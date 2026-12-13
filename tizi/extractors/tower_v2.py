# -*- coding: utf-8 -*-
"""《杆塔明细表》V2.0 确定性构建器（6 项准确性修正 + 多源 Left Join + ProvenanceDAG）。

修正清单：
1. 严格对齐院标模板 杆塔明细表 C01–C19（待填列）+ C20–C26（默认值参考列）；
2. 剔除门型构架行（^AN\\d+ 或 GJ-）进 excluded_gantries 审计列表，基数严格闭环；
3. 线路转角：耐张塔转 4 位十进制度，直线塔按模板要求强制留空；
4. 呼称高 vs 全高：若塔型库提供 head_height 则相加；缺塔头高时暂填呼称高并强制标 pending 告警；
5. 四腿接腿高度 A~D 自动推导「是否高低腿」（是/否）与「基数=1」；
6. 以归一化杆塔号为键 Left Join《土壤电阻率报告》《防雷接地装置图》《敏感因素专章》，
   补齐接地装置 C11–C14（含 kg→t 显式换算与 3 源证据链）及交叉跨越 C15–C19。
"""
import csv
import os
import re

from ..provenance import UnitConverter, make_evidence, make_prov
from ..segments import extract_module_ice_map_from_manual, extract_tower_prefix
from . import crossing as crossing_ext
from . import grounding as grounding_ext
from . import rho as rho_ext

_GANTRY_ID_RE = re.compile(r"^(AN\d+|GJ\d*)$", re.IGNORECASE)
_GANTRY_TYPE_RE = re.compile(r"(^GJ-|构架|门型)", re.IGNORECASE)
_SEG_CODE_RE = re.compile(r"^N([A-Z])\d+", re.IGNORECASE)
_STEEL_POLE_RE = re.compile(r"(GF[JZ]|GJD|GZD|GFT|GG[JZ]|ZGF|JGF|钢管杆)", re.IGNORECASE)
_TUBULAR_TOWER_RE = re.compile(r"(钢管塔|管塔|(?:^|-)(?:SGT|GGT|GT[ZJ]|ZGT|JGT|SG[ZJ]\d))", re.IGNORECASE)
_CONCRETE_POLE_RE = re.compile(r"(混凝土杆|砼杆|水泥杆|环形杆|拔梢杆|(?:^|-)(?:HNT|SN\d|BG\d))", re.IGNORECASE)
_GUYED_TOWER_RE = re.compile(r"(拉线塔|拉线|(?:^|-)(?:LX|LV|L[ZJ]\d|ZML|JML))", re.IGNORECASE)
_COMPACT_TOWER_RE = re.compile(r"(紧凑型|紧凑)", re.IGNORECASE)

VALID_TOWER_KINDS = ("角钢塔", "钢管塔", "钢管杆", "混凝土杆")


def detect_tower_kind(tower_type: str, explicit_kind: str = "") -> str:
    """按塔型代号精准识别模板 4 类杆塔枚举（角钢塔 / 钢管塔 / 钢管杆 / 混凝土杆）。"""
    exp = str(explicit_kind or "").strip()
    if exp in VALID_TOWER_KINDS:
        return exp
    tt = str(tower_type or "").strip()
    if not tt:
        return "角钢塔"
    if _CONCRETE_POLE_RE.search(tt):
        return "混凝土杆"
    if _STEEL_POLE_RE.search(tt):
        return "钢管杆"
    if _TUBULAR_TOWER_RE.search(tt):
        return "钢管塔"
    return "角钢塔"


