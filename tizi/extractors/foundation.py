# -*- coding: utf-8 -*-
"""《基础明细表》+《基础库》联动构建与毫秒级 DAG 增量重算器。

流程：
1. 从结构册 T2（已剥离构架的 214 基有效杆塔）自动提取 A/B/C/D 四腿基础型号与备注中的
   排水沟/护坡/挡土墙辅工提示，铺底生成《基础明细表》；
2. 对全线基础型号去重生成《基础库》清单，优先查内置标准基础图集库（std_foundation_lib.csv）
   填充砼量/HRB400/HPB300/尺寸，未命中的加高/非标型号按代号前缀识别基础类型并标 pending；
3. 当用户在《基础库》中修改或通过局部离线 OCR 确认任一型号参数后，调用 recalc_foundation_links(store)
   在 < 10ms 内联动刷新全线《基础明细表》引用该型号的所有塔位参考砼量与钢筋量（零 PDF 重读）。
"""
import csv
import os
import re

from .. import cache
from ..grid_parser import GridCellExtractor
from ..provenance import make_evidence, make_prov
from ..relation.survey_relations import load_aux_rules
from . import foundation_detail as _fd_detail

_FDN_CODE_RE = re.compile(r"^[A-Z]{1,4}\d{3,6}(?:\([0-9.]+\))?$", re.IGNORECASE)
_STD_FDN_HEIGHT_CODE_RE = re.compile(r"^(?:WK|WZ|TW|L|LH|GZZ|GZ)\d", re.IGNORECASE)
_PILE_FDN_CODE_RE = re.compile(r"^(?:GZZ|GZ|WK|WZ|ZK|GZJ)\d", re.IGNORECASE)
_EXCAV_FDN_CODE_RE = re.compile(r"^(?:LH|L)\d", re.IGNORECASE)
_TOWER_ID_GRID_RE = re.compile(r"^N?[A-Z]{1,2}\d+[A-Z]?$", re.IGNORECASE)
_CLAUSE_SPLIT_RE = re.compile(r"[；;。\n]+")
_OTHER_AUX_KW_RE = re.compile(r"(?:排水沟|挡土墙|护坡|小平台)")
_TOTAL_LEN_RE = re.compile(
    r"(?:共计|总长|合计长(?:度)?|共)\s*(?:长|长度|L=)?[度为约]?\s*(\d+(?:\.\d+)?)\s*(?:米|m)",
    re.IGNORECASE,
)
_SEG_LEN_RE = re.compile(
    r"(?:长|长度|L=)[度为约]?\s*(\d+(?:\.\d+)?)\s*(?:米|m)?",
    re.IGNORECASE,
)
_SMALL_PLAT_TOTAL_RE = re.compile(
    r"(?:合计|共计|总|共)\s*(?:方量|挖方量|土方量|挖土方量|开挖方量)?[为约]?\s*(\d+(?:\.\d+)?)\s*(?:方|m3|m³|立方米?)",
    re.IGNORECASE,
)
_SMALL_PLAT_VOL_RE = re.compile(
    r"(?:方量|挖方量|土方量|挖土方量|开挖方量)[为约]?\s*(\d+(?:\.\d+)?)\s*(?:方|m3|m³|立方米?)",
    re.IGNORECASE,
)
_OUTCROP_REM_RE = re.compile(r"(?:立柱|外露|露头)[^。；;\n]{0,20}?(?:加高|高|为)\s*(\d+(?:\.\d+)?)\s*(?:米|m)?")
_EXTRA_EARTH_KEYWORDS = ("小平台", "弃土", "声波透射", "桩检", "填土", "挖方", "分坑")
_STEEL_LATTICE_KINDS = ("角钢塔", "钢管塔")


def _pos_or_none(v):
    """将 <= 0 或无效值清洗为 None，严禁 0.0 流入护壁砼/护壁高/护壁钢筋 T:W 公式。"""
    if v in (None, ""):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f <= 0:
        return None
    return int(f) if f == int(f) else round(f, 4)


def parse_aux_length_m(rem_text: str, keyword: str) -> tuple[bool, float | None, list[float]]:
    """分句解析挡土墙/排水沟/护坡长度(m)：优先采信同句「共X米」，并对同塔多段长度自动求和。"""
    txt = str(rem_text or "").strip()
    if not txt or keyword not in txt:
        return False, None, []

    mentioned = True
    segments: list[float] = []
    other_kws = [k for k in ("排水沟", "挡土墙", "护坡", "小平台") if k != keyword]
    stop_rx = re.compile("|".join(re.escape(k) for k in other_kws))
    pre_len_rx = re.compile(rf"(\d+(?:\.\d+)?)\s*(?:米|m)[^，,；;。]{{0,8}}?{re.escape(keyword)}", re.IGNORECASE)

    for clause in _CLAUSE_SPLIT_RE.split(txt):
        clause = clause.strip()
        if not clause or keyword not in clause:
            continue
        # 若同一子句多次出现同类构筑物（或混有其他辅工），逐次切分局部上下文
        positions = [m.start() for m in re.finditer(re.escape(keyword), clause)]
        for idx_p, pos in enumerate(positions):
            next_pos = positions[idx_p + 1] if idx_p + 1 < len(positions) else len(clause)
            after = clause[pos + len(keyword):next_pos]
            m_stop = stop_rx.search(after)
            if m_stop:
                after = after[:m_stop.start()]
            # 1) 同段显式总长（如「长度6米，共12米」→ 12.0，「长度3米，共6米」→ 6.0）
            m_tot = _TOTAL_LEN_RE.search(after)
            if m_tot:
                segments.append(float(m_tot.group(1)))
                continue
            # 2) 后置长度（如「高度3米，长12米」/「长度30米」）
            m_seg = _SEG_LEN_RE.search(after)
            if m_seg:
                segments.append(float(m_seg.group(1)))
                continue
            # 3) 前置长度（如「12米挡土墙」/「10m护坡」）
            before_start = positions[idx_p - 1] + len(keyword) if idx_p > 0 else 0
            before_ctx = clause[before_start:pos + len(keyword)]
            m_pre = pre_len_rx.search(before_ctx)
            if m_pre:
                segments.append(float(m_pre.group(1)))

    if not segments:
        return mentioned, None, []
    total = round(sum(segments), 3)
    return mentioned, total, segments


_WALL_HEIGHT_RE = re.compile(
    r"(?:墙高|高度|高|H\s*=)\s*[为约]?\s*(\d+(?:\.\d+)?)\s*(?:米|m)",
    re.IGNORECASE,
)


def parse_retaining_wall_segments(rem_text: str) -> list[dict]:
    """解析备注中各段挡土墙的 (height_m, length_m) 明细，供按墙高精准匹配标准断面 m³/m 并按长度加权。"""
    txt = str(rem_text or "").strip()
    if not txt or "挡土墙" not in txt:
        return []
    out_segs: list[dict] = []
    stop_rx = re.compile(r"排水沟|护坡|小平台")
    pre_len_rx = re.compile(r"(\d+(?:\.\d+)?)\s*(?:米|m)[^，,；;。]{0,8}?挡土墙", re.IGNORECASE)

    for clause in _CLAUSE_SPLIT_RE.split(txt):
        clause = clause.strip()
        if not clause or "挡土墙" not in clause:
            continue
        positions = [m.start() for m in re.finditer("挡土墙", clause)]
        for idx_p, pos in enumerate(positions):
            next_pos = positions[idx_p + 1] if idx_p + 1 < len(positions) else len(clause)
            after = clause[pos + len("挡土墙"):next_pos]
            m_stop = stop_rx.search(after)
            if m_stop:
                after = after[:m_stop.start()]
            m_h = _WALL_HEIGHT_RE.search(after)
            h_val = round(float(m_h.group(1)), 2) if m_h else None
            len_val = None
            m_tot = _TOTAL_LEN_RE.search(after)
            if m_tot:
                len_val = float(m_tot.group(1))
            else:
                m_seg = _SEG_LEN_RE.search(after)
                if m_seg:
                    len_val = float(m_seg.group(1))
                else:
                    before_start = positions[idx_p - 1] + len("挡土墙") if idx_p > 0 else 0
                    before_ctx = clause[before_start:pos + len("挡土墙")]
                    m_pre = pre_len_rx.search(before_ctx)
                    if m_pre:
                        len_val = float(m_pre.group(1))
            if h_val is not None or len_val is not None:
                out_segs.append({"height_m": h_val, "length_m": len_val})
    return out_segs


def _lookup_wall_section_for_height(by_height: dict[float, dict], height_m: float) -> tuple[float | None, float | None, dict | None, str]:
    """在标准挡土墙尺寸表中按墙高 H(m) 精确查表或相邻档线性插值，返回 (excav_m3_m, body_m3_m, ref_rec, match_desc)。"""
    if not by_height or height_m is None:
        return None, None, None, ""
    hk = round(float(height_m), 1)
    if hk in by_height:
        rec = by_height[hk]
        if rec.get("engine") == "rapid_onnx_grid" and abs(hk-float(height_m))>1e-6:
            return None, None, None, ""
        return rec.get("excav_m3_per_m"), rec.get("body_m3_per_m"), rec, f"H={hk:g}m"
    sorted_hs = sorted(by_height.keys())
    for i in range(len(sorted_hs) - 1):
        h0, h1 = sorted_hs[i], sorted_hs[i + 1]
        if h0 < hk < h1:
            r0, r1 = by_height[h0], by_height[h1]
            if any(r.get("engine") == "rapid_onnx_grid" for r in (r0,r1)):
                return None, None, None, ""
            t = (hk - h0) / (h1 - h0)
            b0, b1 = r0.get("body_m3_per_m"), r1.get("body_m3_per_m")
            e0, e1 = r0.get("excav_m3_per_m"), r1.get("excav_m3_per_m")
            body = round(b0 + t * (b1 - b0), 3) if (b0 is not None and b1 is not None) else None
            excav = round(e0 + t * (e1 - e0), 3) if (e0 is not None and e1 is not None) else None
            return excav, body, r0, f"H={hk:g}m（{h0:g}~{h1:g}m插值）"
    return None, None, None, ""


def parse_small_platform_earthwork_m3(rem_text: str) -> tuple[bool, float | None, list[float]]:
    """解析备注中「开小平台」挖土方量（m³），写入 AW 列（尖峰及施工基面.挖土方量(m³)）。"""
    txt = str(rem_text or "").strip()
    if not txt or "小平台" not in txt:
        return False, None, []

    vols: list[float] = []
    stop_rx = re.compile(r"挡土墙|排水沟|护坡")
    for clause in _CLAUSE_SPLIT_RE.split(txt):
        clause = clause.strip()
        if not clause or "小平台" not in clause:
            continue
        pos = clause.find("小平台")
        after = clause[pos + len("小平台"):]
        m_stop = stop_rx.search(after)
        if m_stop:
            after = after[:m_stop.start()]
        m_tot = _SMALL_PLAT_TOTAL_RE.search(after)
        if m_tot:
            vols.append(float(m_tot.group(1)))
            continue
        m_vol = _SMALL_PLAT_VOL_RE.search(after)
        if m_vol:
            vols.append(float(m_vol.group(1)))

    if not vols:
        return True, None, []
    tot = round(sum(vols), 3)
    return True, (int(tot) if tot == int(tot) else tot), vols


def extract_struct_grid_foundation_rows(struct_pdf_path: str, *, cache_dir=None) -> dict[str, list[dict]]:
    """基于 GridCellExtractor 框线网格直提《杆塔及基础配置明细表》四腿型号、合并单腿与无截断多行备注。"""
    if not struct_pdf_path or not os.path.isfile(struct_pdf_path):
        return {}
    try:
        doc = cache.get_doc_features(struct_pdf_path, cache_dir=cache_dir)
    except Exception:  # noqa: BLE001
        return {}

    by_tid: dict[str, list[dict]] = {}
    pages = doc.get("pages") or []
    for p_idx in range(len(pages)):
        grid = GridCellExtractor.extract_page(struct_pdf_path, p_idx, cache_dir=cache_dir)
        hdrs = [re.sub(r"\s+", "", str(h or "")) for h in (grid.get("composite_headers") or [])]
        rows = [r for r in (grid.get("rows") or []) if r.get("kind") == "row"]
        if not rows:
            continue

        # 定位塔号列、4 列基础型号与备注列
        tid_col = 0
        for ci, h in enumerate(hdrs):
            if any(k in h for k in ("杆塔序号", "杆塔号", "塔号", "杆号")):
                tid_col = ci
                break

        fdn_cols = [ci for ci, h in enumerate(hdrs) if ("基础型号" in h or "基础型式" in h) and "预偏" not in h]
        if len(fdn_cols) > 4:
            fdn_cols = fdn_cols[:4]
        if len(fdn_cols) < 4:
            # 数据驱动兜底：扫描连续 4 列命中基础型号编码
            max_c = max((len(r.get("texts") or []) for r in rows), default=0)
            col_hits = []
            for ci in range(max_c):
                hits = 0
                for r in rows:
                    txts = r.get("texts") or []
                    if ci >= len(txts):
                        continue
                    v = re.sub(r"\s+", "", str(txts[ci] or "")).replace("（", "(").replace("）", ")")
                    if _FDN_CODE_RE.match(v) and not re.match(r"^(?:V\d+-)?[12][A-Z]", v, re.IGNORECASE):
                        hits += 1
                col_hits.append((ci, hits))
            best_s, best_sum = None, 0
            for s in range(0, max(0, max_c - 3)):
                tot = sum(col_hits[s + k][1] for k in range(4))
                if tot > best_sum and col_hits[s][1] >= 2:
                    best_sum = tot
                    best_s = s
            if best_s is not None:
                fdn_cols = [best_s, best_s + 1, best_s + 2, best_s + 3]

        rem_cols = [ci for ci, h in enumerate(hdrs) if "备注" in h]
        if not rem_cols and hdrs:
            rem_cols = [len(hdrs) - 1]

        for r in rows:
            txts = r.get("texts") or []
            gcells = r.get("cells") or []
            if tid_col >= len(txts):
                continue
            tid = re.sub(r"\s+", "", str(txts[tid_col] or "")).strip().upper()
            if not tid or not _TOWER_ID_GRID_RE.match(tid) or tid.startswith(("AN", "GJ")):
                continue

            raw_legs = []
            is_merged_single = False
            for ci in fdn_cols[:4]:
                val = str(txts[ci] or "").strip() if ci < len(txts) else ""
                raw_legs.append(val)
                if ci < len(gcells) and int(gcells[ci].get("col_span") or 1) >= 2 and val:
                    is_merged_single = True
            while len(raw_legs) < 4:
                raw_legs.append("")

            rem_parts = []
            rem_bbox = None
            for ci in rem_cols:
                if ci < len(txts):
                    rt = str(txts[ci] or "").strip()
                    if rt:
                        rem_parts.append(rt)
                        if rem_bbox is None and ci < len(gcells):
                            rem_bbox = gcells[ci].get("bbox")
            rem_full = " ".join(rem_parts).strip()

            by_tid.setdefault(tid, []).append({
                "page": p_idx + 1,
                "bbox": r.get("bbox"),
                "raw_legs": raw_legs,
                "is_merged_single": is_merged_single,
                "remark": rem_full,
                "rem_bbox": rem_bbox,
            })
    return by_tid


