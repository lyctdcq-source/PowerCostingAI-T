# -*- coding: utf-8 -*-
"""《基本信息》T1 说明书受控抽取器（按单项工程边界精确切分 + 100% 标 pending + 异常标 conflict）。

解析《施工图设计说明书》（如 1.9.1 主要技术特性各单项工程小节），准确识别：
- 电压等级（按「3）电压等级：」行提取，不跨段串页误判 110kV/220kV）
- 回路类型（单回路 / 双回路，严格对齐母版下拉字典）
- 线路亘长（支持「新建线路长」「新建线路全长」「线路路径长度」）
- 导线型号、地线1型号（OPGW）与地线2型号（JLB/OPGW）
- 地形比例（校验总和 ≤ 100%，显式注明平地余数）
- 人力/汽车运距（自动捕获单位疑似笔误如「15m」并标 conflict 供一键采纳）
"""
import copy
import re
from pathlib import Path

from .. import cache
from ..provenance import make_evidence, make_prov

TERRAIN_COLS = (
    "丘陵（%）",
    "泥沼（%）",
    "一般山地（%）",
    "河网（%）",
    "高山大岭（%）",
    "峻岭（%）",
    "沙漠（%）",
)

_SEG_SPLIT_RE = re.compile(r"(?:^|\n)\s*1\s*[)）]\s*线路名称\s*[：:]")
_LINE_NAME_RE = re.compile(r"1\s*[)）]\s*线路名称\s*[：:]\s*([^\n。；;]{4,70})")
_VOLT_RE = re.compile(r"电压等级\s*[：:]\s*(1000|750|500|330|220|110|66|35)\s*kV", re.IGNORECASE)
_CIRC_RE = re.compile(r"回路数\s*[：:]\s*([^\n。]{2,40})")
_LEN_RE = re.compile(r"(?:线路长度\s*[：:]\s*)?(?:新建)?线路(?:全?长|路径长度|长度)\s*[：:为约]?\s*(\d+(?:\.\d+)?)\s*km", re.IGNORECASE)
_COND_RE = re.compile(r"导线型号\s*[：:]\s*([^\n。；;]{4,70})")
_GW_RE = re.compile(r"地线型号\s*[：:]\s*([\s\S]{4,360}?)(?=\n\s*(?:1[3-9]|2\d)\s*[)）]|\n\s*\n|$)")
_OPGW_RE = re.compile(r"(OPGW[-A-Za-z0-9/.+]+)", re.IGNORECASE)
_JLB_RE = re.compile(r"(JLB[A-Za-z0-9/-]+|GJ-\d+)", re.IGNORECASE)
_GW_LEN_CLAUSE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:km|千米|公里)", re.IGNORECASE)
_ALT_RE = re.compile(r"(?:沿线)?海拔\s*[：:]?\s*(\d{3,4})\s*[～~\-—至]\s*(\d{3,4})\s*(?:米|m)?", re.IGNORECASE)
_ALT_SINGLE_RE = re.compile(r"(?:平均|沿线)海拔(?:高程)?\s*[：:为约]?\s*(\d{3,4}(?:\.\d+)?)\s*(?:米|m)", re.IGNORECASE)
_TOWER_COUNT_SEG_RE = re.compile(r"(?:全线|本工程|本期|线路)?新建(?:自立式)?(?:杆塔|铁塔)(?:共计|共|数量)?\s*[：:为约]?\s*(\d{1,4})\s*基")
_TOWER_COUNT_VOLT_RE = re.compile(r"(?:1000|750|500|330|220|110|66|35)\s*kV\s*线路[^。；;\n]{0,30}?杆塔(?:数量|共计|共)?\s*[：:为约]?\s*(\d{1,4})\s*基", re.IGNORECASE)
_ICE_RE = re.compile(r"覆冰\s*([0-9.、，,/～~\-]+\s*mm)", re.IGNORECASE)
_ICE_SEG_LEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*mm\s*冰区[^，,；;。]{0,16}?(\d+(?:\.\d+)?)\s*km", re.IGNORECASE)
_WIND_RE = re.compile(r"(?:基本|设计|最大)风速\s*[：:为]?\s*(\d+(?:\.\d+)?)\s*m/s", re.IGNORECASE)
_TERRAIN_RE = re.compile(r"(平地|丘陵|一般山地|山地|高山大岭|高山|峻岭|泥沼|河网|沙漠)\s*(\d+(?:\.\d+)?)\s*[%％]")
_SMALL_DIST_RE = re.compile(r"(?:小运距离|人力运距)\s*[：:]?\s*(\d+(?:\.\d+)?)\s*(km|m|公里|米)", re.IGNORECASE)
_CAR_DIST_RE = re.compile(r"(?:工地运距|汽车运距)\s*[：:]?\s*(\d+(?:\.\d+)?)\s*(km|m|公里|米)", re.IGNORECASE)

# 内部统一 .strip() 清理尾随空格（P2-6a），导出侧由 template_writer 按 .strip() 匹配母版字典
_PROVINCE_RULES = (
    (re.compile(r"广州"), "广东(广州)"),
    (re.compile(r"深圳"), "广东(深圳)"),
    (re.compile(r"(?:佛山|东莞|中山|珠海|江门|惠州|肇庆)"), "广东(粤港澳大湾区城市)"),
    (re.compile(r"广东"), "广东(其他地区)"),
    (re.compile(r"(?:广西|南宁|柳州|桂林|百色)"), "广西"),
    (re.compile(r"(?:云南|昆明|曲靖|玉溪|楚雄|红河|大理|昭通|普洱|文山|保山|丽江|临沧)"), "云南"),
    (re.compile(r"(?:贵州|贵阳|遵义|六盘水|毕节|黔)"), "贵州"),
    (re.compile(r"(?:海南|海口|三亚)"), "海南"),
)