def build_conditional_defaults(
    t_kind: str,
    *,
    is_guyed: bool = False,
    is_compact: bool = False,
    grounding_special: bool = False,
    ground_note: str = "",
) -> tuple[dict, dict]:
    """按杆塔类型生成母版 AA..BB 条件默认值与溯源（绝不对非适用塔型盲填无关列）。"""
    is_pole = (t_kind == "钢管杆")
    is_tubular = (t_kind == "钢管塔")
    is_concrete = (t_kind == "混凝土杆")
    guyed_str = "是" if is_guyed else "否"
    compact_str = "是" if is_compact else "否"

    vals = {
        # AA:AB 特殊跨越（严禁克隆 R4 样例 30/40）
        "特殊跨越.跨越架横担上部高度(m)": None,
        "特殊跨越.跨越架跨度(m)": None,
        # AC:AE 钢管杆专有默认列
        "钢管杆.分段数": 3 if is_pole else None,
        "钢管杆.杆数": "单杆" if is_pole else None,
        "钢管杆.杆结构型式": "分段式" if is_pole else None,
        # AF:AG 钢管塔专有默认列
        "钢管塔.灌注砼量(㎡)": 0 if is_tubular else None,
        "钢管塔.灌注高度（m）": 0 if is_tubular else None,
        # AH:AL 混凝土杆专有默认列
        "混凝土杆.分段数": 3 if is_concrete else None,
        "混凝土杆.杆数": "单杆" if is_concrete else None,
        "混凝土杆.杆结构型式": "分段式" if is_concrete else None,
        "混凝土杆.是否套筒": "否" if is_concrete else None,
        "混凝土杆.高空引下线根数": 0 if is_concrete else None,
        # AM:AP 拉线专有默认列（仅拉线塔=是 时填写）
        "拉线.连接方式": "楔形" if is_guyed else None,
        "拉线.横截面积（mm2）": 0 if is_guyed else None,
        "拉线.数量": 0 if is_guyed else None,
        "拉线.高度（m）": 0 if is_guyed else None,
        # AQ:AV 通用杆塔属性列（AQ/AR 留待材料清册材质牌号精准裁定）
        "是否含高强钢": "否" if is_concrete else None,
        "高强钢型号": None,
        "是否刷漆": "否",
        "基础侧面根开（m）": None,
        "紧凑型塔": compact_str,
        "拉线塔": guyed_str,
        # AW:BB 接地默认值列（特殊/未识别接地留 AW pending 不盲填）
        "水平接地体.类型": None if grounding_special else "一般接地体",
        "水平接地体.是否使用降阻剂": "否",
        "垂直接地体.类型": "土",
        "垂直接地体.根数": 0,
        "槽宽（m）": 0.4,
        "接地模块土方开挖量（m³）": 0,
    }

    def _cond_prov(val, applicable_note: str, empty_note: str, unit: str = ""):
        if val is not None:
            return make_prov("constant", conf=0.95, status="confirmed", unit=unit, machine_value=val, note=applicable_note)
        return make_prov("constant", conf=1.0, status="empty", unit=unit, machine_value=None, note=empty_note)

    provs = {
        "特殊跨越.跨越架横担上部高度(m)": make_prov("extract", conf=0.0, status="empty", unit="m", machine_value=None, note="非特殊跨越留空"),
        "特殊跨越.跨越架跨度(m)": make_prov("extract", conf=0.0, status="empty", unit="m", machine_value=None, note="非特殊跨越留空"),
        "钢管杆.分段数": _cond_prov(vals["钢管杆.分段数"], "钢管杆模板默认值", f"{t_kind}不适用钢管杆参数"),
        "钢管杆.杆数": _cond_prov(vals["钢管杆.杆数"], "钢管杆模板默认值", f"{t_kind}不适用钢管杆参数"),
        "钢管杆.杆结构型式": _cond_prov(vals["钢管杆.杆结构型式"], "钢管杆模板默认值", f"{t_kind}不适用钢管杆参数"),
        "钢管塔.灌注砼量(㎡)": _cond_prov(vals["钢管塔.灌注砼量(㎡)"], "钢管塔模板默认值", f"{t_kind}不适用钢管塔参数", unit="㎡"),
        "钢管塔.灌注高度（m）": _cond_prov(vals["钢管塔.灌注高度（m）"], "钢管塔模板默认值", f"{t_kind}不适用钢管塔参数", unit="m"),
        "混凝土杆.分段数": _cond_prov(vals["混凝土杆.分段数"], "混凝土杆模板默认值", f"{t_kind}不适用混凝土杆参数"),
        "混凝土杆.杆数": _cond_prov(vals["混凝土杆.杆数"], "混凝土杆模板默认值", f"{t_kind}不适用混凝土杆参数"),
        "混凝土杆.杆结构型式": _cond_prov(vals["混凝土杆.杆结构型式"], "混凝土杆模板默认值", f"{t_kind}不适用混凝土杆参数"),
        "混凝土杆.是否套筒": _cond_prov(vals["混凝土杆.是否套筒"], "混凝土杆模板默认值", f"{t_kind}不适用混凝土杆参数"),
        "混凝土杆.高空引下线根数": _cond_prov(vals["混凝土杆.高空引下线根数"], "混凝土杆模板默认值", f"{t_kind}不适用混凝土杆参数"),
        "拉线.连接方式": _cond_prov(vals["拉线.连接方式"], "拉线塔模板默认值", "非拉线塔不适用拉线参数"),
        "拉线.横截面积（mm2）": _cond_prov(vals["拉线.横截面积（mm2）"], "拉线塔模板默认值", "非拉线塔不适用拉线参数", unit="mm2"),
        "拉线.数量": _cond_prov(vals["拉线.数量"], "拉线塔模板默认值", "非拉线塔不适用拉线参数"),
        "拉线.高度（m）": _cond_prov(vals["拉线.高度（m）"], "拉线塔模板默认值", "非拉线塔不适用拉线参数", unit="m"),
        "是否含高强钢": (
            make_prov("derive", conf=0.98, status="confirmed", machine_value="否", note="混凝土杆不含高强钢")
            if is_concrete
            else make_prov("derive", conf=0.0, status="empty", machine_value=None, note="待按本单项工程《结构设备材料表》钢材牌号判定")
        ),
        "高强钢型号": make_prov("derive", conf=0.0, status="empty", machine_value=None, note="仅含高强钢时按清册牌号填报"),
        "是否刷漆": make_prov("constant", conf=0.95, status="confirmed", machine_value="否", note="模板默认值"),
        "基础侧面根开（m）": make_prov("extract", conf=0.0, status="empty", unit="m", machine_value=None, note="非常规正方形塔基时补充"),
        "紧凑型塔": make_prov("derive", conf=0.95, status="confirmed", machine_value=compact_str, note="按塔型特征默认"),
        "拉线塔": make_prov("derive", conf=0.95, status="confirmed", machine_value=guyed_str, note="按塔型特征默认"),
        "水平接地体.类型": (
            make_prov("derive", conf=0.0, status="pending", machine_value=None, note=ground_note or "特殊/未识别接地装置，待人工核选水平接地体类型")
            if grounding_special
            else make_prov("constant", conf=0.95, status="confirmed", machine_value="一般接地体", note="常规接地模板默认值")
        ),
        "水平接地体.是否使用降阻剂": make_prov("constant", conf=0.95, status="confirmed", machine_value="否", note="模板默认值"),
        "垂直接地体.类型": make_prov("constant", conf=0.95, status="confirmed", machine_value="土", note="模板默认值"),
        "垂直接地体.根数": make_prov("constant", conf=0.95, status="confirmed", machine_value=0, note="模板默认值"),
        "槽宽（m）": make_prov("constant", conf=0.95, status="confirmed", unit="m", machine_value=0.4, note="模板默认值"),
        "接地模块土方开挖量（m³）": make_prov("constant", conf=0.95, status="confirmed", unit="m³", machine_value=0, note="模板默认值"),
    }
    return vals, provs