def _normalize_leg_pairs(
    cleaned_pairs: list[tuple[str | None, str]],
    *,
    is_steel_pole: bool = False,
    is_merged_single: bool = False,
) -> tuple[list[tuple[str | None, str]], bool]:
    """将横向合并单格基础（联合基础 LH* / 钢管杆独桩）统一归位至 A 腿，杜绝漂移落入 C 腿。"""
    pairs = list(cleaned_pairs[:4])
    while len(pairs) < 4:
        pairs.append((None, ""))
    non_empty = [(idx, p) for idx, p in enumerate(pairs) if p[0]]
    if len(non_empty) == 1:
        idx0, pair0 = non_empty[0]
        code0 = (pair0[0] or "").upper()
        if is_merged_single or is_steel_pole or code0.startswith(("LH", "GZZ", "GZ")):
            if idx0 != 0:
                return [pair0, (None, ""), (None, ""), (None, "")], True
            return pairs, True
    return pairs, False


def build_foundation_conditional_defaults(
    *,
    t_kind: str = "角钢塔",
    leg_models: list[str | None] | None = None,
    has_wall_lining: bool = False,
    has_drainage: bool = False,
    has_retaining_wall: bool = False,
    has_slope: bool = False,
    has_small_platform: bool = False,
    small_platform_m3: float | None = None,
    acoustic_test_steel_pole: bool = False,
    acoustic_test_remark: bool = False,
    acoustic_evidence: dict | None = None,
    remark_evidence: dict | None = None,
    remark_text: str = "",
) -> tuple[dict, dict]:
    """按塔型、基础型式与辅工存在性生成母版 AK..CQ 条件默认值与溯源（与 tower_v2.build_conditional_defaults 同口径；其余 70+ 非适用可选列严格留空 None）。"""
    legs = list(leg_models or [None, None, None, None])[:4]
    while len(legs) < 4:
        legs.append(None)

    is_lattice = str(t_kind or "角钢塔").strip() in _STEEL_LATTICE_KINDS
    is_steel_pole = str(t_kind or "").strip() == "钢管杆"
    has_plat_eff = bool(has_small_platform or (small_platform_m3 is not None and float(small_platform_m3) > 0))

    vals: dict = {}
    provs: dict = {}

    def _set_cond(key: str, val, applicable_note: str, empty_note: str, *, unit: str = "", method: str = "constant"):
        vals[key] = val
        if val is not None:
            provs[key] = make_prov(method, conf=0.95, status="confirmed", unit=unit, machine_value=val, note=applicable_note)
        else:
            provs[key] = make_prov(method, conf=1.0, status="empty", unit=unit, machine_value=None, note=empty_note)

    # 1) AK:AL 护壁默认值（仅实际存在混凝土护壁 > 0 的塔位填写）
    _set_cond("护壁.标号", "C25" if has_wall_lining else None, "有筋护壁塔位模板默认值", "无混凝土护壁留空")
    _set_cond("护壁.最上端单边厚度（m）", 0.15 if has_wall_lining else None, "有筋护壁塔位模板默认值", "无混凝土护壁留空", unit="m")

    # 2) AM:AN 保护帽默认值（仅角钢塔/钢管塔等铁塔适用，钢管杆/混凝土杆留空）
    _set_cond("保护帽.用量（m³/腿）", 0.15 if is_lattice else None, "铁塔基础保护帽模板默认值", f"{t_kind or '非铁塔'}不适用铁塔保护帽", unit="m³/腿")
    _set_cond("保护帽.标号", "C25" if is_lattice else None, "铁塔基础保护帽模板默认值", f"{t_kind or '非铁塔'}不适用铁塔保护帽")

    # 3) AO:AV 排水沟默认值（仅本塔实际有排水沟时填写）
    _set_cond("排水沟.回填方式", "夯填" if has_drainage else None, "有排水沟塔位模板默认值", "无排水沟留空")
    _set_cond("排水沟.回填土方量（m³）", 0 if has_drainage else None, "有排水沟塔位模板默认值", "无排水沟留空", unit="m³")
    _set_cond("排水沟.砌筑方式", "浆砌" if has_drainage else None, "有排水沟塔位模板默认值", "无排水沟留空")
    _set_cond("排水沟.砼量(m³)", 0 if has_drainage else None, "有排水沟塔位模板默认值", "无排水沟留空", unit="m³")
    _set_cond("排水沟.标号", "C20" if has_drainage else None, "有排水沟塔位模板默认值", "无排水沟留空")
    _set_cond("排水沟.砂浆规格", "M10" if has_drainage else None, "有排水沟塔位模板默认值", "无排水沟留空")
    _set_cond("排水沟.钢筋量（kg）.HRB400", 0 if has_drainage else None, "有排水沟塔位模板默认值", "无排水沟留空", unit="kg")
    _set_cond("排水沟.钢筋量（kg）.HPB300", 0 if has_drainage else None, "有排水沟塔位模板默认值", "无排水沟留空", unit="kg")

    # 4) AW:AY 尖峰及施工基面（仅开小平台塔位填写；AW 写入实提挖土方量）
    plat_v = _pos_or_none(small_platform_m3) if has_plat_eff else None
    vals["尖峰及施工基面.挖土方量(m³)"] = plat_v
    if plat_v is not None:
        provs["尖峰及施工基面.挖土方量(m³)"] = make_prov(
            "extract", conf=0.96, status="confirmed", unit="m³",
            machine_value=plat_v,
            note=f"结构册备注开小平台方量直取：{remark_text}" if remark_text else "结构册备注开小平台方量直取",
            formula_trace=f"开小平台 → {plat_v:g} m³",
            evidences=[remark_evidence] if remark_evidence else [],
        )
    elif has_plat_eff:
        provs["尖峰及施工基面.挖土方量(m³)"] = make_prov(
            "extract", conf=0.0, status="pending", unit="m³",
            machine_value=None,
            note=f"结构册备注提及开小平台但未注方量：{remark_text}",
            evidences=[remark_evidence] if remark_evidence else [],
        )
    else:
        provs["尖峰及施工基面.挖土方量(m³)"] = make_prov(
            "constant", conf=1.0, status="empty", unit="m³", machine_value=None, note="无开小平台/尖峰基面挖方留空",
        )
    _set_cond("尖峰及施工基面.回填方式", "夯填" if has_plat_eff else None, "有开小平台塔位模板默认值", "无开小平台留空")
    _set_cond("尖峰及施工基面.回填土方量（m³）", 0 if has_plat_eff else None, "有开小平台塔位模板默认值", "无开小平台留空", unit="m³")

    # 5) AZ:BF 挡土墙默认值（仅本塔实际有挡土墙时填写）
    _set_cond("挡土墙.类型", "斜坡形" if has_retaining_wall else None, "有挡土墙塔位模板默认值", "无挡土墙留空")
    _set_cond("挡土墙.砌筑方式", "浆砌" if has_retaining_wall else None, "有挡土墙塔位模板默认值", "无挡土墙留空")
    _set_cond("挡土墙.砼量(m³)", 0 if has_retaining_wall else None, "有挡土墙塔位模板默认值", "无挡土墙留空", unit="m³")
    _set_cond("挡土墙.标号", "C20" if has_retaining_wall else None, "有挡土墙塔位模板默认值", "无挡土墙留空")
    _set_cond("挡土墙.砂浆规格", "M10" if has_retaining_wall else None, "有挡土墙塔位模板默认值", "无挡土墙留空")
    _set_cond("挡土墙.钢筋量（kg）.HRB400", 0 if has_retaining_wall else None, "有挡土墙塔位模板默认值", "无挡土墙留空", unit="kg")
    _set_cond("挡土墙.钢筋量（kg）.HPB300", 0 if has_retaining_wall else None, "有挡土墙塔位模板默认值", "无挡土墙留空", unit="kg")

    # 6) BG:BM 护坡默认值（仅本塔实际有护坡时填写）
    _set_cond("护坡.类型", "斜坡形" if has_slope else None, "有护坡塔位模板默认值", "无护坡留空")
    _set_cond("护坡.砌筑方式", "浆砌" if has_slope else None, "有护坡塔位模板默认值", "无护坡留空")
    _set_cond("护坡.砼量(m³)", 0 if has_slope else None, "有护坡塔位模板默认值", "无护坡留空", unit="m³")
    _set_cond("护坡.标号", "C20" if has_slope else None, "有护坡塔位模板默认值", "无护坡留空")
    _set_cond("护坡.砂浆规格", "M10" if has_slope else None, "有护坡塔位模板默认值", "无护坡留空")
    _set_cond("护坡.钢筋量（kg）.HRB400", 0 if has_slope else None, "有护坡塔位模板默认值", "无护坡留空", unit="kg")
    _set_cond("护坡.钢筋量（kg）.HPB300", 0 if has_slope else None, "有护坡塔位模板默认值", "无护坡留空", unit="kg")

    # 7) BU:CK 基础垫层（仅大开挖直柱/联合基础 L*/LH* 对应腿填写，严禁污染 WK/WZ/GZZ 原状土桩基）
    any_excav = False
    for leg_ch, leg_code in zip(("A", "B", "C", "D"), legs):
        is_excav = bool(leg_code and _EXCAV_FDN_CODE_RE.match(str(leg_code).strip()))
        if is_excav:
            any_excav = True
        pfx = f"基础垫层.{leg_ch}腿垫层"
        _set_cond(f"{pfx}.类型", "素混凝土" if is_excav else None, "大开挖 L/LH 基础垫层默认值", "非大开挖基础无垫层留空")
        _set_cond(f"{pfx}.标号", "C15" if is_excav else None, "大开挖 L/LH 基础垫层默认值", "非大开挖基础无垫层留空")
        _set_cond(f"{pfx}.碎石粒径", "碎石10" if is_excav else None, "大开挖 L/LH 基础垫层默认值", "非大开挖基础无垫层留空")
        _set_cond(f"{pfx}.厚度(m)", 0.1 if is_excav else None, "大开挖 L/LH 基础垫层默认值", "非大开挖基础无垫层留空", unit="m")
    _set_cond("基础垫层.单边垫层增宽(m)", 0.1 if any_excav else None, "大开挖 L/LH 基础垫层默认值", "非大开挖基础无垫层留空", unit="m")

    # 8) CL:CO 桩基检测（钢管杆桩基础按《编制说明》P6 条款采用声波透射法 100% 检测）
    for leg_ch, leg_code in zip(("A", "B", "C", "D"), legs):
        ck = f"桩基检测.{leg_ch}腿是否声波透射"
        code_s = str(leg_code or "").strip()
        is_pile = bool(code_s and _PILE_FDN_CODE_RE.match(code_s))
        if is_steel_pole and acoustic_test_steel_pole and is_pile:
            vals[ck] = "是"
            provs[ck] = make_prov(
                "rule", conf=0.98, status="confirmed", machine_value="是",
                note="按《编制说明》基础检测条款：钢管杆桩基础采用声波透射法检测（100%）",
                formula_trace=f"钢管杆 + {code_s} → 声波透射 = 是",
                evidences=[acoustic_evidence] if acoustic_evidence else [],
            )
        elif acoustic_test_remark and code_s:
            vals[ck] = "是"
            provs[ck] = make_prov(
                "extract", conf=0.95, status="confirmed", machine_value="是",
                note=f"结构册备注提及声波透射检测：{remark_text}",
                evidences=[remark_evidence] if remark_evidence else [],
            )
        else:
            vals[ck] = None
            provs[ck] = make_prov("constant", conf=1.0, status="empty", machine_value=None, note="非声波透射桩基检测留空")

    # 9) CP:CQ 基础参数通用安全默认值
    _set_cond("基础参数.马道(个/坑)", 0, "通用安全模板默认值", "")
    _set_cond("基础参数.机械在垫板上作业", "否", "通用安全模板默认值", "")

    return vals, provs