def _select_dominant_ground_wires(gw_ctx: str, total_length_km: float | None = None) -> tuple[str | None, str | None, bool, str]:
    """P1-10a：按长度占比选取主力地线1/地线2（不因首段短出线如 4.409km 丢掉占 91% 的主力型号）。

    返回 `(gw1, gw2, selected_by_length, note)`。
    """
    raw = str(gw_ctx or "").strip()
    if not raw:
        return None, None, False, ""

    # 剥离中文折行断词，便于逐句解析长度与型号
    cleaned = re.sub(r"\s*\n\s*", "", raw)
    clauses = [c.strip() for c in re.split(r"[。；;]+", cleaned) if c.strip()]
    parsed_clauses: list[dict] = []
    explicit_sum = 0.0
    for cl in clauses:
        opgws = _OPGW_RE.findall(cl)
        jlbs = _JLB_RE.findall(cl)
        if not opgws and not jlbs:
            continue
        m_len = _GW_LEN_CLAUSE_RE.search(cl)
        cl_len = float(m_len.group(1)) if m_len else None
        is_rem = bool(re.search(r"(其余|剩余|其他区段|其它区段|余下)", cl))
        if cl_len is not None:
            explicit_sum += cl_len
        parsed_clauses.append({
            "text": cl,
            "opgws": opgws,
            "jlbs": jlbs,
            "len": cl_len,
            "is_rem": is_rem,
            "is_dual_same": ("两根" in cl or "2根" in cl or "2 根" in cl),
        })

    if not parsed_clauses:
        return None, None, False, ""

    # 若仅单一句段或均无分段长度差异，直接按原顺序提取
    has_multi_clauses = len(parsed_clauses) > 1 and any(c["len"] is not None or c["is_rem"] for c in parsed_clauses)
    if not has_multi_clauses:
        all_op = _OPGW_RE.findall(cleaned)
        all_jlb = _JLB_RE.findall(cleaned)
        gw1 = all_op[0] if all_op else (all_jlb[0] if all_jlb else None)
        if all_op and all_jlb:
            gw2 = all_jlb[0]
        elif len(all_op) > 1:
            gw2 = all_op[1]
        elif all_op and ("两根" in cleaned or "2根" in cleaned or "2 根" in cleaned):
            gw2 = all_op[0]
        else:
            gw2 = None
        return gw1, gw2, False, ""

    # 多区段地线：按长度占比加权选主力型号
    op_weights: dict[str, float] = {}
    jlb_weights: dict[str, float] = {}
    dual_same_weight = 0.0
    for c in parsed_clauses:
        if c["len"] is not None:
            w = c["len"]
        elif c["is_rem"]:
            if total_length_km is not None and total_length_km > explicit_sum:
                w = round(float(total_length_km) - explicit_sum, 3)
            else:
                w = max(100.0, explicit_sum * 5.0)
        else:
            w = 1.0
        for op in c["opgws"]:
            op_weights[op] = round(op_weights.get(op, 0.0) + w, 3)
        for jl in c["jlbs"]:
            jlb_weights[jl] = round(jlb_weights.get(jl, 0.0) + w, 3)
        if c["is_dual_same"] and c["opgws"] and not c["jlbs"]:
            dual_same_weight += w

    best_op = max(op_weights.items(), key=lambda kv: kv[1])[0] if op_weights else None
    best_jlb = max(jlb_weights.items(), key=lambda kv: kv[1])[0] if jlb_weights else None
    gw1 = best_op or best_jlb
    if best_op and best_jlb:
        gw2 = best_jlb
    elif len(op_weights) > 1:
        ordered_ops = [k for k, _ in sorted(op_weights.items(), key=lambda kv: -kv[1])]
        gw2 = ordered_ops[1]
    elif best_op and dual_same_weight > 0:
        gw2 = best_op
    else:
        gw2 = None

    tot_w = sum(op_weights.values()) or sum(jlb_weights.values())
    best_w = op_weights.get(best_op, 0.0) if best_op else jlb_weights.get(best_jlb, 0.0)
    pct_str = f"（长度占比约 {best_w / tot_w * 100:.1f}%）" if tot_w > 0 else ""
    note = f"按长度占比选取主力地线{pct_str}"
    return gw1, gw2, True, note


def _parse_terrain_from_text(text: str) -> dict[str, float]:
    """从文本片段解析地形比例（包含 7 个模板地形列及可选原文平地%）。"""
    out: dict[str, float] = {}
    for tk, tv in _TERRAIN_RE.findall(str(text or "")):
        val = float(tv)
        if tk == "丘陵":
            out["丘陵（%）"] = val
        elif tk in ("一般山地", "山地"):
            out["一般山地（%）"] = val
        elif tk in ("高山大岭", "高山"):
            out["高山大岭（%）"] = val
        elif tk == "峻岭":
            out["峻岭（%）"] = val
        elif tk == "泥沼":
            out["泥沼（%）"] = val
        elif tk == "河网":
            out["河网（%）"] = val
        elif tk == "沙漠":
            out["沙漠（%）"] = val
        elif tk == "平地":
            out["平地（%）"] = val
    return out


def build_project_terrain_blocks(
    base_terrain: dict | None,
    block_text: str = "",
) -> tuple[dict[str, dict[str, float]], float | None, float | None]:
    """构建单个单项工程的三行地形块（架线/运输/杆塔，仅含 7 个模板列）及隐含/原文平地（%）。"""
    ter = base_terrain if isinstance(base_terrain, dict) else {}
    base_7: dict[str, float] = {}
    for k in TERRAIN_COLS:
        v = ter.get(k)
        if isinstance(v, (int, float)):
            base_7[k] = round(float(v), 1)
    explicit_flat = round(float(ter["平地（%）"]), 1) if isinstance(ter.get("平地（%）"), (int, float)) else None

    def _parse_specific(label_rx: str) -> dict[str, float] | None:
        if not block_text:
            return None
        m_sp = re.search(label_rx + r"[^\n。；;]{0,80}", block_text)
        if not m_sp:
            return None
        parsed = _parse_terrain_from_text(m_sp.group(0))
        only_7 = {k: round(float(parsed[k]), 1) for k in TERRAIN_COLS if k in parsed}
        return only_7 if only_7 else None

    t_str = _parse_specific(r"架线地形") or dict(base_7)
    t_trn = _parse_specific(r"(?:工地)?运输地形") or dict(base_7)
    t_twr = _parse_specific(r"(?:杆塔|基础)地形") or dict(base_7)
    blocks = {
        "架线地形": dict(t_str),
        "运输地形": dict(t_trn),
        "杆塔地形": dict(t_twr),
    }
    if t_str:
        flat_pct = round(max(0.0, 100.0 - sum(t_str.values())), 1)
    elif explicit_flat is not None:
        flat_pct = explicit_flat
    else:
        flat_pct = None
    return blocks, flat_pct, explicit_flat