DEFAULT_SEG_NAMES = {
    "A": "A回（220kV主干段）",
    "B": "B回（220kVπ接侧一）",
    "C": "C回（220kVπ接侧二）",
    "D": "D回（110kV双回段）",
    "E": "E回（110kVπ接侧一）",
    "F": "F回（110kVπ接侧二）",
}


def _load_head_heights(project_root):
    """尝试从 tower_kind.csv 读取可选 head_height 列（塔头高，m）。"""
    out = {}
    if not project_root:
        return out
    for rel in ("data/tower_kind.csv", "defaults/data/tower_kind.csv"):
        p = os.path.join(project_root, rel)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    tt = str(row.get("type") or "").strip().upper()
                    hh = row.get("head_height")
                    if tt and hh not in (None, ""):
                        try:
                            out[tt] = float(hh)
                        except ValueError:
                            pass
        except OSError:
            pass
    return out


def _is_gantry(tower_id: str, tower_type: str) -> bool:
    tid = str(tower_id or "").strip()
    tt = str(tower_type or "").strip()
    if _GANTRY_ID_RE.match(tid):
        return True
    if _GANTRY_TYPE_RE.search(tt):
        return True
    return False


def _extract_leg_heights(cells: dict):
    """从原始解析 cells 中找出四腿接腿高度 A~D。"""
    vals = []
    # 兼容自动探查列名（c6/c7/c8/c9 等）与具名列（leg_a..leg_d）
    named = [cells.get(k) for k in ("leg_a", "leg_b", "leg_c", "leg_d")]
    if any(str(v or "").strip() for v in named):
        raws = named
    else:
        raws = []
    for v in raws:
        m = re.search(r"(-?\d+(?:\.\d+)?)", str(v or ""))
        if m:
            vals.append(round(float(m.group(1)), 2))
    return vals


_LEG_VAL_RE = re.compile(r"^\d+(?:\.\d+)?\s*[-+]\s*\d+(?:\.\d+)?\s*m?$", re.IGNORECASE)