def load_std_foundation_lib(project_root=None, enterprise_memory_dir=None, *, include_static_csv: bool = False):
    """默认仅加载经 HITL 人工确认沉淀的企业长期基础库（human_confirmed=True）；下线静态假库默认回退（Q07）。"""
    lib = {}
    if include_static_csv:
        candidates = []
        if project_root:
            candidates.append(os.path.join(project_root, "data", "std_foundation_lib.csv"))
        candidates.append(os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "defaults", "data", "std_foundation_lib.csv",
        ))
        for p in candidates:
            if not os.path.isfile(p):
                continue
            try:
                with open(p, encoding="utf-8-sig", newline="") as f:
                    for row in csv.DictReader(f):
                        m = str(row.get("model") or "").strip().upper()
                        if m:
                            lib[m] = row
                break
            except OSError:
                pass

    # 合并企业长期记忆库（严格仅限 human_confirmed=True 条目）
    mem_dirs = []
    if enterprise_memory_dir:
        mem_dirs.append(enterprise_memory_dir)
    elif project_root:
        mem_dirs.append(os.path.join(os.path.dirname(os.path.abspath(project_root)), "enterprise_memory"))
    for md in mem_dirs:
        jf = os.path.join(md, "foundation_lib_custom.jsonl")
        if not os.path.isfile(jf):
            continue
        try:
            import json
            with open(jf, encoding="utf-8") as fh:
                for ln in fh:
                    s = ln.strip()
                    if not s:
                        continue
                    rec = json.loads(s)
                    if rec.get("human_confirmed") is True:
                        m = str(rec.get("model") or "").strip().upper()
                        if m:
                            lib[m] = rec
        except (OSError, ValueError):
            pass
    return lib


def _fnum(v):
    if v in (None, ""):
        return None
    try:
        f = float(v)
        return int(f) if f == int(f) else round(f, 3)
    except (TypeError, ValueError):
        return None


_VALID_FDN_B_ENUMS = {
    "大板式", "阶梯式", "插入式", "刚性基础", "桩承台",
    "基础联系梁", "挖孔桩基础", "掏挖基础", "岩石嵌固基础",
}


def _guess_fdn_type(
    code: str,
    *,
    legend_map: dict | None = None,
    has_wall: bool = False,
    has_step: bool = False,
) -> tuple[str | None, bool]:
    """按《结构编制说明》代号表与母版 B 列 9 项合法词条（#30 Q07）映射基础类型，返回 (合法枚举或 None, 是否标 pending)。"""
    c = (code or "").upper()
    if c.startswith(("GZZ", "GZ")):
        # #30 Q07：母版 B 列不含「灌注桩基础」，严禁写非法词或硬映射「桩承台」，B 列留空标 pending
        return None, True
    if c.startswith(("L", "LH", "DB", "BF", "TJ")):
        return ("阶梯式" if has_step else None), True
    if c.startswith("TW"):
        return ("挖孔桩基础" if has_wall else "掏挖基础"), False
    if c.startswith(("WK", "WZ")):
        return "挖孔桩基础", False
    if c.startswith(("YS", "QG")):
        return "岩石嵌固基础", False
    if legend_map:
        for pfx in sorted(legend_map.keys(), key=len, reverse=True):
            if c.startswith(pfx):
                mapped = legend_map[pfx]
                if mapped in _VALID_FDN_B_ENUMS:
                    return mapped, False
                return None, True
    return None, True


def _infer_code_dims(code: str) -> dict:
    """无详图时仅从标准命名编码提取可确定几何尺寸（绝不猜砼量与钢筋量），与 foundation_detail._infer_dimensions_from_code 100% 一致：

    - `WK` / `WZ`（人工挖孔灌注桩）与 `GZZ` / `GZ`（机械钻孔灌注桩）统一归入 **灌注桩 `M~O` 列**（含括号桩长变体如 `WZ1060(5.5)` -> `pile_l=5.5`）；
    - `TW`（掏挖基础）/ `YS` / `QG`（岩石嵌固）归入 **原状土 `F~H` 列**；
    - `L` / `LH`（直柱/联合基础）归入 **重力式 `I~L` 列**；
    - 严格三选一互斥！
    """
    return _fd_detail._infer_dimensions_from_code(code, "")


def build_foundation_lib_conditional_defaults(
    model: str,
    fdn_type: str | None = None,
    *,
    concrete_grade: str | None = None,
    grade_from_drawing: bool = False,
    is_drilled_pile: bool | None = None,
    is_manual_dug_pile: bool | None = None,
    overpour_m: float | None = None,
    is_precast_pile: bool = False,
    is_assembled: bool = False,
    is_steel_pipe_pile: bool = False,
    is_rock_anchor: bool = False,
    is_root_pile: bool = False,
    rules_cfg: dict | None = None,
    evidences: list | None = None,
) -> tuple[dict, dict]:
    """生成《基础库》P..AU（Col 16..47）按基础类型与成孔工艺条件化的模板默认值：

    - 严格区分 **人工挖孔桩（`WK/WZ`）** vs **机械钻孔灌注桩（`GZZ/GZ`）**：
      - 机械钻孔灌注桩：`R 加灌长度(m) = 0.5`（或说明值）、`S 凿桩头总量(个) = 1`；
      - 人工挖孔桩：`S 凿桩头总量(个) = 0`（一般不计凿桩头与泥浆外运）、`R = 说明值或 0（标 pending 提示核认）`；
      - 非灌注桩基础：`R/S` 均留空 `None`；
    - `X..AE` 预制桩参数仅预制桩行填写；`T..W`/`AF`/`AG..AH`/`AI` 仅对应特型基础填写；
    - 其余安全标量默认（`P=0`, `AJ..AM="否"`, `AN..AU="否"/0`）按模板填充。
    """
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    fdn_cfg = cfg.get("foundation") or {}
    base = str(model or "").split("(", 1)[0].strip().upper()
    ft = str(fdn_type or "").strip()

    drilled = bool(is_drilled_pile) if is_drilled_pile is not None else base.startswith(("GZZ", "GZ"))
    manual_dug = (
        bool(is_manual_dug_pile)
        if is_manual_dug_pile is not None
        else (base.startswith(("WK", "WZ")) or ft == "挖孔桩基础")
    )
    if drilled:
        manual_dug = False

    evs = list(evidences or [])
    vals: dict = {}
    provs: dict = {}

    def _set(key: str, val, note: str, *, unit: str = "", method: str = "constant", status: str = "confirmed", conf: float = 0.95):
        vals[key] = val
        if val is not None:
            provs[key] = make_prov(method, conf=conf, status=status, unit=unit, machine_value=val, note=note, evidences=evs[:1])
        else:
            provs[key] = make_prov("constant", conf=1.0, status="empty", unit=unit, machine_value=None, note=note)

    # P (16): 护板重量（kg）
    _set("护板重量（kg）", 0, "模板安全默认值（其他钢材/护板已按配置归并钢筋列，此列默认0防重复计价）", unit="kg")

    # Q (17): 混凝土标号
    eff_grade = concrete_grade or ("C30" if drilled else "C25")
    _set(
        "混凝土标号",
        eff_grade,
        "由基础施工图说明/材料表提取" if grade_from_drawing else "按基础型式默认混凝土标号，待对照详图确认",
        method="extract" if grade_from_drawing else "constant",
        status="confirmed" if grade_from_drawing else "pending",
        conf=0.95 if grade_from_drawing else 0.85,
    )

    # R..S (18..19): 灌注桩加灌长度 & 凿桩头总量（严格区分机械钻孔 vs 人工挖孔！）
    if drilled:
        r_val = float(overpour_m) if overpour_m is not None else float(fdn_cfg.get("drilled_pile_overpour_m", 0.5))
        s_val = int(fdn_cfg.get("drilled_pile_chip_count", 1))
        _set("灌注桩基础.加灌长度(m)", r_val, "机械钻孔灌注桩模板默认值（防漏计超灌费）", unit="m")
        _set("灌注桩基础.凿桩头总量(个)", s_val, "机械钻孔灌注桩模板默认值（防漏计破桩头费）")
    elif manual_dug:
        r_val = float(overpour_m) if overpour_m is not None else 0
        s_val = int(fdn_cfg.get("manual_dug_pile_chip_count", 0))
        _set(
            "灌注桩基础.加灌长度(m)",
            r_val,
            "人工挖孔桩按施工图说明提取" if overpour_m is not None else "人工挖孔桩无说明默认加灌0m，请对照说明核认",
            unit="m",
            status="confirmed" if overpour_m is not None else "pending",
            conf=0.95 if overpour_m is not None else 0.82,
        )
        _set("灌注桩基础.凿桩头总量(个)", s_val, "人工挖孔桩一般不计凿桩头，默认 0 个（防多计破桩头费）")
    else:
        _set("灌注桩基础.加灌长度(m)", None, "非灌注桩基础留空", unit="m")
        _set("灌注桩基础.凿桩头总量(个)", None, "非灌注桩基础留空")

    # T..W (20..23): 混凝土装配式基础
    _set("混凝土装配式基础.每腿体积(m³)", 0 if is_assembled else None, "装配式基础默认" if is_assembled else "非装配式基础留空", unit="m³")
    _set("混凝土装配式基础.长(m)", 0 if is_assembled else None, "装配式基础默认" if is_assembled else "非装配式基础留空", unit="m")
    _set("混凝土装配式基础.宽(m)", 0 if is_assembled else None, "装配式基础默认" if is_assembled else "非装配式基础留空", unit="m")
    _set("混凝土装配式基础.坑深(m)", 0 if is_assembled else None, "装配式基础默认" if is_assembled else "非装配式基础留空", unit="m")

    # X..AE (24..31): 预制桩基础（仅预制桩行填写）
    _set("预制桩基础.桩设计全长(m)", 0 if is_precast_pile else None, "预制桩默认" if is_precast_pile else "非预制桩留空", unit="m")
    _set("预制桩基础.桩尖长度(m)", 0.5 if is_precast_pile else None, "预制桩默认" if is_precast_pile else "非预制桩留空", unit="m")
    _set("预制桩基础.截面直径(mm)", 0 if is_precast_pile else None, "预制桩默认" if is_precast_pile else "非预制桩留空", unit="mm")
    _set("预制桩基础.送桩.桩顶标高(m)", 0 if is_precast_pile else None, "预制桩默认" if is_precast_pile else "非预制桩留空", unit="m")
    _set("预制桩基础.接桩(个)", 0 if is_precast_pile else None, "预制桩默认" if is_precast_pile else "非预制桩留空")
    _set("预制桩基础.截桩(根)", 0 if is_precast_pile else None, "预制桩默认" if is_precast_pile else "非预制桩留空")
    _set("预制桩基础.接桩类型", "焊接桩" if is_precast_pile else None, "预制桩默认" if is_precast_pile else "非预制桩留空")
    _set("预制桩基础.按方桩计算", "是" if is_precast_pile else None, "预制桩默认" if is_precast_pile else "非预制桩留空")

    # AF..AI (32..35): 钢管桩 / 岩石锚杆 / 树根桩
    _set("钢管桩基础.桩设计全长(m)", 0 if is_steel_pipe_pile else None, "钢管桩默认" if is_steel_pipe_pile else "非钢管桩留空", unit="m")
    _set("岩石锚杆基础.桩直径(mm)", 0 if is_rock_anchor else None, "岩石锚杆默认" if is_rock_anchor else "非岩石锚杆留空", unit="mm")
    _set("岩石锚杆基础.埋深(m)", 0 if is_rock_anchor else None, "岩石锚杆默认" if is_rock_anchor else "非岩石锚杆留空", unit="m")
    _set("树根桩基础(m³)", 0 if is_root_pile else None, "树根桩默认" if is_root_pile else "非树根桩留空", unit="m³")

    # AJ..AU (36..47): 通用安全标量默认（商品砼/大体积/无筋/无模板/联梁/承台）
    _set("商品砼", "否", "模板安全默认值")
    _set("大体积混凝土", "否", "模板安全默认值")
    _set("无筋基础", "否", "模板安全默认值")
    _set("无模板基础", "否", "模板安全默认值")
    _set("联梁.搭设平台", "否", "模板安全默认值")
    _set("联梁.砼量(m³)", 0, "模板安全默认值", unit="m³")
    _set("联梁.钢筋量（kg）.HRB400", 0, "模板安全默认值", unit="kg")
    _set("联梁.钢筋量（kg）.HPB300", 0, "模板安全默认值", unit="kg")
    _set("承台.搭设平台", "否", "模板安全默认值")
    _set("承台.砼量(m³)", 0, "模板安全默认值", unit="m³")
    _set("承台.钢筋量（kg）.HRB400", 0, "模板安全默认值", unit="kg")
    _set("承台.钢筋量（kg）.HPB300", 0, "模板安全默认值", unit="kg")

    return vals, provs


def _enforce_three_way_dim_exclusion(out_l: dict, base_code: str, fdn_type: str | None) -> None:
    """强制《基础库》F~H（原状土）/ I~L（重力式）/ M~O（灌注桩）三选一互斥，绝不跨组并存。"""
    orig_keys = ("原状土.基础全高(m)", "原状土.基础直径(m)", "原状土.扩大头高度(m)")
    grav_keys = ("重力式.底板长(m)", "重力式.底板宽(m)", "重力式.基础深度(m)", "重力式.立柱宽(m)")
    pile_keys = ("灌注桩.桩直径(m)", "灌注桩.桩长(m)", "灌注桩.挤扩支盘桩")

    has_orig = any(out_l.get(k) is not None for k in orig_keys)
    has_grav = any(out_l.get(k) is not None for k in grav_keys)
    has_pile = any(out_l.get(k) is not None for k in pile_keys)
    if sum((has_orig, has_grav, has_pile)) <= 1:
        return

    ft = str(fdn_type or "").strip()
    if base_code.startswith(("GZZ", "GZ", "WK", "WZ")) or ft == "挖孔桩基础":
        winner = "pile"
    elif base_code.startswith(("L", "LH", "DB", "BF", "TJ")) or ft in ("大板式", "阶梯式", "插入式", "刚性基础", "桩承台"):
        winner = "grav"
    else:
        winner = "orig"

    if winner != "orig":
        for k in orig_keys:
            out_l[k] = None
    if winner != "grav":
        for k in grav_keys:
            out_l[k] = None
    if winner != "pile":
        for k in pile_keys:
            out_l[k] = None