def evaluate_car_haul_guard(
    car_km,
    human_km,
    *,
    existing_conflict: list[dict] | None = None,
    raw_m_val: float | None = None,
) -> tuple[list[dict] | None, bool, str, str]:
    """汽车运距物理合理性守卫：拦截疑似单位笔误（如 15m -> 0.015km < human_km 或 < 0.2km），将物理合理候选置顶并强制人工显式裁决。"""
    if not isinstance(car_km, (int, float)):
        return None, False, "", ""
    car_val = float(car_km)
    hum_val = float(human_km) if isinstance(human_km, (int, float)) else None
    below_human = hum_val is not None and car_val < hum_val
    below_min = car_val < 0.2
    phys_suspect = below_human or below_min

    if existing_conflict:
        cands = [dict(c) for c in existing_conflict if isinstance(c, dict)]
        min_valid = max(0.2, hum_val if hum_val is not None else 0.0)
        cands.sort(
            key=lambda c: (
                0 if isinstance(c.get("value"), (int, float)) and float(c["value"]) >= min_valid else 1
            )
        )
        req_explicit = bool(
            phys_suspect
            or raw_m_val is not None
            or any("笔误" in str(c.get("label") or "") or "→" in str(c.get("label") or "") for c in cands)
        )
        if below_human:
            warn = f"疑似单位笔误：{car_val:g}km 低于人力运距（{hum_val:g}km），请人工裁决"
        elif below_min:
            warn = f"疑似单位笔误：{car_val:g}km 低于常见汽车运距阈值（0.2km），请人工裁决"
        else:
            warn = "检测到说明书运距单位疑似笔误（原文为 m 而非 km），请人工裁决"
        best_v = cands[0].get("value") if cands else car_val
        if raw_m_val is not None:
            trace = f"原文写「工地运距 {raw_m_val:g}m」（换算 {car_val:g}km），疑似单位笔误，建议核确 {best_v:g} km"
        else:
            trace = f"汽车运距换算为 {car_val:g}km，疑似单位笔误，建议核确 {best_v:g} km"
        return cands, req_explicit, warn, trace

    if phys_suspect:
        cands = []
        if car_val < 0.2 and round(car_val * 1000.0, 3) >= 1.0:
            cand_km = round(car_val * 1000.0, 3)
            cands.append({"label": f"疑似笔误改按公里 ({cand_km:g}km) [推荐]", "value": cand_km})
        cands.append({"label": f"保留当前换算值 ({car_val:g}km)", "value": car_val})
        if below_human:
            warn = f"疑似单位笔误：{car_val:g}km 低于人力运距（{hum_val:g}km），请人工裁决"
        else:
            warn = f"疑似单位笔误：{car_val:g}km 低于常见汽车运距阈值（0.2km），请人工裁决"
        best_v = cands[0].get("value")
        trace = f"汽车运距 {car_val:g}km 低于合理物理阈值（人力运距={hum_val if hum_val is not None else '未知'}km），建议核确 {best_v:g} km"
        return cands, True, warn, trace

    return None, False, "", ""


def _detect_province(text: str) -> str | None:
    s = str(text or "")
    for rx, enum_val in _PROVINCE_RULES:
        if rx.search(s):
            return enum_val.strip()
    return None


_BASE_PERIOD_EXPLICIT_RE = re.compile(
    r"(?:编制基准期|设计基准期|定额基准期|编制日期|出图日期)\s*[：:为]?\s*(20\d{2})\s*(?:年|[./\-])\s*(0?[1-9]|1[0-2])\s*月?",
)
_BASE_PERIOD_CN_RE = re.compile(r"(20\d{2})\s*年\s*(0?[1-9]|1[0-2])\s*月")
_BASE_PERIOD_NUM_RE = re.compile(r"(?<!\d)(20\d{2})\s*[._\-/]\s*(0[1-9]|1[0-2])(?:\D|$)")


def detect_base_period(doc: dict | None, path: str = "", rel: str = "") -> tuple[str | None, str, dict | None]:
    """从设计说明书封面/前言/文件名自动提取「编制基准期」（如 2026年09月），返回 (基准期, 来源说明, evidence)。"""
    pages = (doc or {}).get("pages") or []
    # 1) 优先正文前 5 页显式「编制基准期 / 设计基准期」字段
    for pg in pages[:5]:
        txt = pg.get("text") or ""
        m = _BASE_PERIOD_EXPLICIT_RE.search(txt)
        if m:
            val = f"{int(m.group(1))}年{int(m.group(2)):02d}月"
            pno = int(pg.get("page") or 0) + 1
            bbox = _find_snippet_bbox(pg.get("words") or [], m.group(1))
            ev = make_evidence("说明书编制基准期", rel, page=pno, bbox=bbox, raw_text=m.group(0).strip())
            return val, f"第 {pno} 页正文", ev

    # 2) 其次说明书封面（第 1~2 页）落款年月（如「2026 年09 月」）
    for pg in pages[:2]:
        txt = pg.get("text") or ""
        m = _BASE_PERIOD_CN_RE.search(txt)
        if m:
            val = f"{int(m.group(1))}年{int(m.group(2)):02d}月"
            pno = int(pg.get("page") or 0) + 1
            bbox = _find_snippet_bbox(pg.get("words") or [], m.group(1))
            ev = make_evidence("说明书封面日期", rel, page=pno, bbox=bbox, raw_text=m.group(0).strip())
            return val, f"第 {pno} 页封面", ev
        m_num = _BASE_PERIOD_NUM_RE.search(txt)
        if m_num:
            val = f"{int(m_num.group(1))}年{int(m_num.group(2)):02d}月"
            pno = int(pg.get("page") or 0) + 1
            bbox = _find_snippet_bbox(pg.get("words") or [], m_num.group(1))
            ev = make_evidence("说明书封面日期", rel, page=pno, bbox=bbox, raw_text=m_num.group(0).strip())
            return val, f"第 {pno} 页封面", ev

    # 3) 兜底从文件名提取（如 施工图设计说明书2026.09.pdf）
    for src_name in (Path(str(path or "")).name, Path(str(rel or "")).name):
        if not src_name:
            continue
        m_cn = _BASE_PERIOD_CN_RE.search(src_name)
        if m_cn:
            val = f"{int(m_cn.group(1))}年{int(m_cn.group(2)):02d}月"
            ev = make_evidence("说明书文件名日期", rel or src_name, page=1, bbox=None, raw_text=src_name)
            return val, "文件名", ev
        m_fn = _BASE_PERIOD_NUM_RE.search(src_name)
        if m_fn:
            val = f"{int(m_fn.group(1))}年{int(m_fn.group(2)):02d}月"
            ev = make_evidence("说明书文件名日期", rel or src_name, page=1, bbox=None, raw_text=src_name)
            return val, "文件名", ev

    return None, "", None


def normalize_basic_circuit_enum(raw_circuit: str | None, context_text: str = "") -> tuple[str | None, str]:
    """将回路描述严格归一化至《基本信息》E 列合法枚举（严禁输出非法词条 '双回路'，Q04）。"""
    c = str(raw_circuit or "").strip()
    # 剥离括号附注（如「单回路架设（除两端电站出线采用双回路终端塔预留…」），避免将正常单回误判为单双混架
    c_main = re.sub(r"[（(]除[^）)]*[）)]?", "", c).strip()
    ctx = f"{c_main} {context_text}"
    if c_main in (
        "单回路", "已有一回,新建第二回", "已有一回,新建双回路", "已有一回,新建三回路",
        "已有一回,新建四回路", "已有一回,新建五回路", "同时架设双回路",
        "同时架设三回路", "同时架设四回路", "同时架设六回路",
    ):
        return c_main, ""
    if "单双回" in c_main or "单、双回" in c_main or ("单回" in c_main and "双回" in c_main) or "单双回" in context_text or "单、双回" in context_text:
        return None, f"原文为混架「{c or '单双回'}」，请按同塔双回段与单回段拆分或人工选定母版回路类型"
    if "已有" in ctx and "双回" in ctx:
        return "已有一回,新建双回路", "原文提及既有线路挂建，请人工核认"
    if "已有" in ctx and ("第二回" in ctx or "单回" in ctx):
        return "已有一回,新建第二回", "原文提及既有线路挂建第二回，请人工核认"
    if c_main == "双回路" or ("双回" in c_main and "单回" not in c_main) or ("同塔双回" in ctx and "单回" not in c_main):
        return "同时架设双回路", ""
    if "四回" in c_main:
        return "同时架设四回路", ""
    if "三回" in c_main:
        return "同时架设三回路", ""
    if "单回" in c_main:
        return "单回路", ""
    return None, f"未明确识别回路类型（原文：{c or '无'}），请人工核选"