def _detect_leg_cols(layout: dict, rows: list):
    """数据驱动识别四腿接腿高度列（如 27-4.0m / 30+1.5m），免疫合并表头居中偏列 1 位缺陷。"""
    cols = (layout or {}).get("columns") or []
    named = [c["key"] for c in cols if (c.get("key") or "").startswith("leg_")]
    if len(named) == 4:
        return named
    if rows:
        sample = rows[: min(len(rows), 120)]
        scores = []
        for i, c in enumerate(cols):
            k = c.get("key") or ""
            hits = sum(1 for r in sample if _LEG_VAL_RE.match(str((r.get("cells") or {}).get(k) or "").strip()))
            scores.append((i, k, hits))
        best_win = None
        best_sum = 0
        for s in range(0, max(0, len(cols) - 3)):
            win = scores[s:s + 4]
            if all(w[2] >= 3 for w in win):
                tot = sum(w[2] for w in win)
                if tot > best_sum:
                    best_sum = tot
                    best_win = [w[1] for w in win]
        if best_win:
            return best_win
    for idx, c in enumerate(cols):
        lbl = re.sub(r"\s+", "", str(c.get("label") or c.get("name") or ""))
        if "接腿" in lbl:
            return [cols[j]["key"] for j in range(idx, min(idx + 4, len(cols)))]
    return []


def _find_leg_values(row: dict, leg_keys: list):
    cells = row.get("cells") or {}
    vals = []
    for k in leg_keys[:4]:
        s = str(cells.get(k) or "").strip()
        # 优先提取接腿偏移量（如 "27-4.0m" 中的 "-4.0"），否则取数值
        m_off = re.search(r"([-+]\d+(?:\.\d+)?)\s*m?$", s, re.IGNORECASE)
        if m_off:
            vals.append(round(float(m_off.group(1)), 2))
        else:
            m = re.search(r"(-?\d+(?:\.\d+)?)", s)
            if m:
                vals.append(round(float(m.group(1)), 2))
    return vals


def _to_float(v):
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:\.\d+)?", str(v))
    return float(m.group()) if m else None