def build_foundation_library_rows(
    *,
    unique_models: dict[str, list] | list[str] | tuple[str, ...] | set[str],
    detail_specs: dict | None = None,
    std_lib: dict | None = None,
    models_with_wall: set[str] | None = None,
    legend_map: dict | None = None,
    rules_cfg: dict | None = None,
    project_ids_by_model: dict[str, list[str]] | None = None,
) -> tuple[list[dict], dict]:
    """独立构建《基础库》行列表（供双模自动提取与按需触发 `parse-details` 共享复用）。

    P0-3b：兼容传入 `dict[str, list]` 或 `list[str]`；确保缺详图型号仍产出 `pending` 占位行；
    对未推断出 `基础类型` 的行显式标 `pending`；从 `detail_specs` 命中时为全部提取单元格补挂溯源证据。
    """
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    fdn_cfg = cfg.get("foundation") or {}
    merge_target = str(fdn_cfg.get("other_steel_merge_target") or "HPB300").strip().upper()
    ratio_rng = fdn_cfg.get("rebar_ratio_valid_range") or [25.0, 220.0]
    ratio_lo, ratio_hi = float(ratio_rng[0]), float(ratio_rng[1])

    def _norm_m(s: str) -> str:
        return str(s or "").strip().replace("（", "(").replace("）", ")")

    models_map: dict[str, list] = {}
    if isinstance(unique_models, dict):
        for mk_raw, ev_list in unique_models.items():
            mk = _norm_m(mk_raw)
            if not mk:
                continue
            models_map[mk] = list(ev_list or [])
    else:
        for mk_raw in (unique_models or []):
            mk = _norm_m(mk_raw)
            if mk and mk not in models_map:
                models_map[mk] = []

    d_specs_raw = detail_specs or {}
    d_specs: dict[str, dict] = {}
    for dk, dv in d_specs_raw.items():
        if isinstance(dv, dict):
            d_specs[_norm_m(dk).upper()] = dv

    s_lib_raw = std_lib or {}
    s_lib: dict[str, dict] = {}
    for sk, sv in s_lib_raw.items():
        if isinstance(sv, dict):
            s_lib[_norm_m(sk).upper()] = sv

    wall_set = {_norm_m(w).upper() for w in (models_with_wall or set()) if _norm_m(w)}
    pid_map_raw = project_ids_by_model or {}
    pid_map: dict[str, list[str]] = {}
    for pk, pv in pid_map_raw.items():
        nk = _norm_m(pk).upper()
        if nk and pv:
            pid_map[nk] = list(pv)

    lib_rows: list[dict] = []
    std_hits = 0
    detail_hits = 0
    missing_detail_models: list[str] = []
    source_files: set[str] = set()

    for model in sorted(models_map.keys()):
        evs = list((models_map.get(model) or [])[:4])
        model_up = model.upper()
        base_code = model_up.split("(", 1)[0].strip()
        is_bracket_variant = "(" in model
        exact_d_hit = d_specs.get(model_up)
        base_d_hit = d_specs.get(base_code) if not exact_d_hit else None
        d_hit = exact_d_hit or base_d_hit
        variant_from_base_only = bool(is_bracket_variant and exact_d_hit is None and base_d_hit is not None)

        mem_hit = s_lib.get(model_up) or s_lib.get(base_code)
        hit = d_hit or mem_hit
        from_drawing = d_hit is not None
        is_exact = from_drawing or (mem_hit is not None)
        has_wall_ref = (model_up in wall_set) or (base_code in wall_set)

        if from_drawing and d_hit:
            raw_ft = d_hit.get("fdn_type")
            ftype = raw_ft if raw_ft in _VALID_FDN_B_ENUMS else None
            ftype_pending = bool(d_hit.get("fdn_type_pending")) or (ftype is None)
        elif mem_hit and mem_hit.get("fdn_type") in _VALID_FDN_B_ENUMS:
            ftype = mem_hit["fdn_type"]
            ftype_pending = False
        else:
            ftype, ftype_pending = _guess_fdn_type(
                base_code, legend_map=legend_map, has_wall=has_wall_ref,
                has_step=bool(d_hit and d_hit.get("has_step")),
            )

        conc = _fnum(hit.get("concrete_m3")) if is_exact else None
        hrb_raw = _fnum(hit.get("hrb400_kg")) if is_exact else None
        hpb_raw = _fnum(hit.get("hpb300_kg")) if is_exact else None
        other_st_kg = float((hit or {}).get("other_steel_kg") or 0.0) if is_exact else 0.0
        already_merged_target = str((hit or {}).get("other_steel_merge_target") or "").strip().upper()
        other_st_trace = str((hit or {}).get("other_steel_formula_trace") or "")

        # 若传入的 detail_spec 含未归并的 other_steel_kg（或配置目标切换），按当前 rules_cfg 执行归并
        if is_exact and other_st_kg > 0:
            if already_merged_target and already_merged_target == merge_target and other_st_trace:
                hrb, hpb = hrb_raw, hpb_raw
            else:
                base_hrb = _fnum((hit or {}).get("hrb400_orig_kg")) if (hit or {}).get("hrb400_orig_kg") is not None else hrb_raw
                base_hpb = _fnum((hit or {}).get("hpb300_orig_kg")) if (hit or {}).get("hpb300_orig_kg") is not None else hpb_raw
                m_st = _fd_detail.merge_other_steel_into_rebar(base_hrb, base_hpb, other_st_kg, target=merge_target)
                hrb = m_st["hrb400_kg"]
                hpb = m_st["hpb300_kg"]
                other_st_trace = m_st["formula_trace"]
        else:
            hrb, hpb = hrb_raw, hpb_raw

        # 含钢率物理合理区间校验 [25, 220] kg/m³
        steel_ratio_ok = True
        steel_ratio_val = None
        if conc is not None and conc > 0 and (hrb is not None or hpb is not None):
            steel_ratio_val = round(((hrb or 0.0) + (hpb or 0.0)) / conc, 2)
            steel_ratio_ok = (ratio_lo <= steel_ratio_val <= ratio_hi)

        if from_drawing:
            detail_hits += 1
            d_rel_src = str(d_hit.get("rel") or d_hit.get("file") or d_hit.get("source_file") or "").strip()
            if d_rel_src:
                source_files.add(d_rel_src)
        elif is_exact:
            std_hits += 1
        else:
            missing_detail_models.append(model)

        cdims = _infer_code_dims(model)
        # 优先取详图提取尺寸；若为括号变体且仅命中母图，桩长优先采用括号变体长度
        orig_h = _fnum((hit or {}).get("orig_h")) if (is_exact and (hit or {}).get("orig_h") is not None) else _fnum(cdims["orig_h"])
        orig_d = _fnum((hit or {}).get("orig_d")) if (is_exact and (hit or {}).get("orig_d") is not None) else _fnum(cdims["orig_d"])
        orig_hh = _fnum((hit or {}).get("orig_head_h")) if (is_exact and (hit or {}).get("orig_head_h") is not None) else _fnum(cdims["orig_head_h"])
        grav_l = _fnum((hit or {}).get("grav_l")) if (is_exact and (hit or {}).get("grav_l") is not None) else _fnum(cdims["grav_l"])
        grav_w = _fnum((hit or {}).get("grav_w")) if (is_exact and (hit or {}).get("grav_w") is not None) else _fnum(cdims["grav_w"])
        grav_d = _fnum((hit or {}).get("grav_d")) if (is_exact and (hit or {}).get("grav_d") is not None) else _fnum(cdims["grav_d"])
        grav_cw = _fnum((hit or {}).get("grav_col_w")) if (is_exact and (hit or {}).get("grav_col_w") is not None) else _fnum(cdims["grav_col_w"])
        pile_d = _fnum((hit or {}).get("pile_d")) if (is_exact and (hit or {}).get("pile_d") is not None) else _fnum(cdims["pile_d"])
        if variant_from_base_only and cdims.get("pile_l") is not None:
            pile_l = _fnum(cdims["pile_l"])
        else:
            pile_l = _fnum((hit or {}).get("pile_l")) if (is_exact and (hit or {}).get("pile_l") is not None) else _fnum(cdims["pile_l"])

        is_drilled = bool((d_hit or {}).get("is_drilled_pile")) or base_code.startswith(("GZZ", "GZ"))
        is_manual_dug = (not is_drilled) and (bool((d_hit or {}).get("is_manual_dug_pile")) or base_code.startswith(("WK", "WZ")) or ftype == "挖孔桩基础")
        is_any_pile = is_drilled or is_manual_dug
        pile_branch = ((hit or {}).get("pile_branch") or "否") if is_any_pile else None
        conc_grade = (hit.get("concrete_grade") if hit and hit.get("concrete_grade") else ("C30" if is_drilled else "C25"))

        draw_evs = list(evs[:1])
        if from_drawing and d_hit:
            d_rel = str(d_hit.get("rel") or d_hit.get("file") or d_hit.get("source_file") or "").strip()
            draw_evs.insert(0, make_evidence(
                "基础施工详图·材料汇总表", d_rel, page=d_hit.get("page") or 1,
                bbox=d_hit.get("bbox"),
                raw_text=f"{model}: {conc_grade}={conc}m³, HRB400={hrb}kg, HPB300={hpb}kg",
            ))

        cond_lib_vals, cond_lib_provs = build_foundation_lib_conditional_defaults(
            model,
            ftype,
            concrete_grade=conc_grade,
            grade_from_drawing=bool(from_drawing and d_hit and d_hit.get("concrete_grade")),
            is_drilled_pile=is_drilled,
            is_manual_dug_pile=is_manual_dug,
            overpour_m=(d_hit or {}).get("overpour_m"),
            rules_cfg=cfg,
            evidences=draw_evs,
        )

        if (d_hit or {}).get("raw_grid"):
            cond_lib_provs["混凝土标号"].update(
                status="pending" if variant_from_base_only else "ocr_pending", conf=0.76,
                note="材料汇总表单源识别，请复核混凝土标号",
            )
        out_l = {
            "基础型号": model,
            "基础类型": ftype,
            "基础.砼量(m³)": conc,
            "基础钢筋量（kg）.HRB400": hrb,
            "基础钢筋量（kg）.HPB300": hpb,
            "原状土.基础全高(m)": orig_h,
            "原状土.基础直径(m)": orig_d,
            "原状土.扩大头高度(m)": orig_hh,
            "重力式.底板长(m)": grav_l,
            "重力式.底板宽(m)": grav_w,
            "重力式.基础深度(m)": grav_d,
            "重力式.立柱宽(m)": grav_cw,
            "灌注桩.桩直径(m)": pile_d,
            "灌注桩.桩长(m)": pile_l,
            "灌注桩.挤扩支盘桩": pile_branch,
            **cond_lib_vals,
        }
        _enforce_three_way_dim_exclusion(out_l, base_code, ftype)

        ftype_src = str((d_hit or {}).get("fdn_type_source") or "")
        if ftype is None:
            ftype_status = "pending"
        elif ftype_src == "vlm":
            ftype_status = "vlm_pending"
        elif ftype_src == "notes" and not ftype_pending:
            ftype_status = "confirmed"
        elif ftype_pending or not is_exact:
            ftype_status = "pending"
        else:
            ftype_status = "confirmed"

        if (d_hit or {}).get("fdn_type_note"):
            ftype_note = str(d_hit["fdn_type_note"])
        elif is_drilled:
            ftype_note = "按编制说明 GZZ/GZ 代号判为机械钻孔灌注桩（母版 B 列合法字典不含灌注桩项，故 B 列留空标 pending，桩径/桩长已填 M:N 列）"
        elif base_code.startswith(("L", "LH", "DB", "BF", "TJ")):
            if d_hit and d_hit.get("has_step"):
                ftype_note = "大开挖基础（详图钢筋表检出「台阶」），初判「阶梯式」待人工核认"
            else:
                ftype_note = "大开挖基础（详图未见明确台阶证据），B 列留空标 pending（候选：大板式 / 阶梯式，请人工核选）"
        elif from_drawing and ftype is not None:
            ftype_note = "由编制说明代号与基础施工详图确认"
        else:
            ftype_note = "按基础代号前缀初判，缺施工详图待人工确认"

        ref_cnt = len(models_map.get(model) or [])
        model_evs = evs if evs else draw_evs[:1]
        grid_pending = bool((d_hit or {}).get("raw_grid") and not d_hit.get("independent_verified"))
        if grid_pending and ftype_status == "confirmed":
            ftype_status = "pending"
            ftype_note = "逐格识别仅覆盖材料表，基础类型需对照图签和编制说明确认"
        prov_l = {
            "基础型号": make_prov(
                "extract", conf=0.99 if is_exact and not grid_pending else 0.90,
                status="confirmed" if is_exact and not grid_pending else "pending",
                machine_value=model,
                note=(
                    (f"结构册去重（含括号桩长变体，母型 {base_code}，共 {ref_cnt} 腿引用）" if ref_cnt else f"配置表引用型号（含括号桩长变体，母型 {base_code}）")
                    if is_bracket_variant
                    else (f"结构册去重（共 {ref_cnt} 腿引用）" if ref_cnt else "配置表引用型号")
                ) + ("；需核对详图型号及埋深" if grid_pending else "" if is_exact else "；缺施工详图占位行，请补录"),
                evidences=model_evs,
            ),
            "基础类型": make_prov(
                "vlm" if ftype_src == "vlm" else ("extract" if from_drawing else "derive"),
                conf=0.95 if ftype_status == "confirmed" else (0.82 if ftype_src == "vlm" else 0.78),
                status=ftype_status,
                machine_value=ftype,
                note=ftype_note,
                evidences=draw_evs,
            ),
            **cond_lib_provs,
        }

        for ck, ver_flag, unit_str in (
            ("基础.砼量(m³)", "conc_verified", "m³"),
            ("基础钢筋量（kg）.HRB400", "steel_verified", "kg"),
            ("基础钢筋量（kg）.HPB300", "steel_verified", "kg"),
        ):
            v = out_l[ck]
            is_merged_col = (
                other_st_kg > 0
                and ((ck == "基础钢筋量（kg）.HPB300" and merge_target == "HPB300")
                     or (ck == "基础钢筋量（kg）.HRB400" and merge_target == "HRB400"))
            )
            if from_drawing and d_hit:
                field = {"基础.砼量(m³)": "concrete_m3", "基础钢筋量（kg）.HRB400": "hrb400_kg",
                         "基础钢筋量（kg）.HPB300": "hpb300_kg"}[ck]
                components = [field] + (["other_steel_kg"] if is_merged_col else [])
                field_evs = []
                for component in components:
                    src = (d_hit.get("field_sources") or {}).get(component) or {}
                    exact_box = src.get("bbox") or (d_hit.get("cell_bboxes") or {}).get(component)
                    raw_v = d_hit.get(component.replace("_kg", "_orig_kg"), d_hit.get(component))
                    ev_c = make_evidence(
                        "基础施工详图·材料汇总表", d_rel, d_hit.get("page") or 1, exact_box,
                        raw_text=src.get("raw_text") or str(raw_v if raw_v is not None else ""),
                        cell_ref=src.get("cell_ref"), engine=d_hit.get("text_source") or "",
                        relation_tag="推导输入" if is_merged_col else "主源",
                        logic_bubble=other_st_trace if is_merged_col else f"{component} → {ck}",
                    )
                    ev_c.update(raw_value=raw_v, unit=unit_str, entity_id=model, source_field=component,
                                bbox_kind="measured" if exact_box else "missing")
                    if src.get("ocr_model"):
                        ev_c["ocr_model"] = src["ocr_model"]
                    if src.get("score") is not None:
                        ev_c["ocr_score"] = src["score"]
                    if component == "concrete_m3" and d_hit.get("unit_readings"):
                        ev_c.update(unit_readings=d_hit["unit_readings"], unit_bbox=d_hit["unit_bbox"])
                    field_evs.append(ev_c)
                independent = bool(d_hit.get("independent_verified")) and all(e["bbox"] for e in field_evs)
                quad_ok = (
                    bool(d_hit.get("quad_verified")) and (independent or d_hit.get("text_source") == "native_vector")
                    and not d_hit.get("alias_of")
                    and not variant_from_base_only
                    and steel_ratio_ok
                    and v is not None
                )
                if not steel_ratio_ok or variant_from_base_only or d_hit.get("alias_of"):
                    st_cell = "pending"
                else:
                    st_cell = "confirmed" if quad_ok else ("ocr_pending" if v is not None else "pending")
                m_cell = "ocr_dual_verified" if quad_ok and independent else "extract"
                ratio_txt = f"，含钢率 {steel_ratio_val:g} kg/m³" if steel_ratio_val is not None else ""
                cush_txt = f"（已剥离 {d_hit['cushion_note']}）" if (ck == "基础.砼量(m³)" and d_hit.get("cushion_note")) else ""
                merge_txt = f"（含归并其他钢材：{other_st_trace}）" if is_merged_col and other_st_trace else ""
                if d_hit.get("alias_of"):
                    note_c = (f"{model} 仅找到别名图 {d_hit['alias_of']}，请核对图签、适用型号和埋深，"
                              f"未取得设计依据前不得替代{ratio_txt}{merge_txt}")
                elif variant_from_base_only:
                    note_c = f"括号变体 {model} 仅命中母图 {base_code}，请按变体详图或批准的调整表核填{ratio_txt}{merge_txt}"
                elif not steel_ratio_ok:
                    note_c = f"含钢率 {steel_ratio_val:g} kg/m³ 超出物理合理区间 [{ratio_lo:g}, {ratio_hi:g}]，强制降级 pending 请照图核对{merge_txt}"
                elif quad_ok:
                    note_c = f"由本工程《基础施工详图》材料汇总表提取（四重硬守恒通过{ratio_txt}）{cush_txt}{merge_txt}"
                else:
                    reason = "同源算术守恒通过，缺少独立证据" if d_hit.get("quad_verified") else "未满足算术守恒"
                    note_c = f"《基础施工详图》{reason}{ratio_txt}，请照图确认{merge_txt}"
                if ck == "基础.砼量(m³)" and d_hit.get("raw_grid"):
                    readings = d_hit.get("unit_readings") or []
                    if len(readings) > 1:
                        note_c += f"；表头原读 {readings[0]}，上标两次复读为 3，请核实 m³"
                    if d_hit.get("cushion_unreadable"):
                        note_c += "；垫层未读清，未按差额补值"
                trace_c = other_st_trace if (is_merged_col and other_st_trace) else f"基础详图[{d_hit.get('alias_of') or d_hit.get('model') or (base_code if variant_from_base_only else model)}] → {v}"
                prov_l[ck] = make_prov(
                    m_cell,
                    conf=0.96 if quad_ok else (0.76 if v is not None else 0.0),
                    status=st_cell,
                    unit=unit_str,
                    machine_value=v,
                    note=note_c,
                    formula_trace=trace_c,
                    evidences=field_evs + [dict(e, relation_tag="型号佐证") for e in draw_evs[1:]],
                    cell_ref=field_evs[0].get("cell_ref"),
                )
                prov_l[ck].update(arithmetic_verified=bool(d_hit.get("quad_verified")),
                                  independent_verified=independent,
                                  missing_source_count=sum(not e["bbox"] for e in field_evs))
            elif is_exact and mem_hit:
                prov_l[ck] = make_prov(
                    "std_lib_lookup",
                    conf=0.95 if steel_ratio_ok else 0.70,
                    status="confirmed" if steel_ratio_ok else "pending",
                    unit=unit_str,
                    machine_value=v,
                    note="企业人工确认记忆库命中" + (f"（含归并其他钢材：{other_st_trace}）" if is_merged_col and other_st_trace else ""),
                    formula_trace=other_st_trace if (is_merged_col and other_st_trace) else f"enterprise_memory[{model}] → {v}",
                    evidences=evs[:1],
                )
            else:
                prov_l[ck] = make_prov(
                    "extract",
                    conf=0.0,
                    status="pending",
                    unit=unit_str,
                    machine_value=None,
                    note=f"本工程缺失 {model} 基础施工详图（已禁用静态假库回退），留空待补充详图或人工录入",
                    formula_trace=f"缺失 {model} 施工详图 → None（待人工录入后联动全线 {ref_cnt} 腿）",
                    evidences=evs[:1],
                )

        vlm_traces = (d_hit or {}).get("vlm_dims_trace") or {}
        dim_specs_meta = (
            ("原状土.基础全高(m)", "orig_h", "m", False),
            ("原状土.基础直径(m)", "orig_d", "m", False),
            ("原状土.扩大头高度(m)", "orig_head_h", "m", base_code.startswith("TW")),
            ("重力式.底板长(m)", "grav_l", "m", False),
            ("重力式.底板宽(m)", "grav_w", "m", False),
            ("重力式.基础深度(m)", "grav_d", "m", False),
            ("重力式.立柱宽(m)", "grav_col_w", "m", False),
            ("灌注桩.桩直径(m)", "pile_d", "m", False),
            ("灌注桩.桩长(m)", "pile_l", "m", is_bracket_variant),
            ("灌注桩.挤扩支盘桩", "pile_branch", "", False),
        )
        for dk, dim_k, d_unit, need_dim_pending in dim_specs_meta:
            dv = out_l[dk]
            if dv is None:
                prov_l[dk] = make_prov(
                    "derive", conf=0.0, status="empty", unit=d_unit,
                    machine_value=None, note="当前基础类型不适用或需对照详图补充", evidences=draw_evs[:1],
                )
            else:
                from_vlm_dim = dim_k in vlm_traces
                if from_vlm_dim:
                    st_dim = "vlm_pending"
                    conf_dim = 0.80
                    note_dim = f"由 VLM 从基础施工图尺寸标注读取并换算：{vlm_traces[dim_k]}"
                    trace_dim = vlm_traces[dim_k]
                    m_dim = "vlm"
                else:
                    st_dim = "pending" if (need_dim_pending or not from_drawing) else "confirmed"
                    conf_dim = 0.94 if st_dim == "confirmed" else 0.82
                    note_dim = (
                        f"括号桩长变体 {model} 推算尺寸，请对照详图确认"
                        if is_bracket_variant and dim_k == "pile_l"
                        else ("按基础型号标准几何编码提取" if not need_dim_pending else "按型号编码推算尺寸，请对照基础详图确认")
                    )
                    trace_dim = f"{model} → {dk}={dv}"
                    m_dim = "derive"
                prov_l[dk] = make_prov(
                    m_dim, conf=conf_dim, status=st_dim, unit=d_unit,
                    machine_value=dv, note=note_dim, formula_trace=trace_dim, evidences=draw_evs,
                )

        row_lib: dict = {
            "row_id": model,
            "base_model": base_code,
            "out": out_l,
            "prov": prov_l,
        }
        if model_up in pid_map:
            row_lib["project_ids"] = list(pid_map[model_up])
        lib_rows.append(row_lib)

    lib_meta = {
        "unique_models": len(lib_rows),
        "std_lib_hits": std_hits,
        "detail_drawing_hits": detail_hits,
        "missing_detail_models": missing_detail_models,
        "other_steel_merge_target": merge_target,
        "source_files": sorted(source_files),
    }
    return lib_rows, lib_meta