def _find_snippet_bbox(words, keyword: str):
    if not words or not keyword:
        return None
    hits = [w for w in words if keyword in str(w[4])]
    if not hits:
        return None
    y0 = hits[0][1]
    near = [w for w in words if abs(w[1] - y0) <= 6.0]
    if not near:
        near = hits
    return [
        round(min(w[0] for w in near), 1),
        round(min(w[1] for w in near), 1),
        round(max(w[2] for w in near), 1),
        round(max(w[3] for w in near), 1),
    ]


def _locate_field_evidence(pages, pg_s: int, pg_e: int, rel: str, role: str, keywords, raw_text: str = ""):
    """在本线路段覆盖的起止页内按字段关键词精确定位所属行坐标（不误标上一行）。"""
    lo = max(0, pg_s)
    hi = min(len(pages) - 1, max(lo, pg_e))
    for kw in keywords:
        for pi in range(lo, hi + 1):
            bbox = _find_snippet_bbox(pages[pi].get("words") or [], kw)
            if bbox:
                return make_evidence(role, rel, page=pi + 1, bbox=bbox, raw_text=raw_text)
    return make_evidence(role, rel, page=lo + 1, bbox=None, raw_text=raw_text)


def _extract_segments_from_manual(doc, rel: str):
    """基于「1）线路名称：」小节边界精确切分各单项工程概况块，绝不跨段串页。"""
    pages = doc["pages"]
    # 收集包含主要技术特性的连续页区间
    tech_pages = []
    for pg in pages:
        t = pg.get("text") or ""
        if any(k in t for k in ("1）线路名称", "1)线路名称", "主要技术特性", "地形系数", "小运距离")):
            tech_pages.append(pg["page"])
    if not tech_pages:
        return []

    p_start = max(0, min(tech_pages))
    p_end = min(len(pages) - 1, max(tech_pages) + 1)

    # 拼装带页号标记的文本流，按 `1）线路名称：` 切分成独立单项工程块
    chunks = []
    page_offsets = []  # (char_start, page_idx)
    buf = []
    pos = 0
    for pi in range(p_start, p_end + 1):
        txt = pages[pi].get("text") or ""
        page_offsets.append((pos, pi))
        buf.append(txt)
        pos += len(txt) + 1
    combined = "\n".join(buf)

    def _page_of_offset(char_pos: int) -> int:
        best_p = p_start
        for off, pi in page_offsets:
            if off <= char_pos:
                best_p = pi
            else:
                break
        return best_p

    matches = list(_SEG_SPLIT_RE.finditer(combined))
    if matches:
        for i, m in enumerate(matches):
            s_pos = m.start()
            e_pos = matches[i + 1].start() if i + 1 < len(matches) else min(len(combined), s_pos + 3200)
            block = combined[s_pos:e_pos]
            # 截断到 19）或汇总表之前，避免吸进下一章节
            m_stop = re.search(r"\n\s*(?:1\.9\.2|2\.|二、|序\s*\n\s*号)", block)
            if m_stop:
                block = block[:m_stop.start()]
            if any(k in block for k in ("电压等级", "导线型号", "线路长度")):
                pg_s = _page_of_offset(s_pos)
                pg_e = _page_of_offset(max(s_pos, s_pos + len(block) - 1))
                chunks.append((block, pg_s, pg_e))

    segments = []
    for idx, (block, pg_s, pg_e) in enumerate(chunks, 1):
        # 优先在「3）电压等级：」字段内识别电压，彻底杜绝跨段串电压
        m_v = _VOLT_RE.search(block)
        kv = f"{m_v.group(1)}kV" if m_v else ("110kV" if "110kV" in block[:220] else "220kV")

        # 回路数（Q04：严格对齐母版 $C$1:$C$10 枚举，严禁输出非法词条 '双回路'）
        m_c = _CIRC_RE.search(block)
        c_txt = m_c.group(1).strip() if m_c else ""
        circuit, circuit_note = normalize_basic_circuit_enum(c_txt, block[:260])

        # 新建线路长度（支持「新建线路长49.237km」与「新建线路全长18.595km」）
        m_len = _LEN_RE.search(block)
        length_km = float(m_len.group(1)) if m_len else None

        # 导线型号与分裂数（≥220kV 识别 2× → 二分裂，剥离前缀对齐母版下拉）
        m_cond = _COND_RE.search(block)
        cond_raw = m_cond.group(1).strip() if m_cond else ""
        m_cond_code = re.search(r"(?:(\d)\s*[×*xX]\s*)?(JL\d*/\w+[-\w/]+|LGJ-\d+/\d+)", cond_raw, re.IGNORECASE)
        conductor = m_cond_code.group(2).upper() if m_cond_code else (cond_raw[:32] or None)
        bundle = None
        if int(re.search(r"\d+", kv).group(0)) >= 220 and m_cond_code:
            n_b = int(m_cond_code.group(1)) if m_cond_code.group(1) else 1
            bundle = {1: "无", 2: "二分裂", 4: "四分裂", 6: "六分裂", 8: "八分裂"}.get(n_b)

        # 地线 1 / 地线 2（P1-10a：多区段按长度占比选取主力型号，不因首段短出线丢掉 91% 主力型号）
        m_gw = _GW_RE.search(block)
        gw_ctx = m_gw.group(1) if m_gw else ""
        gw1, gw2, gw_by_len, gw_note_extra = _select_dominant_ground_wires(gw_ctx, total_length_km=length_km)

        # 地形比例（本单项工程独立地形块 + 隐含平地%）
        terrain = _parse_terrain_from_text(block)
        proj_terrain_blocks, proj_flat_pct, proj_explicit_flat = build_project_terrain_blocks(terrain, block)

        # 运距与笔误冲突检测
        m_sm = _SMALL_DIST_RE.search(block)
        human_km = None
        if m_sm:
            v, u = float(m_sm.group(1)), m_sm.group(2).lower()
            human_km = round(v / 1000.0, 3) if u in ("m", "米") else v

        m_car = _CAR_DIST_RE.search(block)
        car_km = None
        car_conflict = None
        car_raw_m = None
        if m_car:
            v, u = float(m_car.group(1)), m_car.group(2).lower()
            if u in ("m", "米") and v >= 5:
                car_km = round(v / 1000.0, 3)
                car_raw_m = float(v)
                car_conflict = [
                    {"label": f"疑似笔误改按公里 ({v:g}km) [推荐]", "value": float(v)},
                    {"label": f"按原文单位换算 ({v:g}m → {car_km:g}km)", "value": car_km},
                ]
            elif u in ("m", "米"):
                car_km = round(v / 1000.0, 3)
                car_raw_m = float(v)
            else:
                car_km = v
        car_conflict, car_req_exp, car_warn, car_trace = evaluate_car_haul_guard(
            car_km, human_km, existing_conflict=car_conflict, raw_m_val=car_raw_m
        )

        # 海拔（区间中值或单值）、多冰区、风速与本单项工程新建塔基数
        m_alt = _ALT_RE.search(block)
        alt_raw_txt = ""
        if m_alt:
            alt_mid = (float(m_alt.group(1)) + float(m_alt.group(2))) / 2.0
            avg_alt = int(round(alt_mid))
            alt_raw_txt = m_alt.group(0)
        else:
            m_alt_s = _ALT_SINGLE_RE.search(block)
            if m_alt_s:
                avg_alt = int(round(float(m_alt_s.group(1))))
                alt_raw_txt = m_alt_s.group(0)
            else:
                avg_alt = None
        m_tc = _TOWER_COUNT_SEG_RE.search(block)
        seg_tower_count = int(m_tc.group(1)) if m_tc else None
        m_ice = _ICE_RE.search(block)
        ice_nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", m_ice.group(1))] if m_ice else []
        ice_mm = ice_nums[0] if ice_nums else None
        ice_splits = [(float(im), float(lk)) for im, lk in _ICE_SEG_LEN_RE.findall(block)]
        m_wind = _WIND_RE.search(block)
        wind_ms = float(m_wind.group(1)) if m_wind else None
        if wind_ms is not None and wind_ms == int(wind_ms):
            wind_ms = int(wind_ms)
        m_lname = _LINE_NAME_RE.search(block)
        line_title = re.sub(r"\s+", "", m_lname.group(1)) if m_lname else None

        # 生成脱敏且语义清晰的唯一线路段名称（供 LineSegmentRegistry 全局共享）
        is_pi = ("π" in block[:180] or "Π" in block[:180])
        is_dbl_flag = bool(circuit and "双回" in circuit)
        suffix = f"{kv}{'双回' if is_dbl_flag else ''}{'π接段' if is_pi else '主干段'}"
        seg_name = f"线路段{idx}（{suffix}）"

        ev_map = {
            "head": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书技术特性", ("电压等级", "回路数", "1）线路名称"), block[:120].replace("\n", " ")),
            "length": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书线路长度", ("线路长度", "新建线路"), m_len.group(0) if m_len else ""),
            "alt": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书沿线海拔", ("沿线海拔", "海拔"), alt_raw_txt),
            "ice": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书气象条件", ("覆冰", "气象条件"), m_ice.group(0) if m_ice else ""),
            "wind": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书设计风速", ("基本风速", "设计风速", "气象条件"), m_wind.group(0) if m_wind else ""),
            "cond": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书导线选型", ("导线型号",), m_cond.group(0)[:100] if m_cond else ""),
            "gw": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书地线选型", ("地线型号", "OPGW"), gw_ctx[:100].replace("\n", " ") if gw_ctx else ""),
            "human": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书人力运距", ("小运距离", "人力运距", "16）运距"), m_sm.group(0) if m_sm else ""),
            "car": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书汽车运距", ("工地运距", "汽车运距", "16）运距"), m_car.group(0) if m_car else ""),
            "terrain": _locate_field_evidence(pages, pg_s, pg_e, rel, "说明书地形系数", ("地形系数", "丘陵", "山地"), "地形比例"),
        }

        base_seg = {
            "seg_name": seg_name,
            "kv": kv,
            "circuit": circuit,
            "circuit_note": circuit_note,
            "conductor": conductor,
            "gw1": gw1,
            "gw2": gw2,
            "gw_by_length": gw_by_len,
            "gw_note_extra": gw_note_extra,
            "length_km": length_km,
            "tower_count": seg_tower_count,
            "human_km": human_km,
            "car_km": car_km,
            "car_conflict": car_conflict,
            "car_require_explicit": car_req_exp,
            "car_warning": car_warn,
            "car_trace": car_trace,
            "terrain": terrain,
            "terrain_blocks": proj_terrain_blocks,
            "flat_pct": proj_flat_pct,
            "explicit_flat_pct": proj_explicit_flat,
            "avg_alt": avg_alt,
            "ice_mm": ice_mm,
            "ice_zones": ice_nums,
            "wind_ms": wind_ms,
            "bundle": bundle,
            "line_title": line_title,
            "sub_project_idx": idx,
            "project_id": f"proj_{idx}",
            "ev_map": ev_map,
        }
        # 仅当各冰区长度之和与总亘长守恒（<=0.1km）时在说明书侧拆行，否则保留总亘长交由材料清册三冰区完整展开（#41）
        if len(ice_splits) > 1 and (length_km is None or abs(sum(x[1] for x in ice_splits) - float(length_km)) <= 0.1):
            for iz, iz_len in ice_splits:
                segments.append({
                    **base_seg,
                    "seg_name": f"{seg_name}·{iz:g}mm冰区",
                    "length_km": iz_len,
                    "ice_mm": iz,
                    "ice_zones": [iz],
                })
        else:
            segments.append(base_seg)
    return segments