def build_tower_sheet_v2(
    *,
    rows: list,
    layout: dict,
    struct_rel: str,
    aux_sources: dict,
    project_root: str,
    cache_dir=None,
    seg_names=None,
    segment_registry=None,
    layout_profiles=None,
    llm_crossing_fn=None,
    module_ice_map=None,
):
    """将结构册解析行与辅助资料源关联，产出院标《杆塔明细表》V2 行集 + 构架审计清单 + 校验汇总。"""
    seg_map = dict(DEFAULT_SEG_NAMES)
    if seg_names:
        seg_map.update(seg_names)

    head_heights = _load_head_heights(project_root)
    leg_keys = _detect_leg_cols(layout, rows)

    # 0) 从设计说明书提取「塔型模块 → 覆冰厚度(mm)」映射，供多冰区逐塔精准路由
    eff_module_ice_map = dict(module_ice_map or {})
    man_src = (aux_sources or {}).get("manual")
    if not eff_module_ice_map and man_src and os.path.isfile(man_src.get("path") or ""):
        eff_module_ice_map = extract_module_ice_map_from_manual(man_src["path"], cache_dir=cache_dir)

    # 1) 按需解析辅助源（复用 PageFeatureCache，零重复开文件）
    rho_records = {}
    rho_rel = ""
    if aux_sources.get("rho") and os.path.isfile(aux_sources["rho"]["path"]):
        rho_rel = aux_sources["rho"]["rel"]
        rho_lp = (layout_profiles or {}).get("rho") if isinstance(layout_profiles, dict) else None
        rho_records = rho_ext.parse_rho_pdf(aux_sources["rho"]["path"], cache_dir=cache_dir, layout_profile=rho_lp)

    ground_lib = {}
    ground_rel = ""
    if aux_sources.get("grounding") and os.path.isfile(aux_sources["grounding"]["path"]):
        ground_rel = aux_sources["grounding"]["rel"]
        ground_lib = grounding_ext.parse_grounding_pdf(aux_sources["grounding"]["path"], cache_dir=cache_dir)

    crossings = {}
    cross_rel = ""
    if aux_sources.get("crossing") and os.path.isfile(aux_sources["crossing"]["path"]):
        cross_rel = aux_sources["crossing"]["rel"]
        crossings = crossing_ext.parse_crossing_pdf(
            aux_sources["crossing"]["path"], rel_path=cross_rel, cache_dir=cache_dir,
            llm_crossing_fn=llm_crossing_fn,
        )

    out_rows = []
    excluded_gantries = []
    stats = {
        "total_input": len(rows),
        "towers": 0,
        "excluded_gantries": 0,
        "grounding_matched": 0,
        "crossings_matched": 0,
        "angle_tower_weight_t": 0.0,
        "steel_pole_weight_t": 0.0,
        "grounding_weight_t": 0.0,
    }

    source_files = [f for f in (struct_rel, rho_rel, ground_rel, cross_rel) if f]

    for src_idx, r in enumerate(rows):
        out_old = r.get("out") or {}
        prov_old = r.get("prov") or {}
        cells_raw = r.get("cells") or {}
        page1 = r.get("page")
        row_bbox = r.get("bbox")

        tid = str(out_old.get("杆塔号") or out_old.get("杆号") or cells_raw.get("tower_id") or "").strip().upper()
        ttype = str(out_old.get("杆塔型号") or cells_raw.get("tower_type") or "").strip()

        if _is_gantry(tid, ttype):
            excluded_gantries.append({
                "source_row": src_idx,
                "tower_id": tid,
                "tower_type": ttype,
                "page": page1,
                "reason": "变电站门型构架（非输电线路杆塔，已剥离不计入塔基数）",
            })
            stats["excluded_gantries"] += 1
            continue

        # 提取主证据节点
        def _ev_for(field_name, role_name):
            opv = prov_old.get(field_name) or {}
            if r.get("structured_source"):
                # DXF 坐标属于预览平面，不能给 PDF 查看器传入第 0 页或模型空间坐标。
                return make_evidence(
                    role_name, struct_rel, page=opv.get("page"), bbox=opv.get("bbox"),
                    raw_text=str(out_old.get(field_name) or ""), engine=r.get("engine", ""),
                    cell_ref=opv.get("cell_ref"),
                )
            return make_evidence(
                role_name, struct_rel,
                page=opv.get("page") or page1,
                bbox=opv.get("bbox") or row_bbox,
                raw_text=f"{tid} | {ttype} | {out_old.get(field_name, '')}".strip(" |"),
            )

        seg_regex = getattr(segment_registry, "tower_id_regex", "") if segment_registry else ""
        seg_code = extract_tower_prefix(tid, tower_id_regex=seg_regex)
        if not seg_code:
            m_seg = _SEG_CODE_RE.match(tid)
            seg_code = m_seg.group(1).upper() if m_seg else ""
        proj_id = ""
        proj_name = ""
        seg_ambiguous = False
        seg_route_reason = ""
        seg_matched_by = ""
        if segment_registry and hasattr(segment_registry, "resolve_tower_segment"):
            route = segment_registry.resolve_tower_segment(
                seg_code,
                tower_type=ttype,
                tower_id=tid,
                module_ice_map=eff_module_ice_map or None,
            )
            seg_name = route.get("segment_name") or ""
            proj_id = route.get("project_id") or ""
            proj_name = route.get("project_name") or ""
            seg_ambiguous = bool(route.get("ambiguous"))
            seg_route_reason = str(route.get("reason") or "")
            seg_matched_by = str(route.get("matched_by") or "")
        elif segment_registry:
            seg_name = segment_registry.for_tower_prefix(seg_code)
            if hasattr(segment_registry, "project_for_segment"):
                proj_id, proj_name = segment_registry.project_for_segment(seg_name)
        else:
            seg_name = seg_map.get(seg_code) or out_old.get("线路段") or (f"{seg_code} 段" if seg_code else "")

        ev_tid = _ev_for("杆塔号", "结构册塔位行")
        ev_tt = _ev_for("杆塔型号", "结构册塔型")

        # 线路转角：仅耐张塔填十进制度，直线塔强制留空
        ang_raw = out_old.get("线路转角") or cells_raw.get("angle") or ""
        is_ten = grounding_ext.is_tension_tower(ttype)
        ang_val = None
        ang_trace = ""
        ang_note = ""
        if is_ten:
            if isinstance(ang_raw, (int, float)):
                ang_val = round(float(ang_raw), 4)
                ang_trace = f"耐张塔转角 = {ang_val}°"
            else:
                ang_val, ang_trace = UnitConverter.dms_to_decimal(str(ang_raw), decimals=4)
                if ang_val is None and str(ang_raw).strip():
                    from .. import transform as _tf
                    tf_ang = _tf.angle(str(ang_raw))
                    if isinstance(tf_ang, (int, float)):
                        ang_val = round(float(tf_ang), 4)
                        ang_trace = f"{str(ang_raw).strip()} = {ang_val}°"
            ang_note = "耐张塔度分秒转十进制度" if ang_val is not None else "耐张塔转角待核"
        else:
            ang_val = None
            ang_trace = f"塔型 {ttype} 判为直线塔，按模板要求 C05 留空"
            ang_note = "直线塔不填转角"

        # 呼称高 vs 全高（严禁静默拿呼高冒充全高）
        call_h = _to_float(out_old.get("呼称高"))
        hh_delta = head_heights.get(ttype.upper())
        ev_h = _ev_for("呼称高", "结构册呼称高")
        if call_h is not None and hh_delta is not None:
            full_h = round(call_h + hh_delta, 2)
            full_h_prov = make_prov(
                "derive", conf=0.95, status="confirmed", unit="m",
                machine_value=full_h,
                note=f"全高 = 呼称高({call_h:g}m) + 塔头高({hh_delta:g}m)",
                formula_trace=f"{call_h:g} m + {hh_delta:g} m = {full_h:g} m",
                evidences=[ev_h],
            )
        elif call_h is not None:
            full_h = None
            full_h_prov = make_prov(
                "extract", conf=0.0, status="pending", unit="m",
                machine_value=None,
                note=f"已知呼称高 {call_h:g}m，缺 {ttype} 塔头高参数（严禁拿呼称高冒充全高），留空待人工补录",
                formula_trace=f"呼称高 {call_h:g} m + 塔头高(?) → 留空待核",
                evidences=[ev_h],
            )
        else:
            full_h = None
            full_h_prov = make_prov(
                "extract", conf=0.0, status="pending", unit="m",
                machine_value=None, note="未提取到呼称高", evidences=[ev_h],
            )

        # 全重(t)：下线静态 tower_weight.csv 的 interval 跨工程抢跑，留给本工程杆塔一览图/清册实算
        wt_old_pv = prov_old.get("全重") or {}
        if wt_old_pv.get("method") == "interval":
            wt_val = None
        else:
            wt_val = _to_float(out_old.get("全重"))
        wt_prov = make_prov(
            wt_old_pv.get("method") if (wt_val is not None and wt_old_pv.get("method")) else "extract",
            conf=wt_old_pv.get("conf", 0.92 if wt_val is not None else 0.0),
            status="confirmed" if wt_val is not None else "pending",
            unit="t",
            machine_value=wt_val,
            note=wt_old_pv.get("note") if wt_val is not None else "待由本工程《全线杆塔型式一览图》或材料清册提取全重",
            formula_trace=f"塔型 {ttype} 呼高 {call_h}m → {wt_val} t" if wt_val is not None else f"塔型 {ttype} 待本工程一览图提取",
            evidences=[ev_tt, ev_h],
        )

        # 杆塔类型（C20 默认值列，覆盖模板全部 4 枚举：角钢塔 / 钢管塔 / 钢管杆 / 混凝土杆）
        t_kind = detect_tower_kind(ttype, explicit_kind=out_old.get("杆塔类型") or "")
        is_guyed = (out_old.get("拉线塔") == "是") or bool(_GUYED_TOWER_RE.search(ttype))
        is_compact = (out_old.get("紧凑型塔") == "是") or bool(_COMPACT_TOWER_RE.search(ttype))

        # 是否高低腿（四腿接腿高度 A~D，数据驱动锁定精确 4 列）
        leg_vals = _find_leg_values(r, leg_keys)
        if not leg_vals:
            leg_vals = _extract_leg_heights(cells_raw)
        if len(leg_vals) >= 2:
            hl_val = "否" if max(leg_vals) == min(leg_vals) else "是"
            hl_trace = f"四腿接腿高 {leg_vals} → {'全等(否)' if hl_val == '否' else '不等(是)'}"
            hl_st = "confirmed"
        elif out_old.get("是否高低腿") in ("是", "否"):
            hl_val = out_old["是否高低腿"]
            hl_trace = f"来自映射派生：{hl_val}"
            hl_st = "confirmed"
        elif t_kind in ("钢管杆", "混凝土杆"):
            hl_val = "否"
            hl_trace = f"{t_kind}无高低腿 → 否"
            hl_st = "confirmed"
        else:
            hl_val = None
            hl_trace = "未识别到四腿接腿列"
            hl_st = "pending"

        # 接地装置 C11–C14
        struct_ev_combo = make_evidence(
            "塔位与呼高", struct_rel, page=page1, bbox=row_bbox,
            raw_text=f"{tid} | {ttype} | 呼高 {call_h if call_h is not None else '-'}m",
        )
        g_res = None
        if rho_records and tid in rho_records:
            g_res = grounding_ext.derive_grounding_for_tower(
                tower_id=tid, seg_code=seg_code, ttype=ttype, call_height=call_h,
                rho_rec=rho_records[tid], ground_lib=ground_lib,
                struct_ev=struct_ev_combo, rho_rel=rho_rel, ground_rel=ground_rel,
            )

        # 交叉跨越 C15–C19
        c_res = crossing_ext.crossing_to_cells(crossings[tid]) if tid in crossings else None

        # 条件默认值列 AA–BB（严格按杆塔类型落位，禁止跨塔型污染）
        cond_vals, cond_provs = build_conditional_defaults(
            t_kind,
            is_guyed=is_guyed,
            is_compact=is_compact,
            grounding_special=False,
        )

        # 组装严格对齐母版 C01–C54 的行对象
        out = {
            "线路段名称": seg_name,
            "杆塔号": tid,
            "杆塔型号": ttype,
            "基数": 1,
            "线路转角度数（耐张），直线塔不填": ang_val,
            "杆塔.全高（m）": full_h,
            "杆塔.全重(t)": wt_val,
            "地脚螺栓（kg）": None,
            "基础正面根开（m）": None,
            "是否高低腿": hl_val,
            "接地装置.型号": None,
            "接地装置.长度（m）": None,
            "接地装置.埋深（m）": None,
            "接地装置.常规接地镀锌接地材料重量（t）": None,
            "交叉跨越.障碍物种类": None,
            "交叉跨越.电压等级": None,
            "交叉跨越.回路类型": None,
            "交叉跨越.跨越方式": None,
            "交叉跨越.跨越数量": None,
            # 默认值列 C20–C26
            "杆塔类型": t_kind,
            "避雷器类型": "氧化锌式",
            "线路类型": "导线",
            "均压环数量": 0,
            "屏蔽环数量": 0,
            "跳线类型": "软跳线" if is_ten else None,
            "每侧导线横担水平排列最大相数": "1相",
            # 条件默认值列 C27–C54 (AA–BB)
            **cond_vals,
        }
        if proj_name:
            out["单项工程名称"] = proj_name
        seg_unresolved = (not seg_name) or ("待核" in str(seg_name))
        seg_need_pending = seg_unresolved or seg_ambiguous
        seg_note = (
            seg_route_reason
            if seg_route_reason
            else ("塔号前缀未能唯一映射至已知线路段，待人工核认" if seg_unresolved else "由杆塔号回路前缀映射")
        )
        seg_trace = f"{tid} ({ttype}) → {seg_name}" if ttype else f"{tid} → {seg_name}"
        if seg_matched_by:
            seg_trace = f"{seg_trace} [{seg_matched_by}]"
        prov = {
            "线路段名称": make_prov(
                "derive",
                conf=0.4 if seg_unresolved else (0.65 if seg_ambiguous else 1.0),
                status="pending" if seg_need_pending else "confirmed",
                machine_value=seg_name or None,
                note=seg_note,
                formula_trace=seg_trace,
                evidences=[ev_tid, ev_tt],
            ),
            "杆塔号": make_prov(
                "extract", conf=0.99, status="confirmed", machine_value=tid,
                note="结构册直取", evidences=[ev_tid],
            ),
            "杆塔型号": make_prov(
                "extract", conf=0.99, status="confirmed", machine_value=ttype,
                note="结构册直取", evidences=[ev_tt],
            ),
            "基数": make_prov(
                "constant", conf=1.0, status="confirmed", machine_value=1,
                note="逐基明细表每行基数固定为 1", evidences=[ev_tid],
            ),
            "线路转角度数（耐张），直线塔不填": make_prov(
                "derive", conf=0.99 if (not is_ten or ang_val is not None) else 0.5,
                status="confirmed" if (not is_ten or ang_val is not None) else "pending",
                unit="°", machine_value=ang_val, note=ang_note,
                formula_trace=ang_trace, evidences=[_ev_for("线路转角", "结构册线路转角")],
            ),
            "杆塔.全高（m）": full_h_prov,
            "杆塔.全重(t)": wt_prov,
            "地脚螺栓（kg）": make_prov(
                "extract", conf=0.0, status="empty", unit="kg",
                machine_value=None, note="结构明细表未列单基地脚螺栓重，总量见结构设备材料表",
            ),
            "基础正面根开（m）": make_prov(
                "extract", conf=0.0, status="empty", unit="m",
                machine_value=None, note="单基根开见各塔型结构图/根开表",
            ),
            "是否高低腿": make_prov(
                "derive", conf=0.99 if hl_val else 0.0, status=hl_st,
                machine_value=hl_val, note="由结构册接腿 A~D 自动比对",
                formula_trace=hl_trace, evidences=[ev_tid],
            ),
            "杆塔类型": make_prov(
                "lookup", conf=0.98, status="confirmed", machine_value=t_kind,
                note="按塔型分类表确定", evidences=[ev_tt],
            ),
            "避雷器类型": make_prov("constant", conf=0.95, status="confirmed", machine_value="氧化锌式", note="模板默认值"),
            "线路类型": make_prov("constant", conf=0.95, status="confirmed", machine_value="导线", note="模板默认值"),
            "均压环数量": make_prov("constant", conf=0.95, status="confirmed", machine_value=0, note="模板默认值"),
            "屏蔽环数量": make_prov("constant", conf=0.95, status="confirmed", machine_value=0, note="模板默认值"),
            "跳线类型": make_prov("derive", conf=0.95, status="confirmed", machine_value=out["跳线类型"], note="耐张塔默认软跳线"),
            "每侧导线横担水平排列最大相数": make_prov("constant", conf=0.95, status="confirmed", machine_value="1相", note="模板默认值"),
            **cond_provs,
        }
        if proj_name:
            prov["单项工程名称"] = make_prov(
                "derive", conf=1.0, status="confirmed", machine_value=proj_name,
                note="由逐塔线路段路由归属单项工程",
            )

        if g_res:
            stats["grounding_matched"] += 1
            for col_k, (val, pv) in g_res.items():
                out[col_k] = val
                prov[col_k] = pv
            if out["接地装置.常规接地镀锌接地材料重量（t）"] is not None:
                stats["grounding_weight_t"] += float(out["接地装置.常规接地镀锌接地材料重量（t）"])
        else:
            for col_k in ("接地装置.型号", "接地装置.长度（m）", "接地装置.埋深（m）", "接地装置.常规接地镀锌接地材料重量（t）"):
                prov[col_k] = make_prov(
                    "multi_join_lookup", conf=0.0,
                    status="pending" if rho_records else "empty",
                    machine_value=None,
                    note="未在土壤电阻率报告中匹配到该塔号" if rho_records else "当前工作空间缺土壤电阻率报告",
                )

        if c_res:
            stats["crossings_matched"] += 1
            for col_k, (val, pv) in c_res.items():
                out[col_k] = val
                prov[col_k] = pv

        if wt_val is not None:
            if t_kind == "钢管杆":
                stats["steel_pole_weight_t"] += wt_val
            else:
                stats["angle_tower_weight_t"] += wt_val

        c_items_raw = []
        if tid in crossings:
            raw_its = crossings[tid].get("items") or [crossings[tid]]
            c_items_raw = sorted(raw_its, key=crossing_ext._obstacle_rank, reverse=True)

        row_obj = {
            "row_id": tid or f"R{len(out_rows) + 1}",
            "page": page1,
            "bbox": row_bbox,
            "cells": cells_raw,
            "call_height": call_h,
            "leg_offsets": leg_vals if (leg_vals and all(-20.0 <= x <= 5.0 for x in leg_vals)) else [],
            "crossing_items": [
                {
                    "obstacle": it.get("obstacle"),
                    "voltage": it.get("voltage") or None,
                    "circuit": it.get("circuit") or None,
                    "method": it.get("method"),
                    "count": int(it.get("count") or 1),
                    "span": it.get("span") or "",
                }
                for it in c_items_raw
            ],
            "out": out,
            "prov": prov,
        }
        if proj_id:
            row_obj["project_id"] = proj_id
        if r.get("structured_source"):
            for col, pv in prov.items():
                source = prov_old.get(col, {})
                for key in ("engine", "bbox_kind", "cell_ref", "cad_source"):
                    if key in source:
                        pv[key] = source[key]
                if out.get(col) is None or pv.get("method") == "constant":
                    continue
                # 新载体直取和依赖该塔位的派生结果均须复核，保留更严格的冲突状态。
                if pv.get("status") == "confirmed":
                    pv.update(status="pending", conf=min(0.75, pv.get("conf", 0.0)),
                              note="新载体候选，待核对原图和单位。" + pv.get("note", ""))
        out_rows.append(row_obj)

    stats["towers"] = len(out_rows)
    stats["angle_tower_weight_t"] = round(stats["angle_tower_weight_t"], 2)
    stats["steel_pole_weight_t"] = round(stats["steel_pole_weight_t"], 2)
    stats["grounding_weight_t"] = round(stats["grounding_weight_t"], 3)

    return {
        "rows": out_rows,
        "excluded_gantries": excluded_gantries,
        "source_files": source_files,
        "stats": stats,
        "rho_records": rho_records,
        "ground_lib": ground_lib,
        "crossings": crossings,
    }