def _find_fdn_and_remark_cols(layout: dict, rows: list = None):
    """数据驱动 + 表头联合定位基础型号 A/B/C/D 四列与备注列，免疫合并表头居中偏列 1 位缺陷。"""
    cols = (layout or {}).get("columns") or []
    rem_keys = []
    named_fdn = []
    hdr_idx = None
    for i, c in enumerate(cols):
        lbl = re.sub(r"\s+", "", str(c.get("label") or c.get("name") or ""))
        key = c.get("key") or ""
        if key in ("fdn_a", "fdn_b", "fdn_c", "fdn_d"):
            named_fdn.append(key)
        if ("基础型号" in lbl or "基础型式" in lbl) and hdr_idx is None:
            hdr_idx = i
        if "备注" in lbl or key in ("remark", "note"):
            rem_keys.append(key)

    if len(named_fdn) == 4:
        return named_fdn, rem_keys

    # 数据驱动：扫描所有列中符合基础型号正则（如 WK1290 / GZZ24140 / L3232）的命中率，锁定连续 4 列
    if rows:
        col_scores = []
        sample = rows[: min(len(rows), 120)]
        for i, c in enumerate(cols):
            k = c.get("key") or ""
            non_empty = 0
            fdn_hits = 0
            for r in sample:
                v = re.sub(r"\s+", "", str((r.get("cells") or {}).get(k) or "")).replace("（", "(").replace("）", ")")
                if not v or v in ("-", "—"):
                    continue
                non_empty += 1
                if _FDN_CODE_RE.match(v) and not re.match(r"^(?:V\d+-)?[12][A-Z]", v, re.IGNORECASE):
                    fdn_hits += 1
            rate = fdn_hits / max(non_empty, 1)
            col_scores.append((i, k, fdn_hits, rate))
        best_win = None
        best_sum = 0
        for s in range(0, max(0, len(cols) - 3)):
            win = col_scores[s:s + 4]
            if all(w[2] >= 3 and w[3] >= 0.4 for w in win):
                tot = sum(w[2] for w in win)
                if tot > best_sum:
                    best_sum = tot
                    best_win = [w[1] for w in win]
        if best_win:
            return best_win, rem_keys

    if hdr_idx is not None:
        return [cols[j]["key"] for j in range(hdr_idx, min(hdr_idx + 4, len(cols)))], rem_keys
    return [], rem_keys


def _clean_fdn_code(raw: str) -> tuple[str | None, str]:
    """清洗基础型号并剥离括号内最小埋深（沟通记录第六章图 27：WK1490(8.5) → WK1490）。"""
    s = str(raw or "").replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s).upper()
    if not s or s in ("-", "—"):
        return None, ""
    if _FDN_CODE_RE.match(s):
        base = s.split("(", 1)[0].strip()
        return base, (s if "(" in s else "")
    return None, ""