def parse_basic_info_pdf(path, rel_path="", *, total_towers=None, cache_dir=None, llm_extract_fn=None):
    """解析设计说明书产出《基本信息》行集（Tier 1 优先 Text LLM 全量章节语义抽取+引用锚定，不可用时回退正则）。"""
    doc = cache.get_doc_features(path, cache_dir=cache_dir)
    rel = (rel_path or "").replace("\\", "/")

    used_llm = False
    project_name_llm = None
    segs = []
    if callable(llm_extract_fn):
        try:
            llm_res = llm_extract_fn(doc.get("pages") or [], rel)
            if isinstance(llm_res, dict) and llm_res.get("segments"):
                project_name_llm = llm_res.get("project_name")
                for llm_idx, ls in enumerate(llm_res["segments"], 1):
                    locs = ls.get("evidence_locs") or {}
                    ev_map = {}
                    role_labels = {
                        "head": "说明书技术特性(LLM)", "length": "说明书线路长度(LLM)",
                        "alt": "说明书沿线海拔(LLM)", "ice": "说明书气象条件(LLM)",
                        "wind": "说明书设计风速(LLM)",
                        "cond": "说明书导线选型(LLM)", "gw": "说明书地线选型(LLM)",
                        "human": "说明书人力运距(LLM)", "car": "说明书汽车运距(LLM)",
                        "terrain": "说明书地形系数(LLM)",
                    }
                    for ek, elbl in role_labels.items():
                        loc = locs.get(ek) or {}
                        ev_map[ek] = make_evidence(
                            elbl, rel,
                            page=loc.get("page") or 1,
                            bbox=loc.get("bbox"),
                            raw_text=loc.get("quote") or "",
                        )
                    raw_title = str(ls.get("segment_title") or ls.get("line_title") or "").strip()
                    clean_title = re.sub(r"\s+", "", raw_title) if raw_title else None
                    sub_p_idx = int(ls["sub_project_idx"]) if ls.get("sub_project_idx") is not None else llm_idx
                    proj_id = str(ls.get("project_id") or f"proj_{sub_p_idx}")
                    raw_circ_in = ls.get("circuit") or ls.get("raw_circuit")
                    circ_ctx = " ".join(
                        str(x) for x in (ls.get("raw_circuit") or "", clean_title or "", ls.get("seg_name") or "", ls.get("circuit_note") or "")
                        if x
                    )
                    norm_circ, c_note = normalize_basic_circuit_enum(raw_circ_in, circ_ctx)
                    if not c_note and ls.get("circuit_note"):
                        c_note = str(ls["circuit_note"])
                    ls_ter = ls.get("terrain") or {}
                    proj_tb, proj_flat_pct, proj_exp_flat = build_project_terrain_blocks(ls_ter)
                    car_cands, car_req_exp, car_warn, car_trace = evaluate_car_haul_guard(
                        ls.get("car_km"),
                        ls.get("human_km"),
                        existing_conflict=ls.get("car_conflict"),
                    )
                    if ls.get("car_require_explicit"):
                        car_req_exp = True
                    if ls.get("car_warning") and not car_warn:
                        car_warn = str(ls["car_warning"])
                    segs.append({
                        "seg_name": ls["seg_name"],
                        "kv": ls["kv"],
                        "circuit": norm_circ,
                        "circuit_note": c_note,
                        "conductor": ls.get("conductor"),
                        "bundle": ls.get("bundle"),
                        "gw1": ls.get("gw1"),
                        "gw2": ls.get("gw2"),
                        "length_km": ls.get("length_km"),
                        "human_km": ls.get("human_km"),
                        "car_km": ls.get("car_km"),
                        "car_conflict": car_cands,
                        "car_require_explicit": car_req_exp,
                        "car_warning": car_warn,
                        "car_trace": car_trace,
                        "terrain": ls_ter,
                        "terrain_blocks": proj_tb,
                        "flat_pct": proj_flat_pct,
                        "explicit_flat_pct": proj_exp_flat,
                        "avg_alt": ls.get("avg_alt"),
                        "ice_mm": ls.get("ice_mm"),
                        "ice_zones": ls.get("ice_zones") or ([ls["ice_mm"]] if ls.get("ice_mm") is not None else []),
                        "wind_ms": ls.get("wind_ms"),
                        "line_title": clean_title,
                        "sub_project_idx": sub_p_idx,
                        "project_id": proj_id,
                        "ev_map": ev_map,
                        "grounded": ls.get("grounded") or {},
                        "self_conf": float(ls.get("self_conf") or 0.85),
                    })
                used_llm = bool(segs)
        except Exception:  # noqa: BLE001
            segs = []

    det_segs = _extract_segments_from_manual(doc, rel)
    if not segs:
        segs = det_segs
    elif det_segs:
        # P1-10a：LLM 路径用确定性章节解析补全缺失海拔、按长度占比校正主力地线，并注入分工程塔基数基准
        det_by_pid = {str(ds.get("project_id") or ""): ds for ds in det_segs if ds.get("project_id")}
        for i_s, ls in enumerate(segs):
            pid_s = str(ls.get("project_id") or f"proj_{ls.get('sub_project_idx') or (i_s + 1)}")
            ds = det_by_pid.get(pid_s) or (det_segs[i_s] if i_s < len(det_segs) else None)
            if not ds:
                continue
            if ls.get("avg_alt") is None and ds.get("avg_alt") is not None:
                ls["avg_alt"] = ds["avg_alt"]
                if ds.get("ev_map", {}).get("alt"):
                    ls.setdefault("ev_map", {})["alt"] = ds["ev_map"]["alt"]
            if ds.get("gw_by_length"):
                if ds.get("gw1"):
                    ls["gw1"] = ds["gw1"]
                if ds.get("gw2"):
                    ls["gw2"] = ds["gw2"]
                ls["gw_by_length"] = True
                ls["gw_note_extra"] = ds.get("gw_note_extra") or ""
                if ds.get("ev_map", {}).get("gw"):
                    ls.setdefault("ev_map", {})["gw"] = ds["ev_map"]["gw"]
            if ls.get("tower_count") is None and ds.get("tower_count") is not None:
                ls["tower_count"] = ds["tower_count"]

    sum_seg_len = round(sum(s["length_km"] for s in segs if s["length_km"]), 3)
    # Only an explicit project-wide total can serve as a second measurement.
    totals = {}
    for page_no, page in enumerate(doc.get("pages") or [], 1):
        for match in re.finditer(
            r"(?:本工程|本项目|全工程)(?:新建)?线路总(?:亘长|长度)\s*(?:为|[:：])?\s*([\d.]+)\s*(?:km|千米|公里)",
            page.get("text") or "", re.I,
        ):
            try:
                totals[float(match.group(1))] = f"{rel or Path(path).name} 第 {page_no} 页：{match.group(0)}"
            except ValueError:
                continue
    independent_total_length = None
    if len(totals) == 1:
        length, source = next(iter(totals.items()))
        independent_total_length = {"value": length, "source": source}


    full_head_txt = "\n".join((pg.get("text") or "") for pg in (doc.get("pages") or [])[:16])
    detected_prov = _detect_province(full_head_txt)
    if isinstance(detected_prov, str):
        detected_prov = detected_prov.strip() or None
    detected_base_period, base_period_src, base_period_ev = detect_base_period(doc, path=str(path or ""), rel=rel)

    # P1-10a：提取全线与分工程塔基数基准（供 pipeline.py CHK-01 使用）
    per_project_towers: dict[str, int] = {}
    for i_tc, s_tc in enumerate(segs):
        sp_idx = int(s_tc["sub_project_idx"]) if s_tc.get("sub_project_idx") is not None else (i_tc + 1)
        pid_tc = str(s_tc.get("project_id") or f"proj_{sp_idx}")
        tc_val = s_tc.get("tower_count")
        if tc_val is not None and pid_tc not in per_project_towers:
            per_project_towers[pid_tc] = int(tc_val)

    extracted_total_towers: int | None = None
    tower_count_source = ""
    if per_project_towers:
        extracted_total_towers = sum(per_project_towers.values())
        tower_count_source = f"说明书各单项工程概况合计（{len(per_project_towers)}个工程={extracted_total_towers}基）"
    else:
        volt_cnts = [int(x) for x in _TOWER_COUNT_VOLT_RE.findall(full_head_txt)]
        if volt_cnts:
            extracted_total_towers = sum(volt_cnts)
            tower_count_source = f"说明书概述分电压等级合计（{'+'.join(str(x) for x in volt_cnts)}={extracted_total_towers}基）"
        else:
            m_tot_t = _TOWER_COUNT_SEG_RE.search(full_head_txt)
            if m_tot_t:
                extracted_total_towers = int(m_tot_t.group(1))
                tower_count_source = f"说明书概述新建杆塔（{extracted_total_towers}基）"
    if extracted_total_towers is None and total_towers is not None:
        try:
            extracted_total_towers = int(total_towers)
            tower_count_source = "外部传入塔基数基准"
        except (TypeError, ValueError):
            extracted_total_towers = None

    unique_proj_ids = {
        str(s.get("project_id") or f"proj_{s.get('sub_project_idx') or (i + 1)}")
        for i, s in enumerate(segs)
    }

    rows = []
    projects_meta: dict[str, dict] = {}
    seen_seg_names: dict[str, int] = {}
    for idx, s in enumerate(segs):
        sub_p_idx = int(s["sub_project_idx"]) if s.get("sub_project_idx") is not None else (idx + 1)
        proj_id = str(s.get("project_id") or f"proj_{sub_p_idx}")
        ter = s.get("terrain") or {}
        proj_tb = s.get("terrain_blocks")
        proj_flat = s.get("flat_pct")
        explicit_flat = s.get("explicit_flat_pct")
        if proj_tb is None:
            proj_tb, proj_flat, explicit_flat = build_project_terrain_blocks(ter)
        flat_pct = explicit_flat if explicit_flat is not None else ter.get("平地（%）")
        non_flat_sum = round(sum(float(ter[k]) for k in TERRAIN_COLS if isinstance(ter.get(k), (int, float))), 1)
        if flat_pct is not None:
            ter_note_extra = f"（其余 {float(flat_pct):g}% 为平地，母版隐含余数=100%-{non_flat_sum:g}%）"
        elif non_flat_sum > 0 and non_flat_sum < 100.0:
            ter_note_extra = f"（隐含平地={round(100.0 - non_flat_sum, 1):g}%，由100%-7项地形合计自动推导）"
        else:
            ter_note_extra = ""

        # Q13：设计风速 >= 30m/s 如实填数值；< 30m/s（如 27m/s）保守置 None 并标 pending 附原文说明
        raw_wind = s.get("wind_ms")
        wind_out = raw_wind if (raw_wind is not None and float(raw_wind) >= 30.0) else None
        ice_zones = s.get("ice_zones") or []
        multi_ice_note = (
            f"；原文含多冰区({'/'.join(f'{z:g}' for z in ice_zones)}mm)，待与材料清册冰区分段表合并或人工拆分"
            if len(ice_zones) > 1
            else ""
        )

        # 确保线路段名称在全工作簿唯一，防下游表外键碰撞
        raw_seg_name = str(s.get("seg_name") or f"线路段{sub_p_idx}").strip()
        if raw_seg_name in seen_seg_names:
            seen_seg_names[raw_seg_name] += 1
            seg_name_uniq = f"{raw_seg_name}·段{seen_seg_names[raw_seg_name]}"
        else:
            seen_seg_names[raw_seg_name] = 1
            seg_name_uniq = raw_seg_name

        # 严禁用全工程总称覆盖多个独立单项工程；仅在全工程仅 1 个单项工程且缺失独立名称时才回退 project_name_llm
        row_proj_name = s.get("line_title") or (
            project_name_llm if (project_name_llm and len(unique_proj_ids) == 1) else "输电线路工程（待核对工程全称）"
        )

        out = {
            "单项工程名称": row_proj_name,
            "电压等级": s["kv"],
            "设计阶段": "施工图预算",
            "线路段名称": seg_name_uniq,
            "回路类型": s["circuit"],
            "导线型号": s["conductor"],
            "地线1型号": s["gw1"],
            "地线2型号": s["gw2"],
            "线路亘长（km）": s["length_km"],
            "人力运距（km）": s["human_km"],
            "汽车运距（km）": s["car_km"],
            "地形类型": "架线地形",
            "丘陵（%）": ter.get("丘陵（%）"),
            "泥沼（%）": ter.get("泥沼（%）"),
            "一般山地（%）": ter.get("一般山地（%）"),
            "河网（%）": ter.get("河网（%）"),
            "高山大岭（%）": ter.get("高山大岭（%）"),
            "峻岭（%）": ter.get("峻岭（%）"),
            "沙漠（%）": ter.get("沙漠（%）"),
            "省份和地区": detected_prov,
            "编制基准期": detected_base_period,
            "导线分裂数": s.get("bundle"),
            "架线方式": "张力架线",
            "冰区（mm）": s["ice_mm"],
            "设计风速≥30m/s": wind_out,
            "平均海拔高程（m）": s["avg_alt"],
        }

        ev_map = s["ev_map"]
        g_map = s.get("grounded") or {}
        prov = {}
        for k, v in out.items():
            if k in ("线路亘长（km）",):
                ev, g_key = ev_map["length"], "length"
            elif k in ("平均海拔高程（m）",):
                ev, g_key = ev_map["alt"], "alt"
            elif k in ("冰区（mm）",):
                ev, g_key = ev_map["ice"], "ice"
            elif k in ("设计风速≥30m/s",):
                ev, g_key = ev_map.get("wind") or ev_map["ice"], "wind"
            elif k in ("导线型号", "导线分裂数"):
                ev, g_key = ev_map["cond"], "cond"
            elif k in ("地线1型号", "地线2型号"):
                ev, g_key = ev_map["gw"], "gw"
            elif k in ("人力运距（km）",):
                ev, g_key = ev_map["human"], "human"
            elif k in ("汽车运距（km）",):
                ev, g_key = ev_map["car"], "car"
            elif k in ("电压等级", "回路类型", "线路段名称", "单项工程名称", "设计阶段", "省份和地区"):
                ev, g_key = ev_map["head"], "head"
            else:
                ev, g_key = ev_map["terrain"], "terrain"

            if k == "汽车运距（km）" and s.get("car_conflict"):
                cands = s["car_conflict"]
                p_car = make_prov(
                    "llm_semantic" if used_llm else "extract", conf=0.5, status="conflict", unit="km",
                    machine_value=v,
                    note=s.get("car_warning") or "检测到说明书运距单位疑似笔误（原文为 m 而非 km），请人工裁决",
                    formula_trace=s.get("car_trace") or f"汽车运距 {v:g}km 疑似单位笔误，建议核确 {cands[0]['value']:g} km",
                    evidences=[ev],
                    conflict_candidates=cands,
                )
                if s.get("car_require_explicit"):
                    p_car["require_explicit_choice"] = True
                prov[k] = p_car
            elif k == "设计风速≥30m/s":
                if raw_wind is not None and float(raw_wind) < 30.0:
                    prov[k] = make_prov(
                        "llm_semantic" if used_llm else "extract",
                        conf=0.95, status="empty", unit="m/s",
                        machine_value=None,
                        note=f"设计风速 {raw_wind:g}m/s < 30m/s，按母版规范留空",
                        formula_trace=f"设计风速 {raw_wind:g}m/s < 30m/s → None（按规范留空）",
                        evidences=[ev],
                    )
                elif v is not None:
                    prov[k] = make_prov(
                        "llm_semantic" if used_llm else "extract",
                        conf=0.78 if used_llm else 0.88, status="llm_pending" if used_llm else "pending", unit="m/s",
                        machine_value=v,
                        note=f"总说明提取设计风速 {v:g}m/s (≥30m/s)，请核对确认",
                        evidences=[ev],
                    )
                else:
                    prov[k] = make_prov("extract", conf=0.0, status="empty", unit="m/s", machine_value=None,
                                        note="未在说明书中检出设计风速≥30m/s，按母版规范留空", evidences=[ev])
            elif k == "编制基准期":
                if v:
                    prov[k] = make_prov(
                        "extract", conf=0.88, status="pending",
                        machine_value=v,
                        note=f"由设计说明书{base_period_src}提取编制基准期「{v}」，请确认",
                        formula_trace=f"说明书{base_period_src} → 编制基准期 = {v}",
                        evidences=[base_period_ev] if base_period_ev else [ev],
                    )
                else:
                    prov[k] = make_prov(
                        "extract", conf=0.0, status="empty",
                        machine_value=None,
                        note="说明书封面及文件名未检出编制基准期，留空待人工填报",
                        evidences=[ev],
                    )
            elif k == "省份和地区":
                prov[k] = make_prov(
                    "extract" if v else "constant",
                    conf=0.85 if v else 0.0,
                    status="pending",
                    machine_value=v,
                    note=f"按工程文本地域特征匹配母版枚举「{v}」，请确认" if v else "说明书未明确省份和地区（严禁硬编码默认云南），请人工选定",
                    evidences=[ev],
                )
            elif k == "回路类型" and v is None:
                prov[k] = make_prov(
                    "llm_semantic" if used_llm else "extract",
                    conf=0.0, status="pending",
                    machine_value=None,
                    note=s.get("circuit_note") or "回路类型混架或未明确，请人工核选",
                    evidences=[ev],
                )
            elif k in ("架线方式", "设计阶段", "地形类型"):
                prov[k] = make_prov("constant", conf=0.95, status="confirmed", machine_value=v, note="模板常用预设值", evidences=[ev])
            elif v is not None:
                gw_extra = f"（{s['gw_note_extra']}）" if (k in ("地线1型号", "地线2型号") and s.get("gw_note_extra")) else ""
                extra = (ter_note_extra if k.endswith("（%）") else "") + (multi_ice_note if k == "冰区（mm）" else "") + gw_extra
                if used_llm:
                    is_grounded = bool(g_map.get(g_key, True))
                    conf_val = round(min(0.78, 0.58 + 0.20 * float(s.get("self_conf") or 0.85)), 3)
                    st_val = "llm_pending"
                    g_tag = "原文已锚定" if is_grounded else "待核对原文引述"
                    prov[k] = make_prov(
                        "llm_semantic", conf=conf_val, status=st_val,
                        machine_value=v,
                        note=f"Tier 1 大模型理解说明书抽取（{g_tag}，待人工确认）{extra}",
                        formula_trace=f"LLM 语义抽取：{k} = {v}{extra}",
                        evidences=[ev],
                    )
                else:
                    prov[k] = make_prov(
                        "extract", conf=0.9, status="pending",
                        machine_value=v,
                        note=f"T1 说明书受控抽取，请核对原文后确认{extra}",
                        formula_trace=f"说明书抽取：{k} = {v}{extra}",
                        evidences=[ev],
                    )
            else:
                prov[k] = make_prov("llm_semantic" if used_llm else "extract", conf=0.0, status="empty", machine_value=None)

        rows.append({
            "row_id": f"B{idx + 1}",
            "project_id": proj_id,
            "sub_project_idx": sub_p_idx,
            "out": out,
            "prov": prov,
        })

        if proj_id not in projects_meta:
            projects_meta[proj_id] = {
                "project_id": proj_id,
                "sub_project_idx": sub_p_idx,
                "project_name": out["单项工程名称"],
                "voltage_kv": out["电压等级"],
                "design_stage": out["设计阶段"],
                "province": out["省份和地区"],
                "base_period": out["编制基准期"],
                "human_km": out["人力运距（km）"],
                "car_km": out["汽车运距（km）"],
                "terrain_blocks": copy.deepcopy(proj_tb),
                "flat_pct": proj_flat,
                "generator_transfer": None,
                "tower_count": per_project_towers.get(proj_id),
            }

    # 向下兼容：保留全工程汇总 terrain_blocks（仅含 7 个模板列，供旧调用方/合并导出读取），权威按工程源在 meta["projects"]
    full_txt = "\n".join((pg.get("text") or "") for pg in (doc.get("pages") or [])[:16])

    def _parse_specific_terrain(label_rx: str) -> dict[str, float] | None:
        m_sp = re.search(label_rx + r"[^\n。；;]{0,80}", full_txt)
        if not m_sp:
            return None
        parsed = _parse_terrain_from_text(m_sp.group(0))
        sub = {k: round(float(parsed[k]), 1) for k in TERRAIN_COLS if k in parsed}
        return sub if sub else None

    weighted_ter: dict[str, float] = {}
    tot_w = sum(float(s["length_km"] or 1.0) for s in segs if s.get("terrain"))
    if tot_w > 0:
        for tc in TERRAIN_COLS:
            acc = sum(
                float(s["length_km"] or 1.0) * float((s.get("terrain") or {}).get(tc, 0.0))
                for s in segs
                if s.get("terrain")
            )
            if acc > 0:
                weighted_ter[tc] = round(acc / tot_w, 1)
        s_all = round(sum(weighted_ter.values()), 1)
        if weighted_ter and 99.5 <= s_all <= 100.5 and s_all != 100.0:
            max_k = max(weighted_ter, key=weighted_ter.get)
            weighted_ter[max_k] = round(weighted_ter[max_k] + (100.0 - s_all), 1)

    t_str = _parse_specific_terrain(r"架线地形") or weighted_ter
    t_trn = _parse_specific_terrain(r"(?:工地)?运输地形") or weighted_ter
    t_twr = _parse_specific_terrain(r"(?:杆塔|基础)地形") or weighted_ter
    terrain_blocks = {}
    if t_str or t_trn or t_twr:
        terrain_blocks = {
            "架线地形": dict(t_str),
            "运输地形": dict(t_trn),
            "杆塔地形": dict(t_twr),
        }

    return {
        "rows": rows,
        "source_files": [rel] if rel else [],
        "meta": {
            "segments": len(rows),
            "sum_length_km": sum_seg_len,
            "independent_total_length": independent_total_length,
            "total_towers": extracted_total_towers,
            "per_project_towers": per_project_towers,
            "tower_count_source": tower_count_source,
            "umbrella_project_name": project_name_llm,
            "projects": projects_meta,
            "terrain_blocks": terrain_blocks,
            "extractor_mode": "llm_tier1" if used_llm else "deterministic_regex",
        },
    }