def build_foundation_sheets(
    *,
    tower_v2_rows: list,
    layout: dict,
    struct_rel: str,
    project_root=None,
    fdn_detail_specs: dict | None = None,
    retaining_walls: dict | None = None,
    default_outcrop_m: float | None = None,
    legend_map: dict | None = None,
    allow_std_lib_fallback: bool = False,
    skip_foundation_library: bool = True,
    preserve_bracketed_variants: bool | None = None,
    rules_cfg: dict | None = None,
    struct_pdf_path: str | None = None,
    notes_pdf_path: str | None = None,
    acoustic_test_rules: dict | None = None,
    aux_section_volumes: dict | None = None,
    cache_dir=None,
):
    """从结构册与第一卷编制说明直提生成《基础明细表》与《基础库》（支持有详图自动提 / 无详图空表免提双模）。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    eff_preserve = (not bool(skip_foundation_library)) if preserve_bracketed_variants is None else bool(preserve_bracketed_variants)
    std_lib = {} if skip_foundation_library else load_std_foundation_lib(project_root, include_static_csv=allow_std_lib_fallback)
    detail_specs = {} if skip_foundation_library else (fdn_detail_specs or {})

    # 若传入结构册 PDF 路径，直接用 GridCellExtractor 获取零截断多行备注与横向合并单格基础
    eff_struct_pdf = struct_pdf_path
    if not eff_struct_pdf and struct_rel and os.path.isfile(struct_rel):
        eff_struct_pdf = struct_rel
    grid_by_tid = extract_struct_grid_foundation_rows(eff_struct_pdf, cache_dir=cache_dir) if eff_struct_pdf else {}

    # 伴生第一卷《编制说明》：P11-P15 护壁明细表 + P6 桩基声波透射检测条款 + 默认外露高
    if retaining_walls is None and notes_pdf_path and os.path.isfile(notes_pdf_path):
        wall_map = _fd_detail.parse_retaining_wall_pdf(notes_pdf_path, cache_dir=cache_dir)
    else:
        wall_map = retaining_walls or {}

    if acoustic_test_rules is None and notes_pdf_path and os.path.isfile(notes_pdf_path):
        acoustic_rules = _fd_detail.parse_acoustic_test_rules(notes_pdf_path, cache_dir=cache_dir)
    else:
        acoustic_rules = acoustic_test_rules or {}

    if default_outcrop_m is None and (eff_struct_pdf or notes_pdf_path):
        default_outcrop_m = _fd_detail.detect_default_outcrop_m(
            eff_struct_pdf or "", notes_pdf_path or "", cache_dir=cache_dir,
        )

    acoustic_ev = None
    if acoustic_rules.get("steel_pole_acoustic"):
        acoustic_ev = make_evidence(
            "编制说明·基础检测条款",
            acoustic_rules.get("rel") or (os.path.basename(notes_pdf_path) if notes_pdf_path else ""),
            page=acoustic_rules.get("page") or 6,
            raw_text=acoustic_rules.get("raw_text") or "钢管杆桩基础：声波透射法检测，检测数量为100%。",
        )

    fdn_keys, rem_keys = _find_fdn_and_remark_cols(layout, tower_v2_rows)

    # 若未显式传入标准断面单位工程量且本工程存在排水沟/挡土墙备注，从 struct_pdf_path 兄弟卷自动发现并解析标准图
    if aux_section_volumes is None and eff_struct_pdf:
        has_any_aux_rem = any(
            ("排水沟" in (rec.get("remark") or "") or "挡土墙" in (rec.get("remark") or ""))
            for recs in grid_by_tid.values()
            for rec in recs
        ) or any(
            any("排水沟" in str((r.get("cells") or {}).get(k) or "") or "挡土墙" in str((r.get("cells") or {}).get(k) or "") for k in rem_keys)
            for r in (tower_v2_rows or [])
        )
        if has_any_aux_rem:
            aux_sec = _fd_detail.parse_aux_section_unit_volumes(
                struct_pdf_path=eff_struct_pdf,
                project_root=project_root,
                cache_dir=cache_dir,
            )
        else:
            aux_sec = {}
    else:
        aux_sec = aux_section_volumes or {}

    wall_sec_by_h: dict[float, dict] = {
        round(float(k), 1): v
        for k, v in ((aux_sec.get("retaining_wall") or {}).get("by_height") or {}).items()
    }
    ditch_sec_default: dict | None = (aux_sec.get("drainage_ditch") or {}).get("default")

    unique_models = {}  # model -> list of sample evidences
    project_ids_by_model: dict[str, list[str]] = {}
    available_models_set: set[str] = set()
    models_with_wall = set()
    detail_rows = []
    source_files_set = {struct_rel} if struct_rel else set()
    if acoustic_rules.get("rel") and acoustic_rules.get("steel_pole_acoustic"):
        source_files_set.add(acoustic_rules["rel"])
    wall_conc_total = 0.0
    wall_rebar_total_kg = 0.0
    wall_matched = 0
    small_platform_towers = 0
    acoustic_test_towers = 0
    ditch_section_matched = 0
    wall_section_matched = 0

    for r in tower_v2_rows or []:
        t_out = r.get("out") or {}
        cells = r.get("cells") or {}
        tid = t_out.get("杆塔号") or ""
        tid_up = str(tid).strip().upper()
        seg = t_out.get("线路段名称") or ""
        proj_id = r.get("project_id")
        proj_name = t_out.get("单项工程名称") or ""
        t_kind = t_out.get("杆塔类型") or "角钢塔"
        base_cnt = t_out.get("基数") if t_out.get("基数") is not None else 1
        page1 = r.get("page")
        bbox = r.get("bbox")

        # 优先采用 GridCellExtractor 精确还原的同塔位四腿型号与完整多行备注
        grid_rec = None
        cand_grids = grid_by_tid.get(tid_up) or []
        if cand_grids:
            grid_rec = next((g for g in cand_grids if page1 and g.get("page") == page1), cand_grids[0])

        is_merged_single = bool(grid_rec and grid_rec.get("is_merged_single"))
        if grid_rec and any(str(x or "").strip() for x in (grid_rec.get("raw_legs") or [])):
            cleaned_pairs = [_clean_fdn_code(v) for v in grid_rec["raw_legs"]]
            if not page1 and grid_rec.get("page"):
                page1 = grid_rec["page"]
            if not bbox and grid_rec.get("bbox"):
                bbox = grid_rec["bbox"]
        else:
            cleaned_pairs = [_clean_fdn_code(cells.get(k)) for k in fdn_keys]

        cleaned_pairs, _ = _normalize_leg_pairs(
            cleaned_pairs,
            is_steel_pole=(t_kind == "钢管杆"),
            is_merged_single=is_merged_single,
        )
        base_legs = [p[0] for p in cleaned_pairs]
        orig_legs = [p[1] for p in cleaned_pairs]
        raw_legs = [(o or b) if eff_preserve else b for b, o in zip(base_legs, orig_legs)]

        ev = make_evidence(
            "结构册基础配置", struct_rel, page=page1, bbox=bbox,
            raw_text=f"{tid} | 基础: {'/'.join((o or m or '-') for m, o in zip(raw_legs, orig_legs))}",
        )
        for m_eff, b_leg, o_leg in zip(raw_legs, base_legs, orig_legs):
            full_var = o_leg or b_leg
            if full_var:
                available_models_set.add(full_var)
            if m_eff:
                unique_models.setdefault(m_eff, []).append(ev)
                if proj_id:
                    pids = project_ids_by_model.setdefault(m_eff, [])
                    if proj_id not in pids:
                        pids.append(proj_id)

        if grid_rec is not None:
            rem_text = str(grid_rec.get("remark") or "").strip()
        else:
            rem_text = " ".join(str(cells.get(k) or "").strip() for k in rem_keys).strip()

        rem_ev = make_evidence(
            "结构册基础备注", struct_rel, page=page1,
            bbox=(grid_rec.get("rem_bbox") if grid_rec and grid_rec.get("rem_bbox") else bbox),
            raw_text=f"{tid} 备注：{rem_text}" if rem_text else f"{tid}",
        )

        has_ditch_mention, ditch_len, ditch_segs = parse_aux_length_m(rem_text, "排水沟")
        has_slope_mention, slope_len, slope_segs = parse_aux_length_m(rem_text, "护坡")
        has_wall_mention, wall_len, wall_segs = parse_aux_length_m(rem_text, "挡土墙")
        has_small_platform, small_platform_m3, _plat_vols = parse_small_platform_earthwork_m3(rem_text)
        if has_small_platform and small_platform_m3 is not None:
            small_platform_towers += 1

        has_extra_earth_note = any(k in rem_text for k in _EXTRA_EARTH_KEYWORDS)
        m_outcrop_rem = _OUTCROP_REM_RE.search(rem_text)

        w_rec = wall_map.get(tid_up)
        w_concs = [_pos_or_none(v) for v in list((w_rec.get("wall_conc") if w_rec else None) or [None, None, None, None])[:4]]
        w_rebars = [_pos_or_none(v) for v in list((w_rec.get("wall_rebar") if w_rec else None) or [None, None, None, None])[:4]]
        w_heights = [_pos_or_none(v) for v in list((w_rec.get("wall_h") if w_rec else None) or [None, None, None, None])[:4]]
        while len(w_concs) < 4:
            w_concs.append(None)
        while len(w_rebars) < 4:
            w_rebars.append(None)
        while len(w_heights) < 4:
            w_heights.append(None)

        has_wall_lining = any(v is not None for v in (*w_concs, *w_rebars, *w_heights))
        if w_rec and has_wall_lining:
            wall_matched += 1
            for idx_w, m_w in enumerate(raw_legs):
                if m_w and (w_concs[idx_w] is not None or w_heights[idx_w] is not None):
                    models_with_wall.add(m_w)
            if w_rec.get("rel"):
                source_files_set.add(w_rec["rel"])
            w_c_sum = _pos_or_none(w_rec.get("wall_conc_sum"))
            if w_c_sum is not None:
                wall_conc_total += float(w_c_sum)
            elif any(x is not None for x in w_concs):
                wall_conc_total += sum(float(x) for x in w_concs if x is not None)
            w_r_sum = _pos_or_none(w_rec.get("wall_rebar_sum"))
            if w_r_sum is not None:
                wall_rebar_total_kg += float(w_r_sum)
            elif any(x is not None for x in w_rebars):
                wall_rebar_total_kg += sum(float(x) for x in w_rebars if x is not None)

        outcrops = []
        outcrop_meta = []  # (status, note, trace)
        extra_concs = []
        for idx_l, (m_code, base_code_l, o_str) in enumerate(zip(raw_legs, base_legs, orig_legs)):
            dsp = (detail_specs.get(m_code) or detail_specs.get(base_code_l)) if m_code else None
            if not m_code:
                outcrops.append(None)
                outcrop_meta.append(("empty", "", ""))
            elif o_str and "(" in o_str:
                # 括号最小埋深型号(d)：按母型编码全高推算 H-d <= 1.0m 直接 confirmed；超高(>1.0m)或非标编码保留 pending
                m_pr = re.search(r"\((\d+(?:\.\d+)?)\)", o_str)
                min_burial = float(m_pr.group(1)) if m_pr else None
                cdims = _infer_code_dims(base_code_l or m_code)
                full_h_fdn = (
                    _fnum((dsp or {}).get("orig_h"))
                    or _fnum(cdims.get("orig_h"))
                    or _fnum((dsp or {}).get("pile_l"))
                    or _fnum(cdims.get("pile_l"))
                    or _fnum((dsp or {}).get("grav_d"))
                    or _fnum(cdims.get("grav_d"))
                )
                is_std_code = bool(_STD_FDN_HEIGHT_CODE_RE.match(base_code_l or m_code))
                if min_burial is not None and full_h_fdn is not None and full_h_fdn > min_burial:
                    cand_out = round(full_h_fdn - min_burial, 3)
                    outcrops.append(cand_out)
                    if is_std_code and cand_out <= 1.0:
                        outcrop_meta.append((
                            "confirmed",
                            f"按标准基础编码确定性推导：原型号 {o_str} 全高 {full_h_fdn:g}m - 最小埋深 {min_burial:g}m = {cand_out:g}m",
                            f"基础全高 {full_h_fdn:g}m - 最小埋深 {min_burial:g}m = {cand_out:g}m",
                        ))
                    else:
                        outcrop_meta.append((
                            "pending",
                            f"原型号 {o_str} 推算露头高 {cand_out:g}m（>1.0m 属加高/填土露头或非标编码），请人工复核实际外露高度",
                            f"基础全高 {full_h_fdn:g}m - 最小埋深 {min_burial:g}m = {cand_out:g}m（超高待核）",
                        ))
                else:
                    outcrops.append(None)
                    outcrop_meta.append((
                        "pending",
                        f"原型号 {o_str} 含括号最小埋深，未知精确基础全高，留空待人工核填外露高度",
                        f"{o_str} → 外露高待核",
                    ))
            elif m_outcrop_rem:
                cand_rem = float(m_outcrop_rem.group(1))
                outcrops.append(cand_rem)
                outcrop_meta.append((
                    "pending",
                    f"备注提及立柱/外露加高（{rem_text[:50]}），请人工核认各腿实际露头高",
                    rem_text[:80],
                ))
            elif default_outcrop_m is not None:
                outcrops.append(default_outcrop_m)
                outcrop_meta.append((
                    "confirmed",
                    f"按结构配置明细表/编制说明附注（未注最小埋深时默认立柱外露高度 {default_outcrop_m:g}m）",
                    f"默认外露高 = {default_outcrop_m:g}m",
                ))
            else:
                outcrops.append(None)
                outcrop_meta.append(("empty", "", ""))

            # Q06：严格分离 L:O（C25 本体附加砼）与 BU:CK（垫层砼），垫层绝不混入 L:O
            ex_c = _fnum(dsp.get("extra_concrete_m3")) if dsp else None
            extra_concs.append(ex_c if (ex_c and ex_c > 0) else None)

        cond_vals, cond_provs = build_foundation_conditional_defaults(
            t_kind=t_kind,
            leg_models=raw_legs,
            has_wall_lining=has_wall_lining,
            has_drainage=has_ditch_mention,
            has_retaining_wall=has_wall_mention,
            has_slope=has_slope_mention,
            has_small_platform=has_small_platform,
            small_platform_m3=small_platform_m3,
            acoustic_test_steel_pole=bool(acoustic_rules.get("steel_pole_acoustic")),
            acoustic_test_remark=("声波透射" in rem_text),
            acoustic_evidence=acoustic_ev,
            remark_evidence=rem_ev,
            remark_text=rem_text,
        )
        if any(cond_vals.get(f"桩基检测.{lc}腿是否声波透射") == "是" for lc in ("A", "B", "C", "D")):
            acoustic_test_towers += 1

        out = {
            "线路段名称": seg,
            "杆塔号": tid,
            "基数": base_cnt,
            "基础型号.A腿": raw_legs[0],
            "基础型号.B腿": raw_legs[1],
            "基础型号.C腿": raw_legs[2],
            "基础型号.D腿": raw_legs[3],
            "露头高度.A腿": outcrops[0],
            "露头高度.B腿": outcrops[1],
            "露头高度.C腿": outcrops[2],
            "露头高度.D腿": outcrops[3],
            "本体附加砼.A腿": extra_concs[0],
            "本体附加砼.B腿": extra_concs[1],
            "本体附加砼.C腿": extra_concs[2],
            "本体附加砼.D腿": extra_concs[3],
            "有筋护壁砼.A腿": w_concs[0],
            "有筋护壁砼.B腿": w_concs[1],
            "有筋护壁砼.C腿": w_concs[2],
            "有筋护壁砼.D腿": w_concs[3],
            "有筋护壁钢筋.A腿": w_rebars[0],
            "有筋护壁钢筋.B腿": w_rebars[1],
            "有筋护壁钢筋.C腿": w_rebars[2],
            "有筋护壁钢筋.D腿": w_rebars[3],
            "有筋护壁高.A腿": w_heights[0],
            "有筋护壁高.B腿": w_heights[1],
            "有筋护壁高.C腿": w_heights[2],
            "有筋护壁高.D腿": w_heights[3],
            # Q15 / ERR-4.4：AB/AE/AH 长度列仅允许填纯数值长度(m)，严禁写入中文句子
            "排水沟.长度（m）": ditch_len,
            "排水沟.挖土方量(m³/m)": None,
            "排水沟.本体方量(m³/m)": None,
            "护坡.面积或方量": slope_len,
            "护坡.挖土方量(m³/m)": None,
            "护坡.本体方量(m³/m)": None,
            "挡土墙.规格说明": wall_len,
            "挡土墙.挖土方量(m³/m)": None,
            "挡土墙.本体方量(m³/m)": None,
            **cond_vals,
            "基础总砼量(参考m³)": None,
            "基础总钢筋(参考kg)": None,
        }
        if proj_name:
            out["单项工程名称"] = proj_name

        prov = {
            "线路段名称": make_prov("derive", conf=1.0, status="confirmed", machine_value=seg, note="直接继承自杆塔明细表", evidences=[ev]),
            "杆塔号": make_prov("extract", conf=0.99, status="confirmed", machine_value=tid, evidences=[ev]),
            "基数": make_prov("constant", conf=1.0, status="confirmed", machine_value=base_cnt, evidences=[ev]),
            **cond_provs,
        }
        if proj_name:
            prov["单项工程名称"] = make_prov(
                "derive", conf=1.0, status="confirmed", machine_value=proj_name,
                note="直接继承自杆塔明细表单项工程归属",
            )
        if has_extra_earth_note and rem_text:
            prov["杆塔号"]["note"] = f"附属土建/检测备注：{rem_text}"

        for leg_i, (leg_name, leg_val, orig_val) in enumerate(zip(("A腿", "B腿", "C腿", "D腿"), raw_legs, orig_legs)):
            col_k = f"基础型号.{leg_name}"
            if orig_val and leg_val == orig_val:
                stripped_note = f"结构册直取（保留括号桩长变体 {orig_val}）"
            elif orig_val:
                stripped_note = f"结构册直取（原值 {orig_val}，按规则剥离括号最小埋深）"
            else:
                stripped_note = "结构册直取" if leg_val else ""
            prov[col_k] = make_prov(
                "extract", conf=0.98 if leg_val else 0.0,
                status="confirmed" if leg_val else "empty",
                machine_value=leg_val, note=stripped_note,
                formula_trace=f"{orig_val} → {leg_val}" if (orig_val and leg_val != orig_val) else "",
                evidences=[ev],
            )

            oc_st, oc_note, oc_trace = outcrop_meta[leg_i]
            if outcrops[leg_i] is not None or oc_st == "pending":
                prov[f"露头高度.{leg_name}"] = make_prov(
                    "derive",
                    conf=0.96 if oc_st == "confirmed" else (0.78 if outcrops[leg_i] is not None else 0.0),
                    status=oc_st,
                    unit="m",
                    machine_value=outcrops[leg_i],
                    note=oc_note,
                    formula_trace=oc_trace,
                    evidences=[ev],
                )

            dsp = detail_specs.get(leg_val) if leg_val else None
            cush_m3 = _fnum((dsp or {}).get("cushion_concrete_m3"))
            if extra_concs[leg_i] is not None and dsp:
                ev_ex = make_evidence(
                    "基础施工详图·本体附加砼", dsp.get("rel") or "", page=dsp.get("page") or 1,
                    bbox=dsp.get("bbox"), raw_text=f"{leg_val} 本体附加砼 = {extra_concs[leg_i]:g} m³",
                )
                prov[f"本体附加砼.{leg_name}"] = make_prov(
                    "extract", conf=0.85, status="pending", unit="m³",
                    machine_value=extra_concs[leg_i],
                    note="由基础施工详图附加混凝土栏提取，请复核",
                    evidences=[ev_ex],
                )
            elif cush_m3 and cush_m3 > 0 and dsp:
                ev_cu = make_evidence(
                    "基础施工详图·垫层提示", dsp.get("rel") or "", page=dsp.get("page") or 1,
                    bbox=dsp.get("bbox"), raw_text=dsp.get("cushion_note") or f"{leg_val} 垫层 {cush_m3:g}m³",
                )
                prov[f"本体附加砼.{leg_name}"] = make_prov(
                    "extract", conf=0.0, status="pending", unit="m³",
                    machine_value=None,
                    note=f"{dsp.get('cushion_note')}；垫层不计入 C25 本体或 L:O 附加砼，请核填右侧 BU:CK 垫层列",
                    evidences=[ev_cu],
                )

            wh = w_heights[leg_i]
            wc = w_concs[leg_i]
            wr = w_rebars[leg_i]
            if w_rec and (wc is not None or wr is not None or wh is not None):
                ev_w = make_evidence(
                    "编制说明·护壁工程量明细表", w_rec.get("rel") or "", page=w_rec.get("page"),
                    bbox=w_rec.get("bbox"),
                    raw_text=f"{tid} {leg_name} 护壁高 {wh if wh is not None else '-'}m, 护壁砼 {wc if wc is not None else '-'}m³, 护壁筋 {wr if wr is not None else '-'}kg",
                )
                if wc is not None:
                    prov[f"有筋护壁砼.{leg_name}"] = make_prov(
                        "extract", conf=0.98, status="confirmed", unit="m³",
                        machine_value=wc,
                        note="由《各塔位混凝土护壁工程量明细表》逐腿直取",
                        formula_trace=f"{tid}.{leg_name}(护壁高 {wh if wh is not None else '-'}m) → {wc:g} m³",
                        evidences=[ev_w],
                    )
                if wr is not None:
                    prov[f"有筋护壁钢筋.{leg_name}"] = make_prov(
                        "extract", conf=0.98, status="confirmed", unit="kg",
                        machine_value=wr,
                        note="由《各塔位混凝土护壁工程量明细表》逐腿直取（替代 =P*50 粗估公式）",
                        formula_trace=f"{tid}.{leg_name} 护壁钢筋 → {wr:g} kg",
                        evidences=[ev_w],
                    )
                elif wc is not None and wc > 0:
                    prov[f"有筋护壁钢筋.{leg_name}"] = make_prov(
                        "derive", conf=0.0, status="pending", unit="kg",
                        machine_value=None,
                        note="有护壁砼但图纸未列护壁钢筋明细，请核对是否按 =P*50 计取",
                        evidences=[ev_w],
                    )
                if wh is not None:
                    prov[f"有筋护壁高.{leg_name}"] = make_prov(
                        "extract", conf=0.98, status="confirmed", unit="m",
                        machine_value=wh,
                        note="由《各塔位混凝土护壁工程量明细表》逐腿直取",
                        formula_trace=f"{tid}.{leg_name} 护壁高 → {wh:g} m",
                        evidences=[ev_w],
                    )

        if has_ditch_mention:
            d_trace = (" + ".join(f"{s:g}" for s in ditch_segs) + f" = {ditch_len:g}m") if len(ditch_segs) > 1 else rem_text[:100]
            d_has_sec = bool(ditch_sec_default and (ditch_sec_default.get("excav_m3_per_m") is not None or ditch_sec_default.get("body_m3_per_m") is not None))
            prov["排水沟.长度（m）"] = make_prov(
                "extract", conf=0.90 if ditch_len is not None else 0.0, status="pending", unit="m",
                machine_value=ditch_len,
                note=(
                    f"结构册备注：{rem_text}（已按标准图匹配 AC:AD 每米方量，请复核）"
                    if d_has_sec
                    else f"结构册备注：{rem_text}（缺断面挖土/本体方量，请复核 AC:AD）"
                ),
                formula_trace=d_trace, evidences=[rem_ev],
            )
            if d_has_sec:
                d_exc = ditch_sec_default.get("excav_m3_per_m")
                d_body = ditch_sec_default.get("body_m3_per_m")
                d_file = ditch_sec_default.get("file") or ditch_sec_default.get("rel") or "排水沟施工图.pdf"
                d_ev = make_evidence(
                    "排水沟施工图·标准断面", ditch_sec_default.get("rel") or d_file,
                    page=ditch_sec_default.get("page") or 1,
                    bbox=ditch_sec_default.get("bbox"),engine=ditch_sec_default.get("engine",""),
                    raw_text=f"{d_file}：梯形断面 上口{ditch_sec_default.get('top_m', 0.8):g}m/底宽{ditch_sec_default.get('bot_m', 0.5):g}m/深{ditch_sec_default.get('depth_m', 0.5):g}m/衬砌{ditch_sec_default.get('lining_m', 0.05):g}m",
                )
                if d_file:
                    source_files_set.add(d_file)
                if d_exc is not None:
                    out["排水沟.挖土方量(m³/m)"] = d_exc
                    prov["排水沟.挖土方量(m³/m)"] = make_prov(
                        "extract", conf=0.84, status="pending", unit="m³/m",
                        machine_value=d_exc,
                        note=f"按《{d_file}》标准梯形断面（上口{ditch_sec_default.get('top_m', 0.8):g}m×底{ditch_sec_default.get('bot_m', 0.5):g}m×深{ditch_sec_default.get('depth_m', 0.5):g}m）推算每米挖土方量，请核认",
                        formula_trace=f"({ditch_sec_default.get('top_m', 0.8):g}+{ditch_sec_default.get('bot_m', 0.5):g})/2×{ditch_sec_default.get('depth_m', 0.5):g} = {d_exc:g} m³/m",
                        evidences=[d_ev, rem_ev],
                    )
                if d_body is not None:
                    out["排水沟.本体方量(m³/m)"] = d_body
                    prov["排水沟.本体方量(m³/m)"] = make_prov(
                        "extract", conf=0.84, status="pending", unit="m³/m",
                        machine_value=d_body,
                        note=f"按《{d_file}》标准断面（M10水泥砂浆衬砌厚{ditch_sec_default.get('lining_m', 0.05):g}m）推算每米本体方量，请核认",
                        formula_trace=f"标准排水沟断面衬砌体积 = {d_body:g} m³/m",
                        evidences=[d_ev, rem_ev],
                    )
                ditch_section_matched += 1
        if has_slope_mention:
            s_trace = (" + ".join(f"{s:g}" for s in slope_segs) + f" = {slope_len:g}m") if len(slope_segs) > 1 else rem_text[:100]
            prov["护坡.面积或方量"] = make_prov(
                "extract", conf=0.88 if slope_len is not None else 0.0, status="pending", unit="m",
                machine_value=slope_len,
                note=f"结构册备注：{rem_text}（AE 列仅填纯数值长度 m，缺断面方量请核填 AF:AG）",
                formula_trace=s_trace, evidences=[rem_ev],
            )
        if has_wall_mention:
            w_trace = (" + ".join(f"{s:g}" for s in wall_segs) + f" = {wall_len:g}m") if len(wall_segs) > 1 else rem_text[:100]
            wall_h_segs = parse_retaining_wall_segments(rem_text)
            matched_wall_parts: list[tuple[float, float | None, float | None, dict, str]] = []
            if wall_sec_by_h and wall_h_segs:
                for ws in wall_h_segs:
                    hv = ws.get("height_m")
                    lv = ws.get("length_m")
                    if hv is None:
                        continue
                    exc_v, body_v, ref_rec, h_desc = _lookup_wall_section_for_height(wall_sec_by_h, hv)
                    if ref_rec is not None and (exc_v is not None or body_v is not None):
                        matched_wall_parts.append((float(lv) if lv and lv > 0 else 1.0, exc_v, body_v, ref_rec, h_desc))

            # 多段墙必须全部有依据，不能以局部可读的段替代全长。
            w_has_sec = bool(matched_wall_parts) and len(matched_wall_parts)==len(wall_h_segs)
            if len(wall_h_segs)>1 and any(not seg.get("length_m") for seg in wall_h_segs):
                w_has_sec = False
            prov["挡土墙.规格说明"] = make_prov(
                "extract", conf=0.90 if wall_len is not None else 0.0, status="pending", unit="m",
                machine_value=wall_len,
                note=(
                    f"结构册备注：{rem_text}（AH 列仅填纯数值长度 m，已按标准图匹配 AI:AJ 每米方量请复核）"
                    if w_has_sec
                    else f"结构册备注：{rem_text}（AH 列仅填纯数值长度 m，缺断面方量请核填 AI:AJ）"
                ),
                formula_trace=w_trace, evidences=[rem_ev],
            )
            if w_has_sec:
                tot_w_len = sum(p[0] for p in matched_wall_parts)
                exc_parts = [(p[0], p[1], p[4]) for p in matched_wall_parts if p[1] is not None]
                body_parts = [(p[0], p[2], p[4]) for p in matched_wall_parts if p[2] is not None]
                ref0 = matched_wall_parts[0][3]
                w_file = ref0.get("file") or ref0.get("rel") or "挡土墙施工图.pdf"
                if w_file:
                    source_files_set.add(w_file)
                h_labels = " + ".join(
                    f"{p[4]}×{p[0]:g}m" if len(matched_wall_parts) > 1 else p[4]
                    for p in matched_wall_parts
                )
                wall_evidence = [
                    make_evidence("挡土墙施工图·标准断面尺寸表", rec.get("rel") or rec.get("file") or w_file,
                                  page=rec.get("page") or 1,bbox=rec.get("bbox"),engine=rec.get("engine",""),
                                  raw_text=f"{rec.get('file') or w_file} 匹配墙高 {label} {rec.get('raw','')}")
                    for _,_,_,rec,label in matched_wall_parts
                ]
                if exc_parts and len(exc_parts) == len(matched_wall_parts):
                    w_exc = round(sum(l * v for l, v, _ in exc_parts) / tot_w_len, 3)
                    out["挡土墙.挖土方量(m³/m)"] = w_exc
                    exc_trace = (
                        " / ".join([
                            "(" + " + ".join(f"{l:g}×{v:g}" for l, v, _ in exc_parts) + ")",
                            f"{tot_w_len:g}m",
                        ]) + f" = {w_exc:g} m³/m"
                        if len(exc_parts) > 1
                        else f"{h_labels}：b×(h1+h2)/2 = {w_exc:g} m³/m"
                    )
                    prov["挡土墙.挖土方量(m³/m)"] = make_prov(
                        "extract", conf=0.84, status="pending", unit="m³/m",
                        machine_value=w_exc,
                        note=f"按《{w_file}》匹配墙高 {h_labels} 推算每米基础槽挖土方量，请核认",
                        formula_trace=exc_trace,
                        evidences=[*wall_evidence, rem_ev],
                    )
                if body_parts and len(body_parts) == len(matched_wall_parts):
                    w_body = round(sum(l * v for l, v, _ in body_parts) / tot_w_len, 3)
                    out["挡土墙.本体方量(m³/m)"] = w_body
                    body_trace = (
                        " / ".join([
                            "(" + " + ".join(f"{l:g}×{v:g}" for l, v, _ in body_parts) + ")",
                            f"{tot_w_len:g}m",
                        ]) + f" = {w_body:g} m³/m"
                        if len(body_parts) > 1
                        else f"{h_labels}：标准图体积 = {w_body:g} m³/m"
                    )
                    prov["挡土墙.本体方量(m³/m)"] = make_prov(
                        "extract", conf=0.84, status="pending", unit="m³/m",
                        machine_value=w_body,
                        note=f"按《{w_file}》匹配墙高 {h_labels} 读取每米本体砌筑方量，请核认",
                        formula_trace=body_trace,
                        evidences=[*wall_evidence, rem_ev],
                    )
                wall_section_matched += 1

        row_obj = {
            "row_id": tid or f"F{len(detail_rows) + 1}",
            "page": page1,
            "bbox": bbox,
            "out": out,
            "prov": prov,
        }
        if proj_id:
            row_obj["project_id"] = proj_id
        detail_rows.append(row_obj)

    # 双模自适应：skip_foundation_library=True 时保持空表免提并记录 available_models；False 时调用详图/参数库构建完整《基础库》
    lib_rows = []
    std_hits = 0
    detail_hits = 0
    merge_target = str((cfg.get("foundation") or {}).get("other_steel_merge_target") or "HPB300").strip().upper()
    if not skip_foundation_library:
        lib_rows, lib_meta_built = build_foundation_library_rows(
            unique_models=unique_models,
            detail_specs=detail_specs,
            std_lib=std_lib,
            models_with_wall=models_with_wall,
            legend_map=legend_map,
            rules_cfg=cfg,
            project_ids_by_model=project_ids_by_model,
        )
        std_hits = lib_meta_built["std_lib_hits"]
        detail_hits = lib_meta_built["detail_drawing_hits"]
        merge_target = lib_meta_built["other_steel_merge_target"]
        for sf in lib_meta_built.get("source_files") or []:
            source_files_set.add(sf)

    return {
        "detail_rows": detail_rows,
        "lib_rows": lib_rows,
        "meta": {
            "towers": len(detail_rows),
            "unique_models": len(lib_rows),
            "mode": "manual_template_only" if skip_foundation_library else "auto_extracted",
            "available_models": sorted(available_models_set),
            "other_steel_merge_target": merge_target,
            "skip_foundation_library": bool(skip_foundation_library),
            "preserve_bracketed_variants": bool(eff_preserve),
            "std_lib_hits": std_hits,
            "detail_drawing_hits": detail_hits,
            "retaining_wall_towers": wall_matched,
            "retaining_wall_conc_m3": round(wall_conc_total, 3) if wall_matched else None,
            "retaining_wall_rebar_t": round(wall_rebar_total_kg / 1000.0, 3) if wall_matched else None,
            "small_platform_towers": small_platform_towers,
            "acoustic_test_towers": acoustic_test_towers,
            "ditch_section_matched": ditch_section_matched,
            "wall_section_matched": wall_section_matched,
        },
        "source_files": sorted(source_files_set),
    }


def recalc_foundation_links(store):
    """DAG 增量重算：将《基础库》单腿砼量/钢筋量毫秒级同步到《基础明细表》各塔四腿参考汇总。

    - 支持「精确括号变体键优先 + `base_model` 回退」双向匹配（如 `WK1490(8.5)` 优先匹配 `WK1490(8.5)`，缺精确项时回退 `WK1490`）；
    - 当《基础库》为空（manual_template_only 默认态）时静默置 None + status='empty'，绝不产生假 pending 告警；
    - 用户后续人工录入或触发详图提取后自动激活联动计算。
    """
    from ..harness.store import is_human_protected

    lib_rows = (store.get_sheet("基础库") or {}).get("rows") or []
    det_rows = (store.get_sheet("基础明细表") or {}).get("rows") or []
    if not det_rows:
        return {"updated_towers": 0}

    def tower_key(out):
        return (out.get("线路段名称"), out.get("杆塔号"))

    tower_rows = (store.get_sheet("杆塔明细表") or {}).get("rows") or []
    towers = {tower_key(row["out"]): row["out"].get("杆塔类型") for row in tower_rows}

    if not lib_rows:
        updated = 0
        for row in det_rows:
            out = row["out"]
            prov = row.setdefault("prov", {})
            legs = {
                leg: str(out.get(f"基础型号.{leg}腿") or "").replace("（", "(").replace("）", ")").strip().upper()
                for leg in "ABCD"
            }
            modeled = [leg for leg, model in legs.items() if model]
            combined = len(modeled) == 1 and legs[modeled[0]].startswith("LH")
            single = towers.get(tower_key(out)) == "钢管杆" or combined
            required = (modeled or ["独桩"]) if single else list("ABCD")

            for col, unit in (
                ("基础总砼量(参考m³)", "m³"),
                ("基础总钢筋(参考kg)", "kg"),
            ):
                if is_human_protected(prov.get(col)):
                    continue
                out[col] = None
                prov[col] = make_prov(
                    "rollup", conf=0.0, status="empty", unit=unit,
                    machine_value=None, formula_trace="",
                    note="《基础库》尚未人工录入型号参数，暂不核算参考汇总（录入后自动联动重算）",
                )
                prov[col]["missing_legs"] = required
                prov[col]["known_subtotal"] = 0
            updated += 1
        return {"updated_towers": updated}

    exact_idx = {}
    for lib_idx, row in enumerate(lib_rows):
        out = row.get("out") or {}
        model = str(out.get("基础型号") or "").replace("（", "(").replace("）", ")").strip().upper()
        if not model:
            continue
        conc = _fnum(out.get("基础.砼量(m³)"))
        hrb = _fnum(out.get("基础钢筋量（kg）.HRB400"))
        hpb = _fnum(out.get("基础钢筋量（kg）.HPB300"))
        rebar = round(hrb + hpb, 3) if (hrb is not None and hpb is not None) else None
        exact_idx[model] = (conc, rebar, lib_idx)

    updated = 0
    for row in det_rows:
        out = row["out"]
        prov = row.setdefault("prov", {})
        legs = {
            leg: str(out.get(f"基础型号.{leg}腿") or "").replace("（", "(").replace("）", ")").strip().upper()
            for leg in "ABCD"
        }
        modeled = [leg for leg, model in legs.items() if model]
        combined = len(modeled) == 1 and legs[modeled[0]].startswith("LH")
        single = towers.get(tower_key(out)) == "钢管杆" or combined
        required = (modeled or ["独桩"]) if single else list("ABCD")

        for col, unit, index, digits in (
            ("基础总砼量(参考m³)", "m³", 0, 3),
            ("基础总钢筋(参考kg)", "kg", 1, 1),
        ):
            if is_human_protected(prov.get(col)):
                continue
            known = {}
            inputs = []
            pending_inputs = False
            for leg in required:
                model = legs.get(leg, "")
                base_m = model.split("(", 1)[0].strip() if model else ""
                pair = exact_idx.get(model)
                if pair is not None and pair[index] is None:
                    fields = ("基础.砼量(m³)",) if index == 0 else ("基础钢筋量（kg）.HRB400", "基础钢筋量（kg）.HPB300")
                    exact_prov = lib_rows[pair[2]].get("prov") or {}
                    if any((exact_prov.get(k) or {}).get("status") == "conflict" or
                           (is_human_protected(exact_prov.get(k)) and lib_rows[pair[2]]["out"].get(k) is None)
                           for k in fields):
                        continue
                if pair is None or pair[index] is None:
                    # 仅允许同名母型作待核参考，禁止把另一埋深变体视为母型。
                    pair = exact_idx.get(base_m)
                    pending_inputs |= model != base_m
                quantity = pair[index] if pair else None
                if quantity is not None:
                    extra_v = _fnum(out.get(f"本体附加砼.{leg}腿")) if index == 0 else None
                    known[leg] = round(quantity + (extra_v or 0.0), 3)
                    source_row = lib_rows[pair[2]]
                    fields = ["基础.砼量(m³)"] if index == 0 else ["基础钢筋量（kg）.HRB400", "基础钢筋量（kg）.HPB300"]
                    parts = [("基础库", source_row, field) for field in fields]
                    if extra_v is not None:
                        parts.append(("基础明细表", row, f"本体附加砼.{leg}腿"))
                    for sheet, part, field in parts:
                        part_prov = (part.get("prov") or {}).get(field) or {}
                        pending_inputs |= part_prov.get("status") in ("conflict", "pending", "llm_pending", "ocr_pending", "vlm_pending", "vlm_verified")
                        raw = part["out"].get(field)
                        entity = part["out"].get("基础型号") or part["out"].get("杆塔号")
                        source_evs = part_prov.get("evidences") or [make_evidence(
                            "表格输入", part_prov.get("source"), part_prov.get("page"),
                            part_prov.get("bbox"), raw_text=str(raw),
                        )]
                        for ev in source_evs:
                            ref = dict(ev.get("cell_ref") or {})
                            ref.update(sheet=sheet, entity_id=entity, col_key=field, leg=leg)
                            if sheet == "基础库":
                                ref["row_idx"] = pair[2]
                            inputs.append({**ev, "cell_ref": ref, "source_sheet": sheet, "source_field": field,
                                           "relation_tag": ev.get("relation_tag") if "佐证" in str(ev.get("relation_tag")) else "推导输入",
                                           "logic_bubble": f"{leg}腿 {entity} {field} = {raw} {unit}",
                                           "normalized_value": raw, "raw_value": ev.get("raw_value", raw), "unit": unit,
                                           "formula_trace": part_prov.get("formula_trace", "")})
            missing = [leg for leg in required if leg not in known]
            subtotal = round(sum(known.values()), digits)
            value = None if missing else subtotal
            out[col] = value
            formula = " + ".join(f"{leg}:{legs[leg]}({quantity:g})" for leg, quantity in known.items())
            prov[col] = make_prov(
                "rollup", conf=0.0 if missing else 0.96,
                status="pending" if missing or pending_inputs else "confirmed", unit=unit,
                evidences=inputs,
                machine_value=value, formula_trace=formula,
                note=(f"已知小计 {subtotal:g} {unit}，缺 {'、'.join(missing)} "
                      f"（已知 {len(known)}/{len(required)}）") if missing else "由《基础库》按实际基础型号汇总",
            )
            prov[col]["missing_source_count"] = sum(not (e.get("file") and e.get("bbox")) for e in inputs)
            prov[col]["missing_legs"] = missing
            prov[col]["known_subtotal"] = subtotal
        updated += 1
    return {"updated_towers": updated}
