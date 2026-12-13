# -*- coding: utf-8 -*-
"""多表工作簿状态仓库（ProjectTiziStore）与 9 张院标提资表 Schema 定义。

严格对齐 110kV某线路工程提资单.xlsx 全部 9 张业务表的列位、双层表头分组与默认值分界线，
支持统一 ProvenanceDAG 溯源、Space 一键确认、修订栈追加与单格/整表回退。
"""
import copy
import re
from datetime import datetime

from .aux_rules import load_aux_rules
from .provenance import append_revision, make_evidence, make_prov

SHEET_ORDER = [
    "基本信息",
    "杆塔明细表",
    "基础明细表",
    "基础库",
    "串型汇总表",
    "勘测信息一览表",
    "结构设备材料表",
    "电气设备材料表",
    "光缆设备材料表",
]

CORE_SHEETS = (
    "基本信息",
    "杆塔明细表",
    "基础明细表",
    "基础库",
)

AUX_SHEETS = (
    "串型汇总表",
    "勘测信息一览表",
    "结构设备材料表",
    "电气设备材料表",
    "光缆设备材料表",
)

AI_PENDING_STATUSES = (
    "vlm_pending",
    "llm_pending",
    "ocr_pending",
    "vlm_verified",
    "llm_verified",
)

TERRAIN_COLS = (
    "丘陵（%）",
    "泥沼（%）",
    "一般山地（%）",
    "河网（%）",
    "高山大岭（%）",
    "峻岭（%）",
    "沙漠（%）",
)

TERRAIN_TYPES = ("架线地形", "运输地形", "杆塔地形")

GEN_TRANSFER_COLS = (
    "发电机转供.数量",
    "发电机转供.价格（万元）",
)

TOWER_MONITOR_COLS = (
    "在线监测装置.装置类型",
    "在线监测装置.装置数量",
    "在线监测装置.安装组件类型",
    "在线监测装置.组件数量",
)

TOWER_MONITOR_COMPONENTS = (
    "蓄电池",
    "电源控制器",
    "太阳能板",
    "数据采集器 导线",
    "数据采集器 杆塔",
    "数据集中器",
    "系统联调",
)

TOWER_CROSSING_FIELDS = (
    ("交叉跨越.障碍物种类", "obstacle"),
    ("交叉跨越.电压等级", "voltage"),
    ("交叉跨越.回路类型", "circuit"),
    ("交叉跨越.跨越方式", "method"),
    ("交叉跨越.跨越数量", "count"),
)
TOWER_CROSSING_COL_SET = frozenset(col for col, _ in TOWER_CROSSING_FIELDS)

_TOWER_YES_NO = ("是", "否")
_TOWER_OBS_OPTIONS = (
    "高压电力线", "弱电线", "低压线", "一般铁路", "电气化铁路",
    "一般公路(双向4车道以内)", "一般公路(双向6车道)", "一般公路(双向8车道)",
    "高速公路(双向4车道以内)", "高速公路(双向6车道)", "高速公路(双向8车道)",
    "河流(河宽50m以内)", "河流(河宽150m以内)", "河流(河宽300m以内)", "河流(河宽300m以上)",
    "土路", "果园、经济作物", "房屋(10m以下)", "房屋(10m以上)",
)
_TOWER_VOLT_OPTIONS = ("10kV", "35kV", "66kV", "110kV", "220kV", "330kV", "500kV", "750kV", "1000kV")
_TOWER_CIRC_OPTIONS = ("单回路", "双回路", "三回路", "四回路", "五回路", "六回路")
_TOWER_CROSS_METHOD_OPTIONS = (
    "脚手架普通跨越", "脚手架带电跨越", "多柱组合式跨越",
    "带羊角横担柱式跨越", "无跨越架索道封网式跨越", "穿越电力线",
)
_TOWER_TYPE_OPTIONS = ("角钢塔", "钢管塔", "钢管杆", "混凝土杆")
_TOWER_ARRESTER_OPTIONS = ("氧化锌式", "阀式")
_TOWER_LINE_KIND_OPTIONS = ("导线", "避雷线", "光缆")
_TOWER_JUMPER_OPTIONS = ("软跳线", "刚性跳线")
_TOWER_MAX_PHASE_OPTIONS = ("1相", "2相", "3相")
_TOWER_POLE_COUNT_OPTIONS = ("单杆", "双杆", "三联杆")
_TOWER_POLE_STRUCT_OPTIONS = ("分段式", "整根式")
_TOWER_GUY_CONN_OPTIONS = ("楔形", "压接")
_TOWER_HS_GRADE_OPTIONS = ("Q345", "Q390", "Q420")
_TOWER_HGROUND_OPTIONS = ("一般接地体", "铜覆钢", "石墨、不锈钢", "非开挖普通土", "非开挖松砂石")
_TOWER_VGROUND_OPTIONS = ("土", "砂石土", "铜覆钢")

_FDN_YES_NO = ("是", "否")
_FDN_LIB_TYPE_OPTIONS = (
    "大板式", "阶梯式", "插入式", "刚性基础", "桩承台",
    "基础联系梁", "挖孔桩基础", "掏挖基础", "岩石嵌固基础",
)
_FDN_CONC_GRADE_OPTIONS = (
    "C10", "C15", "C20", "C25", "C30", "C35", "C40",
    "C20灌", "C25灌", "C30灌", "C35灌", "C40灌", "C45灌",
)
_FDN_SPLICE_TYPE_OPTIONS = ("焊接桩", "硫磺胶泥接桩")
_FDN_BACKFILL_OPTIONS = ("夯填", "松填")
_FDN_MASONRY_OPTIONS = ("干砌", "浆砌", "钢筋混凝土", "素混凝土")
_FDN_MORTAR_OPTIONS = ("M15", "M10", "M7.5", "M5", "M2.5")
_FDN_WALL_TYPE_OPTIONS = ("斜坡形", "锥形")
_FDN_CUSHION_TYPE_OPTIONS = ("坑底铺石", "坑底铺石灌浆", "坑底铺石加浇混凝土", "灰土垫层", "素混凝土")
_FDN_CUSHION_GRADE_OPTIONS = (
    "C10", "C15", "C20", "C25", "C30", "C35", "C40",
    "C20灌", "C25灌", "C30灌", "C35灌", "C40灌", "C45灌",
    "M15", "M10", "M7.5", "M5", "M2.5", "灰土2:8", "灰土3:7",
)
_FDN_GRAVEL_OPTIONS = ("碎石10", "碎石40")
_FDN_SLEEVE_CNT_OPTIONS = ("一根", "二根")
_FDN_SLEEVE_WT_OPTIONS = ("600kg以内", "900kg以内")
_FDN_ANTICORR_CONC_OPTIONS = ("沥青", "特殊材料")
_FDN_CATHODIC_OPTIONS = ("镁合金阳极安装", "测试桩及参比电级安装")
_FDN_ANTICORR_GUY_OPTIONS = ("沥青清漆", "三油二麻沥青")
_FDN_GUY_ROD_LEN_OPTIONS = ("4m以内", "4m以上")
_FDN_ROAD_BASE_OPTIONS = ("块石", "塘渣", "碎石", "砂")
_FDN_ROAD_SURF_OPTIONS = ("粘土:砂", "粘土:石屑")
_FDN_SAND_FIX_OPTIONS = ("草方格", "石方格")
_FDN_CABLEWAY_SUPPORT_OPTIONS = ("木支架", "钢支架")
_FDN_CABLEWAY_LOAD_OPTIONS = ("1t以内", "2t以内", "5t以内")
_FDN_CABLEWAY_FORM_OPTIONS = ("往复式", "循环式")

_STR_SUSP_TYPE_OPTIONS = (
    "I型单联串", "I型双联串", "I型四联串", "I型六联串",
    "V型单联串", "V型双联串", "V型三联串", "V型四联串", "V型六联串",
    "倒伞型单联串", "倒伞型双联串",
)
_STR_DAMPER_TYPE_OPTIONS = ("导线", "避雷线", "光缆")
_STR_CLAMP_TYPE_OPTIONS = ("预绞丝线夹", "非预绞丝线夹")
_STR_INSTALL_MODE_OPTIONS = ("预绞丝", "铝包带")
_STR_XRAY_MODE_OPTIONS = ("每基单侧探伤", "每基双侧探伤")

_SURVEY_SOIL_OPTIONS = (
    "普通土", "坚土", "松砂石", "岩石(爆破)", "岩石(人凿)",
    "泥水坑", "流砂坑", "干砂坑", "水坑", "冻土(≥300mm)",
)
_SURVEY_OCCUPY_TYPE_OPTIONS = ("临时", "永久", "牵张场", "通道", "新修汽车运输道路")
_SURVEY_FRUIT_TYPE_OPTIONS = ("幼苗", "未挂果", "初挂果", "盛挂果", "衰产")
_SURVEY_NONFRUIT_TYPE_OPTIONS = ("微胸径", "微小胸径", "小胸径", "中胸径", "大胸径")
_SURVEY_LAND_TYPE_OPTIONS = (
    "耕地-水浇地", "园地", "林地", "草地", "其他农用地", "集体建设用地", "未利用地",
)
_SURVEY_FOREST_TYPE_OPTIONS = (
    "乔木林地", "竹林地", "苗圃地", "灌木林地", "疏林地", "未成林造林地", "宜林地", "省级公益林",
)
_SURVEY_DIG_MODE_OPTIONS = ("人工挖土", "机械坑内挖土", "机械坑上挖土")
_SURVEY_YES_NO = ("是", "否")

_MAT_SUPPLIER_OPTIONS = ("甲供", "乙供")
_MAT_UNIT_OPTIONS = (
    "千米", "米", "吨", "千克", "串", "付", "套", "个", "片", "块",
    "件", "支", "只", "台", "批", "组", "根", "基", "平方米",
    "km", "m", "t", "kg", "g", "m²", "m³", "kW.h", "工日",
)

BASIC_PROJECT_COLS = (
    "单项工程名称",
    "电压等级",
    "设计阶段",
    "人力运距（km）",
    "汽车运距（km）",
    "省份和地区",
)

BASIC_PROJECT_FIELD_MAP = {
    "单项工程名称": "project_name",
    "电压等级": "voltage_kv",
    "设计阶段": "design_stage",
    "人力运距（km）": "human_km",
    "汽车运距（km）": "car_km",
    "省份和地区": "province",
}

PROJECT_LINKED_SHEETS = (
    "杆塔明细表",
    "基础明细表",
    "串型汇总表",
    "勘测信息一览表",
    "电气设备材料表",
    "光缆设备材料表",
)

PROJECT_OWNERSHIP_SHEETS = (
    "基础库",
    "结构设备材料表",
)

MAX_SEGMENTS_PER_PROJECT = 12

_CONFLICT_SANITY_HINTS = ("笔误", "低于人力运距", "物理", "异常", "量纲", "请人工裁决")


def _is_number(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _compute_flat_pct(terrain_map):
    if not isinstance(terrain_map, dict):
        return None
    vals = [float(terrain_map[k]) for k in TERRAIN_COLS if _is_number(terrain_map.get(k))]
    if not vals:
        return None
    return round(max(0.0, 100.0 - sum(vals)), 1)


def _empty_terrain_row():
    return {k: None for k in TERRAIN_COLS}


def _has_any_terrain(row_map) -> bool:
    return isinstance(row_map, dict) and any(_is_number(row_map.get(k)) for k in TERRAIN_COLS)


def _normalize_terrain_row(src):
    if not isinstance(src, dict):
        return _empty_terrain_row()
    return {
        k: (src.get(k) if _is_number(src.get(k)) else None)
        for k in TERRAIN_COLS
    }


def _normalize_terrain_blocks(raw_blocks=None, fallback_row=None, legacy_global=None, *, use_legacy: bool = False):
    raw = raw_blocks if isinstance(raw_blocks, dict) else {}
    leg = legacy_global if isinstance(legacy_global, dict) else {}

    str_explicit = isinstance(raw.get("架线地形"), dict) and len(raw.get("架线地形")) > 0
    if str_explicit:
        t_str = _normalize_terrain_row(raw.get("架线地形"))
    elif _has_any_terrain(fallback_row):
        t_str = _normalize_terrain_row(fallback_row)
    elif use_legacy and _has_any_terrain(leg.get("架线地形")):
        t_str = _normalize_terrain_row(leg.get("架线地形"))
    else:
        t_str = _empty_terrain_row()

    out = {"架线地形": t_str}
    for t_type in ("运输地形", "杆塔地形"):
        explicit = isinstance(raw.get(t_type), dict) and len(raw.get(t_type)) > 0
        if explicit:
            out[t_type] = _normalize_terrain_row(raw.get(t_type))
        elif use_legacy and _has_any_terrain(leg.get(t_type)):
            out[t_type] = _normalize_terrain_row(leg.get(t_type))
        elif _has_any_terrain(t_str):
            out[t_type] = dict(t_str)
        else:
            out[t_type] = _empty_terrain_row()
    return out


def _aggregate_top_terrain_blocks(projects: dict) -> dict:
    """将各单项工程独立的 terrain_blocks 聚合回写顶层 meta['terrain_blocks']（单工程直通、多工程按亘长加权）。"""
    if not isinstance(projects, dict) or not projects:
        return {}
    if len(projects) == 1:
        only_proj = next(iter(projects.values()))
        tb = only_proj.get("terrain_blocks") if isinstance(only_proj, dict) else None
        if isinstance(tb, dict) and any(_has_any_terrain(tb.get(t)) for t in TERRAIN_TYPES):
            return copy.deepcopy(tb)
        return {}
    out: dict[str, dict] = {}
    for t_type in TERRAIN_TYPES:
        weighted_rows = []
        for p_ent in projects.values():
            if not isinstance(p_ent, dict):
                continue
            tb = p_ent.get("terrain_blocks")
            t_row = tb.get(t_type) if isinstance(tb, dict) else None
            if not _has_any_terrain(t_row):
                continue
            w = float(p_ent.get("total_length_km") or 0.0)
            weighted_rows.append((w if w > 0 else 1.0, t_row))
        if not weighted_rows:
            continue
        w_sum = sum(w for w, _ in weighted_rows)
        agg_row = {}
        for tc in TERRAIN_COLS:
            acc = sum(w * float(tr[tc]) for w, tr in weighted_rows if _is_number(tr.get(tc)))
            if acc > 0:
                agg_row[tc] = round(acc / w_sum, 1)
        if agg_row:
            out[t_type] = agg_row
    return out


def _next_project_num(existing_ids) -> int:
    max_n = 0
    for pid in existing_ids or ():
        s = str(pid or "").strip()
        if s.startswith("proj_"):
            tail = s[5:]
            if tail.isdigit():
                max_n = max(max_n, int(tail))
    return max_n + 1


def _is_gen_item_empty(item) -> bool:
    if not isinstance(item, dict):
        return True
    return item.get("qty") in (None, "") and item.get("price_wan") in (None, "")


def _normalize_gen_item(item, default_kind: str) -> dict:
    if isinstance(item, dict):
        out = copy.deepcopy(item)
        q = out.get("qty")
        p = out.get("price_wan")
        out["qty"] = None if q == "" else q
        out["price_wan"] = None if p == "" else p
        out.setdefault("kind", default_kind)
        return out
    return {"kind": default_kind, "qty": None, "price_wan": None}


def _recalc_gen_totals(gen: dict) -> dict:
    v_items = gen.get("vehicle_items") or []
    d_items = gen.get("diesel_items") or []
    v_qtys = [float(x["qty"]) for x in v_items if isinstance(x, dict) and _is_number(x.get("qty"))]
    v_prcs = [float(x["price_wan"]) for x in v_items if isinstance(x, dict) and _is_number(x.get("price_wan"))]
    d_qtys = [float(x["qty"]) for x in d_items if isinstance(x, dict) and _is_number(x.get("qty"))]
    d_prcs = [float(x["price_wan"]) for x in d_items if isinstance(x, dict) and _is_number(x.get("price_wan"))]
    v_sum = round(sum(v_qtys), 4) if v_qtys else 0
    if isinstance(v_sum, float) and v_sum == int(v_sum):
        v_sum = int(v_sum)
    d_sum = round(sum(d_qtys), 4) if d_qtys else None
    if isinstance(d_sum, float) and d_sum == int(d_sum):
        d_sum = int(d_sum)
    gen["vehicle_total_qty"] = v_sum
    gen["vehicle_total_price_wan"] = round(sum(v_prcs), 4) if v_prcs else None
    gen["diesel_total_qty"] = d_sum
    gen["diesel_total_price_wan"] = round(sum(d_prcs), 4) if d_prcs else None
    if any(not _is_gen_item_empty(x) for x in (*v_items, *d_items)):
        gen["available"] = True
    return gen


def _normalize_generator_transfer(raw=None) -> dict:
    src = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    raw_v = src.get("vehicle_items") if isinstance(src.get("vehicle_items"), list) else []
    raw_d = src.get("diesel_items") if isinstance(src.get("diesel_items"), list) else []
    v_items = [_normalize_gen_item(x, "发电车（台班）") for x in raw_v[:6]]
    d_items = [_normalize_gen_item(x, "柴油发电机") for x in raw_d[:6]]
    confirmed = bool(src.get("confirmed") or src.get("human_confirmed"))
    note = str(src.get("note") or "")
    out = dict(src)
    out["vehicle_items"] = v_items
    out["diesel_items"] = d_items
    out["confirmed"] = confirmed
    out["human_confirmed"] = confirmed
    out["note"] = note
    return _recalc_gen_totals(out)


def _clean_line_match_text(text: str) -> str:
    s = str(text or "").upper()
    s = re.sub(r"\d+\s*KV", "", s)
    s = re.sub(r"(?:送出|线路|工程|部分|变电站|变|侧)", "", s)
    s = re.sub(r"[“”\"'（）()【】\[\]~～\-－—·、,，。\s]+", "", s)
    return s


def _match_gen_item_to_pid(item: dict, proj_infos: list[dict]) -> str | None:
    if not proj_infos:
        return None
    if len(proj_infos) == 1:
        return proj_infos[0]["pid"]
    pid_set = {p["pid"] for p in proj_infos}
    raw_pid = str(item.get("project_id") or "").strip()
    if raw_pid and raw_pid in pid_set:
        return raw_pid

    line_tag = str(item.get("line") or item.get("seg") or "").strip().upper()
    kv_str = str(item.get("voltage_kv") or "").strip().upper()
    if not kv_str and line_tag:
        m_kv = re.search(r"(500|220|110|35)\s*KV", line_tag)
        if m_kv:
            kv_str = f"{m_kv.group(1)}KV"

    candidates = list(proj_infos)
    if kv_str:
        kv_matched = [p for p in candidates if kv_str in p["voltage_kv"].upper()]
        if kv_matched:
            candidates = kv_matched

    if line_tag:
        item_codes = set(re.findall(r"(?<![A-Z])[A-F](?=回|线|\b|、|,)", line_tag))
        if item_codes:
            code_hits = [p for p in candidates if item_codes & p["codes"]]
            if len(code_hits) == 1:
                return code_hits[0]["pid"]
            if code_hits:
                candidates = code_hits

        clean_tag = _clean_line_match_text(line_tag)
        if len(clean_tag) >= 2:
            best_pid = None
            best_score = 0
            for p in candidates:
                clean_p = p["clean_name"]
                clean_s = p["clean_seg"]
                score = 0
                if clean_p and (clean_tag in clean_p or clean_p in clean_tag):
                    score = max(score, min(len(clean_tag), len(clean_p)) + 10)
                if clean_s and (clean_tag in clean_s or clean_s in clean_tag):
                    score = max(score, min(len(clean_tag), len(clean_s)) + 8)
                if score == 0 and len(clean_tag) >= 3 and len(clean_p) >= 3:
                    g_a = {clean_tag[i:i + 2] for i in range(len(clean_tag) - 1)}
                    g_b = {clean_p[i:i + 2] for i in range(len(clean_p) - 1)}
                    ov = len(g_a & g_b)
                    if ov >= 2:
                        score = ov
                if score > best_score:
                    best_score = score
                    best_pid = p["pid"]
            if best_pid is not None:
                return best_pid

    if len(candidates) == 1:
        return candidates[0]["pid"]
    return proj_infos[0]["pid"]


def _aggregate_top_generator_transfer(projects: dict, existing_top=None) -> dict:
    base = copy.deepcopy(existing_top) if isinstance(existing_top, dict) else {}
    agg_v = []
    agg_d = []
    projs_with_items = []
    notes = []
    for pid, proj in (projects or {}).items():
        if not isinstance(proj, dict):
            continue
        gt = proj.get("generator_transfer")
        if not isinstance(gt, dict):
            continue
        pv = [copy.deepcopy(it) for it in (gt.get("vehicle_items") or []) if not _is_gen_item_empty(it)]
        pd = [copy.deepcopy(it) for it in (gt.get("diesel_items") or []) if not _is_gen_item_empty(it)]
        pname = str(proj.get("project_name") or "").strip()
        pkv = str(proj.get("voltage_kv") or "").strip()
        for it in pv:
            it.setdefault("kind", "发电车（台班）")
            it.setdefault("project_id", pid)
            if not it.get("line") and pname:
                it["line"] = pname
            if not it.get("voltage_kv") and pkv:
                it["voltage_kv"] = pkv
        for it in pd:
            it.setdefault("kind", "柴油发电机")
            it.setdefault("project_id", pid)
            if not it.get("line") and pname:
                it["line"] = pname
            if not it.get("voltage_kv") and pkv:
                it["voltage_kv"] = pkv
        if pv or pd:
            projs_with_items.append(gt)
        agg_v.extend(pv)
        agg_d.extend(pd)
        if gt.get("note"):
            notes.append(str(gt["note"]).strip())

    confirmed = bool(
        projs_with_items and all(bool(g.get("confirmed") or g.get("human_confirmed")) for g in projs_with_items)
    ) or (not projs_with_items and bool(base.get("confirmed") or base.get("human_confirmed")))
    base["vehicle_items"] = agg_v
    base["diesel_items"] = agg_d
    base["confirmed"] = confirmed
    base["human_confirmed"] = confirmed
    if notes and not base.get("note"):
        base["note"] = "；".join(dict.fromkeys(notes))
    else:
        base.setdefault("note", "")
    return _recalc_gen_totals(base)


def _is_monitor_device_empty(item) -> bool:
    if not isinstance(item, dict):
        return True
    return str(item.get("device_type") or "").strip() == "" and item.get("qty") in (None, "")


def _is_monitor_comp_empty(item) -> bool:
    if not isinstance(item, dict):
        return True
    return str(item.get("component_type") or "").strip() == "" and item.get("qty") in (None, "")


def _normalize_online_monitor_block(raw=None, *, project_id: str = "", project_name: str = "") -> dict:
    src = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    devices = []
    for d in (src.get("devices") or []):
        if not isinstance(d, dict):
            continue
        item = copy.deepcopy(d)
        item["device_type"] = str(item.get("device_type") or "").strip() or None
        q = item.get("qty")
        item["qty"] = None if q == "" else q
        item.setdefault("by_segment", {})
        devices.append(item)
    components = []
    for c in (src.get("components") or []):
        if not isinstance(c, dict):
            continue
        item = copy.deepcopy(c)
        item["component_type"] = str(item.get("component_type") or "").strip() or None
        q = item.get("qty")
        item["qty"] = None if q == "" else q
        item.setdefault("by_segment", {})
        components.append(item)
    total_qty = sum(float(d["qty"]) for d in devices if _is_number(d.get("qty")))
    if total_qty == int(total_qty):
        total_qty = int(total_qty)
    else:
        total_qty = round(total_qty, 4)
    has_itemized = any(_is_number(c.get("qty")) for c in components)
    out = dict(src)
    if project_id:
        out["project_id"] = project_id
    if project_name:
        out["project_name"] = project_name
    out["devices"] = devices
    out["components"] = components
    out["total_device_qty"] = total_qty
    out["components_itemized"] = bool(src.get("components_itemized") or has_itemized)
    if "human_confirmed" in src:
        out["human_confirmed"] = bool(src["human_confirmed"])
    return out


def _aggregate_top_online_monitors(by_project: dict, existing_top=None) -> dict:
    base = copy.deepcopy(existing_top) if isinstance(existing_top, dict) else {}
    dev_map: dict[str, dict] = {}
    dev_order: list[str] = []
    comp_map: dict[str, dict] = {}
    comp_order: list[str] = []
    any_confirmed = False
    proj_with_items = 0
    all_confirmed = True

    for pid, blk in (by_project or {}).items():
        if not isinstance(blk, dict):
            continue
        devs = blk.get("devices") or []
        comps = blk.get("components") or []
        if devs or comps:
            proj_with_items += 1
            if blk.get("human_confirmed"):
                any_confirmed = True
            else:
                all_confirmed = False
        for d in devs:
            if not isinstance(d, dict) or _is_monitor_device_empty(d):
                continue
            dtype = str(d.get("device_type") or "").strip()
            qty = d.get("qty")
            if dtype not in dev_map:
                dev_order.append(dtype)
                dev_map[dtype] = copy.deepcopy(d)
                dev_map[dtype]["qty"] = qty if _is_number(qty) else 0
                dev_map[dtype]["by_segment"] = dict(d.get("by_segment") or {})
            else:
                if _is_number(qty):
                    cur_q = dev_map[dtype].get("qty")
                    dev_map[dtype]["qty"] = (cur_q if _is_number(cur_q) else 0) + qty
                for sk, sv in (d.get("by_segment") or {}).items():
                    if _is_number(sv):
                        dev_map[dtype]["by_segment"][sk] = dev_map[dtype]["by_segment"].get(sk, 0) + sv
        for c in comps:
            if not isinstance(c, dict) or _is_monitor_comp_empty(c):
                continue
            ctype = str(c.get("component_type") or "").strip()
            qty = c.get("qty")
            if ctype not in comp_map:
                comp_order.append(ctype)
                comp_map[ctype] = copy.deepcopy(c)
                comp_map[ctype]["by_segment"] = dict(c.get("by_segment") or {})
            else:
                if _is_number(qty):
                    cur_q = comp_map[ctype].get("qty")
                    comp_map[ctype]["qty"] = (cur_q if _is_number(cur_q) else 0) + qty
                if c.get("explicit"):
                    comp_map[ctype]["explicit"] = True
                for sk, sv in (c.get("by_segment") or {}).items():
                    if _is_number(sv):
                        comp_map[ctype]["by_segment"][sk] = comp_map[ctype]["by_segment"].get(sk, 0) + sv

    agg_devs = []
    for k in dev_order:
        it = dev_map[k]
        q = it.get("qty")
        if isinstance(q, float) and q == int(q):
            it["qty"] = int(q)
        agg_devs.append(it)
    agg_comps = []
    for k in comp_order:
        it = comp_map[k]
        q = it.get("qty")
        if isinstance(q, float) and q == int(q):
            it["qty"] = int(q)
        agg_comps.append(it)

    tot = sum(float(d["qty"]) for d in agg_devs if _is_number(d.get("qty")))
    if tot == int(tot):
        tot = int(tot)
    else:
        tot = round(tot, 4)
    base["devices"] = agg_devs
    base["components"] = agg_comps
    base["total_device_qty"] = tot
    base["components_itemized"] = any(_is_number(c.get("qty")) for c in agg_comps)
    if proj_with_items > 0:
        base["human_confirmed"] = bool(any_confirmed and all_confirmed)
    return base


def _coerce_crossing_count(val):
    if val in (None, ""):
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(val) if float(val) == int(val) else round(float(val), 2)
    try:
        f = float(str(val).strip())
        return int(f) if f == int(f) else round(f, 2)
    except ValueError:
        return str(val).strip()


def _normalize_crossing_item(raw: dict) -> dict:
    src = raw if isinstance(raw, dict) else {}
    out = {}
    for col_key, short_key in TOWER_CROSSING_FIELDS:
        if col_key in src:
            v = src.get(col_key)
        elif short_key in src:
            v = src.get(short_key)
        else:
            v = None
        if isinstance(v, str):
            v = v.strip() or None
        if short_key == "count":
            v = _coerce_crossing_count(v)
        out[short_key] = v
    if isinstance(src.get("prov"), dict):
        out["prov"] = copy.deepcopy(src["prov"])
    return out


def _crossing_item_has_data(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    return any(item.get(sk) not in (None, "") for _, sk in TOWER_CROSSING_FIELDS)


def serialize_crossing_items(row: dict) -> list[dict]:
    """返回标准化的同塔跨越列表，每条同时携带简写键与完整列名键以兼容导出与前端。"""
    if not isinstance(row, dict):
        return []
    raw_items = row.get("crossing_items")
    items = []
    if isinstance(raw_items, list) and raw_items:
        for it in raw_items:
            norm = _normalize_crossing_item(it)
            if _crossing_item_has_data(norm):
                items.append(norm)
    else:
        out_m = row.get("out") or {}
        from_out = _normalize_crossing_item(out_m)
        if _crossing_item_has_data(from_out):
            items.append(from_out)
    res = []
    for it in items:
        d = {
            "obstacle": it.get("obstacle"),
            "voltage": it.get("voltage"),
            "circuit": it.get("circuit"),
            "method": it.get("method"),
            "count": it.get("count"),
            "交叉跨越.障碍物种类": it.get("obstacle"),
            "交叉跨越.电压等级": it.get("voltage"),
            "交叉跨越.回路类型": it.get("circuit"),
            "交叉跨越.跨越方式": it.get("method"),
            "交叉跨越.跨越数量": it.get("count"),
        }
        if isinstance(it.get("prov"), dict):
            d["prov"] = copy.deepcopy(it["prov"])
        res.append(d)
    return res


def _col(
    key,
    label,
    col_idx,
    group="",
    is_default=False,
    unit="",
    formula_col=False,
    virtual=False,
    scope="",
    default_value=None,
    slot_defaults=None,
    row_merges=None,
    header_r1=None,
    header_r2=None,
    header_r3=None,
    options=None,
    requires_foundation_lib=False,
):
    d = {
        "key": key,
        "group": group,
        "label": label,
        "col_idx": col_idx,
        "is_default": is_default,
        "unit": unit,
        "formula_col": formula_col,
        "virtual": bool(virtual),
    }
    if scope:
        d["scope"] = scope
        d["default_value"] = default_value
    elif default_value is not None:
        d["default_value"] = default_value
    if slot_defaults is not None:
        d["slot_defaults"] = list(slot_defaults)
    if row_merges is not None:
        d["row_merges"] = [list(pair) for pair in row_merges]
    if header_r1 is not None:
        d["header_r1"] = header_r1
    if header_r2 is not None:
        d["header_r2"] = header_r2
    if header_r3 is not None:
        d["header_r3"] = header_r3
    if options is not None:
        d["options"] = list(options)
    if requires_foundation_lib:
        d["requires_foundation_lib"] = True
    return d


SHEET_SCHEMAS = {
    "基本信息": {
        "name": "基本信息",
        "short_title": "基本信息",
        "tier": "core",
        "primary_key": "线路段名称",
        "view_mode": "basic_table",
        "header_rows": 3,
        "data_start_row": 4,
        "default_col_start": 20,
        "fixed_rows": False,
        "columns": [
            # A1:S1 基本信息核心列（Col 1..19 + 虚拟平地列）
            _col("单项工程名称", "单项工程名称", 1, scope="project"),
            _col("电压等级", "电压等级", 2, scope="project"),
            _col("设计阶段", "设计阶段", 3, scope="project", default_value="施工图预算"),
            _col("线路段名称", "线路段名称", 4, "线路类型", scope="segment"),
            _col("回路类型", "回路类型", 5, "线路类型", scope="segment"),
            _col("导线型号", "导线型号", 6, "线路类型", scope="segment"),
            _col("地线1型号", "地线1型号", 7, "线路类型", scope="segment"),
            _col("地线2型号", "地线2型号", 8, "线路类型", scope="segment"),
            _col("线路亘长（km）", "线路亘长（km）", 9, "线路类型", unit="km", scope="segment"),
            _col("人力运距（km）", "人力运距（km）", 10, "运距信息", unit="km", scope="project"),
            _col("汽车运距（km）", "汽车运距（km）", 11, "运距信息", unit="km", scope="project"),
            _col("地形类型", "类型", 12, "地形比例", scope="terrain"),
            _col("丘陵（%）", "丘陵（%）", 13, "地形比例", unit="%", scope="terrain"),
            _col("泥沼（%）", "泥沼（%）", 14, "地形比例", unit="%", scope="terrain"),
            _col("一般山地（%）", "一般山地（%）", 15, "地形比例", unit="%", scope="terrain"),
            _col("河网（%）", "河网（%）", 16, "地形比例", unit="%", scope="terrain"),
            _col("高山大岭（%）", "高山大岭（%）", 17, "地形比例", unit="%", scope="terrain"),
            _col("峻岭（%）", "峻岭（%）", 18, "地形比例", unit="%", scope="terrain"),
            _col("沙漠（%）", "沙漠（%）", 19, "地形比例", unit="%", scope="terrain"),
            _col("平地（%）", "平地*（%）", None, "地形比例", unit="%", virtual=True, scope="terrain"),
            # T1:DI1 全部模板默认值列（Col 20..113，与 line_tizi_template.xlsx 1:1 严格对齐）
            _col("省份和地区", "省份和地区", 20, "", is_default=True, scope="project"),
            _col("编制基准期", "编制基准期", 21, "", is_default=True, scope="project"),
            _col("市场价来源", "市场价来源", 22, "", is_default=True, scope="project", default_value="框招价"),
            _col("临近有带电且非同塔架设线路", "临近有带电且非同塔架设线路", 23, "线路类型", is_default=True, scope="segment", default_value="否"),
            _col("导线分裂数", "导线分裂数", 24, "线路类型", is_default=True, scope="segment"),
            _col("架线方式", "架线方式", 25, "线路类型", is_default=True, scope="segment", default_value="张力架线"),
            _col("冰区（mm）", "冰区（mm）", 26, "线路类型", is_default=True, unit="mm", scope="segment"),
            _col("设计风速≥30m/s", "设计风速≥30m/s", 27, "线路类型", is_default=True, unit="m/s", scope="segment"),
            _col("平均海拔高程（m）", "平均海拔高程（m）", 28, "线路类型", is_default=True, unit="m", scope="segment"),
            # AC..AI 导线架设 (Col 29..35)
            _col("导线架设.是否为独立线路", "是否为独立线路", 29, "导线架设", is_default=True, scope="segment", default_value="是"),
            _col("导线架设.所属连续线路", "所属连续线路", 30, "导线架设", is_default=True, scope="segment", default_value="线路一"),
            _col("导线架设.引绳展放方式", "引绳展放方式", 31, "导线架设", is_default=True, scope="segment", default_value="飞行器展放"),
            _col("导线架设.建设类型", "建设类型", 32, "导线架设", is_default=True, scope="segment", default_value="新建"),
            _col("导线架设.盘长(公里)", "盘长(公里)", 33, "导线架设", is_default=True, unit="km", scope="segment", default_value=2.5),
            _col("导线架设.钢板铺设(处)", "钢板铺设(处)", 34, "导线架设", is_default=True, unit="处", scope="segment", default_value=0),
            _col("导线架设.场地平整(处)", "场地平整(处)", 35, "导线架设", is_default=True, unit="处", scope="segment"),
            # AJ..AL 避雷线架设 (Col 36..38)
            _col("避雷线架设.是否单独架设", "是否单独架设", 36, "避雷线架设", is_default=True, scope="segment", default_value="否"),
            _col("避雷线架设.建设类型", "建设类型", 37, "避雷线架设", is_default=True, scope="segment", default_value="新建"),
            _col("避雷线架设.盘长(公里)", "盘长(公里)", 38, "避雷线架设", is_default=True, unit="km", scope="segment", default_value=2.5),
            # AM..AU OPGW架设 (Col 39..47)
            _col("OPGW架设.是否单独架设", "是否单独架设", 39, "OPGW架设", is_default=True, scope="segment", default_value="否"),
            _col("OPGW架设.接续类型", "接续类型", 40, "OPGW架设", is_default=True, scope="segment", default_value="单窗口"),
            _col("OPGW架设.OPPC架设", "OPPC架设", 41, "OPGW架设", is_default=True, scope="segment", default_value="否"),
            _col("OPGW架设.全程测量（段）", "全程测量（段）", 42, "OPGW架设", is_default=True, unit="段", scope="segment"),
            _col("OPGW架设.全程测量芯数", "全程测量芯数", 43, "OPGW架设", is_default=True, scope="segment"),
            _col("OPGW架设.盘长(公里)", "盘长(公里)", 44, "OPGW架设", is_default=True, unit="km", scope="segment", default_value=4),
            _col("OPGW架设.钢板铺设(处)", "钢板铺设(处)", 45, "OPGW架设", is_default=True, unit="处", scope="segment", default_value=0),
            _col("OPGW架设.场地平整(处)", "场地平整(处)", 46, "OPGW架设", is_default=True, unit="处", scope="segment"),
            _col("OPGW架设.建设类型", "建设类型", 47, "OPGW架设", is_default=True, scope="segment", default_value="新建"),
            # AV..AY 导引光缆敷设 (Col 48..51)
            _col("导引光缆敷设.导引光缆1型号", "导引光缆1型号", 48, "导引光缆敷设", is_default=True, scope="segment"),
            _col("导引光缆敷设.导引光缆1长度（km）", "导引光缆1长度（km）", 49, "导引光缆敷设", is_default=True, unit="km", scope="segment", default_value=0),
            _col("导引光缆敷设.导引光缆2型号", "导引光缆2型号", 50, "导引光缆敷设", is_default=True, scope="segment"),
            _col("导引光缆敷设.导引光缆2长度（km）", "导引光缆2长度（km）", 51, "导引光缆敷设", is_default=True, unit="km", scope="segment", default_value=0),
            # AZ..BA 耦合屏蔽线架设 (Col 52..53)
            _col("耦合屏蔽线架设.型号", "型号", 52, "耦合屏蔽线架设", is_default=True, scope="segment"),
            _col("耦合屏蔽线架设.盘长(公里)", "盘长(公里)", 53, "耦合屏蔽线架设", is_default=True, unit="km", scope="segment", default_value=4),
            # BB..BJ 工程级参数与地区/水运/拖拉机/船舶运距 (Col 54..62, R4:R15 合并)
            _col("是否为大跨越", "是否为大跨越", 54, "", is_default=True, scope="project", default_value="一般线路"),
            _col("地区类型.高海拔地区", "高海拔地区", 55, "地区类型", is_default=True, scope="project", default_value="否"),
            _col("地区类型.高纬度寒冷地区", "高纬度寒冷地区", 56, "地区类型", is_default=True, scope="project", default_value="否"),
            _col("地区类型.酷热地区", "酷热地区", 57, "地区类型", is_default=True, scope="project", default_value="否"),
            _col("水运距（km）", "水运距（km）", 58, "运距信息", is_default=True, unit="km", scope="project"),
            _col("水超运（km）", "水超运（km）", 59, "运距信息", is_default=True, unit="km", scope="project"),
            _col("拖拉机运距（km）", "拖拉机运距（km）", 60, "运距信息", is_default=True, unit="km", scope="project", default_value=0),
            _col("船舶运距（km）", "船舶运距（km）", 61, "运距信息", is_default=True, unit="km", scope="project", default_value=0),
            _col("海缆船舶运距（km）", "海缆船舶运距（km）", 62, "运距信息", is_default=True, unit="km", scope="project", default_value=0),
            # BK..BN 索道运输 (Col 63..66)
            _col("索道运输.运距（km）", "运距（km）", 63, "索道运输", is_default=True, unit="km", scope="segment", default_value=0),
            _col("索道运输.运输方式", "运输方式", 64, "索道运输", is_default=True, scope="segment", default_value="循环式"),
            _col("索道运输.荷载", "荷载", 65, "索道运输", is_default=True, scope="segment", default_value="1t以内"),
            _col("索道运输.弦倾角(°)", "弦倾角(°)", 66, "索道运输", is_default=True, unit="°", scope="segment", default_value=0),
            # BO..BZ 建贷利息 / 穿越城区 / 变电站性质 / 勘察费参数与复杂程度 (Col 67..78, R4:R15 合并)
            _col("建贷利息.贷款比例（%）", "贷款比例（%）", 67, "建贷利息", is_default=True, unit="%", scope="project", default_value=80),
            _col("建贷利息.贷款年数", "贷款年数", 68, "建贷利息", is_default=True, scope="project", default_value=1),
            _col("建贷利息.贷款利息-实际利率（%）", "贷款利息-实际利率（%）", 69, "建贷利息", is_default=True, unit="%", scope="project", default_value=4.01),
            _col("穿越城区", "穿越城区", 70, "", is_default=True, scope="project", default_value="否"),
            _col("所属项目变电站性质", "所属项目变电站性质", 71, "", is_default=True, scope="project", default_value="改扩建变电站工程"),
            _col("勘察费.计算方法", "计算方法", 72, "勘察费.相关参数", is_default=True, scope="project", default_value="《工程勘察设计收费标准》2002修订本"),
            _col("勘察费.路径计算长度(km)", "路径计算长度(km)", 73, "勘察费.相关参数", is_default=True, unit="km", scope="project"),
            _col("勘察费.工程复杂程度.地形", "地形", 74, "勘察费.工程复杂程度", is_default=True, scope="project", default_value="Ⅲ"),
            _col("勘察费.工程复杂程度.通视通行", "通视通行", 75, "勘察费.工程复杂程度", is_default=True, scope="project", default_value="Ⅲ"),
            _col("勘察费.工程复杂程度.地物", "地物", 76, "勘察费.工程复杂程度", is_default=True, scope="project", default_value="Ⅲ"),
            _col("勘察费.工程复杂程度.工程地质", "工程地质", 77, "勘察费.工程复杂程度", is_default=True, scope="project", default_value="Ⅲ"),
            _col("勘察费.工程复杂程度.水文气象", "水文气象", 78, "勘察费.工程复杂程度", is_default=True, scope="project", default_value="Ⅲ"),
            # CA..CD 勘察费.工程附加调整系数 (Col 79..82)
            _col(
                "勘察费.附加调整.工程内容", "工程内容", 79, "勘察费.工程附加调整系数",
                is_default=True, scope="segment",
                slot_defaults=[
                    "35kV及以下送电工程",
                    "全数字摄影测量系统优化路径",
                    "110kV、220kV施工阶段分2次进行勘察",
                    "重冰区勘察",
                    "稳定性评价",
                    "增加塔基地形测量",
                    "同杆双回路勘察",
                    "量测房屋分布",
                    "测土壤电阻率及大地导电率",
                    "隐蔽地区面积占线路长度>60%",
                    "在气温>=35度或<=-10度条件下勘察作业",
                    "高程附加调整系数",
                ],
            ),
            _col(
                "勘察费.附加调整.初步", "初步", 80, "勘察费.工程附加调整系数",
                is_default=True, scope="segment",
                slot_defaults=[None, "是", "否", None, "是", "否", None, "否", "否", None, "否", None],
            ),
            _col(
                "勘察费.附加调整.施工图", "施工图", 81, "勘察费.工程附加调整系数",
                is_default=True, scope="segment",
                slot_defaults=[None, "是", "否", None, "是", "是", None, "否", "是", None, "否", None],
            ),
            _col("勘察费.附加调整.超长线路（km）", "超长线路（km）", 82, "勘察费.工程附加调整系数", is_default=True, unit="km", scope="project", default_value=0),
            # CE..CM 设计费.相关参数 (Col 83..91, R4:R15 合并)
            _col("设计费.计算方法", "计算方法", 83, "设计费.相关参数", is_default=True, scope="project", default_value="南方电网定额[2020]6号文"),
            _col("设计费.新建线路亘长（km）", "新建线路亘长（km）", 84, "设计费.相关参数", is_default=True, unit="km", scope="project"),
            _col("设计费.加挂线路亘长（km）", "加挂线路亘长（km）", 85, "设计费.相关参数", is_default=True, unit="km", scope="project", default_value=0),
            _col("设计费.导线截面", "导线截面", 86, "设计费.相关参数", is_default=True, scope="project"),
            _col("设计费.三维设计", "三维设计", 87, "设计费.相关参数", is_default=True, scope="project", default_value="否"),
            _col("设计费.精细化建模费", "精细化建模费", 88, "设计费.相关参数", is_default=True, scope="project", default_value="否"),
            _col("设计费.改扩建调整系数", "改扩建调整系数", 89, "设计费.相关参数", is_default=True, scope="project", default_value=1),
            _col("设计费.复杂调整系数（%）", "复杂调整系数（%）", 90, "设计费.相关参数", is_default=True, unit="%", scope="project", default_value=0),
            _col("设计费.三维设计费（万元）", "三维设计费（万元）", 91, "设计费.相关参数", is_default=True, unit="万元", scope="project", default_value=0),
            # CN..CP 设计费.线路调整系数 (Col 92..94)
            _col(
                "设计费.线路调整.名称", "名称", 92, "设计费.线路调整系数",
                is_default=True, scope="segment",
                slot_defaults=["气象组合种类", None, "高程", None, "地形", None, None, "回路调整系数", None, None, None, None],
                row_merges=[[0, 2], [2, 2], [4, 3], [7, 5]],
            ),
            _col(
                "设计费.线路调整.描述", "描述", 93, "设计费.线路调整系数",
                is_default=True, scope="segment",
                slot_defaults=[
                    "2-3种气象组合", "4种及以上气象组合", "海拔1000~2000米", "海拔2000米及以上",
                    "山地", "高山、峻岭、河网", "泥沼", "双回路", "三回路", "四回路", "五回路", "六回路",
                ],
            ),
            _col("设计费.线路调整.全线占比（%）", "全线占比（%）", 94, "设计费.线路调整系数", is_default=True, unit="%", scope="segment"),
            # CQ..CR 10kV带电作业 (Col 95..96)
            _col("10kV带电作业.类型", "类型", 95, "10kV带电作业", is_default=True, scope="segment"),
            _col("10kV带电作业.数量", "数量", 96, "10kV带电作业", is_default=True, scope="segment", default_value=0),
            # CS..CU 发电机转供 (Col 97..99)
            _col(
                "发电机转供.类型", "类型", 97, "发电机转供",
                is_default=True, scope="segment",
                slot_defaults=["发电车（台班）", None, None, None, None, None, "柴油发电机", None, None, None, None, None],
                row_merges=[[0, 6], [6, 6]],
            ),
            _col("发电机转供.数量", "数量", 98, "发电机转供", is_default=True, scope="segment", default_value=0),
            _col("发电机转供.价格（万元）", "价格（万元）", 99, "发电机转供", is_default=True, unit="万元", scope="segment"),
            # CV..CX 项目前期工作费 (Col 100..102)
            _col("项目前期工作费.可行性研究费用（万元）", "可行性研究费用（万元）", 100, "项目前期工作费", is_default=True, unit="万元", scope="project"),
            _col(
                "项目前期工作费.费用名称", "费用名称", 101, "项目前期工作费",
                is_default=True, scope="segment",
                slot_defaults=[
                    "环境影响评价费用", "建设项目规划选址费", "水土保持方案编审费用", "地质灾害危险性评估费用",
                    "地震安全性评价费用", "文物调查费用", "矿产压覆评估费用", "用地预审费用",
                    "节能评估费用", "社会稳定风险评估费用", "使用林地可行性研究费用", "前期工作管理费用",
                ],
            ),
            _col("项目前期工作费.费用金额（万元）", "费用金额（万元）", 102, "项目前期工作费", is_default=True, unit="万元", scope="segment"),
            # CY..DB 一笔性费用 (Col 103..106)
            _col("一笔性费用.费用名称", "费用名称", 103, "一笔性费用", is_default=True, scope="segment"),
            _col("一笔性费用.费用金额（万元）", "费用金额（万元）", 104, "一笔性费用", is_default=True, unit="万元", scope="segment", default_value=0),
            _col("一笔性费用.计算方式", "计算方式", 105, "一笔性费用", is_default=True, scope="segment", default_value="叠加"),
            _col("一笔性费用.所属项目划分", "所属项目划分", 106, "一笔性费用", is_default=True, scope="segment"),
            # DC..DI 拆除工作 (Col 107..113)
            _col("拆除工作.拆除内容", "拆除内容", 107, "拆除工作", is_default=True, scope="segment"),
            _col("拆除工作.工作量", "工作量", 108, "拆除工作", is_default=True, scope="segment", default_value=0),
            _col("拆除工作.返库运距（km）", "返库运距（km）", 109, "拆除工作", is_default=True, unit="km", scope="segment", default_value=0),
            _col("拆除工作.返库单重（kg）", "返库单重（kg）", 110, "拆除工作", is_default=True, unit="kg", scope="segment", default_value=0),
            _col("拆除工作.返库数量", "返库数量", 111, "拆除工作", is_default=True, scope="segment", default_value=0),
            _col("拆除工作.汽运类型", "汽运类型", 112, "拆除工作", is_default=True, scope="segment"),
            _col("拆除工作.拆除类型", "拆除类型", 113, "拆除工作", is_default=True, scope="segment"),
        ],
    },
    "杆塔明细表": {
        "name": "杆塔明细表",
        "short_title": "杆塔明细",
        "tier": "core",
        "primary_key": "杆塔号",
        "view_mode": "grid",
        "header_rows": 3,
        "data_start_row": 4,
        "default_col_start": 20,
        "fixed_rows": False,
        "columns": [
            _col("单项工程名称", "单项工程名称", None, virtual=True, scope="tower",
                 header_r1="杆塔明细表", header_r2="单项工程名称", header_r3=""),
            # A..S 杆塔明细表核心列（Col 1..19，严格对齐 line_tizi_template.xlsx A1:S3）
            _col("线路段名称", "线路段名称", 1, scope="tower",
                 header_r1="杆塔明细表", header_r2="线路段名称", header_r3=""),
            _col("杆塔号", "杆塔号", 2, scope="tower",
                 header_r1="杆塔明细表", header_r2="杆塔号", header_r3=""),
            _col("杆塔型号", "杆塔型号", 3, scope="tower",
                 header_r1="杆塔明细表", header_r2="杆塔型号", header_r3=""),
            _col("基数", "基数", 4, scope="tower",
                 header_r1="杆塔明细表", header_r2="基数", header_r3=""),
            _col("线路转角度数（耐张），直线塔不填", "转角(°)", 5, unit="°", scope="tower",
                 header_r1="杆塔明细表", header_r2="线路转角度数（耐张），直线塔不填", header_r3=""),
            _col("杆塔.全高（m）", "全高(m)", 6, "杆塔", unit="m", scope="tower",
                 header_r1="杆塔明细表", header_r2="杆塔", header_r3="全高（m）"),
            _col("杆塔.全重(t)", "全重(t)", 7, "杆塔", unit="t", scope="tower",
                 header_r1="杆塔明细表", header_r2="杆塔", header_r3="全重(t)"),
            _col("地脚螺栓（kg）", "地脚螺栓(kg)", 8, unit="kg", scope="tower",
                 header_r1="杆塔明细表", header_r2="地脚螺栓（kg）", header_r3=""),
            _col("基础正面根开（m）", "正面根开(m)", 9, unit="m", scope="tower",
                 header_r1="杆塔明细表", header_r2="基础正面根开（m）", header_r3=""),
            _col("是否高低腿", "高低腿", 10, scope="tower", options=_TOWER_YES_NO,
                 header_r1="杆塔明细表", header_r2="是否高低腿", header_r3=""),
            _col("接地装置.型号", "型号", 11, "接地装置", scope="tower",
                 header_r1="杆塔明细表", header_r2="接地装置", header_r3="型号"),
            _col("接地装置.长度（m）", "长度(m)", 12, "接地装置", unit="m", scope="tower",
                 header_r1="杆塔明细表", header_r2="接地装置", header_r3="长度（m）"),
            _col("接地装置.埋深（m）", "埋深(m)", 13, "接地装置", unit="m", scope="tower",
                 header_r1="杆塔明细表", header_r2="接地装置", header_r3="埋深（m）"),
            _col("接地装置.常规接地镀锌接地材料重量（t）", "镀锌重(t)", 14, "接地装置", unit="t", scope="tower",
                 header_r1="杆塔明细表", header_r2="接地装置", header_r3="常规接地镀锌接地材料重量（t）"),
            _col("交叉跨越.障碍物种类", "障碍物种类", 15, "", scope="tower", options=_TOWER_OBS_OPTIONS,
                 header_r1="杆塔明细表", header_r2="交叉跨越障碍物种类", header_r3=""),
            _col("交叉跨越.电压等级", "电压等级", 16, "电力线障碍物专有属性", scope="tower", options=_TOWER_VOLT_OPTIONS,
                 header_r1="杆塔明细表", header_r2="电力线障碍物专有属性", header_r3="电压等级"),
            _col("交叉跨越.回路类型", "回路类型", 17, "电力线障碍物专有属性", scope="tower", options=_TOWER_CIRC_OPTIONS,
                 header_r1="杆塔明细表", header_r2="电力线障碍物专有属性", header_r3="回路类型"),
            _col("交叉跨越.跨越方式", "跨越方式", 18, "", scope="tower", options=_TOWER_CROSS_METHOD_OPTIONS,
                 header_r1="杆塔明细表", header_r2="跨越方式", header_r3=""),
            _col("交叉跨越.跨越数量", "数量(处)", 19, "", unit="处", scope="tower",
                 header_r1="杆塔明细表", header_r2="跨越数量（处）", header_r3=""),
            # T..BF 全部默认值列（Col 20..58，严格对齐 line_tizi_template.xlsx T1:BF3）
            _col("杆塔类型", "杆塔类型", 20, "", is_default=True, scope="tower",
                 default_value="角钢塔", options=_TOWER_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="杆塔类型", header_r3=""),
            _col("避雷器类型", "避雷器类型", 21, "", is_default=True, scope="tower",
                 default_value="氧化锌式", options=_TOWER_ARRESTER_OPTIONS,
                 header_r1="默认值", header_r2="避雷器类型", header_r3=""),
            _col("线路类型", "线路类型", 22, "", is_default=True, scope="tower",
                 default_value="导线", options=_TOWER_LINE_KIND_OPTIONS,
                 header_r1="默认值", header_r2="线路类型", header_r3=""),
            _col("均压环数量", "均压环", 23, "", is_default=True, scope="tower",
                 default_value=0,
                 header_r1="默认值", header_r2="均压环数量", header_r3=""),
            _col("屏蔽环数量", "屏蔽环", 24, "", is_default=True, scope="tower",
                 default_value=0,
                 header_r1="默认值", header_r2="屏蔽环数量", header_r3=""),
            _col("跳线类型", "跳线类型", 25, "", is_default=True, scope="tower",
                 default_value="软跳线", options=_TOWER_JUMPER_OPTIONS,
                 header_r1="默认值", header_r2="跳线类型", header_r3=""),
            _col("每侧导线横担水平排列最大相数", "最大相数", 26, "", is_default=True, scope="tower",
                 default_value="1相", options=_TOWER_MAX_PHASE_OPTIONS,
                 header_r1="默认值", header_r2="每侧导线横担水平排列最大相数", header_r3=""),
            # AA..AB 特殊跨越 (Col 27..28)
            _col("特殊跨越.跨越架横担上部高度(m)", "跨越架横担上部高度(m)", 27, "特殊跨越", is_default=True, unit="m", scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="特殊跨越", header_r3="跨越架横担上部高度(m)"),
            _col("特殊跨越.跨越架跨度(m)", "跨越架跨度(m)", 28, "特殊跨越", is_default=True, unit="m", scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="特殊跨越", header_r3="跨越架跨度(m)"),
            # AC..AE 钢管杆 (Col 29..31)
            _col("钢管杆.分段数", "分段数", 29, "钢管杆", is_default=True, scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="钢管杆", header_r3="分段数"),
            _col("钢管杆.杆数", "杆数", 30, "钢管杆", is_default=True, scope="tower",
                 default_value=None, options=_TOWER_POLE_COUNT_OPTIONS,
                 header_r1="默认值", header_r2="钢管杆", header_r3="杆数"),
            _col("钢管杆.杆结构型式", "杆结构型式", 31, "钢管杆", is_default=True, scope="tower",
                 default_value=None, options=_TOWER_POLE_STRUCT_OPTIONS,
                 header_r1="默认值", header_r2="钢管杆", header_r3="杆结构型式"),
            # AF..AG 钢管塔 (Col 32..33)
            _col("钢管塔.灌注砼量(㎡)", "灌注砼量(㎡)", 32, "钢管塔", is_default=True, unit="㎡", scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="钢管塔", header_r3="灌注砼量(㎡)"),
            _col("钢管塔.灌注高度（m）", "灌注高度（m）", 33, "钢管塔", is_default=True, unit="m", scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="钢管塔", header_r3="灌注高度（m）"),
            # AH..AL 混凝土杆 (Col 34..38)
            _col("混凝土杆.分段数", "分段数", 34, "混凝土杆", is_default=True, scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="混凝土杆", header_r3="分段数"),
            _col("混凝土杆.杆数", "杆数", 35, "混凝土杆", is_default=True, scope="tower",
                 default_value=None, options=_TOWER_POLE_COUNT_OPTIONS,
                 header_r1="默认值", header_r2="混凝土杆", header_r3="杆数"),
            _col("混凝土杆.杆结构型式", "杆结构型式", 36, "混凝土杆", is_default=True, scope="tower",
                 default_value=None, options=_TOWER_POLE_STRUCT_OPTIONS,
                 header_r1="默认值", header_r2="混凝土杆", header_r3="杆结构型式"),
            _col("混凝土杆.是否套筒", "是否套筒", 37, "混凝土杆", is_default=True, scope="tower",
                 default_value=None, options=_TOWER_YES_NO,
                 header_r1="默认值", header_r2="混凝土杆", header_r3="是否套筒"),
            _col("混凝土杆.高空引下线根数", "高空引下线根数", 38, "混凝土杆", is_default=True, scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="混凝土杆", header_r3="高空引下线根数"),
            # AM..AP 拉线 (Col 39..42)
            _col("拉线.连接方式", "连接方式", 39, "拉线", is_default=True, scope="tower",
                 default_value=None, options=_TOWER_GUY_CONN_OPTIONS,
                 header_r1="默认值", header_r2="拉线", header_r3="连接方式"),
            _col("拉线.横截面积（mm2）", "横截面积（mm2）", 40, "拉线", is_default=True, unit="mm2", scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="拉线", header_r3="横截面积（mm2）"),
            _col("拉线.数量", "数量", 41, "拉线", is_default=True, scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="拉线", header_r3="数量"),
            _col("拉线.高度（m）", "高度（m）", 42, "拉线", is_default=True, unit="m", scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="拉线", header_r3="高度（m）"),
            # AQ..AV 钢材/涂漆/根开/特殊塔型 (Col 43..48)
            _col("是否含高强钢", "是否含高强钢", 43, "", is_default=True, scope="tower",
                 default_value=None, options=_TOWER_YES_NO,
                 header_r1="默认值", header_r2="是否含高强钢", header_r3=""),
            _col("高强钢型号", "高强钢型号", 44, "", is_default=True, scope="tower",
                 default_value=None, options=_TOWER_HS_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="高强钢型号", header_r3=""),
            _col("是否刷漆", "是否刷漆", 45, "", is_default=True, scope="tower",
                 default_value="否", options=_TOWER_YES_NO,
                 header_r1="默认值", header_r2="是否刷漆", header_r3=""),
            _col("基础侧面根开（m）", "基础侧面根开（m）", 46, "", is_default=True, unit="m", scope="tower",
                 default_value=None,
                 header_r1="默认值", header_r2="基础侧面根开（m）", header_r3=""),
            _col("紧凑型塔", "紧凑型塔", 47, "", is_default=True, scope="tower",
                 default_value="否", options=_TOWER_YES_NO,
                 header_r1="默认值", header_r2="紧凑型塔", header_r3=""),
            _col("拉线塔", "拉线塔", 48, "", is_default=True, scope="tower",
                 default_value="否", options=_TOWER_YES_NO,
                 header_r1="默认值", header_r2="拉线塔", header_r3=""),
            # AW..BB 接地体默认值 (Col 49..54)
            _col("水平接地体.类型", "类型", 49, "水平接地体", is_default=True, scope="tower",
                 default_value="一般接地体", options=_TOWER_HGROUND_OPTIONS,
                 header_r1="默认值", header_r2="水平接地体", header_r3="类型"),
            _col("水平接地体.是否使用降阻剂", "是否使用降阻剂", 50, "水平接地体", is_default=True, scope="tower",
                 default_value="否", options=_TOWER_YES_NO,
                 header_r1="默认值", header_r2="水平接地体", header_r3="是否使用降阻剂"),
            _col("垂直接地体.类型", "类型", 51, "垂直接地体", is_default=True, scope="tower",
                 default_value="土", options=_TOWER_VGROUND_OPTIONS,
                 header_r1="默认值", header_r2="垂直接地体", header_r3="类型"),
            _col("垂直接地体.根数", "根数", 52, "垂直接地体", is_default=True, scope="tower",
                 default_value=0,
                 header_r1="默认值", header_r2="垂直接地体", header_r3="根数"),
            _col("槽宽（m）", "槽宽（m）", 53, "", is_default=True, unit="m", scope="tower",
                 default_value=0.4,
                 header_r1="默认值", header_r2="槽宽（m）", header_r3=""),
            _col("接地模块土方开挖量（m³）", "接地模块土方开挖量（m³）", 54, "", is_default=True, unit="m³", scope="tower",
                 default_value=0,
                 header_r1="默认值", header_r2="接地模块土方开挖量（m³）", header_r3=""),
            # BC..BF 在线监测装置（单项工程独立区块，Col 55..58）
            _col("在线监测装置.装置类型", "装置类型", 55, "在线监测装置（特殊监测装置）", is_default=True, scope="project_monitor",
                 default_value=None,
                 header_r1="默认值", header_r2="在线监测装置（特殊监测装置）", header_r3="装置类型"),
            _col("在线监测装置.装置数量", "装置数量", 56, "在线监测装置（特殊监测装置）", is_default=True, scope="project_monitor",
                 default_value=0,
                 header_r1="默认值", header_r2="在线监测装置（特殊监测装置）", header_r3="装置数量"),
            _col("在线监测装置.安装组件类型", "安装组件类型", 57, "在线监测装置（特殊监测装置）", is_default=True, scope="project_monitor",
                 default_value=None, options=TOWER_MONITOR_COMPONENTS,
                 header_r1="默认值", header_r2="在线监测装置（特殊监测装置）", header_r3="安装组件类型"),
            _col("在线监测装置.组件数量", "组件数量", 58, "在线监测装置（特殊监测装置）", is_default=True, scope="project_monitor",
                 default_value=0,
                 header_r1="默认值", header_r2="在线监测装置（特殊监测装置）", header_r3="组件数量"),
        ],
    },
    "基础明细表": {
        "name": "基础明细表",
        "short_title": "基础明细",
        "tier": "core",
        "primary_key": "杆塔号",
        "view_mode": "grid",
        "header_rows": 3,
        "data_start_row": 4,
        "default_col_start": 37,
        "fixed_rows": False,
        "columns": [
            _col("单项工程名称", "单项工程名称", None, virtual=True, scope="foundation",
                 header_r1="基础明细表", header_r2="单项工程名称", header_r3=""),
            # A..AJ 基础明细表核心列（Col 1..36，严格对齐 line_tizi_template.xlsx A1:AJ3）
            _col("线路段名称", "线路段名称", 1, scope="foundation",
                 header_r1="基础明细表", header_r2="线路段名称", header_r3=""),
            _col("杆塔号", "杆塔号", 2, scope="foundation",
                 header_r1="基础明细表", header_r2="杆塔号", header_r3=""),
            _col("基数", "基数", 3, scope="foundation",
                 header_r1="基础明细表", header_r2="基数", header_r3=""),
            _col("基础型号.A腿", "A腿", 4, "基础型号", scope="foundation",
                 header_r1="基础明细表", header_r2="基础型号", header_r3="A腿"),
            _col("基础型号.B腿", "B腿", 5, "基础型号", scope="foundation",
                 header_r1="基础明细表", header_r2="基础型号", header_r3="B腿"),
            _col("基础型号.C腿", "C腿", 6, "基础型号", scope="foundation",
                 header_r1="基础明细表", header_r2="基础型号", header_r3="C腿"),
            _col("基础型号.D腿", "D腿", 7, "基础型号", scope="foundation",
                 header_r1="基础明细表", header_r2="基础型号", header_r3="D腿"),
            _col("露头高度.A腿", "A腿", 8, "立柱中心处露头高度（m）", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="立柱中心处露头高度（m）", header_r3="A腿"),
            _col("露头高度.B腿", "B腿", 9, "立柱中心处露头高度（m）", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="立柱中心处露头高度（m）", header_r3="B腿"),
            _col("露头高度.C腿", "C腿", 10, "立柱中心处露头高度（m）", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="立柱中心处露头高度（m）", header_r3="C腿"),
            _col("露头高度.D腿", "D腿", 11, "立柱中心处露头高度（m）", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="立柱中心处露头高度（m）", header_r3="D腿"),
            _col("本体附加砼.A腿", "A腿", 12, "基础.本体附加砼(m³)", unit="m³", scope="foundation",
                 header_r1="基础明细表", header_r2="基础.本体附加砼(m³)", header_r3="A腿"),
            _col("本体附加砼.B腿", "B腿", 13, "基础.本体附加砼(m³)", unit="m³", scope="foundation",
                 header_r1="基础明细表", header_r2="基础.本体附加砼(m³)", header_r3="B腿"),
            _col("本体附加砼.C腿", "C腿", 14, "基础.本体附加砼(m³)", unit="m³", scope="foundation",
                 header_r1="基础明细表", header_r2="基础.本体附加砼(m³)", header_r3="C腿"),
            _col("本体附加砼.D腿", "D腿", 15, "基础.本体附加砼(m³)", unit="m³", scope="foundation",
                 header_r1="基础明细表", header_r2="基础.本体附加砼(m³)", header_r3="D腿"),
            _col("有筋护壁砼.A腿", "A腿", 16, "有筋护壁.砼量(m³)", unit="m³", scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.砼量(m³)", header_r3="A腿"),
            _col("有筋护壁砼.B腿", "B腿", 17, "有筋护壁.砼量(m³)", unit="m³", scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.砼量(m³)", header_r3="B腿"),
            _col("有筋护壁砼.C腿", "C腿", 18, "有筋护壁.砼量(m³)", unit="m³", scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.砼量(m³)", header_r3="C腿"),
            _col("有筋护壁砼.D腿", "D腿", 19, "有筋护壁.砼量(m³)", unit="m³", scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.砼量(m³)", header_r3="D腿"),
            _col("有筋护壁钢筋.A腿", "A腿", 20, "有筋护壁.钢筋量(kg)", unit="kg", formula_col=True, scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.钢筋量(kg)", header_r3="A腿"),
            _col("有筋护壁钢筋.B腿", "B腿", 21, "有筋护壁.钢筋量(kg)", unit="kg", formula_col=True, scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.钢筋量(kg)", header_r3="B腿"),
            _col("有筋护壁钢筋.C腿", "C腿", 22, "有筋护壁.钢筋量(kg)", unit="kg", formula_col=True, scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.钢筋量(kg)", header_r3="C腿"),
            _col("有筋护壁钢筋.D腿", "D腿", 23, "有筋护壁.钢筋量(kg)", unit="kg", formula_col=True, scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.钢筋量(kg)", header_r3="D腿"),
            _col("有筋护壁高.A腿", "A腿", 24, "有筋护壁.高度(m)", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.高度(m)", header_r3="A腿"),
            _col("有筋护壁高.B腿", "B腿", 25, "有筋护壁.高度(m)", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.高度(m)", header_r3="B腿"),
            _col("有筋护壁高.C腿", "C腿", 26, "有筋护壁.高度(m)", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.高度(m)", header_r3="C腿"),
            _col("有筋护壁高.D腿", "D腿", 27, "有筋护壁.高度(m)", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="有筋护壁.高度(m)", header_r3="D腿"),
            # AB..AJ 排水沟 / 护坡 / 挡土墙核心列 (Col 28..36)
            _col("排水沟.长度（m）", "长度（m）", 28, "排水沟", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="排水沟", header_r3="长度（m）"),
            _col("排水沟.挖土方量(m³/m)", "挖土方量(m³/m)", 29, "排水沟", unit="m³/m", scope="foundation",
                 header_r1="基础明细表", header_r2="排水沟", header_r3="挖土方量(m³/m)"),
            _col("排水沟.本体方量(m³/m)", "本体方量(m³/m)", 30, "排水沟", unit="m³/m", scope="foundation",
                 header_r1="基础明细表", header_r2="排水沟", header_r3="本体方量(m³/m)"),
            _col("护坡.面积或方量", "长度（m）", 31, "护坡", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="护坡", header_r3="长度（m）"),
            _col("护坡.挖土方量(m³/m)", "挖土方量(m³/m)", 32, "护坡", unit="m³/m", scope="foundation",
                 header_r1="基础明细表", header_r2="护坡", header_r3="挖土方量(m³/m)"),
            _col("护坡.本体方量(m³/m)", "本体方量(m³/m)", 33, "护坡", unit="m³/m", scope="foundation",
                 header_r1="基础明细表", header_r2="护坡", header_r3="本体方量(m³/m)"),
            _col("挡土墙.规格说明", "长度（m）", 34, "挡土墙", unit="m", scope="foundation",
                 header_r1="基础明细表", header_r2="挡土墙", header_r3="长度（m）"),
            _col("挡土墙.挖土方量(m³/m)", "挖土方量(m³/m)", 35, "挡土墙", unit="m³/m", scope="foundation",
                 header_r1="基础明细表", header_r2="挡土墙", header_r3="挖土方量(m³/m)"),
            _col("挡土墙.本体方量(m³/m)", "本体方量(m³/m)", 36, "挡土墙", unit="m³/m", scope="foundation",
                 header_r1="基础明细表", header_r2="挡土墙", header_r3="本体方量(m³/m)"),
            # AK..EO 全部默认值列（Col 37..145，严格对齐 line_tizi_template.xlsx AK1:EO3）
            # AK..AL 护壁 (Col 37..38)
            _col("护壁.标号", "标号", 37, "护壁", is_default=True, scope="foundation",
                 default_value="C25", options=_FDN_CONC_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="护壁", header_r3="标号"),
            _col("护壁.最上端单边厚度（m）", "最上端单边厚度（m）", 38, "护壁", is_default=True, unit="m", scope="foundation",
                 default_value=0.15,
                 header_r1="默认值", header_r2="护壁", header_r3="最上端单边厚度（m）"),
            # AM..AN 保护帽 (Col 39..40)
            _col("保护帽.用量（m³/腿）", "用量（m³/腿）", 39, "保护帽", is_default=True, unit="m³/腿", scope="foundation",
                 default_value=0.15,
                 header_r1="默认值", header_r2="保护帽", header_r3="用量（m³/腿）"),
            _col("保护帽.标号", "标号", 40, "保护帽", is_default=True, scope="foundation",
                 default_value="C25", options=_FDN_CONC_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="保护帽", header_r3="标号"),
            # AO..AV 排水沟默认参数 (Col 41..48)
            _col("排水沟.回填方式", "回填方式", 41, "排水沟", is_default=True, scope="foundation",
                 default_value="夯填", options=_FDN_BACKFILL_OPTIONS,
                 header_r1="默认值", header_r2="排水沟", header_r3="回填方式"),
            _col("排水沟.回填土方量（m³）", "回填土方量（m³）", 42, "排水沟", is_default=True, unit="m³", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="排水沟", header_r3="回填土方量（m³）"),
            _col("排水沟.砌筑方式", "砌筑方式", 43, "排水沟", is_default=True, scope="foundation",
                 default_value="浆砌", options=_FDN_MASONRY_OPTIONS,
                 header_r1="默认值", header_r2="排水沟", header_r3="砌筑方式"),
            _col("排水沟.砼量(m³)", "砼量(m³)", 44, "排水沟", is_default=True, unit="m³", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="排水沟", header_r3="砼量(m³)"),
            _col("排水沟.标号", "标号", 45, "排水沟", is_default=True, scope="foundation",
                 default_value="C20", options=_FDN_CONC_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="排水沟", header_r3="标号"),
            _col("排水沟.砂浆规格", "砂浆规格", 46, "排水沟", is_default=True, scope="foundation",
                 default_value="M10", options=_FDN_MORTAR_OPTIONS,
                 header_r1="默认值", header_r2="排水沟", header_r3="砂浆规格"),
            _col("排水沟.钢筋量（kg）.HRB400", "钢筋量（kg）.HRB400", 47, "排水沟", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="排水沟", header_r3="钢筋量（kg）.HRB400"),
            _col("排水沟.钢筋量（kg）.HPB300", "钢筋量（kg）.HPB300", 48, "排水沟", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="排水沟", header_r3="钢筋量（kg）.HPB300"),
            # AW..AY 尖峰及施工基面 (Col 49..51)
            _col("尖峰及施工基面.挖土方量(m³)", "挖土方量(m³)", 49, "尖峰及施工基面", is_default=True, unit="m³", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="尖峰及施工基面", header_r3="挖土方量(m³)"),
            _col("尖峰及施工基面.回填方式", "回填方式", 50, "尖峰及施工基面", is_default=True, scope="foundation",
                 default_value="夯填", options=_FDN_BACKFILL_OPTIONS,
                 header_r1="默认值", header_r2="尖峰及施工基面", header_r3="回填方式"),
            _col("尖峰及施工基面.回填土方量（m³）", "回填土方量（m³）", 51, "尖峰及施工基面", is_default=True, unit="m³", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="尖峰及施工基面", header_r3="回填土方量（m³）"),
            # AZ..BF 挡土墙默认参数 (Col 52..58)
            _col("挡土墙.类型", "类型", 52, "挡土墙", is_default=True, scope="foundation",
                 default_value="斜坡形", options=_FDN_WALL_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="挡土墙", header_r3="类型"),
            _col("挡土墙.砌筑方式", "砌筑方式", 53, "挡土墙", is_default=True, scope="foundation",
                 default_value="浆砌", options=_FDN_MASONRY_OPTIONS,
                 header_r1="默认值", header_r2="挡土墙", header_r3="砌筑方式"),
            _col("挡土墙.砼量(m³)", "砼量(m³)", 54, "挡土墙", is_default=True, unit="m³", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="挡土墙", header_r3="砼量(m³)"),
            _col("挡土墙.标号", "标号", 55, "挡土墙", is_default=True, scope="foundation",
                 default_value="C20", options=_FDN_CONC_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="挡土墙", header_r3="标号"),
            _col("挡土墙.砂浆规格", "砂浆规格", 56, "挡土墙", is_default=True, scope="foundation",
                 default_value="M10", options=_FDN_MORTAR_OPTIONS,
                 header_r1="默认值", header_r2="挡土墙", header_r3="砂浆规格"),
            _col("挡土墙.钢筋量（kg）.HRB400", "钢筋量（kg）.HRB400", 57, "挡土墙", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="挡土墙", header_r3="钢筋量（kg）.HRB400"),
            _col("挡土墙.钢筋量（kg）.HPB300", "钢筋量（kg）.HPB300", 58, "挡土墙", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="挡土墙", header_r3="钢筋量（kg）.HPB300"),
            # BG..BM 护坡默认参数 (Col 59..65)
            _col("护坡.类型", "类型", 59, "护坡", is_default=True, scope="foundation",
                 default_value="斜坡形", options=_FDN_WALL_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="护坡", header_r3="类型"),
            _col("护坡.砌筑方式", "砌筑方式", 60, "护坡", is_default=True, scope="foundation",
                 default_value="浆砌", options=_FDN_MASONRY_OPTIONS,
                 header_r1="默认值", header_r2="护坡", header_r3="砌筑方式"),
            _col("护坡.砼量(m³)", "砼量(m³)", 61, "护坡", is_default=True, unit="m³", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="护坡", header_r3="砼量(m³)"),
            _col("护坡.标号", "标号", 62, "护坡", is_default=True, scope="foundation",
                 default_value="C20", options=_FDN_CONC_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="护坡", header_r3="标号"),
            _col("护坡.砂浆规格", "砂浆规格", 63, "护坡", is_default=True, scope="foundation",
                 default_value="M10", options=_FDN_MORTAR_OPTIONS,
                 header_r1="默认值", header_r2="护坡", header_r3="砂浆规格"),
            _col("护坡.钢筋量（kg）.HRB400", "钢筋量（kg）.HRB400", 64, "护坡", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="护坡", header_r3="钢筋量（kg）.HRB400"),
            _col("护坡.钢筋量（kg）.HPB300", "钢筋量（kg）.HPB300", 65, "护坡", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="护坡", header_r3="钢筋量（kg）.HPB300"),
            # BN..BP 喷射型护坡 (Col 66..68)
            _col("喷射型护坡.挂网（t）", "挂网（t）", 66, "喷射型护坡", is_default=True, unit="t", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="喷射型护坡", header_r3="挂网（t）"),
            _col("喷射型护坡.标号", "标号", 67, "喷射型护坡", is_default=True, scope="foundation",
                 default_value="C20", options=_FDN_CONC_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="喷射型护坡", header_r3="标号"),
            _col("喷射型护坡.混凝土（m³）", "混凝土（m³）", 68, "喷射型护坡", is_default=True, unit="m³", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="喷射型护坡", header_r3="混凝土（m³）"),
            # BQ..BT 防撞墩或防撞墙 (Col 69..72)
            _col("防撞墩或防撞墙.砼量(m³)", "砼量(m³)", 69, "防撞墩或防撞墙", is_default=True, unit="m³", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="防撞墩或防撞墙", header_r3="砼量(m³)"),
            _col("防撞墩或防撞墙.标号", "标号", 70, "防撞墩或防撞墙", is_default=True, scope="foundation",
                 default_value="C20", options=_FDN_CONC_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="防撞墩或防撞墙", header_r3="标号"),
            _col("防撞墩或防撞墙.钢筋量（kg）.HRB400", "钢筋量（kg）.HRB400", 71, "防撞墩或防撞墙", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="防撞墩或防撞墙", header_r3="钢筋量（kg）.HRB400"),
            _col("防撞墩或防撞墙.钢筋量（kg）.HPB300", "钢筋量（kg）.HPB300", 72, "防撞墩或防撞墙", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="防撞墩或防撞墙", header_r3="钢筋量（kg）.HPB300"),
            # BU..CK 基础垫层 (Col 73..89)
            _col("基础垫层.A腿垫层.类型", "A腿垫层.类型", 73, "基础垫层", is_default=True, scope="foundation",
                 default_value="素混凝土", options=_FDN_CUSHION_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="A腿垫层.类型"),
            _col("基础垫层.A腿垫层.标号", "A腿垫层.标号", 74, "基础垫层", is_default=True, scope="foundation",
                 default_value="C15", options=_FDN_CUSHION_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="A腿垫层.标号"),
            _col("基础垫层.A腿垫层.碎石粒径", "A腿垫层.碎石粒径", 75, "基础垫层", is_default=True, scope="foundation",
                 default_value="碎石10", options=_FDN_GRAVEL_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="A腿垫层.碎石粒径"),
            _col("基础垫层.A腿垫层.厚度(m)", "A腿垫层.厚度(m)", 76, "基础垫层", is_default=True, unit="m", scope="foundation",
                 default_value=0.1,
                 header_r1="默认值", header_r2="基础垫层", header_r3="A腿垫层.厚度(m)"),
            _col("基础垫层.B腿垫层.类型", "B腿垫层.类型", 77, "基础垫层", is_default=True, scope="foundation",
                 default_value="素混凝土", options=_FDN_CUSHION_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="B腿垫层.类型"),
            _col("基础垫层.B腿垫层.标号", "B腿垫层.标号", 78, "基础垫层", is_default=True, scope="foundation",
                 default_value="C15", options=_FDN_CUSHION_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="B腿垫层.标号"),
            _col("基础垫层.B腿垫层.碎石粒径", "B腿垫层.碎石粒径", 79, "基础垫层", is_default=True, scope="foundation",
                 default_value="碎石10", options=_FDN_GRAVEL_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="B腿垫层.碎石粒径"),
            _col("基础垫层.B腿垫层.厚度(m)", "B腿垫层.厚度(m)", 80, "基础垫层", is_default=True, unit="m", scope="foundation",
                 default_value=0.1,
                 header_r1="默认值", header_r2="基础垫层", header_r3="B腿垫层.厚度(m)"),
            _col("基础垫层.C腿垫层.类型", "C腿垫层.类型", 81, "基础垫层", is_default=True, scope="foundation",
                 default_value="素混凝土", options=_FDN_CUSHION_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="C腿垫层.类型"),
            _col("基础垫层.C腿垫层.标号", "C腿垫层.标号", 82, "基础垫层", is_default=True, scope="foundation",
                 default_value="C15", options=_FDN_CUSHION_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="C腿垫层.标号"),
            _col("基础垫层.C腿垫层.碎石粒径", "C腿垫层.碎石粒径", 83, "基础垫层", is_default=True, scope="foundation",
                 default_value="碎石10", options=_FDN_GRAVEL_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="C腿垫层.碎石粒径"),
            _col("基础垫层.C腿垫层.厚度(m)", "C腿垫层.厚度(m)", 84, "基础垫层", is_default=True, unit="m", scope="foundation",
                 default_value=0.1,
                 header_r1="默认值", header_r2="基础垫层", header_r3="C腿垫层.厚度(m)"),
            _col("基础垫层.D腿垫层.类型", "D腿垫层.类型", 85, "基础垫层", is_default=True, scope="foundation",
                 default_value="素混凝土", options=_FDN_CUSHION_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="D腿垫层.类型"),
            _col("基础垫层.D腿垫层.标号", "D腿垫层.标号", 86, "基础垫层", is_default=True, scope="foundation",
                 default_value="C15", options=_FDN_CUSHION_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="D腿垫层.标号"),
            _col("基础垫层.D腿垫层.碎石粒径", "D腿垫层.碎石粒径", 87, "基础垫层", is_default=True, scope="foundation",
                 default_value="碎石10", options=_FDN_GRAVEL_OPTIONS,
                 header_r1="默认值", header_r2="基础垫层", header_r3="D腿垫层.碎石粒径"),
            _col("基础垫层.D腿垫层.厚度(m)", "D腿垫层.厚度(m)", 88, "基础垫层", is_default=True, unit="m", scope="foundation",
                 default_value=0.1,
                 header_r1="默认值", header_r2="基础垫层", header_r3="D腿垫层.厚度(m)"),
            _col("基础垫层.单边垫层增宽(m)", "单边垫层增宽(m)", 89, "基础垫层", is_default=True, unit="m", scope="foundation",
                 default_value=0.1,
                 header_r1="默认值", header_r2="基础垫层", header_r3="单边垫层增宽(m)"),
            # CL..CO 桩基检测 (Col 90..93)
            _col("桩基检测.A腿是否声波透射", "A腿是否声波透射", 90, "桩基检测", is_default=True, scope="foundation",
                 default_value=None, options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="桩基检测", header_r3="A腿是否声波透射"),
            _col("桩基检测.B腿是否声波透射", "B腿是否声波透射", 91, "桩基检测", is_default=True, scope="foundation",
                 default_value=None, options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="桩基检测", header_r3="B腿是否声波透射"),
            _col("桩基检测.C腿是否声波透射", "C腿是否声波透射", 92, "桩基检测", is_default=True, scope="foundation",
                 default_value=None, options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="桩基检测", header_r3="C腿是否声波透射"),
            _col("桩基检测.D腿是否声波透射", "D腿是否声波透射", 93, "桩基检测", is_default=True, scope="foundation",
                 default_value=None, options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="桩基检测", header_r3="D腿是否声波透射"),
            # CP..CQ 基础参数 (Col 94..95)
            _col("基础参数.马道(个/坑)", "马道(个/坑)", 94, "基础参数", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="基础参数", header_r3="马道(个/坑)"),
            _col("基础参数.机械在垫板上作业", "机械在垫板上作业", 95, "基础参数", is_default=True, scope="foundation",
                 default_value="否", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="基础参数", header_r3="机械在垫板上作业"),
            # CR..CX 底盘安装 (Col 96..102)
            _col("底盘安装.每基坑数", "每基坑数", 96, "底盘安装", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="底盘安装", header_r3="每基坑数"),
            _col("底盘安装.长（m）", "长（m）", 97, "底盘安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="底盘安装", header_r3="长（m）"),
            _col("底盘安装.宽（m）", "宽（m）", 98, "底盘安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="底盘安装", header_r3="宽（m）"),
            _col("底盘安装.坑深（m）", "坑深（m）", 99, "底盘安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="底盘安装", header_r3="坑深（m）"),
            _col("底盘安装.是否绞结", "是否绞结", 100, "底盘安装", is_default=True, scope="foundation",
                 default_value="否", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="底盘安装", header_r3="是否绞结"),
            _col("底盘安装.每基块数", "每基块数", 101, "底盘安装", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="底盘安装", header_r3="每基块数"),
            _col("底盘安装.每块重量(kg)", "每块重量(kg)", 102, "底盘安装", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="底盘安装", header_r3="每块重量(kg)"),
            # CY..CZ 套筒安装 (Col 103..104)
            _col("套筒安装.每基根数", "每基根数", 103, "套筒安装", is_default=True, scope="foundation",
                 default_value=None, options=_FDN_SLEEVE_CNT_OPTIONS,
                 header_r1="默认值", header_r2="套筒安装", header_r3="每基根数"),
            _col("套筒安装.每根重量(kg)", "每根重量(kg)", 104, "套筒安装", is_default=True, unit="kg", scope="foundation",
                 default_value=None, options=_FDN_SLEEVE_WT_OPTIONS,
                 header_r1="默认值", header_r2="套筒安装", header_r3="每根重量(kg)"),
            # DA..DF 卡盘安装 (Col 105..110)
            _col("卡盘安装.每基坑数", "每基坑数", 105, "卡盘安装", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="卡盘安装", header_r3="每基坑数"),
            _col("卡盘安装.长(m)", "长(m)", 106, "卡盘安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="卡盘安装", header_r3="长(m)"),
            _col("卡盘安装.宽(m)", "宽(m)", 107, "卡盘安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="卡盘安装", header_r3="宽(m)"),
            _col("卡盘安装.坑深(m)", "坑深(m)", 108, "卡盘安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="卡盘安装", header_r3="坑深(m)"),
            _col("卡盘安装.每基块数", "每基块数", 109, "卡盘安装", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="卡盘安装", header_r3="每基块数"),
            _col("卡盘安装.每块重量(kg)", "每块重量(kg)", 110, "卡盘安装", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="卡盘安装", header_r3="每块重量(kg)"),
            # DG..DM 拉线盘安装 (Col 111..117)
            _col("拉线盘安装.组数", "组数", 111, "拉线盘安装", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="拉线盘安装", header_r3="组数"),
            _col("拉线盘安装.每组坑数", "每组坑数", 112, "拉线盘安装", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="拉线盘安装", header_r3="每组坑数"),
            _col("拉线盘安装.长(m)", "长(m)", 113, "拉线盘安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="拉线盘安装", header_r3="长(m)"),
            _col("拉线盘安装.宽(m)", "宽(m)", 114, "拉线盘安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="拉线盘安装", header_r3="宽(m)"),
            _col("拉线盘安装.坑深(m)", "坑深(m)", 115, "拉线盘安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="拉线盘安装", header_r3="坑深(m)"),
            _col("拉线盘安装.每组块数", "每组块数", 116, "拉线盘安装", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="拉线盘安装", header_r3="每组块数"),
            _col("拉线盘安装.每块重量(kg)", "每块重量(kg)", 117, "拉线盘安装", is_default=True, unit="kg", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="拉线盘安装", header_r3="每块重量(kg)"),
            # DN..DU 基础防护 (Col 118..125)
            _col("基础防护.每基坑数", "每基坑数", 118, "基础防护", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="基础防护", header_r3="每基坑数"),
            _col("基础防护.混凝土基础防腐.防腐材料", "混凝土基础防腐.防腐材料", 119, "基础防护", is_default=True, scope="foundation",
                 default_value="沥青", options=_FDN_ANTICORR_CONC_OPTIONS,
                 header_r1="默认值", header_r2="基础防护", header_r3="混凝土基础防腐.防腐材料"),
            _col("基础防护.混凝土基础防腐.防腐面积(m2)", "混凝土基础防腐.防腐面积(m2)", 120, "基础防护", is_default=True, unit="m2", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="基础防护", header_r3="混凝土基础防腐.防腐面积(m2)"),
            _col("基础防护.混凝土基础阴极保护.阴极保护类型", "混凝土基础阴极保护.阴极保护类型", 121, "基础防护", is_default=True, scope="foundation",
                 default_value="镁合金阳极安装", options=_FDN_CATHODIC_OPTIONS,
                 header_r1="默认值", header_r2="基础防护", header_r3="混凝土基础阴极保护.阴极保护类型"),
            _col("基础防护.混凝土基础阴极保护.阴极保护数量", "混凝土基础阴极保护.阴极保护数量", 122, "基础防护", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="基础防护", header_r3="混凝土基础阴极保护.阴极保护数量"),
            _col("基础防护.拉线棒防腐.防腐材料", "拉线棒防腐.防腐材料", 123, "基础防护", is_default=True, scope="foundation",
                 default_value="沥青清漆", options=_FDN_ANTICORR_GUY_OPTIONS,
                 header_r1="默认值", header_r2="基础防护", header_r3="拉线棒防腐.防腐材料"),
            _col("基础防护.拉线棒防腐.单根棒长", "拉线棒防腐.单根棒长", 124, "基础防护", is_default=True, scope="foundation",
                 default_value="4m以内", options=_FDN_GUY_ROD_LEN_OPTIONS,
                 header_r1="默认值", header_r2="基础防护", header_r3="拉线棒防腐.单根棒长"),
            _col("基础防护.拉线棒防腐.单坑根数", "拉线棒防腐.单坑根数", 125, "基础防护", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="基础防护", header_r3="拉线棒防腐.单坑根数"),
            # DV..EB 施工道路修筑 (Col 126..132)
            _col("施工道路修筑.长(m)", "长(m)", 126, "施工道路修筑", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="施工道路修筑", header_r3="长(m)"),
            _col("施工道路修筑.宽(m)", "宽(m)", 127, "施工道路修筑", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="施工道路修筑", header_r3="宽(m)"),
            _col("施工道路修筑.道路基层.厚度(cm)", "道路基层.厚度(cm)", 128, "施工道路修筑", is_default=True, unit="cm", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="施工道路修筑", header_r3="道路基层.厚度(cm)"),
            _col("施工道路修筑.道路基层.材料类型", "道路基层.材料类型", 129, "施工道路修筑", is_default=True, scope="foundation",
                 default_value="碎石", options=_FDN_ROAD_BASE_OPTIONS,
                 header_r1="默认值", header_r2="施工道路修筑", header_r3="道路基层.材料类型"),
            _col("施工道路修筑.道路面层.厚度(cm)", "道路面层.厚度(cm)", 130, "施工道路修筑", is_default=True, unit="cm", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="施工道路修筑", header_r3="道路面层.厚度(cm)"),
            _col("施工道路修筑.道路面层.材料类型", "道路面层.材料类型", 131, "施工道路修筑", is_default=True, scope="foundation",
                 default_value="粘土:砂", options=_FDN_ROAD_SURF_OPTIONS,
                 header_r1="默认值", header_r2="施工道路修筑", header_r3="道路面层.材料类型"),
            _col("施工道路修筑.路床整形增宽(m)", "路床整形增宽(m)", 132, "施工道路修筑", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="施工道路修筑", header_r3="路床整形增宽(m)"),
            # EC 施工平台搭设（钢板） (Col 133)
            _col("施工平台搭设（钢板）.搭设面积（m²）", "搭设面积（m²）", 133, "施工平台搭设（钢板）", is_default=True, unit="m²", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="施工平台搭设（钢板）", header_r3="搭设面积（m²）"),
            # ED..EE 打桩 (Col 134..135)
            _col("打桩.打、拔松木桩(m³)", "打、拔松木桩(m³)", 134, "打桩", is_default=True, unit="m³", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="打桩", header_r3="打、拔松木桩(m³)"),
            _col("打桩.是否拔桩", "是否拔桩", 135, "打桩", is_default=True, scope="foundation",
                 default_value="否", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="打桩", header_r3="是否拔桩"),
            # EF..EH 固沙 (Col 136..138)
            _col("固沙.长度(m)", "长度(m)", 136, "固沙", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="固沙", header_r3="长度(m)"),
            _col("固沙.宽(m)", "宽(m)", 137, "固沙", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="固沙", header_r3="宽(m)"),
            _col("固沙.固沙方式", "固沙方式", 138, "固沙", is_default=True, scope="foundation",
                 default_value="草方格", options=_FDN_SAND_FIX_OPTIONS,
                 header_r1="默认值", header_r2="固沙", header_r3="固沙方式"),
            # EI..EO 索道设施运输、安装 (Col 139..145)
            _col("索道设施运输、安装.索道站个数", "索道站个数", 139, "索道设施运输、安装", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="索道设施运输、安装", header_r3="索道站个数"),
            _col("索道设施运输、安装.支架材质", "支架材质", 140, "索道设施运输、安装", is_default=True, scope="foundation",
                 default_value="木支架", options=_FDN_CABLEWAY_SUPPORT_OPTIONS,
                 header_r1="默认值", header_r2="索道设施运输、安装", header_r3="支架材质"),
            _col("索道设施运输、安装.索道处数", "索道处数", 141, "索道设施运输、安装", is_default=True, scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="索道设施运输、安装", header_r3="索道处数"),
            _col("索道设施运输、安装.索道站用设施重量（t）", "索道站用设施重量（t）", 142, "索道设施运输、安装", is_default=True, unit="t", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="索道设施运输、安装", header_r3="索道站用设施重量（t）"),
            _col("索道设施运输、安装.跨度(m)", "跨度(m)", 143, "索道设施运输、安装", is_default=True, unit="m", scope="foundation",
                 default_value=0,
                 header_r1="默认值", header_r2="索道设施运输、安装", header_r3="跨度(m)"),
            _col("索道设施运输、安装.荷载", "荷载", 144, "索道设施运输、安装", is_default=True, scope="foundation",
                 default_value="1t以内", options=_FDN_CABLEWAY_LOAD_OPTIONS,
                 header_r1="默认值", header_r2="索道设施运输、安装", header_r3="荷载"),
            _col("索道设施运输、安装.索道形式", "索道形式", 145, "索道设施运输、安装", is_default=True, scope="foundation",
                 default_value="往复式", options=_FDN_CABLEWAY_FORM_OPTIONS,
                 header_r1="默认值", header_r2="索道设施运输、安装", header_r3="索道形式"),
            # 虚拟联动参考列（仅在基础库有人工参数时展示，绝不占用物理列）
            _col("基础总砼量(参考m³)", "四腿参考砼(m³)", None, "联动参考", is_default=True, unit="m³",
                 virtual=True, requires_foundation_lib=True,
                 header_r1="联动参考", header_r2="联动参考", header_r3="四腿参考砼(m³)"),
            _col("基础总钢筋(参考kg)", "四腿参考钢筋(kg)", None, "联动参考", is_default=True, unit="kg",
                 virtual=True, requires_foundation_lib=True,
                 header_r1="联动参考", header_r2="联动参考", header_r3="四腿参考钢筋(kg)"),
        ],
    },
    "基础库": {
        "name": "基础库",
        "short_title": "基础库",
        "tier": "core",
        "primary_key": "基础型号",
        "view_mode": "grid",
        "header_rows": 3,
        "data_start_row": 4,
        "default_col_start": 16,
        "fixed_rows": False,
        "manual_template_only": True,
        "dual_mode": True,
        "columns": [
            _col("所属单项工程", "所属单项工程", None, virtual=True,
                 header_r1="基础库", header_r2="所属单项工程", header_r3=""),
            # A..O 基础库核心列（Col 1..15，严格对齐 line_tizi_template.xlsx A1:O3）
            _col("基础型号", "基础型号", 1,
                 header_r1="基础库", header_r2="基础型号", header_r3=""),
            _col("基础类型", "基础类型", 2, options=_FDN_LIB_TYPE_OPTIONS,
                 header_r1="基础库", header_r2="基础类型", header_r3=""),
            _col("基础.砼量(m³)", "基础.砼量(m³),不含本体附加砼", 3, unit="m³",
                 header_r1="基础库", header_r2="基础.砼量(m³),不含本体附加砼", header_r3=""),
            _col("基础钢筋量（kg）.HRB400", "基础钢筋量（kg）.HRB400", 4, unit="kg",
                 header_r1="基础库", header_r2="基础钢筋量（kg）.HRB400", header_r3=""),
            _col("基础钢筋量（kg）.HPB300", "基础钢筋量（kg）.HPB300", 5, unit="kg",
                 header_r1="基础库", header_r2="基础钢筋量（kg）.HPB300", header_r3=""),
            _col("原状土.基础全高(m)", "基础全高(m)", 6, "原状土基础", unit="m",
                 header_r1="基础库", header_r2="原状土基础", header_r3="基础全高(m)"),
            _col("原状土.基础直径(m)", "基础直径(m)", 7, "原状土基础", unit="m",
                 header_r1="基础库", header_r2="原状土基础", header_r3="基础直径(m)"),
            _col("原状土.扩大头高度(m)", "扩大头.高度(m)", 8, "原状土基础", unit="m",
                 header_r1="基础库", header_r2="原状土基础", header_r3="扩大头.高度(m)"),
            _col("重力式.底板长(m)", "基础底板长(m)", 9, "重力式基础", unit="m",
                 header_r1="基础库", header_r2="重力式基础", header_r3="基础底板长(m)"),
            _col("重力式.底板宽(m)", "基础底板宽(m)", 10, "重力式基础", unit="m",
                 header_r1="基础库", header_r2="重力式基础", header_r3="基础底板宽(m)"),
            _col("重力式.基础深度(m)", "基础深度(m)", 11, "重力式基础", unit="m",
                 header_r1="基础库", header_r2="重力式基础", header_r3="基础深度(m)"),
            _col("重力式.立柱宽(m)", "立柱宽(m)", 12, "重力式基础", unit="m",
                 header_r1="基础库", header_r2="重力式基础", header_r3="立柱宽(m)"),
            _col("灌注桩.桩直径(m)", "桩直径(m)", 13, "灌注桩基础", unit="m",
                 header_r1="基础库", header_r2="灌注桩基础", header_r3="桩直径(m)"),
            _col("灌注桩.桩长(m)", "桩长(m)", 14, "灌注桩基础", unit="m",
                 header_r1="基础库", header_r2="灌注桩基础", header_r3="桩长(m)"),
            _col("灌注桩.挤扩支盘桩", "挤扩支盘桩", 15, "灌注桩基础", options=_FDN_YES_NO,
                 header_r1="基础库", header_r2="灌注桩基础", header_r3="挤扩支盘桩"),
            # P..AU 全部默认值列（Col 16..47，严格对齐 line_tizi_template.xlsx P1:AU3）
            _col("护板重量（kg）", "护板重量（kg）", 16, "", is_default=True, unit="kg", default_value=0,
                 header_r1="默认值", header_r2="护板重量（kg）", header_r3=""),
            _col("混凝土标号", "混凝土标号", 17, "", is_default=True, default_value="C25", options=_FDN_CONC_GRADE_OPTIONS,
                 header_r1="默认值", header_r2="混凝土标号", header_r3=""),
            _col("灌注桩基础.加灌长度(m)", "加灌长度(m)", 18, "灌注桩基础", is_default=True, unit="m", default_value=0.5,
                 header_r1="默认值", header_r2="灌注桩基础", header_r3="加灌长度(m)"),
            _col("灌注桩基础.凿桩头总量(个)", "凿桩头总量(个)", 19, "灌注桩基础", is_default=True, default_value=1,
                 header_r1="默认值", header_r2="灌注桩基础", header_r3="凿桩头总量(个)"),
            _col("混凝土装配式基础.每腿体积(m³)", "每腿体积(m³)", 20, "混凝土装配式基础", is_default=True, unit="m³", default_value=0,
                 header_r1="默认值", header_r2="混凝土装配式基础", header_r3="每腿体积(m³)"),
            _col("混凝土装配式基础.长(m)", "长(m)", 21, "混凝土装配式基础", is_default=True, unit="m", default_value=0,
                 header_r1="默认值", header_r2="混凝土装配式基础", header_r3="长(m)"),
            _col("混凝土装配式基础.宽(m)", "宽(m)", 22, "混凝土装配式基础", is_default=True, unit="m", default_value=0,
                 header_r1="默认值", header_r2="混凝土装配式基础", header_r3="宽(m)"),
            _col("混凝土装配式基础.坑深(m)", "坑深(m)", 23, "混凝土装配式基础", is_default=True, unit="m", default_value=0,
                 header_r1="默认值", header_r2="混凝土装配式基础", header_r3="坑深(m)"),
            _col("预制桩基础.桩设计全长(m)", "桩设计全长(m)", 24, "预制桩基础", is_default=True, unit="m", default_value=0,
                 header_r1="默认值", header_r2="预制桩基础", header_r3="桩设计全长(m)"),
            _col("预制桩基础.桩尖长度(m)", "桩尖长度(m)", 25, "预制桩基础", is_default=True, unit="m", default_value=0.5,
                 header_r1="默认值", header_r2="预制桩基础", header_r3="桩尖长度(m)"),
            _col("预制桩基础.截面直径(mm)", "截面直径(mm)", 26, "预制桩基础", is_default=True, unit="mm", default_value=0,
                 header_r1="默认值", header_r2="预制桩基础", header_r3="截面直径(mm)"),
            _col("预制桩基础.送桩.桩顶标高(m)", "送桩.桩顶标高(m)", 27, "预制桩基础", is_default=True, unit="m", default_value=0,
                 header_r1="默认值", header_r2="预制桩基础", header_r3="送桩.桩顶标高(m)"),
            _col("预制桩基础.接桩(个)", "接桩(个)", 28, "预制桩基础", is_default=True, default_value=0,
                 header_r1="默认值", header_r2="预制桩基础", header_r3="接桩(个)"),
            _col("预制桩基础.截桩(根)", "截桩(根)", 29, "预制桩基础", is_default=True, default_value=0,
                 header_r1="默认值", header_r2="预制桩基础", header_r3="截桩(根)"),
            _col("预制桩基础.接桩类型", "接桩类型", 30, "预制桩基础", is_default=True, default_value="焊接桩", options=_FDN_SPLICE_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="预制桩基础", header_r3="接桩类型"),
            _col("预制桩基础.按方桩计算", "按方桩计算", 31, "预制桩基础", is_default=True, default_value="是", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="预制桩基础", header_r3="按方桩计算"),
            _col("钢管桩基础.桩设计全长(m)", "桩设计全长(m)", 32, "钢管桩基础", is_default=True, unit="m", default_value=0,
                 header_r1="默认值", header_r2="钢管桩基础", header_r3="桩设计全长(m)"),
            _col("岩石锚杆基础.桩直径(mm)", "桩直径(mm)", 33, "岩石锚杆基础", is_default=True, unit="mm", default_value=0,
                 header_r1="默认值", header_r2="岩石锚杆基础", header_r3="桩直径(mm)"),
            _col("岩石锚杆基础.埋深(m)", "埋深(m)", 34, "岩石锚杆基础", is_default=True, unit="m", default_value=0,
                 header_r1="默认值", header_r2="岩石锚杆基础", header_r3="埋深(m)"),
            _col("树根桩基础(m³)", "树根桩基础(m³)", 35, "", is_default=True, unit="m³", default_value=0,
                 header_r1="默认值", header_r2="树根桩基础(m³)", header_r3=""),
            _col("商品砼", "商品砼", 36, "", is_default=True, default_value="否", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="商品砼", header_r3=""),
            _col("大体积混凝土", "大体积混凝土", 37, "", is_default=True, default_value="否", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="大体积混凝土", header_r3=""),
            _col("无筋基础", "无筋基础", 38, "", is_default=True, default_value="否", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="无筋基础", header_r3=""),
            _col("无模板基础", "无模板基础", 39, "", is_default=True, default_value="否", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="无模板基础", header_r3=""),
            _col("联梁.搭设平台", "搭设平台", 40, "联梁", is_default=True, default_value="否", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="联梁", header_r3="搭设平台"),
            _col("联梁.砼量(m³)", "联梁.砼量(m³)", 41, "联梁", is_default=True, unit="m³", default_value=0,
                 header_r1="默认值", header_r2="联梁", header_r3="联梁.砼量(m³)"),
            _col("联梁.钢筋量（kg）.HRB400", "钢筋量（kg）.HRB400", 42, "联梁", is_default=True, unit="kg", default_value=0,
                 header_r1="默认值", header_r2="联梁", header_r3="钢筋量（kg）.HRB400"),
            _col("联梁.钢筋量（kg）.HPB300", "钢筋量（kg）.HPB300", 43, "联梁", is_default=True, unit="kg", default_value=0,
                 header_r1="默认值", header_r2="联梁", header_r3="钢筋量（kg）.HPB300"),
            _col("承台.搭设平台", "搭设平台", 44, "承台", is_default=True, default_value="否", options=_FDN_YES_NO,
                 header_r1="默认值", header_r2="承台", header_r3="搭设平台"),
            _col("承台.砼量(m³)", "承台.砼量(m³)", 45, "承台", is_default=True, unit="m³", default_value=0,
                 header_r1="默认值", header_r2="承台", header_r3="承台.砼量(m³)"),
            _col("承台.钢筋量（kg）.HRB400", "钢筋量（kg）.HRB400", 46, "承台", is_default=True, unit="kg", default_value=0,
                 header_r1="默认值", header_r2="承台", header_r3="钢筋量（kg）.HRB400"),
            _col("承台.钢筋量（kg）.HPB300", "钢筋量（kg）.HPB300", 47, "承台", is_default=True, unit="kg", default_value=0,
                 header_r1="默认值", header_r2="承台", header_r3="钢筋量（kg）.HPB300"),
        ],
    },
    "串型汇总表": {
        "name": "串型汇总表",
        "short_title": "串型汇总",
        "tier": "auxiliary",
        "primary_key": "线路段名称",
        "view_mode": "grid",
        "header_rows": 3,
        "data_start_row": 4,
        "default_col_start": 13,
        "fixed_rows": False,
        "columns": [
            _col("单项工程名称", "单项工程名称", None, virtual=True,
                 header_r1="串型汇总表", header_r2="单项工程名称", header_r3=""),
            # A..L 串型汇总表核心列（Col 1..12，严格对齐 line_tizi_template.xlsx A1:L3）
            _col("线路段名称", "线路段名称", 1,
                 header_r1="串型汇总表", header_r2="线路段名称", header_r3=""),
            _col("导线悬垂串.型号", "型号", 2, "导线悬垂串",
                 header_r1="串型汇总表", header_r2="导线悬垂串", header_r3="型号"),
            _col("导线悬垂串.类型", "类型", 3, "导线悬垂串", options=_STR_SUSP_TYPE_OPTIONS,
                 header_r1="串型汇总表", header_r2="导线悬垂串", header_r3="类型"),
            _col("导线悬垂串.串数", "串数", 4, "导线悬垂串",
                 header_r1="串型汇总表", header_r2="导线悬垂串", header_r3="串数"),
            _col("导线耐张串.型号", "型号", 5, "导线耐张串",
                 header_r1="串型汇总表", header_r2="导线耐张串", header_r3="型号"),
            _col("导线耐张串.数量(组)", "数量(组)", 6, "导线耐张串",
                 header_r1="串型汇总表", header_r2="导线耐张串", header_r3="数量(组)"),
            _col("导线跳线串.型号", "型号", 7, "导线跳线串",
                 header_r1="串型汇总表", header_r2="导线跳线串", header_r3="型号"),
            _col("导线跳线串.类型", "类型", 8, "导线跳线串", options=_STR_SUSP_TYPE_OPTIONS,
                 header_r1="串型汇总表", header_r2="导线跳线串", header_r3="类型"),
            _col("导线跳线串.串数", "串数", 9, "导线跳线串",
                 header_r1="串型汇总表", header_r2="导线跳线串", header_r3="串数"),
            _col("防振锤.型号", "型号", 10, "防振锤",
                 header_r1="串型汇总表", header_r2="防振锤", header_r3="型号"),
            _col("防振锤.类型", "类型", 11, "防振锤", options=_STR_DAMPER_TYPE_OPTIONS,
                 header_r1="串型汇总表", header_r2="防振锤", header_r3="类型"),
            _col("防振锤.数量（个）", "数量（个）", 12, "防振锤",
                 header_r1="串型汇总表", header_r2="防振锤", header_r3="数量（个）"),
            # M..V 全部默认值列（Col 13..22，严格对齐 line_tizi_template.xlsx M1:V3）
            _col("悬垂线夹类型", "线夹类型", 13, "导线悬垂串", is_default=True,
                 default_value="非预绞丝线夹", options=_STR_CLAMP_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="导线悬垂串", header_r3="线夹类型"),
            _col("悬垂安装方式", "线夹安装方式", 14, "导线悬垂串", is_default=True,
                 default_value="预绞丝", options=_STR_INSTALL_MODE_OPTIONS,
                 header_r1="默认值", header_r2="导线悬垂串", header_r3="线夹安装方式"),
            _col("导线耐张串.X射线探伤（基）", "X射线探伤（基）", 15, "导线耐张串", is_default=True,
                 unit="基", default_value=0,
                 header_r1="默认值", header_r2="导线耐张串", header_r3="X射线探伤（基）"),
            _col("导线耐张串.探伤型式", "探伤型式", 16, "导线耐张串", is_default=True,
                 default_value="每基单侧探伤", options=_STR_XRAY_MODE_OPTIONS,
                 header_r1="默认值", header_r2="导线耐张串", header_r3="探伤型式"),
            _col("导线跳线串.线夹类型", "线夹类型", 17, "导线跳线串", is_default=True,
                 default_value="非预绞丝线夹", options=_STR_CLAMP_TYPE_OPTIONS,
                 header_r1="默认值", header_r2="导线跳线串", header_r3="线夹类型"),
            _col("导线跳线串.线夹安装方式", "线夹安装方式", 18, "导线跳线串", is_default=True,
                 default_value="铝包带", options=_STR_INSTALL_MODE_OPTIONS,
                 header_r1="默认值", header_r2="导线跳线串", header_r3="线夹安装方式"),
            _col("防振锤.安装方式", "安装方式", 19, "防振锤", is_default=True,
                 default_value="预绞丝", options=_STR_INSTALL_MODE_OPTIONS,
                 header_r1="默认值", header_r2="防振锤", header_r3="安装方式"),
            _col("重锤.相数", "相数", 20, "重锤", is_default=True, default_value=0,
                 header_r1="默认值", header_r2="重锤", header_r3="相数"),
            _col("重锤.每相重量(kg)", "每相重量(kg)", 21, "重锤", is_default=True, unit="kg", default_value=0,
                 header_r1="默认值", header_r2="重锤", header_r3="每相重量(kg)"),
            _col("接续管X射线探伤数量（基）", "接续管X射线探伤数量（基）", 22, "", is_default=True,
                 unit="基", default_value=0,
                 header_r1="默认值", header_r2="接续管X射线探伤数量（基）", header_r3=""),
        ],
    },
    "勘测信息一览表": {
        "name": "勘测信息一览表",
        "short_title": "勘测一览",
        "tier": "auxiliary",
        "primary_key": "杆塔号",
        "view_mode": "grid",
        "header_rows": 3,
        "data_start_row": 4,
        "default_col_start": 22,
        "fixed_rows": False,
        "columns": [
            _col("单项工程名称", "单项工程名称", None, virtual=True,
                 header_r1="土质分层一览表", header_r2="单项工程名称", header_r3=""),
            # A..U 勘测信息一览表核心列（Col 1..21，严格对齐 line_tizi_template.xlsx A1:U3）
            _col("杆塔号", "杆塔号", 1,
                 header_r1="土质分层一览表", header_r2="杆塔号", header_r3=""),
            _col("基础土质.土质类型", "土质类型", 2, "基础土质信息", options=_SURVEY_SOIL_OPTIONS,
                 header_r1="土质分层一览表", header_r2="基础土质信息", header_r3="土质类型"),
            _col("基础土质.比例（%）", "比例（%）-可研初设", 3, "基础土质信息", unit="%",
                 header_r1="土质分层一览表", header_r2="基础土质信息", header_r3="比例（%）-可研初设"),
            _col("基础土质.分层深(m)", "分层深(m)-施设", 4, "基础土质信息", unit="m",
                 header_r1="土质分层一览表", header_r2="基础土质信息", header_r3="分层深(m)-施设"),
            _col("青苗.种类", "种类", 5, "青苗",
                 header_r1="土质分层一览表", header_r2="青苗", header_r3="种类"),
            _col("青苗.占地面积（亩）", "占地面积（亩）", 6, "青苗", unit="亩",
                 header_r1="土质分层一览表", header_r2="青苗", header_r3="占地面积（亩）"),
            _col("青苗.占地类型", "占地类型", 7, "青苗", options=_SURVEY_OCCUPY_TYPE_OPTIONS,
                 header_r1="土质分层一览表", header_r2="青苗", header_r3="占地类型"),
            _col("挂果类林木.种类", "种类", 8, "挂果类林木",
                 header_r1="土质分层一览表", header_r2="挂果类林木", header_r3="种类"),
            _col("挂果类林木.类型", "类型", 9, "挂果类林木", options=_SURVEY_FRUIT_TYPE_OPTIONS,
                 header_r1="土质分层一览表", header_r2="挂果类林木", header_r3="类型"),
            _col("挂果类林木.占地面积（亩）", "占地面积（亩）", 10, "挂果类林木", unit="亩",
                 header_r1="土质分层一览表", header_r2="挂果类林木", header_r3="占地面积（亩）"),
            _col("挂果类林木.占地类型", "占地类型", 11, "挂果类林木", options=_SURVEY_OCCUPY_TYPE_OPTIONS,
                 header_r1="土质分层一览表", header_r2="挂果类林木", header_r3="占地类型"),
            _col("非挂果类林木.种类", "种类", 12, "非挂果类林木",
                 header_r1="土质分层一览表", header_r2="非挂果类林木", header_r3="种类"),
            _col("非挂果类林木.类型", "类型", 13, "非挂果类林木", options=_SURVEY_NONFRUIT_TYPE_OPTIONS,
                 header_r1="土质分层一览表", header_r2="非挂果类林木", header_r3="类型"),
            _col("非挂果类林木.占地面积（亩）", "占地面积（亩）", 14, "非挂果类林木", unit="亩",
                 header_r1="土质分层一览表", header_r2="非挂果类林木", header_r3="占地面积（亩）"),
            _col("非挂果类林木.占地类型", "占地类型", 15, "非挂果类林木", options=_SURVEY_OCCUPY_TYPE_OPTIONS,
                 header_r1="土质分层一览表", header_r2="非挂果类林木", header_r3="占地类型"),
            _col("塔基位土地性质", "塔基位土地性质", 16, options=_SURVEY_LAND_TYPE_OPTIONS,
                 header_r1="土质分层一览表", header_r2="塔基位土地性质", header_r3=""),
            _col("林地类型", "林地类型", 17, options=_SURVEY_FOREST_TYPE_OPTIONS,
                 header_r1="土质分层一览表", header_r2="林地类型", header_r3=""),
            _col("地点.州（市）", "州（市）", 18, "地点",
                 header_r1="土质分层一览表", header_r2="地点", header_r3="州（市）"),
            _col("地点.县（市、区）", "县（市、区）", 19, "地点",
                 header_r1="土质分层一览表", header_r2="地点", header_r3="县（市、区）"),
            _col("地点.镇（街道）", "镇（街道）", 20, "地点",
                 header_r1="土质分层一览表", header_r2="地点", header_r3="镇（街道）"),
            _col("地点.村（社区）", "村（社区）", 21, "地点",
                 header_r1="土质分层一览表", header_r2="地点", header_r3="村（社区）"),
            # V..AG 全部默认值列（Col 22..33，严格对齐 line_tizi_template.xlsx V1:AG3）
            _col("临时占地林地面积", "临时占地林地面积", 22, "", is_default=True,
                 header_r1="默认值", header_r2="临时占地林地面积", header_r3=""),
            _col("挖土方式", "挖土方式", 23, "", is_default=True, options=_SURVEY_DIG_MODE_OPTIONS,
                 header_r1="默认值", header_r2="挖土方式", header_r3=""),
            _col("接地土质类型", "接地土质类型", 24, "", is_default=True, options=_SURVEY_SOIL_OPTIONS,
                 header_r1="默认值", header_r2="接地土质类型", header_r3=""),
            _col("排水沟土质类型", "排水沟土质类型", 25, "", is_default=True, options=_SURVEY_SOIL_OPTIONS,
                 header_r1="默认值", header_r2="排水沟土质类型", header_r3=""),
            _col("尖峰及施工基面土质类型", "尖峰及施工基面土质类型", 26, "", is_default=True, options=_SURVEY_SOIL_OPTIONS,
                 header_r1="默认值", header_r2="尖峰及施工基面土质类型", header_r3=""),
            _col("挡土墙土质类型", "挡土墙土质类型", 27, "", is_default=True, options=_SURVEY_SOIL_OPTIONS,
                 header_r1="默认值", header_r2="挡土墙土质类型", header_r3=""),
            _col("护坡土质类型", "护坡土质类型", 28, "", is_default=True, options=_SURVEY_SOIL_OPTIONS,
                 header_r1="默认值", header_r2="护坡土质类型", header_r3=""),
            _col("湿陷性黄土", "湿陷性黄土", 29, "", is_default=True, options=_SURVEY_YES_NO,
                 header_r1="默认值", header_r2="湿陷性黄土", header_r3=""),
            _col("实际弃土距离.人运", "人运", 30, "实际弃土距离（m）", is_default=True, unit="m",
                 header_r1="默认值", header_r2="实际弃土距离（m）", header_r3="人运"),
            _col("实际弃土距离.汽运", "汽运", 31, "实际弃土距离（m）", is_default=True, unit="m",
                 header_r1="默认值", header_r2="实际弃土距离（m）", header_r3="汽运"),
            _col("实际取土距离.人运", "人运", 32, "实际取土距离（m）", is_default=True, unit="m",
                 header_r1="默认值", header_r2="实际取土距离（m）", header_r3="人运"),
            _col("实际取土距离.汽运", "汽运", 33, "实际取土距离（m）", is_default=True, unit="m",
                 header_r1="默认值", header_r2="实际取土距离（m）", header_r3="汽运"),
        ],
    },
    "结构设备材料表": {
        "name": "结构设备材料表",
        "short_title": "结构材料",
        "tier": "auxiliary",
        "primary_key": "规格",
        "view_mode": "grid",
        "header_rows": 2,
        "data_start_row": 3,
        "default_col_start": None,
        "fixed_rows": True,
        "columns": [
            _col("所属单项工程", "所属单项工程", None, virtual=True,
                 header_r1="结构材料表", header_r2="所属单项工程", header_r3=""),
            _col("材料名称", "材料名称", 1,
                 header_r1="结构材料表", header_r2="材料名称", header_r3=""),
            _col("规格", "规格", 2,
                 header_r1="结构材料表", header_r2="规格", header_r3=""),
            _col("单位", "单位", 3,
                 header_r1="结构材料表", header_r2="单位", header_r3=""),
            _col("数量（不含损耗）", "数量（不含损耗）", 4,
                 header_r1="结构材料表", header_r2="数量（不含损耗）", header_r3=""),
            _col("合同单价含税（元）", "合同单价含税（元）", 5, unit="元",
                 header_r1="结构材料表", header_r2="合同单价含税（元）", header_r3=""),
            _col("合同单价不含税（元）", "合同单价不含税（元）", 6, unit="元",
                 header_r1="结构材料表", header_r2="合同单价不含税（元）", header_r3=""),
            _col("供货方", "供货方", 7, options=_MAT_SUPPLIER_OPTIONS,
                 header_r1="结构材料表", header_r2="供货方", header_r3=""),
        ],
    },
    "电气设备材料表": {
        "name": "电气设备材料表",
        "short_title": "电气材料",
        "tier": "auxiliary",
        "primary_key": "材料名称",
        "view_mode": "grid",
        "header_rows": 2,
        "data_start_row": 3,
        "default_col_start": None,
        "fixed_rows": False,
        "columns": [
            _col("单项工程名称", "单项工程名称", None, virtual=True,
                 header_r1="电气材料表", header_r2="单项工程名称", header_r3=""),
            _col("线路段名称", "线路段名称", 1,
                 header_r1="电气材料表", header_r2="线路段名称", header_r3=""),
            _col("材料名称", "材料名称", 2,
                 header_r1="电气材料表", header_r2="材料名称", header_r3=""),
            _col("规格型号", "规格型号", 3,
                 header_r1="电气材料表", header_r2="规格型号", header_r3=""),
            _col("单位", "单位", 4, options=_MAT_UNIT_OPTIONS,
                 header_r1="电气材料表", header_r2="单位", header_r3=""),
            _col("设计用量（不含损耗）", "设计用量（不含损耗）", 5,
                 header_r1="电气材料表", header_r2="设计用量（不含损耗）", header_r3=""),
            _col("试验或备用量", "试验或备用量", 6,
                 header_r1="电气材料表", header_r2="试验或备用量", header_r3=""),
            _col("单重（kg）", "单重（kg）", 7, unit="kg",
                 header_r1="电气材料表", header_r2="单重（kg）", header_r3=""),
            _col("合同单价含税（元）", "合同单价含税（元）", 8, unit="元",
                 header_r1="电气材料表", header_r2="合同单价含税（元）", header_r3=""),
            _col("供货方", "供货方", 9, options=_MAT_SUPPLIER_OPTIONS,
                 header_r1="电气材料表", header_r2="供货方", header_r3=""),
        ],
    },
    "光缆设备材料表": {
        "name": "光缆设备材料表",
        "short_title": "光缆材料",
        "tier": "auxiliary",
        "primary_key": "材料名称",
        "view_mode": "grid",
        "header_rows": 2,
        "data_start_row": 3,
        "default_col_start": None,
        "fixed_rows": False,
        "columns": [
            _col("单项工程名称", "单项工程名称", None, virtual=True,
                 header_r1="光缆材料表", header_r2="单项工程名称", header_r3=""),
            _col("线路段名称", "线路段名称", 1,
                 header_r1="光缆材料表", header_r2="线路段名称", header_r3=""),
            _col("材料名称", "材料名称", 2,
                 header_r1="光缆材料表", header_r2="材料名称", header_r3=""),
            _col("规格型号", "规格型号", 3,
                 header_r1="光缆材料表", header_r2="规格型号", header_r3=""),
            _col("单位", "单位", 4, options=_MAT_UNIT_OPTIONS,
                 header_r1="光缆材料表", header_r2="单位", header_r3=""),
            _col("设计用量（不含损耗）", "设计用量（不含损耗）", 5,
                 header_r1="光缆材料表", header_r2="设计用量（不含损耗）", header_r3=""),
            _col("试验或备用量", "试验或备用量", 6,
                 header_r1="光缆材料表", header_r2="试验或备用量", header_r3=""),
            _col("单重（kg）", "单重（kg）", 7, unit="kg",
                 header_r1="光缆材料表", header_r2="单重（kg）", header_r3=""),
            _col("合同单价含税（元）", "合同单价含税（元）", 8, unit="元",
                 header_r1="光缆材料表", header_r2="合同单价含税（元）", header_r3=""),
            _col("供货方", "供货方", 9, options=_MAT_SUPPLIER_OPTIONS,
                 header_r1="光缆材料表", header_r2="供货方", header_r3=""),
        ],
    },
}

# 《基本信息》严格 1:1 补全母版 3 行表头元数据（R1: 基本信息/默认值，R2: 分组或 rowspan=2 独立列，R3: 叶子列标题）
for _bi_col in SHEET_SCHEMAS["基本信息"]["columns"]:
    _bi_col.setdefault("header_r1", "默认值" if _bi_col.get("is_default") else "基本信息")
    if _bi_col.get("group"):
        _bi_col.setdefault("header_r2", _bi_col["group"])
        _bi_col.setdefault("header_r3", _bi_col["label"])
    else:
        _bi_col.setdefault("header_r2", _bi_col["label"])
        _bi_col.setdefault("header_r3", "")

# 结构设备材料表固定 26 行母版骨架（R03–R28）
# 全部《基本信息》工程级合并列（含核心列与全部 scope="project" 的默认值列）
PROJECT_LEVEL_COLS = tuple(
    c["key"]
    for c in SHEET_SCHEMAS["基本信息"]["columns"]
    if c.get("scope") == "project"
)
BASIC_PROJECT_COLS = PROJECT_LEVEL_COLS
BASIC_PROJECT_EXTRA_COLS = tuple(
    k for k in PROJECT_LEVEL_COLS if k not in BASIC_PROJECT_FIELD_MAP
)

STRUCT_MATERIAL_FIXED_ROWS = [
    (3, "杆塔", "角钢（含高强钢）", "t"),
    (4, "杆塔", "角钢（不含高强钢）", "t"),
    (5, "杆塔", "钢管（含高强钢）", "t"),
    (6, "杆塔", "钢管（不含高强钢）", "t"),
    (7, "钢筋", "基础护板", "t"),
    (8, "钢筋", "基础钢筋", "t"),
    (9, "钢筋", "护壁钢筋", "t"),
    (10, "地脚螺栓", "综合", "t"),
    (11, "混凝土", "基础本体（含附加）", "m³"),
    (12, "混凝土", "基础护壁", "m³"),
    (13, "混凝土", "基础垫层", "m³"),
    (14, "混凝土", "基础保护帽", "m³"),
    (15, "排水沟", "综合", "m³"),
    (16, "护坡", "综合", "m³"),
    (17, "挡土墙", "综合", "m³"),
    (18, "防撞墩或防撞墙", "综合", "m³"),
    (19, "防坠落装置", "不锈钢钢绞线1", "m"),
    (20, "防坠落装置", "防坠器1", "个"),
    (21, "防坠落装置", "连接器1", "个"),
    (22, "防坠落装置", "张紧装置1", "套"),
    (23, "防坠落装置", "导轨2", "m"),
    (24, "防坠落装置", "防坠器2", "个"),
    (25, "防坠落装置", "转向器2", "个"),
    (26, "防坠落装置", "截止器2", "个"),
    (27, "防坠落装置", "连接器2", "个"),
    (28, "防坠落装置", "其他部件2", "个"),
]


def cell_display_status(val, prov):
    method = (prov or {}).get("method", "extract")
    st = (prov or {}).get("status", "confirmed")
    flag = (prov or {}).get("flag")
    if st == "conflict":
        return "conflict"
    if st in AI_PENDING_STATUSES:
        return "ai_pending"
    if flag == "pending" or st == "pending":
        return "pending"
    if method in ("manual", "ai_chat_rule"):
        return "manual"
    if method == "drawing_select" or (method == "ai_chat_extract" and (prov or {}).get("evidences")):
        return "drawing"
    if method == "ai_chat_extract":
        return "manual"
    if val in (None, ""):
        return "empty"
    if method in ("derive", "lookup", "interval", "constant", "multi_join_lookup", "std_lib_lookup", "price_ref", "rollup"):
        return "rule"
    return "extract"


def _review_entity(sheet, row):
    out = row.get("out") or {}
    if sheet in ("杆塔明细表", "基础明细表") and out.get("杆塔号"):
        return (out.get("线路段名称"), str(out["杆塔号"]).strip().upper())
    if sheet == "勘测信息一览表" and out.get("杆塔号"):
        return (str(out["杆塔号"]).strip().upper(), str(row.get("row_id") or ""))
    if sheet == "基础库" and out.get("基础型号"):
        return (str(out["基础型号"]).strip().upper(),)
    if sheet == "基本信息" and out.get("线路段名称"):
        return (str(out["线路段名称"]).strip(), str(out.get("冰区（mm）") or ""))
    if sheet == "结构设备材料表" and (out.get("材料名称") or out.get("规格")):
        return (str(out.get("材料名称") or "").strip(), str(out.get("规格") or "").strip())
    if sheet in ("电气设备材料表", "光缆设备材料表") and out.get("材料名称"):
        return (
            str(out.get("线路段名称") or "").strip(),
            str(out.get("材料名称") or "").strip(),
            str(out.get("规格型号") or "").strip(),
        )
    if sheet == "串型汇总表" and out.get("线路段名称"):
        return (
            str(out.get("线路段名称") or "").strip(),
            str(out.get("导线悬垂串.型号") or ""),
            str(out.get("导线耐张串.型号") or ""),
            str(out.get("导线跳线串.型号") or ""),
            str(out.get("防振锤.型号") or ""),
        )
    return None


def _review_basis(value, prov):
    return {
        "value": prov.get("machine_value", value),
        "method": prov.get("method"),
        "status": prov.get("status"),
        "unit": prov.get("unit"),
        "formula": prov.get("formula_trace"),
        "source": [prov.get(key) for key in ("source", "page", "bbox")],
        "evidence": copy.deepcopy(prov.get("evidences") or []),
        "candidates": copy.deepcopy(prov.get("conflict_candidates") or []),
    }


class ProjectTiziStore:
    """多表工作簿状态仓库，持久化在 job.json['store'] 中。"""

    def __init__(self):
        self.sheets = {}
        self.revisions = []  # 全局修订记录栈
        self.excluded_gantries = []  # 从杆塔表中剥离的变电站构架审计清单
        self.batch_history = []  # AI 对话/批量修改撤销栈（按 batch_id 精确还原）
        self.signoff_note = ""  # 人工签发/偏差放行说明
        self.revision = 0  # 状态变更版本号（供 sheet_summaries 缓存失效）
        self._summaries_cache_key = None
        self._summaries_cache_val = None
        self.reset()

    def bump_revision(self) -> int:
        self.revision = int(getattr(self, "revision", 0)) + 1
        self._summaries_cache_key = None
        self._summaries_cache_val = None
        return self.revision

    def reset(self):
        self.sheets = {}
        for name in SHEET_ORDER:
            self.sheets[name] = {
                "rows": [],
                "missing_source": "",
                "source_files": [],
                "meta": {},
            }
        self.revisions = []
        self.excluded_gantries = []
        self.batch_history = []
        self.signoff_note = ""
        self.bump_revision()

    def set_sheet(self, name: str, rows: list, *, missing_source: str = "", source_files=None, meta=None):
        if name not in SHEET_SCHEMAS:
            raise ValueError(f"未知提资表：{name}")
        old = {}
        for row in self.sheets[name]["rows"]:
            key = _review_entity(name, row)
            if key is not None:
                old.setdefault(key, []).append(row)
        new_counts = {}
        for row in rows:
            key = _review_entity(name, row)
            new_counts[key] = new_counts.get(key, 0) + 1
        for row in rows:
            key = _review_entity(name, row)
            matches = old.get(key, [])
            if len(matches) != 1 or new_counts[key] != 1:
                continue
            prior = matches[0]
            previous_values = prior.get("out") or {}
            for col, prov in (prior.get("prov") or {}).items():
                basis = prov.get("review_basis")
                if not basis or prov.get("status") != "confirmed":
                    continue
                current = (row.get("prov") or {}).get(col)
                if current is not None and basis == _review_basis(row["out"].get(col), current):
                    row["out"][col] = previous_values.get(col)
                    row["prov"][col] = copy.deepcopy(prov)
                    row["prov"][col].pop("aggregate_checks", None)

        prior_meta = dict((self.sheets.get(name) or {}).get("meta") or {})
        merged_meta = dict(meta or {})
        if prior_meta.get("_human_overrides") and "_human_overrides" not in merged_meta:
            merged_meta["_human_overrides"] = copy.deepcopy(prior_meta["_human_overrides"])
            for mk, mv in prior_meta["_human_overrides"].items():
                merged_meta[mk] = copy.deepcopy(mv)

        self.sheets[name] = {
            "rows": rows,
            "missing_source": missing_source or "",
            "source_files": list(source_files or []),
            "meta": merged_meta,
        }
        self.bump_revision()

    def get_sheet(self, name: str) -> dict:
        if name not in self.sheets:
            raise ValueError(f"未知提资表：{name}")
        return self.sheets[name]

    def schema(self, name: str) -> dict:
        if name not in SHEET_SCHEMAS:
            raise ValueError(f"未知提资表：{name}")
        return SHEET_SCHEMAS[name]

    def sheet_summaries(self):
        cache_key = (
            int(getattr(self, "revision", 0)),
            len(self.revisions),
            tuple(
                (
                    s,
                    len((self.sheets.get(s) or {}).get("rows") or ()),
                    id((self.sheets.get(s) or {}).get("rows")),
                    (self.sheets.get(s) or {}).get("missing_source") or "",
                    str(((self.sheets.get(s) or {}).get("meta") or {}).get("mode") or ""),
                )
                for s in SHEET_ORDER
            ),
        )
        if getattr(self, "_summaries_cache_key", None) == cache_key and self._summaries_cache_val is not None:
            return [dict(item, source_files=list(item.get("source_files") or [])) for item in self._summaries_cache_val]

        out = []
        _sev_rank = {"conflict": 3, "ai_pending": 2, "pending": 1}
        for name in SHEET_ORDER:
            sc = SHEET_SCHEMAS[name]
            sd = self.sheets.get(name) or {"rows": [], "missing_source": "", "meta": {}}
            rows = sd.get("rows") or []
            core_cols = [c["key"] for c in sc["columns"] if not c["is_default"] and not c.get("virtual")]
            check_cols = [c["key"] for c in sc["columns"] if not c.get("virtual")]
            proj_scope_cols = (
                {c["key"] for c in sc["columns"] if not c.get("virtual") and c.get("scope") == "project"}
                if name == "基本信息"
                else set()
            )
            proj_col_worst: dict[tuple[str, str], str] = {}
            filled = pending = ai_pending = conflict = 0
            for r_idx, r in enumerate(rows):
                out_map = r.get("out") or {}
                prov_map = r.get("prov") or {}
                for col in core_cols:
                    if out_map.get(col) not in (None, ""):
                        filled += 1
                pid_key = str(r.get("project_id") or "").strip() or f"__row_{r_idx}"
                for col in check_cols:
                    v = out_map.get(col)
                    st = cell_display_status(v, prov_map.get(col))
                    if col in proj_scope_cols:
                        if st in _sev_rank:
                            pk = (pid_key, col)
                            prev_st = proj_col_worst.get(pk)
                            if prev_st is None or _sev_rank[st] > _sev_rank[prev_st]:
                                proj_col_worst[pk] = st
                        continue
                    if st == "pending":
                        pending += 1
                    elif st == "ai_pending":
                        pending += 1
                        ai_pending += 1
                    elif st == "conflict":
                        conflict += 1
            for st in proj_col_worst.values():
                if st == "pending":
                    pending += 1
                elif st == "ai_pending":
                    pending += 1
                    ai_pending += 1
                elif st == "conflict":
                    conflict += 1
            total_core = len(rows) * len(core_cols)
            is_manual_only = bool(sc.get("manual_template_only"))
            is_dual_mode = bool(sc.get("dual_mode"))
            sd_meta = sd.get("meta") if isinstance(sd.get("meta"), dict) else {}
            sheet_mode = str(sd_meta.get("mode") or "").strip()
            if is_manual_only:
                if not sheet_mode:
                    sheet_mode = "manual_populated" if rows else "manual_template_only"
                manual_flag = not (sheet_mode == "auto_extracted" and bool(rows))
            else:
                manual_flag = False
            out.append({
                "name": name,
                "short_title": sc["short_title"],
                "tier": sc.get("tier", "core"),
                "primary_key": sc.get("primary_key", ""),
                "view_mode": sc["view_mode"],
                "rows": len(rows),
                "core_cols": len(core_cols),
                "total_cols": len(sc["columns"]),
                "filled": filled,
                "coverage": round(filled / total_core * 100, 1) if total_core else 0.0,
                "pending": pending,
                "ai_pending": ai_pending,
                "conflict": conflict,
                "missing_source": sd.get("missing_source") or "",
                "source_files": list(sd.get("source_files") or []),
                "manual_only": manual_flag,
                "template_only": manual_flag,
                "dual_mode": is_dual_mode,
                "mode": sheet_mode,
                "ready": True if is_manual_only else (bool(rows) and not sd.get("missing_source")),
            })
        self._summaries_cache_key = cache_key
        self._summaries_cache_val = [dict(item, source_files=list(item.get("source_files") or [])) for item in out]
        return out

    def get_projects_list(self) -> list:
        """返回《基本信息》有序单项工程列表（若缺失则自动从当前行集合成）。"""
        basic_sd = self.get_sheet("基本信息")
        basic_rows = basic_sd.get("rows") or []
        basic_meta = basic_sd.setdefault("meta", {})
        projs = basic_meta.get("projects")
        if basic_rows and (not isinstance(projs, dict) or not projs):
            self.sync_project_metadata_and_links()
            projs = basic_meta.get("projects")
        if not isinstance(projs, dict):
            return []
        return [copy.deepcopy(v) for v in projs.values() if isinstance(v, dict)]

    def sync_project_metadata_and_links(self) -> dict:
        """规范化《基本信息》meta['projects']、动态计算平地*(%)，并将单项工程主外键贯通至全部下游工作表。"""
        basic_sd = self.get_sheet("基本信息")
        basic_rows = basic_sd.get("rows") or []
        basic_meta = basic_sd.setdefault("meta", {})
        existing_projects = basic_meta.get("projects") if isinstance(basic_meta.get("projects"), dict) else {}
        legacy_global_tb = basic_meta.get("terrain_blocks") if isinstance(basic_meta.get("terrain_blocks"), dict) else {}
        legacy_gen = basic_meta.get("generator_transfer") if isinstance(basic_meta.get("generator_transfer"), dict) else None

        existing_ids = set(existing_projects.keys())
        for r in basic_rows:
            if r.get("project_id"):
                existing_ids.add(str(r["project_id"]).strip())
        next_num = _next_project_num(existing_ids)

        existing_by_name = {}
        for ep_id, ep_val in existing_projects.items():
            if isinstance(ep_val, dict):
                ep_name = str(ep_val.get("project_name") or "").strip()
                if ep_name and ep_name not in existing_by_name:
                    existing_by_name[ep_name] = ep_id

        groups = {}
        name_to_pid = {}
        for idx, r in enumerate(basic_rows):
            out = r.setdefault("out", {})
            raw_pid = str(r.get("project_id") or "").strip()
            if raw_pid:
                pid = raw_pid
            elif r.get("sub_project_idx") is not None:
                pid = f"proj_{r['sub_project_idx']}"
            else:
                pname = str(r.get("sub_project") or out.get("单项工程名称") or "").strip()
                if pname and pname in name_to_pid:
                    pid = name_to_pid[pname]
                elif pname and pname in existing_by_name:
                    pid = existing_by_name[pname]
                else:
                    pid = f"proj_{next_num}"
                    next_num += 1
                if pname:
                    name_to_pid[pname] = pid
            r["project_id"] = pid
            groups.setdefault(pid, []).append(idx)

        projects_dict = {}
        single_proj = len(groups) == 1
        for order_idx, (pid, r_indices) in enumerate(groups.items(), 1):
            prev = copy.deepcopy(existing_projects.get(pid)) if isinstance(existing_projects.get(pid), dict) else {}
            sub_idx = None
            for i in r_indices:
                if basic_rows[i].get("sub_project_idx") is not None:
                    sub_idx = basic_rows[i]["sub_project_idx"]
                    break
            if sub_idx is None:
                sub_idx = prev.get("sub_project_idx") if prev.get("sub_project_idx") is not None else order_idx
            for i in r_indices:
                basic_rows[i]["sub_project_idx"] = sub_idx

            proj_fields = {}
            for col_key, field_name in BASIC_PROJECT_FIELD_MAP.items():
                val = None
                for i in r_indices:
                    cand = (basic_rows[i].get("out") or {}).get(col_key)
                    if cand not in (None, ""):
                        val = cand
                        break
                if val in (None, "") and prev.get(field_name) not in (None, ""):
                    val = prev.get(field_name)
                proj_fields[field_name] = val
                if val not in (None, ""):
                    for i in r_indices:
                        row_out = basic_rows[i].setdefault("out", {})
                        if row_out.get(col_key) in (None, ""):
                            row_out[col_key] = val

            prev_defaults = prev.get("project_defaults") if isinstance(prev.get("project_defaults"), dict) else {}
            proj_defaults = {}
            for col_key in BASIC_PROJECT_EXTRA_COLS:
                val = None
                for i in r_indices:
                    cand = (basic_rows[i].get("out") or {}).get(col_key)
                    if cand not in (None, ""):
                        val = cand
                        break
                if val in (None, "") and prev_defaults.get(col_key) not in (None, ""):
                    val = prev_defaults.get(col_key)
                if val not in (None, ""):
                    proj_defaults[col_key] = val
                    for i in r_indices:
                        row_out = basic_rows[i].setdefault("out", {})
                        if row_out.get(col_key) in (None, ""):
                            row_out[col_key] = val

            row_ter_fallback = None
            for i in r_indices:
                ro = basic_rows[i].get("out") or {}
                if _has_any_terrain(ro):
                    row_ter_fallback = ro
                    break

            raw_tb = prev.get("terrain_blocks") if isinstance(prev.get("terrain_blocks"), dict) else None
            tb = _normalize_terrain_blocks(
                raw_tb,
                fallback_row=row_ter_fallback,
                legacy_global=legacy_global_tb,
                use_legacy=single_proj,
            )
            str_ter = tb.get("架线地形") or {}
            str_has_data = _has_any_terrain(str_ter)
            for i in r_indices:
                ro = basic_rows[i].setdefault("out", {})
                if raw_tb is not None or str_has_data:
                    for tc in TERRAIN_COLS:
                        ro[tc] = str_ter.get(tc)
                ro["平地（%）"] = _compute_flat_pct(ro)

            tot_len = round(
                sum(
                    float((basic_rows[i].get("out") or {}).get("线路亘长（km）"))
                    for i in r_indices
                    if _is_number((basic_rows[i].get("out") or {}).get("线路亘长（km）"))
                ),
                3,
            )
            gen_tr = _normalize_generator_transfer(prev.get("generator_transfer"))

            entry = dict(prev)
            entry.update({
                "project_id": pid,
                "sub_project_idx": sub_idx,
                "project_name": str(proj_fields.get("project_name") or "").strip(),
                "voltage_kv": str(proj_fields.get("voltage_kv") or "").strip(),
                "design_stage": str(proj_fields.get("design_stage") or "").strip(),
                "province": str(proj_fields.get("province") or "").strip(),
                "human_km": proj_fields.get("human_km"),
                "car_km": proj_fields.get("car_km"),
                "project_defaults": proj_defaults,
                "terrain_blocks": tb,
                "generator_transfer": gen_tr,
                "row_indices": list(r_indices),
                "segment_count": len(r_indices),
                "total_length_km": tot_len,
            })
            projects_dict[pid] = entry

        # 若各单项工程尚无发电机转供数据，从顶层 meta["generator_transfer"] 规范水合至对应单项工程
        any_proj_gen = any(
            bool(p["generator_transfer"].get("_edited"))
            or any(not _is_gen_item_empty(it) for it in (p["generator_transfer"].get("vehicle_items") or []))
            or any(not _is_gen_item_empty(it) for it in (p["generator_transfer"].get("diesel_items") or []))
            for p in projects_dict.values()
        )
        if not any_proj_gen and isinstance(legacy_gen, dict) and projects_dict:
            leg_v = [it for it in (legacy_gen.get("vehicle_items") or []) if not _is_gen_item_empty(it)]
            leg_d = [it for it in (legacy_gen.get("diesel_items") or []) if not _is_gen_item_empty(it)]
            if leg_v or leg_d:
                proj_infos = []
                for pid, p_ent in projects_dict.items():
                    p_rows = [basic_rows[i] for i in p_ent["row_indices"] if 0 <= i < len(basic_rows)]
                    codes = set()
                    seg_parts = [p_ent.get("project_name") or ""]
                    for pr in p_rows:
                        ro = pr.get("out") or {}
                        seg_parts.append(str(ro.get("线路段名称") or ""))
                        for c in (pr.get("circuit_codes") or pr.get("codes") or []):
                            if c:
                                codes.add(str(c).strip().upper())
                        if pr.get("seg_code"):
                            codes.add(str(pr["seg_code"]).strip().upper())
                    proj_infos.append({
                        "pid": pid,
                        "project_name": p_ent.get("project_name") or "",
                        "voltage_kv": p_ent.get("voltage_kv") or "",
                        "codes": codes,
                        "clean_name": _clean_line_match_text(p_ent.get("project_name") or ""),
                        "clean_seg": _clean_line_match_text(" ".join(seg_parts)),
                    })
                bucket_v: dict[str, list] = {}
                bucket_d: dict[str, list] = {}
                for it in leg_v:
                    t_pid = _match_gen_item_to_pid(it, proj_infos)
                    if t_pid:
                        bucket_v.setdefault(t_pid, []).append(_normalize_gen_item(it, "发电车（台班）"))
                for it in leg_d:
                    t_pid = _match_gen_item_to_pid(it, proj_infos)
                    if t_pid:
                        bucket_d.setdefault(t_pid, []).append(_normalize_gen_item(it, "柴油发电机"))
                for pid, p_ent in projects_dict.items():
                    if bucket_v.get(pid) or bucket_d.get(pid):
                        p_gen = copy.deepcopy(legacy_gen)
                        p_gen["vehicle_items"] = bucket_v.get(pid, [])[:6]
                        p_gen["diesel_items"] = bucket_d.get(pid, [])[:6]
                        p_ent["generator_transfer"] = _normalize_generator_transfer(p_gen)

        # 将各单项工程 generator_transfer 同步镜像至已物化子行 CS:CU，并聚合回写顶层 meta["generator_transfer"]
        for p_ent in projects_dict.values():
            self._mirror_project_generator_to_rows(p_ent, basic_rows)
        has_any_gen_items = any(
            bool(p["generator_transfer"].get("_edited"))
            or any(not _is_gen_item_empty(it) for it in (p["generator_transfer"].get("vehicle_items") or []))
            or any(not _is_gen_item_empty(it) for it in (p["generator_transfer"].get("diesel_items") or []))
            for p in projects_dict.values()
        )
        if legacy_gen is not None or has_any_gen_items:
            basic_meta["generator_transfer"] = _aggregate_top_generator_transfer(projects_dict, legacy_gen)

        basic_meta["projects"] = projects_dict
        if basic_rows:
            basic_meta["segments"] = len(basic_rows)
            basic_meta["sum_length_km"] = round(sum(p["total_length_km"] for p in projects_dict.values()), 3)
        agg_tb = _aggregate_top_terrain_blocks(projects_dict)
        if agg_tb:
            basic_meta["terrain_blocks"] = agg_tb

        # 构建 线路段名称 -> (project_id, project_name) 映射，并向全部下游表贯通主外键
        seg_exact = {}
        seg_base = {}
        base_conflicts = set()
        proj_name_map = {}
        for idx, r in enumerate(basic_rows):
            pid = r.get("project_id")
            if not pid or pid not in projects_dict:
                continue
            pname = projects_dict[pid]["project_name"]
            if pname:
                proj_name_map[pname] = (pid, pname)
            seg_n = str((r.get("out") or {}).get("线路段名称") or "").strip()
            if not seg_n:
                continue
            seg_exact[seg_n] = (pid, pname)
            base_n = seg_n.split("·")[0].strip()
            if base_n:
                if base_n in seg_base and seg_base[base_n][0] != pid:
                    base_conflicts.add(base_n)
                else:
                    seg_base[base_n] = (pid, pname)
        for bk in base_conflicts:
            seg_base.pop(bk, None)

        sole_proj = None
        if len(projects_dict) == 1:
            only_pid = next(iter(projects_dict.keys()))
            sole_proj = (only_pid, projects_dict[only_pid]["project_name"])

        def _resolve_seg(seg_val, current_pid=None, *, allow_sole_fallback: bool = True):
            s = str(seg_val or "").strip()
            if s:
                if s in seg_exact:
                    return seg_exact[s]
                if s in proj_name_map:
                    return proj_name_map[s]
                s_base = s.split("·")[0].strip()
                if s_base in seg_base:
                    return seg_base[s_base]
                sub_hits = {
                    pair[0]: pair
                    for key_s, pair in seg_exact.items()
                    if key_s and (key_s in s or s in key_s)
                }
                if len(sub_hits) == 1:
                    return next(iter(sub_hits.values()))
                name_hits = {
                    pair[0]: pair
                    for pn, pair in proj_name_map.items()
                    if pn and (pn in s or s in pn)
                }
                if len(name_hits) == 1:
                    return next(iter(name_hits.values()))
            if current_pid and current_pid in projects_dict:
                return (current_pid, projects_dict[current_pid]["project_name"])
            if allow_sole_fallback and sole_proj is not None:
                return sole_proj
            return (None, "")

        def _write_virtual_link(row_obj, col_key, pid, pname, *, prov_note="自动关联自《基本信息》单项工程"):
            out_m = row_obj.setdefault("out", {})
            prov_m = row_obj.setdefault("prov", {})
            out_m[col_key] = pname
            if pid:
                row_obj["project_id"] = pid
            else:
                row_obj.pop("project_id", None)
            if pname:
                prov_m[col_key] = make_prov(
                    "derive", conf=1.0, status="confirmed", machine_value=pname, note=prov_note,
                )

        # 1) 杆塔明细表（同时建立 杆塔号 -> (project_id, project_name) 索引，并按单项工程顺序稳定排序）
        tower_to_proj = {}
        tower_sd = self.get_sheet("杆塔明细表")
        tower_rows = tower_sd.get("rows") or []
        for tr in tower_rows:
            tout = tr.setdefault("out", {})
            pid, pname = _resolve_seg(tout.get("线路段名称"), current_pid=tr.get("project_id"))
            _write_virtual_link(tr, "单项工程名称", pid, pname)
            tid = str(tout.get("杆塔号") or "").strip().upper()
            if tid and pid:
                tower_to_proj[tid] = (pid, pname)

        if tower_rows and projects_dict:
            proj_order = {pid: idx for idx, pid in enumerate(projects_dict.keys())}
            fallback_order = len(proj_order)
            tower_rows.sort(key=lambda tr: proj_order.get(tr.get("project_id"), fallback_order))

        # 1b) 规范化并同步《杆塔明细表》meta["online_monitors_by_project"][pid]（兼容 legacy meta["online_monitors"] 双向同步）
        tower_meta = tower_sd.setdefault("meta", {})
        raw_mon_by_proj = tower_meta.get("online_monitors_by_project")
        raw_mon_by_proj = raw_mon_by_proj if isinstance(raw_mon_by_proj, dict) else {}
        legacy_mon = tower_meta.get("online_monitors") if isinstance(tower_meta.get("online_monitors"), dict) else None
        has_existing_proj_mon = any(
            isinstance(v, dict) and (v.get("devices") or v.get("components") or v.get("_edited"))
            for v in raw_mon_by_proj.values()
        )
        mon_by_proj: dict[str, dict] = {}
        if projects_dict:
            hydrated_devs: dict[str, list[dict]] = {}
            hydrated_comps: dict[str, list[dict]] = {}
            if not has_existing_proj_mon and legacy_mon and (legacy_mon.get("devices") or legacy_mon.get("components")):
                first_pid = next(iter(projects_dict.keys()))
                for dev in (legacy_mon.get("devices") or []):
                    if not isinstance(dev, dict) or _is_monitor_device_empty(dev):
                        continue
                    by_seg = dev.get("by_segment") if isinstance(dev.get("by_segment"), dict) else {}
                    if len(projects_dict) == 1:
                        hydrated_devs.setdefault(first_pid, []).append(copy.deepcopy(dev))
                    elif by_seg:
                        per_pid_qty: dict[str, float] = {}
                        per_pid_seg: dict[str, dict] = {}
                        for seg_k, seg_q in by_seg.items():
                            t_pid, _ = _resolve_seg(seg_k, allow_sole_fallback=False)
                            if not t_pid:
                                t_pid = first_pid
                            if _is_number(seg_q):
                                per_pid_qty[t_pid] = per_pid_qty.get(t_pid, 0) + seg_q
                                per_pid_seg.setdefault(t_pid, {})[seg_k] = seg_q
                        if not per_pid_qty:
                            hydrated_devs.setdefault(first_pid, []).append(copy.deepcopy(dev))
                        else:
                            for t_pid, pq in per_pid_qty.items():
                                d_copy = copy.deepcopy(dev)
                                d_copy["qty"] = int(pq) if float(pq) == int(pq) else round(float(pq), 4)
                                d_copy["by_segment"] = per_pid_seg.get(t_pid, {})
                                hydrated_devs.setdefault(t_pid, []).append(d_copy)
                    else:
                        hydrated_devs.setdefault(first_pid, []).append(copy.deepcopy(dev))
                for comp in (legacy_mon.get("components") or []):
                    if not isinstance(comp, dict) or _is_monitor_comp_empty(comp):
                        continue
                    by_seg = comp.get("by_segment") if isinstance(comp.get("by_segment"), dict) else {}
                    if len(projects_dict) == 1:
                        hydrated_comps.setdefault(first_pid, []).append(copy.deepcopy(comp))
                    elif by_seg:
                        per_pid_qty = {}
                        per_pid_seg = {}
                        for seg_k, seg_q in by_seg.items():
                            t_pid, _ = _resolve_seg(seg_k, allow_sole_fallback=False)
                            if not t_pid:
                                t_pid = first_pid
                            if _is_number(seg_q):
                                per_pid_qty[t_pid] = per_pid_qty.get(t_pid, 0) + seg_q
                                per_pid_seg.setdefault(t_pid, {})[seg_k] = seg_q
                        for t_pid, pq in per_pid_qty.items():
                            c_copy = copy.deepcopy(comp)
                            c_copy["qty"] = int(pq) if float(pq) == int(pq) else round(float(pq), 4)
                            c_copy["by_segment"] = per_pid_seg.get(t_pid, {})
                            hydrated_comps.setdefault(t_pid, []).append(c_copy)
                    else:
                        for t_pid in hydrated_devs.keys():
                            hydrated_comps.setdefault(t_pid, []).append(copy.deepcopy(comp))

            for pid, p_ent in projects_dict.items():
                pname = p_ent.get("project_name") or ""
                if pid in raw_mon_by_proj and isinstance(raw_mon_by_proj[pid], dict):
                    mon_by_proj[pid] = _normalize_online_monitor_block(
                        raw_mon_by_proj[pid], project_id=pid, project_name=pname,
                    )
                elif hydrated_devs.get(pid) or hydrated_comps.get(pid):
                    mon_by_proj[pid] = _normalize_online_monitor_block(
                        {
                            "devices": hydrated_devs.get(pid, []),
                            "components": hydrated_comps.get(pid, []),
                            "human_confirmed": bool((legacy_mon or {}).get("human_confirmed")),
                        },
                        project_id=pid,
                        project_name=pname,
                    )
                else:
                    mon_by_proj[pid] = _normalize_online_monitor_block(
                        {}, project_id=pid, project_name=pname,
                    )
        else:
            for pid, blk in raw_mon_by_proj.items():
                if isinstance(blk, dict):
                    mon_by_proj[pid] = _normalize_online_monitor_block(blk, project_id=str(pid))

        tower_meta["online_monitors_by_project"] = mon_by_proj
        has_any_mon = any(
            (b.get("devices") or b.get("components") or b.get("_edited"))
            for b in mon_by_proj.values()
        )
        if legacy_mon is not None or has_any_mon:
            tower_meta["online_monitors"] = _aggregate_top_online_monitors(mon_by_proj, legacy_mon)

        # 2) 基础明细表 & 勘测信息一览表（优先 线路段名称，次选 杆塔号 -> 杆塔明细表）
        for sname in ("基础明细表", "勘测信息一览表"):
            for sr in (self.get_sheet(sname).get("rows") or []):
                sout = sr.setdefault("out", {})
                pid, pname = _resolve_seg(sout.get("线路段名称"), current_pid=None, allow_sole_fallback=False)
                if not pid:
                    tid = str(sout.get("杆塔号") or "").strip().upper()
                    if tid and tid in tower_to_proj:
                        pid, pname = tower_to_proj[tid]
                if not pid:
                    pid, pname = _resolve_seg(None, current_pid=sr.get("project_id"), allow_sole_fallback=True)
                _write_virtual_link(sr, "单项工程名称", pid, pname)

        # 2b) 《基础明细表》与《勘测信息一览表》严格按 (project_id, tower_order) 与《杆塔明细表》1:1 稳定排序对齐
        if projects_dict or tower_rows:
            proj_order_f = {pid: idx for idx, pid in enumerate(projects_dict.keys())}
            fallback_proj_f = len(proj_order_f)
            tower_pos_pid_tid = {}
            tower_pos_tid = {}
            for t_idx, tr in enumerate(tower_rows):
                t_pid = tr.get("project_id")
                t_id = str((tr.get("out") or {}).get("杆塔号") or "").strip().upper()
                if t_id:
                    tower_pos_pid_tid.setdefault((t_pid, t_id), t_idx)
                    tower_pos_tid.setdefault(t_id, t_idx)
            fallback_tower_pos = len(tower_rows) + 1
            for aligned_sheet in ("基础明细表", "勘测信息一览表"):
                aligned_rows = self.get_sheet(aligned_sheet).get("rows") or []
                if aligned_rows:
                    aligned_rows.sort(
                        key=lambda fr: (
                            proj_order_f.get(fr.get("project_id"), fallback_proj_f),
                            tower_pos_pid_tid.get(
                                (fr.get("project_id"), str((fr.get("out") or {}).get("杆塔号") or "").strip().upper()),
                                tower_pos_tid.get(
                                    str((fr.get("out") or {}).get("杆塔号") or "").strip().upper(),
                                    fallback_tower_pos,
                                ),
                            ),
                        )
                    )

        # 3) 串型汇总表 / 电气设备材料表 / 光缆设备材料表（贯通外键并按基本信息单项工程顺序稳定排序）
        proj_order_s = {pid: idx for idx, pid in enumerate(projects_dict.keys())}
        fallback_proj_s = len(proj_order_s)
        for sname in ("串型汇总表", "电气设备材料表", "光缆设备材料表"):
            srows = self.get_sheet(sname).get("rows") or []
            for sr in srows:
                sout = sr.setdefault("out", {})
                pid, pname = _resolve_seg(sout.get("线路段名称"), current_pid=sr.get("project_id"))
                _write_virtual_link(sr, "单项工程名称", pid, pname)
            if srows and proj_order_s:
                srows.sort(key=lambda sr: proj_order_s.get(sr.get("project_id"), fallback_proj_s))

        # 4) 基础库：统计基础明细表各腿引用的单项工程（精确括号变体优先 + base_model 回退）
        def _norm_fdn_model(raw_m: str) -> tuple[str, str]:
            s = str(raw_m or "").strip().replace("（", "(").replace("）", ")").upper()
            b = s.split("(")[0].strip() if s else ""
            return s, b

        exact_refs = {}
        base_refs = {}
        available_models_map = {}
        for fr in (self.get_sheet("基础明细表").get("rows") or []):
            fout = fr.get("out") or {}
            f_pid = fr.get("project_id")
            f_pname = str(fout.get("单项工程名称") or "").strip()
            for leg in ("A", "B", "C", "D"):
                m_disp = str(fout.get(f"基础型号.{leg}腿") or "").strip()
                if not m_disp:
                    continue
                m_norm, m_base = _norm_fdn_model(m_disp)
                if m_norm:
                    available_models_map.setdefault(m_norm, m_disp)
                if not f_pid and not f_pname:
                    continue
                for target_map, mk in ((exact_refs, m_norm), (base_refs, m_base)):
                    if not mk:
                        continue
                    bucket = target_map.setdefault(mk, [])
                    if not any((p == f_pid and f_pid) or (n == f_pname and f_pname) for p, n in bucket):
                        bucket.append((f_pid, f_pname))

        lib_sd = self.get_sheet("基础库")
        lib_meta = lib_sd.setdefault("meta", {})
        if available_models_map:
            lib_meta["available_models"] = [available_models_map[k] for k in sorted(available_models_map.keys())]

        for lr in (lib_sd.get("rows") or []):
            lout = lr.setdefault("out", {})
            lprov = lr.setdefault("prov", {})
            m_norm, m_base = _norm_fdn_model(lout.get("基础型号"))
            if m_base:
                lr["base_model"] = m_base
            # 精确变体优先，仅无精确命中时回退至 base_model
            refs = exact_refs.get(m_norm) or base_refs.get(m_base) or []
            pids = [p for p, _ in refs if p]
            pnames = [n for _, n in refs if n]
            lr["project_ids"] = pids
            lr["project_names"] = pnames
            if len(pnames) == 1:
                owner = pnames[0]
            elif len(pnames) > 1:
                owner = f"共用 ({len(pnames)}个工程)"
            elif len(pids) == 1 and pids[0] in projects_dict:
                owner = projects_dict[pids[0]]["project_name"]
            elif len(pids) > 1:
                owner = f"共用 ({len(pids)}个工程)"
            else:
                owner = ""
            lout["所属单项工程"] = owner
            if len(pids) == 1:
                lr["project_id"] = pids[0]
            else:
                lr.pop("project_id", None)
            if owner:
                lprov["所属单项工程"] = make_prov(
                    "derive", conf=1.0, status="confirmed", machine_value=owner,
                    note="自动统计自《基础明细表》各塔腿引用关系（精确变体优先）",
                )

        # 5) 结构设备材料表：多单项工程为“全工程汇总”，单工程为该单项工程名
        ordered_projs = list(projects_dict.values())
        all_pids = [p["project_id"] for p in ordered_projs]
        all_names = [p["project_name"] for p in ordered_projs if p.get("project_name")]
        struct_owner = "全工程汇总" if len(ordered_projs) > 1 else (all_names[0] if all_names else "")
        for sr in (self.get_sheet("结构设备材料表").get("rows") or []):
            sout = sr.setdefault("out", {})
            sprov = sr.setdefault("prov", {})
            sout["所属单项工程"] = struct_owner
            sr["project_ids"] = list(all_pids)
            sr["project_names"] = list(all_names)
            if len(all_pids) == 1:
                sr["project_id"] = all_pids[0]
            else:
                sr.pop("project_id", None)
            if struct_owner:
                sprov["所属单项工程"] = make_prov(
                    "derive", conf=1.0, status="confirmed", machine_value=struct_owner,
                    note="按工程单项工程数量自动标识归属范围",
                )

        return copy.deepcopy(projects_dict)

    def compute_tower_project_stats(self) -> dict:
        """按单项工程跨全表汇总《杆塔明细表》核心统计指标（永不受分页截断影响）。"""
        basic_sd = self.get_sheet("基本信息")
        basic_rows = basic_sd.get("rows") or []
        projects_meta = (basic_sd.get("meta") or {}).get("projects")
        projects_meta = projects_meta if isinstance(projects_meta, dict) else {}

        stats: dict[str, dict] = {}
        for pid, p_ent in projects_meta.items():
            if not isinstance(p_ent, dict):
                continue
            segs = []
            for r_idx in (p_ent.get("row_indices") or []):
                if 0 <= r_idx < len(basic_rows):
                    sn = str((basic_rows[r_idx].get("out") or {}).get("线路段名称") or "").strip()
                    if sn and sn not in segs:
                        segs.append(sn)
            stats[pid] = {
                "project_id": pid,
                "project_name": str(p_ent.get("project_name") or "").strip(),
                "voltage_kv": str(p_ent.get("voltage_kv") or "").strip(),
                "tower_count": 0,
                "total_weight_t": 0.0,
                "angle_weight_t": 0.0,
                "pole_weight_t": 0.0,
                "bolt_kg": 0.0,
                "ground_weight_t": 0.0,
                "crossing_count": 0,
                "pending_count": 0,
                "conflict_count": 0,
                "segments": segs,
            }

        tower_cols = [c["key"] for c in SHEET_SCHEMAS["杆塔明细表"]["columns"] if not c.get("virtual")]
        tower_rows = (self.get_sheet("杆塔明细表") or {}).get("rows") or []
        for r in tower_rows:
            out = r.get("out") or {}
            prov = r.get("prov") or {}
            pid = str(r.get("project_id") or "").strip() or "_unassigned"
            if pid not in stats:
                stats[pid] = {
                    "project_id": pid,
                    "project_name": str(out.get("单项工程名称") or ("未归属工程" if pid == "_unassigned" else pid)).strip(),
                    "voltage_kv": "",
                    "tower_count": 0,
                    "total_weight_t": 0.0,
                    "angle_weight_t": 0.0,
                    "pole_weight_t": 0.0,
                    "bolt_kg": 0.0,
                    "ground_weight_t": 0.0,
                    "crossing_count": 0,
                    "pending_count": 0,
                    "conflict_count": 0,
                    "segments": [],
                }
            st = stats[pid]
            seg_n = str(out.get("线路段名称") or "").strip()
            if seg_n and seg_n not in st["segments"]:
                st["segments"].append(seg_n)

            cnt_v = out.get("基数")
            t_qty = int(cnt_v) if _is_number(cnt_v) else 1
            st["tower_count"] += t_qty

            wt = out.get("杆塔.全重(t)")
            if _is_number(wt):
                wt_f = float(wt)
                st["total_weight_t"] += wt_f
                if out.get("杆塔类型") == "钢管杆":
                    st["pole_weight_t"] += wt_f
                else:
                    st["angle_weight_t"] += wt_f

            bolt = out.get("地脚螺栓（kg）")
            if _is_number(bolt):
                st["bolt_kg"] += float(bolt)

            gw = out.get("接地装置.常规接地镀锌接地材料重量（t）")
            if _is_number(gw):
                st["ground_weight_t"] += float(gw)

            c_items = serialize_crossing_items(r)
            if c_items:
                for ci in c_items:
                    cc = ci.get("count")
                    if _is_number(cc):
                        st["crossing_count"] += int(cc)
                    elif ci.get("obstacle") or ci.get("method"):
                        st["crossing_count"] += 1
            else:
                cc_raw = out.get("交叉跨越.跨越数量")
                if _is_number(cc_raw):
                    st["crossing_count"] += int(cc_raw)

            for ck in tower_cols:
                ds = cell_display_status(out.get(ck), prov.get(ck))
                if ds in ("pending", "ai_pending"):
                    st["pending_count"] += 1
                elif ds == "conflict":
                    st["conflict_count"] += 1

        for st in stats.values():
            st["total_weight_t"] = round(st["total_weight_t"], 3)
            st["angle_weight_t"] = round(st["angle_weight_t"], 3)
            st["pole_weight_t"] = round(st["pole_weight_t"], 3)
            st["bolt_kg"] = round(st["bolt_kg"], 2)
            st["ground_weight_t"] = round(st["ground_weight_t"], 3)
        return stats

    def compute_foundation_project_stats(self) -> dict:
        """按单项工程跨全表汇总《基础明细表》核心统计指标（永不受分页截断影响）。"""
        basic_sd = self.get_sheet("基本信息")
        basic_rows = basic_sd.get("rows") or []
        projects_meta = (basic_sd.get("meta") or {}).get("projects")
        projects_meta = projects_meta if isinstance(projects_meta, dict) else {}

        stats: dict[str, dict] = {}
        for pid, p_ent in projects_meta.items():
            if not isinstance(p_ent, dict):
                continue
            segs = []
            for r_idx in (p_ent.get("row_indices") or []):
                if 0 <= r_idx < len(basic_rows):
                    sn = str((basic_rows[r_idx].get("out") or {}).get("线路段名称") or "").strip()
                    if sn and sn not in segs:
                        segs.append(sn)
            stats[pid] = {
                "project_id": pid,
                "project_name": str(p_ent.get("project_name") or "").strip(),
                "voltage_kv": str(p_ent.get("voltage_kv") or "").strip(),
                "tower_count": 0,
                "extra_conc_m3": 0.0,
                "wall_conc_m3": 0.0,
                "wall_rebar_kg": 0.0,
                "drain_m": 0.0,
                "slope_m": 0.0,
                "retaining_m": 0.0,
                "pending_count": 0,
                "conflict_count": 0,
                "segments": segs,
            }

        fdn_cols = [c["key"] for c in SHEET_SCHEMAS["基础明细表"]["columns"] if not c.get("virtual")]
        fdn_rows = (self.get_sheet("基础明细表") or {}).get("rows") or []
        for r in fdn_rows:
            out = r.get("out") or {}
            prov = r.get("prov") or {}
            pid = str(r.get("project_id") or "").strip() or "_unassigned"
            if pid not in stats:
                stats[pid] = {
                    "project_id": pid,
                    "project_name": str(out.get("单项工程名称") or ("未归属工程" if pid == "_unassigned" else pid)).strip(),
                    "voltage_kv": "",
                    "tower_count": 0,
                    "extra_conc_m3": 0.0,
                    "wall_conc_m3": 0.0,
                    "wall_rebar_kg": 0.0,
                    "drain_m": 0.0,
                    "slope_m": 0.0,
                    "retaining_m": 0.0,
                    "pending_count": 0,
                    "conflict_count": 0,
                    "segments": [],
                }
            st = stats[pid]
            seg_n = str(out.get("线路段名称") or "").strip()
            if seg_n and seg_n not in st["segments"]:
                st["segments"].append(seg_n)

            cnt_v = out.get("基数")
            t_qty = int(cnt_v) if _is_number(cnt_v) else 1
            st["tower_count"] += t_qty

            for lg in ("A", "B", "C", "D"):
                ec = out.get(f"本体附加砼.{lg}腿")
                if _is_number(ec):
                    st["extra_conc_m3"] += float(ec)
                wc = out.get(f"有筋护壁砼.{lg}腿")
                if _is_number(wc):
                    st["wall_conc_m3"] += float(wc)
                wr = out.get(f"有筋护壁钢筋.{lg}腿")
                if _is_number(wr):
                    st["wall_rebar_kg"] += float(wr)

            dv = out.get("排水沟.长度（m）")
            if _is_number(dv):
                st["drain_m"] += float(dv)
            sv = out.get("护坡.面积或方量")
            if _is_number(sv):
                st["slope_m"] += float(sv)
            rv = out.get("挡土墙.规格说明")
            if _is_number(rv):
                st["retaining_m"] += float(rv)

            for ck in fdn_cols:
                ds = cell_display_status(out.get(ck), prov.get(ck))
                if ds in ("pending", "ai_pending"):
                    st["pending_count"] += 1
                elif ds == "conflict":
                    st["conflict_count"] += 1

        for st in stats.values():
            st["extra_conc_m3"] = round(st["extra_conc_m3"], 3)
            st["wall_conc_m3"] = round(st["wall_conc_m3"], 3)
            st["wall_rebar_kg"] = round(st["wall_rebar_kg"], 2)
            st["drain_m"] = round(st["drain_m"], 2)
            st["slope_m"] = round(st["slope_m"], 2)
            st["retaining_m"] = round(st["retaining_m"], 2)
        return stats

    def _init_project_stats_buckets(self, extra_factory) -> dict[str, dict]:
        basic_sd = self.get_sheet("基本信息")
        basic_rows = basic_sd.get("rows") or []
        projects_meta = (basic_sd.get("meta") or {}).get("projects")
        projects_meta = projects_meta if isinstance(projects_meta, dict) else {}
        stats: dict[str, dict] = {}
        for pid, p_ent in projects_meta.items():
            if not isinstance(p_ent, dict):
                continue
            segs = []
            for r_idx in (p_ent.get("row_indices") or []):
                if 0 <= r_idx < len(basic_rows):
                    sn = str((basic_rows[r_idx].get("out") or {}).get("线路段名称") or "").strip()
                    if sn and sn not in segs:
                        segs.append(sn)
            bucket = {
                "project_id": pid,
                "project_name": str(p_ent.get("project_name") or "").strip(),
                "voltage_kv": str(p_ent.get("voltage_kv") or "").strip(),
                "row_count": 0,
                "pending_count": 0,
                "conflict_count": 0,
                "segments": segs,
            }
            bucket.update(extra_factory())
            stats[pid] = bucket
        return stats

    def compute_string_project_stats(self) -> dict:
        """按单项工程跨全表汇总《串型汇总表》核心统计指标（永不受分页截断影响）。"""
        def _extra():
            return {"susp_cnt": 0.0, "tens_cnt": 0.0, "jump_cnt": 0.0, "damper_cnt": 0.0}

        stats = self._init_project_stats_buckets(_extra)
        cols = [c["key"] for c in SHEET_SCHEMAS["串型汇总表"]["columns"] if not c.get("virtual")]
        rows = (self.get_sheet("串型汇总表") or {}).get("rows") or []
        for r in rows:
            out = r.get("out") or {}
            prov = r.get("prov") or {}
            pid = str(r.get("project_id") or "").strip() or "_unassigned"
            if pid not in stats:
                stats[pid] = {
                    "project_id": pid,
                    "project_name": str(out.get("单项工程名称") or ("未归属工程" if pid == "_unassigned" else pid)).strip(),
                    "voltage_kv": "",
                    "row_count": 0,
                    "pending_count": 0,
                    "conflict_count": 0,
                    "segments": [],
                    **_extra(),
                }
            st = stats[pid]
            st["row_count"] += 1
            seg_n = str(out.get("线路段名称") or "").strip()
            if seg_n and seg_n not in st["segments"]:
                st["segments"].append(seg_n)
            for col_k, stat_k in (
                ("导线悬垂串.串数", "susp_cnt"),
                ("导线耐张串.数量(组)", "tens_cnt"),
                ("导线跳线串.串数", "jump_cnt"),
                ("防振锤.数量（个）", "damper_cnt"),
            ):
                v = out.get(col_k)
                if _is_number(v):
                    st[stat_k] += float(v)
            for ck in cols:
                ds = cell_display_status(out.get(ck), prov.get(ck))
                if ds in ("pending", "ai_pending"):
                    st["pending_count"] += 1
                elif ds == "conflict":
                    st["conflict_count"] += 1
        for st in stats.values():
            for stat_k in ("susp_cnt", "tens_cnt", "jump_cnt", "damper_cnt"):
                val = round(st[stat_k], 2)
                st[stat_k] = int(val) if val == int(val) else val
        return stats

    def compute_survey_project_stats(self) -> dict:
        """按单项工程跨全表汇总《勘测信息一览表》核心统计指标（永不受分页截断影响）。"""
        stats = self._init_project_stats_buckets(lambda: {"tower_count": 0})
        cols = [c["key"] for c in SHEET_SCHEMAS["勘测信息一览表"]["columns"] if not c.get("virtual")]
        rows = (self.get_sheet("勘测信息一览表") or {}).get("rows") or []
        seen_towers: dict[str, set[str]] = {pid: set() for pid in stats}
        for r in rows:
            out = r.get("out") or {}
            prov = r.get("prov") or {}
            pid = str(r.get("project_id") or "").strip() or "_unassigned"
            if pid not in stats:
                stats[pid] = {
                    "project_id": pid,
                    "project_name": str(out.get("单项工程名称") or ("未归属工程" if pid == "_unassigned" else pid)).strip(),
                    "voltage_kv": "",
                    "row_count": 0,
                    "tower_count": 0,
                    "pending_count": 0,
                    "conflict_count": 0,
                    "segments": [],
                }
                seen_towers[pid] = set()
            st = stats[pid]
            st["row_count"] += 1
            tid = str(out.get("杆塔号") or "").strip().upper()
            if tid:
                seen_towers[pid].add(tid)
            for ck in cols:
                ds = cell_display_status(out.get(ck), prov.get(ck))
                if ds in ("pending", "ai_pending"):
                    st["pending_count"] += 1
                elif ds == "conflict":
                    st["conflict_count"] += 1
        for pid, st in stats.items():
            st["tower_count"] = len(seen_towers.get(pid) or ())
        return stats

    def compute_material_project_stats(self, sheet_name: str) -> dict:
        """按单项工程跨全表汇总《电气设备材料表》/《光缆设备材料表》核心统计指标（永不受分页截断影响）。"""
        stats = self._init_project_stats_buckets(lambda: {"design_qty_sum": 0.0})
        cols = [c["key"] for c in SHEET_SCHEMAS[sheet_name]["columns"] if not c.get("virtual")]
        rows = (self.get_sheet(sheet_name) or {}).get("rows") or []
        for r in rows:
            out = r.get("out") or {}
            prov = r.get("prov") or {}
            pid = str(r.get("project_id") or "").strip() or "_unassigned"
            if pid not in stats:
                stats[pid] = {
                    "project_id": pid,
                    "project_name": str(out.get("单项工程名称") or ("未归属工程" if pid == "_unassigned" else pid)).strip(),
                    "voltage_kv": "",
                    "row_count": 0,
                    "design_qty_sum": 0.0,
                    "pending_count": 0,
                    "conflict_count": 0,
                    "segments": [],
                }
            st = stats[pid]
            st["row_count"] += 1
            seg_n = str(out.get("线路段名称") or "").strip()
            if seg_n and seg_n not in st["segments"]:
                st["segments"].append(seg_n)
            dq = out.get("设计用量（不含损耗）")
            if _is_number(dq):
                st["design_qty_sum"] += float(dq)
            for ck in cols:
                ds = cell_display_status(out.get(ck), prov.get(ck))
                if ds in ("pending", "ai_pending"):
                    st["pending_count"] += 1
                elif ds == "conflict":
                    st["conflict_count"] += 1
        for st in stats.values():
            st["design_qty_sum"] = round(st["design_qty_sum"], 3)
        return stats

    def compute_sheet_project_stats(self, sheet_name: str) -> dict | None:
        """统一分派各单项工程分组表的全量服务端统计。"""
        if sheet_name == "杆塔明细表":
            return self.compute_tower_project_stats()
        if sheet_name == "基础明细表":
            return self.compute_foundation_project_stats()
        if sheet_name == "串型汇总表":
            return self.compute_string_project_stats()
        if sheet_name == "勘测信息一览表":
            return self.compute_survey_project_stats()
        if sheet_name in ("电气设备材料表", "光缆设备材料表"):
            return self.compute_material_project_stats(sheet_name)
        return None

    def _edit_tower_monitor_cell(
        self,
        row_idx: int,
        col_key: str,
        value,
        *,
        slot_idx=None,
        project_id: str = None,
        flag=None,
        evidence=None,
        action: str = "edit",
    ):
        sd = self.get_sheet("杆塔明细表")
        rows = sd["rows"]
        meta = sd.setdefault("meta", {})
        basic_projects = (self.get_sheet("基本信息").get("meta") or {}).get("projects")
        basic_projects = basic_projects if isinstance(basic_projects, dict) else {}
        if basic_projects and not isinstance(meta.get("online_monitors_by_project"), dict):
            self.sync_project_metadata_and_links()

        by_proj = meta.setdefault("online_monitors_by_project", {})
        pid = str(project_id or "").strip()
        if not pid and 0 <= row_idx < len(rows):
            pid = str(rows[row_idx].get("project_id") or "").strip()
        if not pid and basic_projects:
            pid = next(iter(basic_projects.keys()))
        if not pid:
            pid = "proj_1"

        proj_tower_indices = [i for i, r in enumerate(rows) if str(r.get("project_id") or "").strip() == pid]
        if slot_idx is not None and slot_idx != "":
            try:
                slot = int(slot_idx)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"非法的在线监测槽位索引：{slot_idx}") from exc
            if slot < 0:
                raise ValueError(f"在线监测槽位索引不能为负：{slot}")
        elif row_idx in proj_tower_indices:
            slot = proj_tower_indices.index(row_idx)
        else:
            slot = 0

        pname = (
            (basic_projects.get(pid) or {}).get("project_name")
            or (by_proj.get(pid) or {}).get("project_name")
            or ""
        )
        proj_mon = _normalize_online_monitor_block(by_proj.get(pid), project_id=pid, project_name=pname)

        is_device = col_key in ("在线监测装置.装置类型", "在线监测装置.装置数量")
        is_qty = col_key in ("在线监测装置.装置数量", "在线监测装置.组件数量")
        list_key = "devices" if is_device else "components"
        field_name = (
            "device_type" if col_key == "在线监测装置.装置类型"
            else ("component_type" if col_key == "在线监测装置.安装组件类型" else "qty")
        )
        prov_key = (
            "prov_type" if col_key == "在线监测装置.装置类型"
            else ("prov_qty" if col_key == "在线监测装置.装置数量" else "prov")
        )

        items = list(proj_mon.get(list_key) or [])
        if slot < len(items):
            cur_item = copy.deepcopy(items[slot])
        else:
            if is_device:
                cur_item = {"device_type": None, "qty": None, "by_segment": {}, "from_unsplit_summary": False}
            else:
                default_comp = TOWER_MONITOR_COMPONENTS[slot] if slot < len(TOWER_MONITOR_COMPONENTS) else None
                cur_item = {"component_type": default_comp, "qty": None, "by_segment": {}}

        old_val = cur_item.get(field_name)
        if action == "confirm":
            new_val = old_val if value is None else self._coerce(value)
        elif flag == "pending":
            new_val = old_val
        else:
            new_val = self._coerce(value)

        if is_qty and new_val is not None:
            if not _is_number(new_val):
                raise ValueError(f"{col_key} 必须为数值：{value}")
            if float(new_val) < 0.0:
                raise ValueError(f"{col_key} 不能为负数：{new_val}")
        elif not is_qty and new_val is not None:
            new_val = str(new_val).strip() or None

        cur_pv = copy.deepcopy(cur_item.get(prov_key)) or make_prov("extract", machine_value=old_val)
        if action == "confirm":
            cur_pv = append_revision(cur_pv, action="confirm", old_val=old_val, new_val=new_val, note="人工确认无误")
            cur_pv["status"] = "confirmed"
            cur_pv["flag"] = None
            cur_pv["conf"] = 1.0
        elif flag == "pending":
            cur_pv = append_revision(cur_pv, action="flag_pending", old_val=old_val, new_val=old_val, note="人工标记待复核")
            cur_pv["status"] = "pending"
            cur_pv["flag"] = "pending"
        elif evidence:
            ev_obj = make_evidence(
                "图纸框选取值", evidence["path"],
                page=int(evidence["page"]) + 1,
                bbox=evidence["bbox"],
                raw_text=(evidence.get("text") or "").strip()[:120],
            )
            cur_pv = append_revision(cur_pv, action="drawing_select", old_val=old_val, new_val=new_val, note="图纸框选取值", evidence=ev_obj)
            cur_pv["method"] = "drawing_select"
            cur_pv["status"] = "confirmed"
            cur_pv["flag"] = None
            cur_pv["conf"] = 0.99
        else:
            cur_pv = append_revision(cur_pv, action="manual_edit", old_val=old_val, new_val=new_val, note=f"人工修订（原值：{old_val}）")
            cur_pv["method"] = "manual"
            cur_pv["status"] = "confirmed"
            cur_pv["flag"] = None
            cur_pv["conf"] = 1.0

        cur_item[field_name] = new_val
        cur_item[prov_key] = cur_pv
        if not is_device and (new_val is not None or action == "confirm"):
            cur_item["explicit"] = True

        empty_fn = _is_monitor_device_empty if is_device else _is_monitor_comp_empty
        if slot >= len(items):
            if not empty_fn(cur_item) or flag == "pending":
                while len(items) < slot:
                    if is_device:
                        items.append({"device_type": None, "qty": None, "by_segment": {}, "from_unsplit_summary": False})
                    else:
                        idx_pad = len(items)
                        items.append({
                            "component_type": TOWER_MONITOR_COMPONENTS[idx_pad] if idx_pad < len(TOWER_MONITOR_COMPONENTS) else None,
                            "qty": None,
                            "by_segment": {},
                        })
                items.append(cur_item)
        else:
            items[slot] = cur_item

        while items and empty_fn(items[-1]) and (items[-1].get(prov_key) or {}).get("flag") != "pending":
            items.pop()

        proj_mon[list_key] = items
        proj_mon["_edited"] = True
        if action == "confirm" or (not is_device and is_qty and new_val is not None):
            proj_mon["human_confirmed"] = True
        proj_mon = _normalize_online_monitor_block(proj_mon, project_id=pid, project_name=pname)
        proj_mon["_edited"] = True
        by_proj[pid] = proj_mon
        meta["online_monitors_by_project"] = by_proj
        meta["online_monitors"] = _aggregate_top_online_monitors(by_proj, meta.get("online_monitors"))

        cell_row_idx = proj_tower_indices[slot] if 0 <= slot < len(proj_tower_indices) else None
        rev_row = cell_row_idx if cell_row_idx is not None else (proj_tower_indices[0] if proj_tower_indices else 0)
        kind_lbl = "装置" if is_device else "组件"
        self.revisions.append({
            "sheet": "杆塔明细表",
            "row": rev_row,
            "line_no": rev_row + 1,
            "anchor": f"{(pname or pid)[:16]}·监测{kind_lbl}#{slot + 1}",
            "column": col_key,
            "old": old_val,
            "value": new_val,
            "kind": "确认" if action == "confirm" else ("标待复核" if flag == "pending" else ("图纸框选" if evidence else "改值")),
            "time": datetime.now().strftime("%H:%M:%S"),
        })
        self.revisions = self.revisions[-500:]
        return {
            "changed": True,
            "old": old_val,
            "value": new_val,
            "status": cur_pv.get("status", "confirmed"),
            "project_id": pid,
            "slot_idx": slot,
            "online_monitors": copy.deepcopy(proj_mon),
            "_cell_row_idx": cell_row_idx,
            "_prov": copy.deepcopy(cur_pv),
        }

    def manage_crossing(self, row_idx: int, op: str, crossing_idx=None, data=None) -> dict:
        """对《杆塔明细表》指定塔位执行同塔多跨越 CRUD（add / edit / delete），保持 crossing_items[0] 与 O:S 双向同步。"""
        sd = self.get_sheet("杆塔明细表")
        rows = sd["rows"]
        if not (0 <= int(row_idx) < len(rows)):
            raise ValueError(f"行号超出范围：{row_idx}")
        row_i = int(row_idx)
        r = rows[row_i]
        out_map = r.setdefault("out", {})
        prov_map = r.setdefault("prov", {})

        norm_op = str(op or "").strip().lower()
        if norm_op not in ("add", "edit", "delete"):
            raise ValueError(f"不支持的跨越操作：{op}（仅支持 add / edit / delete）")

        # 若 crossing_items 为空但主行 O:S 有值，先水合为首条跨越
        raw_items = r.get("crossing_items")
        if isinstance(raw_items, list) and raw_items:
            c_items = [_normalize_crossing_item(it) for it in raw_items]
        else:
            from_out = _normalize_crossing_item(out_map)
            c_items = [from_out] if _crossing_item_has_data(from_out) else []

        old_snap = copy.deepcopy(c_items)
        payload = data if isinstance(data, dict) else {}

        if norm_op == "add":
            new_item = _normalize_crossing_item(payload)
            if new_item.get("count") is None and (new_item.get("obstacle") or new_item.get("method")):
                new_item["count"] = 1
            if crossing_idx is not None and str(crossing_idx) != "":
                c_idx = max(0, min(len(c_items), int(crossing_idx)))
                c_items.insert(c_idx, new_item)
            else:
                c_items.append(new_item)
                c_idx = len(c_items) - 1
            rev_kind = "新增跨越"
        elif norm_op == "edit":
            if not c_items:
                raise ValueError("当前塔位尚无跨越记录，请先使用 add 新增")
            c_idx = 0 if (crossing_idx is None or str(crossing_idx) == "") else int(crossing_idx)
            if not (0 <= c_idx < len(c_items)):
                raise ValueError(f"跨越索引超出范围：{c_idx}（共 {len(c_items)} 条）")
            item = dict(c_items[c_idx])
            for col_key, short_key in TOWER_CROSSING_FIELDS:
                if col_key in payload or short_key in payload:
                    raw_v = payload[col_key] if col_key in payload else payload[short_key]
                    if isinstance(raw_v, str):
                        raw_v = raw_v.strip() or None
                    if short_key == "count":
                        raw_v = _coerce_crossing_count(raw_v)
                    item[short_key] = raw_v
            c_items[c_idx] = item
            rev_kind = "改值"
        else:  # delete
            if not c_items:
                raise ValueError("当前塔位无可删除的跨越记录")
            c_idx = len(c_items) - 1 if (crossing_idx is None or str(crossing_idx) == "") else int(crossing_idx)
            if not (0 <= c_idx < len(c_items)):
                raise ValueError(f"跨越索引超出范围：{c_idx}（共 {len(c_items)} 条）")
            c_items.pop(c_idx)
            rev_kind = "删除跨越"

        r["crossing_items"] = c_items

        # 保持 crossing_items[0] 与主行 out O:S 严格双向同步并保留 provenance/revisions
        first = c_items[0] if c_items else None
        for col_key, short_key in TOWER_CROSSING_FIELDS:
            old_v = out_map.get(col_key)
            new_v = first.get(short_key) if first else None
            if new_v != old_v or (norm_op in ("add", "edit", "delete") and c_idx == 0):
                cur_pv = copy.deepcopy(prov_map.get(col_key)) or make_prov("extract", machine_value=old_v)
                cur_pv = append_revision(
                    cur_pv,
                    action=f"crossing_{norm_op}",
                    old_val=old_v,
                    new_val=new_v,
                    note=f"人工{rev_kind}（跨越#{c_idx + 1}）",
                )
                cur_pv["method"] = "manual"
                cur_pv["status"] = "confirmed"
                cur_pv["flag"] = None
                cur_pv["conf"] = 1.0
                out_map[col_key] = new_v
                prov_map[col_key] = cur_pv

        self._log_rev(
            "杆塔明细表", row_i, r, "交叉跨越",
            f"{len(old_snap)}条", f"{len(c_items)}条", rev_kind,
        )
        return {
            "changed": True,
            "row": row_i,
            "op": norm_op,
            "crossing_idx": c_idx,
            "crossing_items": serialize_crossing_items(r),
            "out": copy.deepcopy(out_map),
            "prov": copy.deepcopy(prov_map),
        }

    def _edit_project_terrain_cell(
        self,
        row_idx: int,
        col_key: str,
        value,
        *,
        terrain_type: str,
        project_id: str = None,
        flag=None,
        evidence=None,
        action: str = "edit",
    ):
        sd = self.get_sheet("基本信息")
        rows = sd["rows"]
        meta = sd.setdefault("meta", {})
        if not isinstance(meta.get("projects"), dict) or not meta.get("projects"):
            self.sync_project_metadata_and_links()
        projects = meta.setdefault("projects", {})

        pid = str(project_id or "").strip()
        if not pid or pid not in projects:
            if 0 <= row_idx < len(rows):
                pid = str(rows[row_idx].get("project_id") or "").strip()
        if not pid or pid not in projects:
            raise ValueError(f"未找到目标单项工程：{project_id or row_idx}")

        proj = projects[pid]
        tb = proj.setdefault("terrain_blocks", _normalize_terrain_blocks())
        t_row = tb.setdefault(terrain_type, _empty_terrain_row())
        old_val = t_row.get(col_key)

        if action == "confirm":
            new_val = old_val if value is None else self._coerce(value)
        elif flag == "pending":
            new_val = old_val
        else:
            new_val = self._coerce(value)

        if new_val is not None:
            if not _is_number(new_val):
                raise ValueError(f"地形比例必须为数值：{value}")
            f_val = float(new_val)
            if f_val < 0.0 or f_val > 100.0:
                raise ValueError(f"地形比例必须在 0~100% 之间：{new_val}")

        t_row[col_key] = new_val
        t_prov_map = proj.setdefault("terrain_prov", {}).setdefault(terrain_type, {})
        cur_tpv = copy.deepcopy(t_prov_map.get(col_key)) or make_prov("extract", machine_value=old_val)
        if action == "confirm":
            cur_tpv = append_revision(cur_tpv, action="confirm", old_val=old_val, new_val=new_val, note="人工确认无误")
            cur_tpv["status"] = "confirmed"
            cur_tpv["flag"] = None
            cur_tpv["conf"] = 1.0
        elif flag == "pending":
            cur_tpv = append_revision(cur_tpv, action="flag_pending", old_val=old_val, new_val=old_val, note="人工标记待复核")
            cur_tpv["status"] = "pending"
            cur_tpv["flag"] = "pending"
        elif evidence:
            ev_obj = make_evidence(
                "图纸框选取值", evidence["path"],
                page=int(evidence["page"]) + 1,
                bbox=evidence["bbox"],
                raw_text=(evidence.get("text") or "").strip()[:120],
            )
            cur_tpv = append_revision(cur_tpv, action="drawing_select", old_val=old_val, new_val=new_val, note="图纸框选取值", evidence=ev_obj)
            cur_tpv["method"] = "drawing_select"
            cur_tpv["status"] = "confirmed"
            cur_tpv["flag"] = None
            cur_tpv["conf"] = 0.99
        else:
            cur_tpv = append_revision(cur_tpv, action="manual_edit", old_val=old_val, new_val=new_val, note=f"人工修订（原值：{old_val}）")
            cur_tpv["method"] = "manual"
            cur_tpv["status"] = "confirmed"
            cur_tpv["flag"] = None
            cur_tpv["conf"] = 1.0
        t_prov_map[col_key] = cur_tpv

        # 架线地形改动同步回写该单项工程所有子行，并重算平地*(%)
        if terrain_type == "架线地形":
            for i in proj.get("row_indices") or []:
                if 0 <= i < len(rows):
                    ro = rows[i].setdefault("out", {})
                    rp = rows[i].setdefault("prov", {})
                    ro[col_key] = new_val
                    rp[col_key] = copy.deepcopy(cur_tpv)
                    ro["平地（%）"] = _compute_flat_pct(ro)

        agg_tb = _aggregate_top_terrain_blocks(projects)
        if agg_tb:
            meta["terrain_blocks"] = agg_tb
        meta.setdefault("_human_overrides", {})["projects"] = copy.deepcopy(projects)

        self.revisions.append({
            "sheet": "基本信息",
            "row": row_idx if 0 <= row_idx < len(rows) else (proj.get("row_indices") or [0])[0],
            "line_no": (row_idx + 1) if 0 <= row_idx < len(rows) else 1,
            "anchor": f"{(proj.get('project_name') or pid)[:20]}·{terrain_type}",
            "column": col_key,
            "old": old_val,
            "value": new_val,
            "kind": "确认" if action == "confirm" else ("标待复核" if flag == "pending" else "改值"),
            "time": datetime.now().strftime("%H:%M:%S"),
        })
        self.revisions = self.revisions[-500:]
        return {
            "changed": True,
            "old": old_val,
            "value": new_val,
            "status": cur_tpv.get("status", "confirmed"),
            "project_id": pid,
            "terrain_type": terrain_type,
            "terrain_blocks": copy.deepcopy(tb),
            "flat_pct": _compute_flat_pct(t_row),
        }

    @staticmethod
    def _mirror_project_generator_to_rows(proj: dict, basic_rows: list) -> None:
        gt = proj.get("generator_transfer") if isinstance(proj.get("generator_transfer"), dict) else {}
        v_items = gt.get("vehicle_items") or []
        d_items = gt.get("diesel_items") or []
        r_indices = proj.get("row_indices") or []
        for slot_i, r_idx in enumerate(r_indices):
            if not (0 <= r_idx < len(basic_rows)):
                continue
            ro = basic_rows[r_idx].setdefault("out", {})
            rp = basic_rows[r_idx].setdefault("prov", {})
            if 0 <= slot_i < 6:
                item = v_items[slot_i] if slot_i < len(v_items) else None
                kind_lbl = "发电车（台班）"
            elif 6 <= slot_i < 12:
                d_i = slot_i - 6
                item = d_items[d_i] if d_i < len(d_items) else None
                kind_lbl = "柴油发电机"
            else:
                continue

            if item is not None and not _is_gen_item_empty(item):
                ro["发电机转供.类型"] = kind_lbl
                q_val = item.get("qty")
                p_val = item.get("price_wan")
                ro["发电机转供.数量"] = q_val
                ro["发电机转供.价格（万元）"] = p_val
                if isinstance(item.get("prov_qty"), dict):
                    rp["发电机转供.数量"] = copy.deepcopy(item["prov_qty"])
                elif q_val is not None and "发电机转供.数量" not in rp:
                    evs = [copy.deepcopy(item["ev"])] if isinstance(item.get("ev"), dict) else []
                    ln = str(item.get("line") or "").strip()
                    rp["发电机转供.数量"] = make_prov(
                        "extract",
                        conf=0.85,
                        status="confirmed",
                        unit="台班",
                        machine_value=q_val,
                        note=f"来自《停电及转供电报告》· {ln}" if ln else "来自《停电及转供电报告》",
                        evidences=evs,
                    )
                if isinstance(item.get("prov_price"), dict):
                    rp["发电机转供.价格（万元）"] = copy.deepcopy(item["prov_price"])
                elif p_val is not None and "发电机转供.价格（万元）" not in rp:
                    evs = [copy.deepcopy(item["ev"])] if isinstance(item.get("ev"), dict) else []
                    ln = str(item.get("line") or "").strip()
                    rp["发电机转供.价格（万元）"] = make_prov(
                        "extract",
                        conf=0.85,
                        status="confirmed",
                        unit="万元",
                        machine_value=p_val,
                        note=f"来自《停电及转供电报告》· {ln}" if ln else "来自《停电及转供电报告》",
                        evidences=evs,
                    )
            else:
                if "发电机转供.数量" in ro:
                    ro["发电机转供.数量"] = None
                if "发电机转供.价格（万元）" in ro:
                    ro["发电机转供.价格（万元）"] = None
                if item is not None:
                    if isinstance(item.get("prov_qty"), dict):
                        rp["发电机转供.数量"] = copy.deepcopy(item["prov_qty"])
                    if isinstance(item.get("prov_price"), dict):
                        rp["发电机转供.价格（万元）"] = copy.deepcopy(item["prov_price"])

    def _edit_project_generator_cell(
        self,
        row_idx: int,
        col_key: str,
        value,
        *,
        slot_idx=None,
        project_id: str = None,
        flag=None,
        evidence=None,
        action: str = "edit",
    ):
        sd = self.get_sheet("基本信息")
        rows = sd["rows"]
        meta = sd.setdefault("meta", {})
        if not isinstance(meta.get("projects"), dict) or not meta.get("projects"):
            self.sync_project_metadata_and_links()
        projects = meta.setdefault("projects", {})

        pid = str(project_id or "").strip()
        if not pid or pid not in projects:
            if 0 <= row_idx < len(rows):
                pid = str(rows[row_idx].get("project_id") or "").strip()
        if not pid or pid not in projects:
            raise ValueError(f"未找到目标单项工程：{project_id or row_idx}")

        proj = projects[pid]
        proj_row_indices = list(proj.get("row_indices") or [])
        if slot_idx is not None and slot_idx != "":
            try:
                raw_slot = int(slot_idx)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"非法的发电机转供槽位索引：{slot_idx}") from exc
        elif row_idx in proj_row_indices:
            raw_slot = proj_row_indices.index(row_idx)
        else:
            raw_slot = 0
        slot = max(0, min(11, raw_slot))

        is_vehicle = slot < 6
        list_key = "vehicle_items" if is_vehicle else "diesel_items"
        item_idx = slot if is_vehicle else (slot - 6)
        default_kind = "发电车（台班）" if is_vehicle else "柴油发电机"
        field_name = "qty" if col_key == "发电机转供.数量" else "price_wan"
        prov_key = "prov_qty" if col_key == "发电机转供.数量" else "prov_price"

        gen_tr = _normalize_generator_transfer(proj.get("generator_transfer"))
        items = list(gen_tr.get(list_key) or [])
        cur_item = copy.deepcopy(items[item_idx]) if item_idx < len(items) else {
            "kind": default_kind,
            "qty": None,
            "price_wan": None,
            "project_id": pid,
            "line": proj.get("project_name") or pid,
            "voltage_kv": proj.get("voltage_kv") or None,
        }
        old_val = cur_item.get(field_name)

        if action == "confirm":
            new_val = old_val if value is None else self._coerce(value)
        elif flag == "pending":
            new_val = old_val
        else:
            new_val = self._coerce(value)

        if new_val is not None:
            if not _is_number(new_val):
                raise ValueError(f"{col_key} 必须为数值：{value}")
            if float(new_val) < 0.0:
                raise ValueError(f"{col_key} 不能为负数：{new_val}")

        cur_pv = copy.deepcopy(cur_item.get(prov_key)) or make_prov("extract", machine_value=old_val)
        if action == "confirm":
            cur_pv = append_revision(cur_pv, action="confirm", old_val=old_val, new_val=new_val, note="人工确认无误")
            cur_pv["status"] = "confirmed"
            cur_pv["flag"] = None
            cur_pv["conf"] = 1.0
        elif flag == "pending":
            cur_pv = append_revision(cur_pv, action="flag_pending", old_val=old_val, new_val=old_val, note="人工标记待复核")
            cur_pv["status"] = "pending"
            cur_pv["flag"] = "pending"
        elif evidence:
            ev_obj = make_evidence(
                "图纸框选取值", evidence["path"],
                page=int(evidence["page"]) + 1,
                bbox=evidence["bbox"],
                raw_text=(evidence.get("text") or "").strip()[:120],
            )
            cur_pv = append_revision(cur_pv, action="drawing_select", old_val=old_val, new_val=new_val, note="图纸框选取值", evidence=ev_obj)
            cur_pv["method"] = "drawing_select"
            cur_pv["status"] = "confirmed"
            cur_pv["flag"] = None
            cur_pv["conf"] = 0.99
        else:
            cur_pv = append_revision(cur_pv, action="manual_edit", old_val=old_val, new_val=new_val, note=f"人工修订（原值：{old_val}）")
            cur_pv["method"] = "manual"
            cur_pv["status"] = "confirmed"
            cur_pv["flag"] = None
            cur_pv["conf"] = 1.0

        cur_item[field_name] = new_val
        cur_item[prov_key] = cur_pv
        cur_item.setdefault("kind", default_kind)
        cur_item.setdefault("project_id", pid)
        if not cur_item.get("line"):
            cur_item["line"] = proj.get("project_name") or pid
        if not cur_item.get("voltage_kv") and proj.get("voltage_kv"):
            cur_item["voltage_kv"] = proj.get("voltage_kv")

        if item_idx >= len(items):
            if not _is_gen_item_empty(cur_item) or flag == "pending":
                while len(items) < item_idx:
                    items.append({
                        "kind": default_kind,
                        "qty": None,
                        "price_wan": None,
                        "project_id": pid,
                        "line": proj.get("project_name") or pid,
                        "voltage_kv": proj.get("voltage_kv") or None,
                    })
                items.append(cur_item)
        else:
            items[item_idx] = cur_item

        while items and _is_gen_item_empty(items[-1]) and (
            (items[-1].get("prov_qty") or {}).get("flag") != "pending"
            and (items[-1].get("prov_price") or {}).get("flag") != "pending"
        ):
            items.pop()

        gen_tr[list_key] = items[:6]
        gen_tr["_edited"] = True
        if action == "confirm":
            gen_tr["confirmed"] = True
            gen_tr["human_confirmed"] = True
        _recalc_gen_totals(gen_tr)
        proj["generator_transfer"] = gen_tr

        # 仅在对应槽位已物化时镜像回写 seg_rows[slot]["out"]，绝不新增虚假线路类型行
        cell_row_idx = None
        if 0 <= slot < len(proj_row_indices):
            target_r_idx = proj_row_indices[slot]
            if 0 <= target_r_idx < len(rows):
                cell_row_idx = target_r_idx
                ro = rows[target_r_idx].setdefault("out", {})
                rp = rows[target_r_idx].setdefault("prov", {})
                if item_idx < len(items) and not _is_gen_item_empty(items[item_idx]):
                    ro["发电机转供.类型"] = default_kind
                    ro["发电机转供.数量"] = items[item_idx].get("qty")
                    ro["发电机转供.价格（万元）"] = items[item_idx].get("price_wan")
                    if isinstance(items[item_idx].get("prov_qty"), dict):
                        rp["发电机转供.数量"] = copy.deepcopy(items[item_idx]["prov_qty"])
                    if isinstance(items[item_idx].get("prov_price"), dict):
                        rp["发电机转供.价格（万元）"] = copy.deepcopy(items[item_idx]["prov_price"])
                else:
                    ro[col_key] = new_val
                    rp[col_key] = copy.deepcopy(cur_pv)

        # 聚合回写顶层 meta["generator_transfer"]，保障 template_writer 导出 CS4:CU15 精确一致
        meta["generator_transfer"] = _aggregate_top_generator_transfer(projects, meta.get("generator_transfer"))
        meta.setdefault("_human_overrides", {})["projects"] = copy.deepcopy(projects)
        meta["_human_overrides"]["generator_transfer"] = copy.deepcopy(meta["generator_transfer"])

        kind_label = "发电车" if is_vehicle else "柴油发电机"
        rev_row = cell_row_idx if cell_row_idx is not None else (proj_row_indices[0] if proj_row_indices else 0)
        self.revisions.append({
            "sheet": "基本信息",
            "row": rev_row,
            "line_no": rev_row + 1,
            "anchor": f"{(proj.get('project_name') or pid)[:18]}·{kind_label}#{item_idx + 1}",
            "column": col_key,
            "old": old_val,
            "value": new_val,
            "kind": "确认" if action == "confirm" else ("标待复核" if flag == "pending" else ("图纸框选" if evidence else "改值")),
            "time": datetime.now().strftime("%H:%M:%S"),
        })
        self.revisions = self.revisions[-500:]
        return {
            "changed": True,
            "old": old_val,
            "value": new_val,
            "status": cur_pv.get("status", "confirmed"),
            "project_id": pid,
            "slot_idx": slot,
            "generator_transfer": copy.deepcopy(gen_tr),
            "_cell_row_idx": cell_row_idx,
            "_prov": copy.deepcopy(cur_pv),
        }

    def edit_cell(self, sheet_name: str, row_idx: int, col_key: str, value=None,
                  *, flag=None, evidence=None, action="edit", terrain_type=None, project_id=None, slot_idx=None):
        col_s = str(col_key or "")
        if col_s.startswith("__meta__:"):
            meta_k = col_s.split(":", 1)[1]
            return self.update_meta(sheet_name, meta_k, value, action=action, project_id=project_id)
        if col_s.startswith("__terrain__:"):
            parts = col_s.split(":", 2)
            if len(parts) == 3:
                terrain_type = terrain_type or parts[1]
                col_key = parts[2]

        if sheet_name == "基本信息" and terrain_type in TERRAIN_TYPES and col_key in TERRAIN_COLS:
            return self._edit_project_terrain_cell(
                row_idx, col_key, value,
                terrain_type=terrain_type, project_id=project_id,
                flag=flag, evidence=evidence, action=action,
            )

        if sheet_name == "基本信息" and col_key in GEN_TRANSFER_COLS:
            return self._edit_project_generator_cell(
                row_idx, col_key, value,
                slot_idx=slot_idx, project_id=project_id,
                flag=flag, evidence=evidence, action=action,
            )

        if sheet_name == "杆塔明细表" and col_key in TOWER_MONITOR_COLS:
            return self._edit_tower_monitor_cell(
                row_idx, col_key, value,
                slot_idx=slot_idx, project_id=project_id,
                flag=flag, evidence=evidence, action=action,
            )

        sd = self.get_sheet(sheet_name)
        rows = sd["rows"]
        if not (0 <= row_idx < len(rows)):
            raise ValueError(f"行号超出范围：{row_idx}")
        schema_cols = {c["key"]: c for c in SHEET_SCHEMAS[sheet_name]["columns"]}
        if col_key not in schema_cols:
            raise ValueError(f"字段不存在：{sheet_name}.{col_key}")
        if schema_cols[col_key].get("virtual"):
            if sheet_name == "基本信息" and col_key == "平地（%）":
                raise ValueError("「平地*(%)」为系统按 100% - 7类地形之和自动计算的隐含余数，请直接编辑 7 类地形比例")
            if col_key in ("单项工程名称", "所属单项工程"):
                raise ValueError("该列为跨表关联只读列，请在《基本信息》表中修改单项工程名称（将自动级联同步全表）")

        r = rows[row_idx]
        out_map = r.setdefault("out", {})
        prov_map = r.setdefault("prov", {})
        old_val = out_map.get(col_key)
        cur_prov = copy.deepcopy(prov_map.get(col_key)) or make_prov("extract", machine_value=old_val)
        machine_val = cur_prov.get("machine_value", old_val)
        cur_prov.setdefault("review_basis", _review_basis(old_val, cur_prov))

        if action == "revert":
            return self.revert_cell(sheet_name, row_idx, col_key)

        result = None
        if action == "confirm":
            # 冲突安全护栏：带 require_explicit_choice 或物理合理性预警的冲突格严禁空值直接确认
            if value is None and cur_prov.get("status") == "conflict":
                needs_explicit = bool(cur_prov.get("require_explicit_choice"))
                if not needs_explicit:
                    cands = cur_prov.get("conflict_candidates") or []
                    note_txt = str(cur_prov.get("note") or "")
                    if cands and (
                        any(w in note_txt for w in _CONFLICT_SANITY_HINTS)
                        or any(
                            isinstance(c, dict)
                            and any(w in str(c.get("label") or c.get("note") or c.get("reason") or "") for w in _CONFLICT_SANITY_HINTS)
                            for c in cands
                        )
                    ):
                        needs_explicit = True
                if needs_explicit:
                    raise ValueError(
                        f"字段「{col_key}」存在冲突或物理合理性预警（当前值：{old_val}），"
                        "请明确选择候选值或手工输入正确数值，禁止直接确认"
                    )
            # 极速确认（Space）：保留当前值（或传入的候选值），状态置 confirmed
            new_val = old_val if value is None else self._coerce(value)
            out_map[col_key] = new_val
            new_prov = append_revision(
                cur_prov, action="confirm", old_val=old_val, new_val=new_val,
                note="人工确认无误",
            )
            new_prov["status"] = "confirmed"
            new_prov["flag"] = None
            new_prov["conf"] = 1.0
            new_prov.pop("require_explicit_choice", None)
            new_prov["note"] = (new_prov.get("note") or "") + (" · 已人工确认" if "已人工确认" not in (new_prov.get("note") or "") else "")
            prov_map[col_key] = new_prov
            self._log_rev(sheet_name, row_idx, r, col_key, old_val, new_val, "确认")
            result = {"changed": True, "old": old_val, "value": new_val, "status": "confirmed"}
        else:
            new_val = self._coerce(value)
            is_flag = (flag == "pending")
            if is_flag:
                new_val = old_val
                new_prov = append_revision(
                    cur_prov, action="flag_pending", old_val=old_val, new_val=old_val,
                    note="人工标记待复核",
                )
                new_prov["status"] = "pending"
                new_prov["flag"] = "pending"
                new_prov["note"] = "人工标记待复核，值未改动"
                prov_map[col_key] = new_prov
                self._log_rev(sheet_name, row_idx, r, col_key, old_val, new_val, "标待复核")
                result = {"changed": True, "old": old_val, "value": new_val, "flagged": True}
            elif evidence:
                ev_obj = make_evidence(
                    "图纸框选取值", evidence["path"],
                    page=int(evidence["page"]) + 1,
                    bbox=evidence["bbox"],
                    raw_text=(evidence.get("text") or "").strip()[:120],
                )
                new_prov = append_revision(
                    cur_prov, action="drawing_select", old_val=old_val, new_val=new_val,
                    note="图纸框选取值", evidence=ev_obj,
                )
                new_prov["method"] = "drawing_select"
                new_prov["status"] = "confirmed"
                new_prov["flag"] = None
                new_prov["conf"] = 0.99
                new_prov.pop("require_explicit_choice", None)
                new_prov["note"] = f"图纸框选取值 · {ev_obj['raw_text'][:40]}" if ev_obj["raw_text"] else "图纸框选取值"
                out_map[col_key] = new_val
                prov_map[col_key] = new_prov
                self._log_rev(sheet_name, row_idx, r, col_key, old_val, new_val, "图纸框选")
                result = {"changed": True, "old": machine_val, "value": new_val, "drawing": True}
            elif new_val == old_val and cur_prov.get("status") not in ("pending", "conflict", *AI_PENDING_STATUSES):
                return {"changed": False, "old": old_val, "value": new_val}
            else:
                new_prov = append_revision(
                    cur_prov, action="manual_edit", old_val=old_val, new_val=new_val,
                    note=f"人工修订（机器原值：{machine_val}）",
                )
                new_prov["method"] = "manual"
                new_prov["status"] = "confirmed"
                new_prov["flag"] = None
                new_prov["conf"] = 1.0
                new_prov.pop("require_explicit_choice", None)
                new_prov["note"] = f"人工修订（原值：{machine_val if machine_val not in (None, '') else '空'}）"
                out_map[col_key] = new_val
                prov_map[col_key] = new_prov
                self._log_rev(sheet_name, row_idx, r, col_key, old_val, new_val, "改值")
                result = {"changed": True, "old": machine_val, "value": new_val}

        # 《基本信息》单项工程级属性原子同步 & 单项工程改名级联贯通全表
        if sheet_name == "基本信息" and result and result.get("changed"):
            meta = sd.setdefault("meta", {})
            if not isinstance(meta.get("projects"), dict) or not r.get("project_id"):
                self.sync_project_metadata_and_links()
            pid = r.get("project_id")
            projects = meta.get("projects") or {}
            if col_key in BASIC_PROJECT_COLS and pid and pid in projects:
                cur_val = out_map.get(col_key)
                cur_pv_copy = copy.deepcopy(prov_map.get(col_key))
                for other_r in rows:
                    if other_r is r or other_r.get("project_id") != pid:
                        continue
                    other_r.setdefault("out", {})[col_key] = cur_val
                    if cur_pv_copy is not None:
                        other_r.setdefault("prov", {})[col_key] = copy.deepcopy(cur_pv_copy)
                if col_key in BASIC_PROJECT_FIELD_MAP:
                    field_name = BASIC_PROJECT_FIELD_MAP[col_key]
                    projects[pid][field_name] = (
                        str(cur_val or "").strip()
                        if field_name in ("project_name", "voltage_kv", "design_stage", "province")
                        else cur_val
                    )
                else:
                    pdefs = projects[pid].setdefault("project_defaults", {})
                    if cur_val in (None, ""):
                        pdefs.pop(col_key, None)
                    else:
                        pdefs[col_key] = cur_val
                if col_key == "单项工程名称":
                    new_pname = str(cur_val or "").strip()
                    old_pname = str(old_val or "").strip()
                    for ds_name in PROJECT_LINKED_SHEETS:
                        for sr in (self.get_sheet(ds_name).get("rows") or []):
                            so = sr.setdefault("out", {})
                            if sr.get("project_id") == pid or (old_pname and str(so.get("单项工程名称") or "").strip() == old_pname):
                                sr["project_id"] = pid
                                so["单项工程名称"] = new_pname
                self.sync_project_metadata_and_links()
            elif col_key in TERRAIN_COLS and pid and pid in projects:
                cur_val = out_map.get(col_key)
                tb = projects[pid].setdefault("terrain_blocks", _normalize_terrain_blocks())
                tb.setdefault("架线地形", _empty_terrain_row())[col_key] = cur_val
                for other_r in rows:
                    if other_r.get("project_id") == pid:
                        other_r.setdefault("out", {})[col_key] = cur_val
                        other_r["out"]["平地（%）"] = _compute_flat_pct(other_r["out"])
                agg_tb = _aggregate_top_terrain_blocks(projects)
                if agg_tb:
                    meta["terrain_blocks"] = agg_tb
            elif col_key == "线路亘长（km）":
                self.sync_project_metadata_and_links()

        # 《杆塔明细表》线路段变更级联同步 project_id/单项工程名称 及关联的基础/勘测表；跨越 O:S 双向同步 crossing_items[0]
        if sheet_name == "杆塔明细表" and result and result.get("changed"):
            if col_key == "线路段名称":
                new_seg = out_map.get("线路段名称")
                tid = str(out_map.get("杆塔号") or "").strip().upper()
                if tid:
                    for linked_sheet in ("基础明细表", "勘测信息一览表"):
                        for lr in (self.get_sheet(linked_sheet).get("rows") or []):
                            lout = lr.setdefault("out", {})
                            if str(lout.get("杆塔号") or "").strip().upper() == tid:
                                cur_lseg = lout.get("线路段名称")
                                if cur_lseg in (None, "", old_val):
                                    lout["线路段名称"] = new_seg
                self.sync_project_metadata_and_links()
                if r in rows:
                    result["_cell_row_idx"] = rows.index(r)
                    result["row"] = result["_cell_row_idx"]
                result["project_id"] = r.get("project_id") or ""
                result["project_name"] = out_map.get("单项工程名称") or ""
            elif col_key in TOWER_CROSSING_COL_SET:
                c_items = r.get("crossing_items")
                if not isinstance(c_items, list):
                    c_items = []
                else:
                    c_items = [_normalize_crossing_item(it) for it in c_items]
                item0 = dict(c_items[0]) if c_items else {}
                for ck, sk in TOWER_CROSSING_FIELDS:
                    v = out_map.get(ck)
                    if sk == "count":
                        v = _coerce_crossing_count(v)
                    item0[sk] = v
                if _crossing_item_has_data(item0):
                    if c_items:
                        c_items[0] = item0
                    else:
                        c_items = [item0]
                elif len(c_items) <= 1:
                    c_items = []
                else:
                    c_items[0] = item0
                r["crossing_items"] = c_items

        # 其余按单项工程分组的辅助表：编辑线路段名称（串型/电气/光缆）或杆塔号（勘测）后同步外键与排序
        if (
            result
            and result.get("changed")
            and (
                (sheet_name in ("串型汇总表", "电气设备材料表", "光缆设备材料表") and col_key == "线路段名称")
                or (sheet_name == "勘测信息一览表" and col_key == "杆塔号")
            )
        ):
            self.sync_project_metadata_and_links()
            if r in rows:
                result["_cell_row_idx"] = rows.index(r)
                result["row"] = result["_cell_row_idx"]
            result["project_id"] = r.get("project_id") or ""
            result["project_name"] = out_map.get("单项工程名称") or ""

        if result and result.get("changed"):
            self.bump_revision()
        return result

    def revert_cell(self, sheet_name: str, row_idx=None, col_key=None):
        sd = self.get_sheet(sheet_name)
        rows = sd["rows"]
        reverted = 0
        reverted_basic_project_cols = []
        indices = [row_idx] if row_idx is not None else list(range(len(rows)))
        for idx in indices:
            if not (0 <= idx < len(rows)):
                continue
            r = rows[idx]
            prov_map = r.get("prov") or {}
            cols = [col_key] if col_key is not None else list(prov_map.keys())
            for col in cols:
                pv = prov_map.get(col)
                if not pv or not pv.get("revisions"):
                    continue
                mval = pv.get("machine_value")
                r["out"][col] = mval
                pv["revisions"] = []
                pv["flag"] = None
                basis = pv.pop("review_basis", None)
                if basis:
                    pv["method"] = basis["method"]
                    pv["status"] = basis.get("status") or "pending"
                    pv["evidences"] = basis["evidence"]
                    pv["conflict_candidates"] = basis["candidates"]
                    pv["formula_trace"] = basis["formula"]
                else:
                    if pv.get("method") in ("manual", "drawing_select"):
                        pv["method"] = "extract" if pv.get("evidences") else "rule"
                    model_status = {"vlm_visual_read": "vlm_pending", "llm_semantic": "llm_pending",
                                    "llm_page_extract": "llm_pending"}.get(pv.get("method"))
                    pv["status"] = model_status or ("confirmed" if mval not in (None, "") else "pending")
                pv.pop("aggregate_checks", None)
                if sheet_name == "基本信息" and col in BASIC_PROJECT_COLS:
                    reverted_basic_project_cols.append((r.get("project_id"), col, mval, copy.deepcopy(pv)))
                reverted += 1
        if reverted and sheet_name == "基本信息":
            for pid, col, mval, pv_copy in reverted_basic_project_cols:
                if not pid:
                    continue
                for other_r in rows:
                    if other_r.get("project_id") == pid:
                        other_r.setdefault("out", {})[col] = mval
                        other_r.setdefault("prov", {})[col] = copy.deepcopy(pv_copy)
                projs = (sd.get("meta") or {}).get("projects") or {}
                if pid in projs:
                    if col in BASIC_PROJECT_FIELD_MAP:
                        projs[pid][BASIC_PROJECT_FIELD_MAP[col]] = mval
                    else:
                        pdefs = projs[pid].setdefault("project_defaults", {})
                        if mval in (None, ""):
                            pdefs.pop(col, None)
                        else:
                            pdefs[col] = mval
            self.sync_project_metadata_and_links()
        if reverted:
            self.bump_revision()
        return {"changed": reverted > 0, "reverted": reverted}

    def batch_identity(self, sheet, row_idx):
        rows = self.sheets.get(sheet, {}).get("rows", [])
        if not 0 <= row_idx < len(rows):
            raise ValueError("提案目标行已失效，请重新生成提案")
        row = rows[row_idx]
        return [row.get("project_id"), row.get("row_id"), *(_review_entity(sheet, row) or ())]

    def _check_batch_targets(self, items, *, reverting=None):
        from .harness.store import is_human_protected
        seen = set()
        for it in items:
            sheet, idx, col = it.get("sheet"), int(it.get("row_idx", -1)), it.get("col_key")
            identity = self.batch_identity(sheet, idx)
            target = (sheet, idx, col)
            if (target in seen or col not in {c["key"] for c in SHEET_SCHEMAS[sheet]["columns"]}
                    or it.get("row_identity", identity) != identity):
                raise ValueError(f"{sheet} 第 {idx + 1} 行目标重复或已变更，请刷新后重试")
            seen.add(target)
            row = self.sheets[sheet]["rows"][idx]
            value = (row.get("out") or {}).get(col)
            pv = (row.get("prov") or {}).get(col) or {}
            if reverting is not None:
                if (value != it["new_val"] or pv.get("batch_id") != reverting
                        or len(pv.get("revisions") or []) != it.get("revision_count", len(pv.get("revisions") or []))):
                    raise ValueError(f"{sheet} 第 {idx + 1} 行 {col} 已被修改，无法撤销旧批次")
            elif (it.get("old_value", value) != value or it.get("guardrail_ok") is False or
                  (is_human_protected(pv) and not it.get("allow_manual"))):
                raise ValueError(f"{sheet} 第 {idx + 1} 行 {col} 已变更或受人工保护，请重新生成提案")

    def apply_batch_edits(
        self,
        items: list,
        *,
        batch_id: str,
        method: str = "ai_chat_rule",
        rule_summary: str = "",
    ):
        """原子应用一批经过人工确认的 AI 对话修改/规则重提取条目，并记录精确回滚快照。"""
        self._check_batch_targets(items or [])
        entries = []
        sheets_touched = []
        rev_kind = "AI规则重提" if method == "ai_chat_extract" else "AI对话修改"
        for it in (items or []):
            sheet_name = str(it.get("sheet") or "")
            if sheet_name not in SHEET_SCHEMAS:
                continue
            sd = self.get_sheet(sheet_name)
            rows = sd["rows"]
            row_idx = int(it.get("row_idx", -1))
            col_key = str(it.get("col_key") or "")
            if not (0 <= row_idx < len(rows)):
                continue
            col_keys = {c["key"] for c in SHEET_SCHEMAS[sheet_name]["columns"]}
            if col_key not in col_keys:
                continue

            r = rows[row_idx]
            out_map = r.setdefault("out", {})
            prov_map = r.setdefault("prov", {})
            old_val = out_map.get(col_key)
            old_prov_snap = copy.deepcopy(prov_map.get(col_key))
            cur_prov = copy.deepcopy(old_prov_snap) or make_prov("extract", machine_value=old_val)
            cur_prov.setdefault("review_basis", _review_basis(old_val, cur_prov))
            action = str(it.get("action") or "edit").strip().lower()

            if action == "flag_pending":
                new_val = old_val
                new_prov = append_revision(
                    cur_prov, action="ai_flag_pending", old_val=old_val, new_val=old_val,
                    note=f"AI 规则标待复核：{rule_summary[:60]}",
                )
                new_prov["status"] = "pending"
                new_prov["flag"] = "pending"
                new_prov["batch_id"] = batch_id
                new_prov["note"] = str(it.get("note") or f"AI 对话标待复核：{rule_summary[:60]}")
            elif action == "confirm":
                new_val = old_val if it.get("new_value") is None else self._coerce(it.get("new_value"))
                new_prov = append_revision(
                    cur_prov, action="ai_confirm", old_val=old_val, new_val=new_val,
                    note=f"AI 对话批量确认：{rule_summary[:60]}",
                )
                new_prov["status"] = "confirmed"
                new_prov["flag"] = None
                new_prov["conf"] = 1.0
                new_prov["batch_id"] = batch_id
                new_prov["note"] = str(it.get("note") or f"AI 对话批量确认：{rule_summary[:60]}")
            else:
                new_val = self._coerce(it.get("new_value"))
                ev_raw = it.get("evidence")
                ev_obj = None
                if isinstance(ev_raw, dict) and ev_raw.get("file"):
                    ev_obj = make_evidence(
                        "AI按规则定向重提",
                        ev_raw["file"],
                        page=ev_raw.get("page"),
                        bbox=ev_raw.get("bbox"),
                        raw_text=str(ev_raw.get("quote") or ev_raw.get("raw_text") or "")[:140],
                    )
                note_txt = str(it.get("note") or "").strip()
                if not note_txt:
                    note_txt = f"{rev_kind}：{rule_summary[:80]}" if rule_summary else rev_kind
                new_prov = append_revision(
                    cur_prov,
                    action=method,
                    old_val=old_val,
                    new_val=new_val,
                    note=note_txt,
                    evidence=ev_obj,
                )
                new_prov["method"] = method
                new_prov["status"] = "confirmed"
                new_prov["flag"] = None
                new_prov["conf"] = 0.96 if method == "ai_chat_extract" else 1.0
                new_prov["batch_id"] = batch_id
                new_prov["note"] = note_txt
                if it.get("formula_trace"):
                    new_prov["formula_trace"] = str(it["formula_trace"])[:180]

            out_map[col_key] = new_val
            prov_map[col_key] = new_prov
            self._log_rev(sheet_name, row_idx, r, col_key, old_val, new_val, rev_kind, batch_id=batch_id)
            entries.append({
                "sheet": sheet_name,
                "row_idx": row_idx,
                "col_key": col_key,
                "old_val": old_val,
                "old_prov": old_prov_snap,
                "new_val": new_val,
            })
            if sheet_name not in sheets_touched:
                sheets_touched.append(sheet_name)

        if entries:
            for ent in entries:
                ent["row_identity"] = self.batch_identity(ent["sheet"], ent["row_idx"])
                pv = self.sheets[ent["sheet"]]["rows"][ent["row_idx"]]["prov"][ent["col_key"]]
                ent["revision_count"] = len(pv.get("revisions") or [])
            self.batch_history.append({
                "batch_id": batch_id,
                "time": datetime.now().strftime("%H:%M:%S"),
                "method": method,
                "rule_summary": rule_summary[:200],
                "applied_count": len(entries),
                "sheets": sheets_touched,
                "reverted": False,
                "entries": entries,
            })
            self.batch_history = self.batch_history[-30:]
            if "基本信息" in sheets_touched:
                self.sync_project_metadata_and_links()
            self.bump_revision()

        return {
            "changed": bool(entries),
            "batch_id": batch_id,
            "applied": len(entries),
            "sheets_touched": sheets_touched,
        }

    def revert_batch(self, batch_id: str = ""):
        """按 batch_id（缺省为最近一次未撤销批次）整批精确回滚到修改前状态。"""
        target = None
        if batch_id:
            for rec in reversed(self.batch_history):
                if rec.get("batch_id") == batch_id and not rec.get("reverted"):
                    target = rec
                    break
        else:
            for rec in reversed(self.batch_history):
                if not rec.get("reverted"):
                    target = rec
                    break
        if target is None:
            return {"changed": False, "batch_id": batch_id or "", "reverted": 0, "rule_summary": "", "sheets_touched": []}

        self._check_batch_targets(target["entries"], reverting=target["batch_id"])
        reverted = 0
        sheets_touched = []
        for ent in reversed(target.get("entries") or []):
            sname = ent["sheet"]
            ridx = int(ent["row_idx"])
            col = ent["col_key"]
            sd = self.sheets.get(sname)
            if not sd or not (0 <= ridx < len(sd["rows"])):
                continue
            row_obj = sd["rows"][ridx]
            row_obj.setdefault("out", {})[col] = ent.get("old_val")
            if ent.get("old_prov") is None:
                row_obj.setdefault("prov", {}).pop(col, None)
            else:
                row_obj.setdefault("prov", {})[col] = copy.deepcopy(ent["old_prov"])
            reverted += 1
            if sname not in sheets_touched:
                sheets_touched.append(sname)

        target["reverted"] = True
        self.revisions.append({
            "sheet": "、".join(sheets_touched) or "工作簿",
            "row": 0,
            "line_no": 0,
            "anchor": f"批次 {target['batch_id'][-6:]}",
            "column": f"整批撤销({reverted}格)",
            "old": "AI批修改",
            "value": "已回滚原值",
            "kind": "批撤销",
            "batch_id": target["batch_id"],
            "time": datetime.now().strftime("%H:%M:%S"),
        })
        self.revisions = self.revisions[-500:]
        if "基本信息" in sheets_touched:
            self.sync_project_metadata_and_links()
        self.bump_revision()
        return {
            "changed": reverted > 0,
            "batch_id": target["batch_id"],
            "reverted": reverted,
            "rule_summary": target.get("rule_summary") or "",
            "sheets_touched": sheets_touched,
        }

    def update_meta(
        self,
        sheet_name: str,
        meta_key: str = "",
        meta_value=None,
        *,
        action: str = "edit",
        project_id: str = None,
        terrain_blocks=None,
        sync_terrain_from_stringing: bool = False,
        terrain_type: str = None,
        col_key: str = None,
    ):
        """更新或人工确认工作表独立区块元数据（含按单项工程编辑三类地形与一键同步架线→运/杆）。"""
        sd = self.get_sheet(sheet_name)
        meta = sd.setdefault("meta", {})

        # 按单项工程粒度更新地形块 / 一键同步架线→运输/杆塔
        pid = str(project_id or "").strip()
        if sheet_name == "基本信息" and pid:
            if not isinstance(meta.get("projects"), dict) or not meta.get("projects"):
                self.sync_project_metadata_and_links()
            projects = meta.setdefault("projects", {})
            if pid not in projects:
                raise ValueError(f"未找到单项工程：{pid}")
            proj = projects[pid]
            rows = sd["rows"]

            if terrain_type in TERRAIN_TYPES and col_key in TERRAIN_COLS:
                row_idx = (proj.get("row_indices") or [0])[0]
                return self._edit_project_terrain_cell(
                    row_idx, col_key, meta_value,
                    terrain_type=terrain_type, project_id=pid, action=action,
                )

            tb = proj.setdefault("terrain_blocks", _normalize_terrain_blocks())
            incoming_tb = terrain_blocks if isinstance(terrain_blocks, dict) else (
                meta_value if (meta_key == "terrain_blocks" and isinstance(meta_value, dict)) else None
            )
            if incoming_tb is not None:
                for t_type in TERRAIN_TYPES:
                    if isinstance(incoming_tb.get(t_type), dict):
                        norm_row = {}
                        for tc in TERRAIN_COLS:
                            raw_v = incoming_tb[t_type].get(tc)
                            cv = self._coerce(raw_v)
                            if cv is not None:
                                if not _is_number(cv):
                                    raise ValueError(f"{t_type}.{tc} 必须为数值：{raw_v}")
                                if float(cv) < 0.0 or float(cv) > 100.0:
                                    raise ValueError(f"{t_type}.{tc} 必须在 0~100% 之间：{cv}")
                            norm_row[tc] = cv
                        tb[t_type] = norm_row
                # 同步架线地形到该工程子行并重算平地*(%)
                str_row = tb.get("架线地形") or {}
                for i in proj.get("row_indices") or []:
                    if 0 <= i < len(rows):
                        ro = rows[i].setdefault("out", {})
                        for tc in TERRAIN_COLS:
                            ro[tc] = str_row.get(tc)
                        ro["平地（%）"] = _compute_flat_pct(ro)

            if sync_terrain_from_stringing:
                str_copy = copy.deepcopy(_normalize_terrain_row(tb.get("架线地形")))
                tb["运输地形"] = copy.deepcopy(str_copy)
                tb["杆塔地形"] = copy.deepcopy(str_copy)
                for i in proj.get("row_indices") or []:
                    if 0 <= i < len(rows):
                        ro = rows[i].setdefault("out", {})
                        for tc in TERRAIN_COLS:
                            ro[tc] = str_copy.get(tc)
                        ro["平地（%）"] = _compute_flat_pct(ro)

            if meta_key == "generator_transfer" and (meta_value is not None or action == "confirm"):
                src_gt = meta_value if meta_value is not None else (
                    proj.get("generator_transfer") or meta.get("generator_transfer") or {}
                )
                norm_gt = _normalize_generator_transfer(src_gt)
                norm_gt["_edited"] = True
                if action == "confirm":
                    norm_gt["confirmed"] = True
                    norm_gt["human_confirmed"] = True
                    if isinstance(norm_gt.get("prov"), dict):
                        for pv in norm_gt["prov"].values():
                            if isinstance(pv, dict):
                                pv["status"] = "confirmed"
                                pv["flag"] = None
                                pv["conf"] = 1.0
                    for lk in ("vehicle_items", "diesel_items"):
                        for elem in norm_gt.get(lk) or []:
                            if isinstance(elem, dict):
                                for pk in ("prov", "prov_qty", "prov_price"):
                                    if isinstance(elem.get(pk), dict):
                                        elem[pk]["status"] = "confirmed"
                                        elem[pk]["flag"] = None
                proj["generator_transfer"] = norm_gt
                self._mirror_project_generator_to_rows(proj, rows)
                meta["generator_transfer"] = _aggregate_top_generator_transfer(projects, meta.get("generator_transfer"))
                if action == "confirm" and isinstance(meta.get("generator_transfer"), dict):
                    meta["generator_transfer"]["confirmed"] = True
                    meta["generator_transfer"]["human_confirmed"] = True
                meta.setdefault("_human_overrides", {})["generator_transfer"] = copy.deepcopy(meta["generator_transfer"])

            proj["terrain_blocks"] = tb
            agg_tb = _aggregate_top_terrain_blocks(projects)
            if agg_tb:
                meta["terrain_blocks"] = agg_tb
            meta.setdefault("_human_overrides", {})["projects"] = copy.deepcopy(projects)

            rev_col = "sync_terrain_from_stringing" if sync_terrain_from_stringing else (meta_key or "terrain_blocks")
            self.revisions.append({
                "sheet": sheet_name,
                "row": (proj.get("row_indices") or [0])[0],
                "line_no": ((proj.get("row_indices") or [0])[0]) + 1,
                "anchor": f"{(proj.get('project_name') or pid)[:22]}·地形比例",
                "column": rev_col,
                "old": "原地形比例",
                "value": "已同步架线→运/杆" if sync_terrain_from_stringing else "人工已修订",
                "kind": "确认" if action == "confirm" else "改值",
                "time": datetime.now().strftime("%H:%M:%S"),
            })
            self.revisions = self.revisions[-500:]
            self.bump_revision()
            return {
                "changed": True,
                "sheet": sheet_name,
                "project_id": pid,
                "meta_key": rev_col,
                "terrain_blocks": copy.deepcopy(tb),
                "meta": copy.deepcopy(meta),
                "projects": self.get_projects_list(),
            }

        old_val = copy.deepcopy(meta.get(meta_key))
        if action == "confirm":
            target = copy.deepcopy(old_val) if meta_value is None else copy.deepcopy(meta_value)
            if isinstance(target, dict):
                target["human_confirmed"] = True
                if meta_key == "generator_transfer":
                    target["confirmed"] = True
                if isinstance(target.get("prov"), dict):
                    for pv in target["prov"].values():
                        if isinstance(pv, dict):
                            pv["status"] = "confirmed"
                            pv["flag"] = None
                            pv["conf"] = 1.0
                for list_k in ("devices", "components", "vehicle_items", "diesel_items"):
                    for elem in target.get(list_k) or []:
                        if isinstance(elem, dict):
                            for pk in ("prov", "prov_qty", "prov_price", "prov_type"):
                                if isinstance(elem.get(pk), dict):
                                    elem[pk]["status"] = "confirmed"
                                    elem[pk]["flag"] = None
            meta[meta_key] = target
        else:
            target = copy.deepcopy(meta_value)
            if isinstance(target, dict):
                target["human_confirmed"] = True
                if meta_key == "generator_transfer":
                    target["confirmed"] = True
            meta[meta_key] = target
        meta.setdefault("_human_overrides", {})[meta_key] = copy.deepcopy(meta[meta_key])
        if sheet_name == "基本信息" and meta_key == "generator_transfer" and isinstance(meta.get("projects"), dict):
            if len(meta["projects"]) == 1 and isinstance(meta[meta_key], dict):
                only_proj = next(iter(meta["projects"].values()))
                only_proj["generator_transfer"] = _normalize_generator_transfer(meta[meta_key])
                only_proj["generator_transfer"]["_edited"] = True
                self._mirror_project_generator_to_rows(only_proj, sd["rows"])
            elif action == "confirm":
                for p_ent in meta["projects"].values():
                    if isinstance(p_ent, dict) and isinstance(p_ent.get("generator_transfer"), dict):
                        p_ent["generator_transfer"]["confirmed"] = True
                        p_ent["generator_transfer"]["human_confirmed"] = True
        if sheet_name == "基本信息" and meta_key == "terrain_blocks" and isinstance(meta.get("projects"), dict) and len(meta["projects"]) == 1:
            only_proj = next(iter(meta["projects"].values()))
            only_proj["terrain_blocks"] = _normalize_terrain_blocks(meta[meta_key])
            str_row = only_proj["terrain_blocks"].get("架线地形") or {}
            for i in only_proj.get("row_indices") or []:
                if 0 <= i < len(sd["rows"]):
                    ro = sd["rows"][i].setdefault("out", {})
                    for tc in TERRAIN_COLS:
                        ro[tc] = str_row.get(tc)
                    ro["平地（%）"] = _compute_flat_pct(ro)
        self.revisions.append({
            "sheet": sheet_name,
            "row": 0,
            "line_no": 0,
            "anchor": f"独立区块·{meta_key}",
            "column": meta_key,
            "old": "待复核区块",
            "value": "人工已确认" if action == "confirm" else "人工已修订",
            "kind": "确认" if action == "confirm" else "改值",
            "time": datetime.now().strftime("%H:%M:%S"),
        })
        self.revisions = self.revisions[-500:]
        self.bump_revision()
        return {"changed": True, "sheet": sheet_name, "meta_key": meta_key, "meta": copy.deepcopy(meta)}

    def insert_row(self, sheet_name: str, row_idx=None, values=None, *, mode=None, project_id=None, slot_label=None):
        """在动态业务表中插入新行并记录人工溯源；《基本信息》支持 mode='project' | 'segment'。"""
        sc = self.schema(sheet_name)
        if sc.get("fixed_rows"):
            raise ValueError(f"《{sheet_name}》为固定行结构表，不支持增删行")
        sd = self.get_sheet(sheet_name)
        rows = sd["rows"]
        valid_cols = {c["key"] for c in sc["columns"] if not c.get("virtual")}

        norm_mode = str(mode or "").strip().lower()
        if sheet_name == "基本信息" and norm_mode in ("project", "segment"):
            meta = sd.setdefault("meta", {})
            if rows and (not isinstance(meta.get("projects"), dict) or not meta.get("projects")):
                self.sync_project_metadata_and_links()
            projects = meta.setdefault("projects", {})

            if norm_mode == "project":
                next_n = _next_project_num(list(projects.keys()) + [r.get("project_id") for r in rows])
                new_pid = f"proj_{next_n}"
                init_vals = dict(values or {})
                slot_lbl = str(slot_label or init_vals.pop("slot_label", None) or "").strip()
                default_name = str(init_vals.get("单项工程名称") or "").strip() or f"新建单项工程{next_n}"
                default_seg = str(init_vals.get("线路段名称") or "").strip() or slot_lbl or f"线路段{len(rows) + 1}"
                base_out = {
                    "单项工程名称": default_name,
                    "电压等级": init_vals.get("电压等级") or "",
                    "设计阶段": init_vals.get("设计阶段") or "施工图预算",
                    "线路段名称": default_seg,
                    "地形类型": "架线地形",
                    "架线方式": init_vals.get("架线方式") or "张力架线",
                }
                for k, v in init_vals.items():
                    if k in valid_cols:
                        base_out[k] = self._coerce(v)
                out_map = {}
                prov_map = {}
                for k, v in base_out.items():
                    if k in valid_cols:
                        out_map[k] = self._coerce(v)
                        prov_map[k] = make_prov("manual", status="confirmed", conf=1.0, machine_value=None, note="人工新增单项工程")
                idx = len(rows) if row_idx is None else max(0, min(len(rows), int(row_idx)))
                new_row = {
                    "row_id": f"M_{int(datetime.now().timestamp() * 1000)}_{next_n}",
                    "project_id": new_pid,
                    "sub_project_idx": next_n,
                    "out": out_map,
                    "prov": prov_map,
                }
                rows.insert(idx, new_row)
                proj_defs = {
                    k: out_map[k]
                    for k in BASIC_PROJECT_EXTRA_COLS
                    if out_map.get(k) not in (None, "")
                }
                projects[new_pid] = {
                    "project_id": new_pid,
                    "sub_project_idx": next_n,
                    "project_name": default_name,
                    "voltage_kv": str(out_map.get("电压等级") or "").strip(),
                    "design_stage": str(out_map.get("设计阶段") or "施工图预算").strip(),
                    "province": str(out_map.get("省份和地区") or "").strip(),
                    "human_km": out_map.get("人力运距（km）"),
                    "car_km": out_map.get("汽车运距（km）"),
                    "project_defaults": proj_defs,
                    "terrain_blocks": {
                        "架线地形": _empty_terrain_row(),
                        "运输地形": _empty_terrain_row(),
                        "杆塔地形": _empty_terrain_row(),
                    },
                    "generator_transfer": _normalize_generator_transfer(),
                    "row_indices": [idx],
                    "segment_count": 1,
                    "total_length_km": 0.0,
                }
                self.sync_project_metadata_and_links()
                self._log_rev(sheet_name, idx, new_row, "整行", None, f"新增单项工程：{default_name}", "新增行")
                return {
                    "changed": True,
                    "row_idx": idx,
                    "total": len(rows),
                    "mode": "project",
                    "project_id": new_pid,
                    "projects": self.get_projects_list(),
                }

            # norm_mode == "segment"
            target_pid = str(project_id or "").strip()
            if not target_pid or target_pid not in projects:
                if row_idx is not None and 0 <= int(row_idx) - 1 < len(rows):
                    target_pid = str(rows[int(row_idx) - 1].get("project_id") or "").strip()
                elif projects:
                    target_pid = list(projects.keys())[-1]
            if not target_pid or target_pid not in projects:
                raise ValueError("请先指定所属单项工程（project_id）")

            proj = projects[target_pid]
            proj_row_indices = [i for i, r in enumerate(rows) if r.get("project_id") == target_pid]
            if len(proj_row_indices) >= MAX_SEGMENTS_PER_PROJECT:
                raise ValueError(
                    f"单项工程「{proj.get('project_name') or target_pid}」已达母版上限 {MAX_SEGMENTS_PER_PROJECT} 条线路类型，无法继续添加"
                )

            seg_seq = len(proj_row_indices) + 1
            init_vals = dict(values or {})
            slot_lbl = str(slot_label or init_vals.pop("slot_label", None) or "").strip()
            seg_name = (
                str(init_vals.get("线路段名称") or "").strip()
                or slot_lbl
                or f"{proj.get('project_name') or target_pid}·线路类型{seg_seq}"
            )
            base_out = {
                "单项工程名称": proj.get("project_name") or "",
                "电压等级": proj.get("voltage_kv") or "",
                "设计阶段": proj.get("design_stage") or "施工图预算",
                "人力运距（km）": proj.get("human_km"),
                "汽车运距（km）": proj.get("car_km"),
                "省份和地区": proj.get("province") or None,
                "线路段名称": seg_name,
                "地形类型": "架线地形",
                "架线方式": init_vals.get("架线方式") or "张力架线",
            }
            for pk, pv in (proj.get("project_defaults") or {}).items():
                if pk in valid_cols and pv not in (None, ""):
                    base_out[pk] = pv
            str_ter = (proj.get("terrain_blocks") or {}).get("架线地形") or {}
            for tc in TERRAIN_COLS:
                if str_ter.get(tc) is not None:
                    base_out[tc] = str_ter.get(tc)
            explicit_project_updates = {}
            for k, v in init_vals.items():
                if k in valid_cols:
                    cv = self._coerce(v)
                    if k == "线路段名称" and cv in (None, ""):
                        cv = seg_name
                    base_out[k] = cv
                    if k in BASIC_PROJECT_COLS:
                        explicit_project_updates[k] = cv

            out_map = {}
            prov_map = {}
            for k, v in base_out.items():
                if k in valid_cols:
                    out_map[k] = self._coerce(v)
                    prov_map[k] = make_prov("manual", status="confirmed", conf=1.0, machine_value=None, note="人工新增线路类型")

            if proj_row_indices:
                default_insert_idx = max(proj_row_indices) + 1
            else:
                default_insert_idx = len(rows)
            idx = default_insert_idx if row_idx is None else max(0, min(len(rows), int(row_idx)))
            new_row = {
                "row_id": f"M_{int(datetime.now().timestamp() * 1000)}_{seg_seq}",
                "project_id": target_pid,
                "sub_project_idx": proj.get("sub_project_idx"),
                "out": out_map,
                "prov": prov_map,
            }
            rows.insert(idx, new_row)
            if explicit_project_updates:
                for pk, pv in explicit_project_updates.items():
                    for other_r in rows:
                        if other_r is not new_row and other_r.get("project_id") == target_pid:
                            other_r.setdefault("out", {})[pk] = pv
                    if pk in BASIC_PROJECT_FIELD_MAP:
                        projects[target_pid][BASIC_PROJECT_FIELD_MAP[pk]] = pv
                    else:
                        pdefs = projects[target_pid].setdefault("project_defaults", {})
                        if pv in (None, ""):
                            pdefs.pop(pk, None)
                        else:
                            pdefs[pk] = pv
            self.sync_project_metadata_and_links()
            self._log_rev(sheet_name, idx, new_row, "整行", None, f"新增线路类型：{out_map.get('线路段名称')}", "新增行")
            return {
                "changed": True,
                "row_idx": idx,
                "total": len(rows),
                "mode": "segment",
                "project_id": target_pid,
                "projects": self.get_projects_list(),
            }

        idx = len(rows) if row_idx is None else max(0, min(len(rows), int(row_idx)))
        out_map = {}
        prov_map = {}
        init_vals = dict(values or {})
        bound_pid = None
        if sheet_name in PROJECT_LINKED_SHEETS and project_id:
            basic_sd = self.get_sheet("基本信息")
            basic_meta = basic_sd.setdefault("meta", {})
            if (basic_sd.get("rows") or []) and not isinstance(basic_meta.get("projects"), dict):
                self.sync_project_metadata_and_links()
            basic_projects = basic_meta.get("projects") if isinstance(basic_meta.get("projects"), dict) else {}
            target_pid = str(project_id).strip()
            if target_pid in basic_projects:
                bound_pid = target_pid
                proj_ent = basic_projects[target_pid]
                basic_rows = basic_sd.get("rows") or []
                first_seg = ""
                for bi_idx in (proj_ent.get("row_indices") or []):
                    if 0 <= bi_idx < len(basic_rows):
                        sn = str((basic_rows[bi_idx].get("out") or {}).get("线路段名称") or "").strip()
                        if sn:
                            first_seg = sn
                            break
                if first_seg and "线路段名称" in valid_cols and not init_vals.get("线路段名称"):
                    init_vals["线路段名称"] = first_seg
                if sheet_name in ("杆塔明细表", "基础明细表") and init_vals.get("基数") in (None, ""):
                    init_vals["基数"] = 1
                if sheet_name == "杆塔明细表" and init_vals.get("杆塔类型") in (None, ""):
                    init_vals["杆塔类型"] = "角钢塔"
                if row_idx is None:
                    proj_sheet_idxs = [i for i, tr in enumerate(rows) if tr.get("project_id") == target_pid]
                    if proj_sheet_idxs:
                        idx = max(proj_sheet_idxs) + 1
        for k, v in init_vals.items():
            if k in valid_cols:
                cv = self._coerce(v)
                out_map[k] = cv
                prov_map[k] = make_prov("manual", status="confirmed", conf=1.0, machine_value=None, note="人工新增行")
        new_row = {"row_id": f"M_{int(datetime.now().timestamp() * 1000)}", "out": out_map, "prov": prov_map}
        if bound_pid:
            new_row["project_id"] = bound_pid
        rows.insert(idx, new_row)
        if sheet_name in ("基本信息", *PROJECT_LINKED_SHEETS, *PROJECT_OWNERSHIP_SHEETS):
            self.sync_project_metadata_and_links()
        if new_row in rows:
            idx = rows.index(new_row)
        self._log_rev(sheet_name, idx, new_row, "整行", None, "人工新增", "新增行")
        self.bump_revision()
        ret = {"changed": True, "row_idx": idx, "total": len(rows)}
        if new_row.get("project_id"):
            ret["project_id"] = new_row["project_id"]
        return ret

    def delete_row(self, sheet_name: str, row_idx: int):
        """在动态业务表中删除指定行并记录修订。"""
        sc = self.schema(sheet_name)
        if sc.get("fixed_rows"):
            raise ValueError(f"《{sheet_name}》为固定行结构表，不支持增删行")
        sd = self.get_sheet(sheet_name)
        rows = sd["rows"]
        if not (0 <= int(row_idx) < len(rows)):
            raise ValueError(f"行号超出范围：{row_idx}")
        removed = rows.pop(int(row_idx))
        pk_def = sc.get("primary_key") or ()
        pk_cols = pk_def if isinstance(pk_def, (list, tuple)) else [pk_def]
        old_pk = "|".join(str((removed.get("out") or {}).get(k) or "") for k in pk_cols if k) or None
        if sheet_name in ("基本信息", *PROJECT_LINKED_SHEETS, *PROJECT_OWNERSHIP_SHEETS):
            self.sync_project_metadata_and_links()
        self._log_rev(sheet_name, int(row_idx), removed, "整行", old_pk, None, "删除行")
        self.bump_revision()
        return {"changed": True, "row_idx": int(row_idx), "total": len(rows)}

    def seed_foundation_lib_models(self) -> dict:
        """P1#5：扫描《基础明细表》四腿基础型号，去重排序后一键向《基础库》带入缺失型号骨架行。"""
        fdn_rows = (self.get_sheet("基础明细表") or {}).get("rows") or []
        lib_sd = self.get_sheet("基础库")
        lib_rows = lib_sd["rows"]
        preserve_variants = bool(
            (load_aux_rules().get("foundation") or {}).get("preserve_bracketed_variants", True)
        )

        leg_counts: dict[str, int] = {}
        canon_display: dict[str, str] = {}
        for fr in fdn_rows:
            fout = fr.get("out") or {}
            for lg in ("A", "B", "C", "D"):
                raw = str(fout.get(f"基础型号.{lg}腿") or "").strip()
                if not raw:
                    continue
                norm = raw.replace("（", "(").replace("）", ")")
                disp_key = norm if preserve_variants else norm.split("(")[0].strip()
                if not disp_key:
                    continue
                k_up = disp_key.upper()
                leg_counts[k_up] = leg_counts.get(k_up, 0) + 1
                canon_display.setdefault(k_up, disp_key)

        existing_upper = {
            str((lr.get("out") or {}).get("基础型号") or "").strip().replace("（", "(").replace("）", ")").upper()
            for lr in lib_rows
            if str((lr.get("out") or {}).get("基础型号") or "").strip()
        }

        added_models: list[str] = []
        model_refs: list[dict] = []
        ts_ms = int(datetime.now().timestamp() * 1000)
        for seq_i, k_up in enumerate(sorted(leg_counts.keys()), 1):
            if k_up in existing_upper:
                continue
            disp = canon_display[k_up]
            base_m = k_up.split("(")[0].strip()
            legs = leg_counts[k_up]
            note = f"被基础明细表引用 {legs} 腿次"
            new_row = {
                "row_id": f"SEED_{ts_ms}_{seq_i}",
                "base_model": base_m,
                "out": {"基础型号": disp},
                "prov": {
                    "基础型号": make_prov(
                        "derive",
                        conf=1.0,
                        status="confirmed",
                        machine_value=disp,
                        note=note,
                    ),
                },
            }
            lib_rows.append(new_row)
            added_models.append(disp)
            model_refs.append({"model": disp, "legs": legs, "note": note})

        self.sync_project_metadata_and_links()
        if added_models:
            self.revisions.append({
                "sheet": "基础库",
                "row": max(0, len(lib_rows) - len(added_models)),
                "line_no": max(1, len(lib_rows) - len(added_models) + 1),
                "anchor": f"带入 {len(added_models)} 个型号",
                "column": "基础型号",
                "old": len(lib_rows) - len(added_models),
                "value": len(lib_rows),
                "kind": "一键带入",
                "time": datetime.now().strftime("%H:%M:%S"),
            })
            self.revisions = self.revisions[-500:]
            self.bump_revision()
        return {
            "changed": len(added_models) > 0,
            "added": len(added_models),
            "total": len(lib_rows),
            "models": added_models,
            "model_refs": model_refs,
        }

    def batch_paste(
        self,
        sheet_name: str,
        start_row: int,
        start_col: str,
        matrix: list,
        *,
        project_id=None,
        columns=None,
    ) -> dict:
        """P1#5：批量粘贴二维矩阵（支持自动补齐新行、保护冲突/只读列、单次同步外键）。"""
        sc = self.schema(sheet_name)
        if not isinstance(matrix, list):
            raise ValueError("matrix 必须为二维数组")
        sd = self.get_sheet(sheet_name)
        rows = sd["rows"]
        schema_cols = sc["columns"]
        schema_by_key = {c["key"]: c for c in schema_cols}

        start_col_s = str(start_col or "").strip()
        if isinstance(columns, list) and start_col_s in columns:
            s_idx = columns.index(start_col_s)
            col_slice = [str(k) for k in columns[s_idx:] if str(k) in schema_by_key]
        else:
            phys_cols = [c["key"] for c in schema_cols if not c.get("virtual")]
            if start_col_s not in phys_cols:
                raise ValueError(f"起始列不存在或不可编辑：{sheet_name}.{start_col_s}")
            col_slice = phys_cols[phys_cols.index(start_col_s):]

        if not col_slice:
            raise ValueError(f"未解析到可粘贴的目标列：{sheet_name}.{start_col_s}")

        start_r = max(0, int(start_row or 0))
        pid_clean = str(project_id or "").strip()
        if pid_clean.lower() == "all":
            pid_clean = ""

        # 预解析 project_id 关联的默认线路段（供按单项工程分组表自动增行绑定归属）
        bound_pid = None
        bound_seg = ""
        if sheet_name in PROJECT_LINKED_SHEETS and pid_clean:
            basic_sd = self.get_sheet("基本信息")
            basic_meta = basic_sd.setdefault("meta", {})
            if (basic_sd.get("rows") or []) and not isinstance(basic_meta.get("projects"), dict):
                self.sync_project_metadata_and_links()
            basic_projects = basic_meta.get("projects") if isinstance(basic_meta.get("projects"), dict) else {}
            if pid_clean in basic_projects:
                bound_pid = pid_clean
                basic_rows = basic_sd.get("rows") or []
                for bi in (basic_projects[pid_clean].get("row_indices") or []):
                    if 0 <= bi < len(basic_rows):
                        sn = str((basic_rows[bi].get("out") or {}).get("线路段名称") or "").strip()
                        if sn:
                            bound_seg = sn
                            break

        # 如粘贴行数超出当前行数且非固定行表，一次性物化缺失行（避免中途触发重排）
        added_rows = 0
        needed_total = start_r + len(matrix)
        ts_ms = int(datetime.now().timestamp() * 1000)
        if not sc.get("fixed_rows") and needed_total > len(rows):
            has_seg_col = "线路段名称" in schema_by_key
            has_cnt_col = sheet_name in ("杆塔明细表", "基础明细表")
            for seq_n in range(len(rows), needed_total):
                new_out = {}
                new_prov = {}
                new_row = {
                    "row_id": f"PASTE_{ts_ms}_{seq_n}",
                    "out": new_out,
                    "prov": new_prov,
                }
                if bound_pid:
                    new_row["project_id"] = bound_pid
                    if bound_seg and has_seg_col:
                        new_out["线路段名称"] = bound_seg
                        new_prov["线路段名称"] = make_prov("manual", status="confirmed", conf=1.0, machine_value=None, note="批量粘贴新增行")
                    if has_cnt_col:
                        new_out["基数"] = 1
                        new_prov["基数"] = make_prov("manual", status="confirmed", conf=1.0, machine_value=None, note="批量粘贴新增行")
                elif sheet_name == "基本信息" and pid_clean:
                    new_row["project_id"] = pid_clean
                rows.append(new_row)
                added_rows += 1

        updated = 0
        skipped = 0
        touched_rows: set[int] = set()
        touched_cols: set[str] = set()
        basic_proj_sync: list[tuple[str, str, object, dict]] = []
        basic_terrain_pids: set[str] = set()

        for r_off, raw_row in enumerate(matrix):
            target_r = start_r + r_off
            if target_r >= len(rows):
                break
            if not isinstance(raw_row, (list, tuple)):
                continue
            row_obj = rows[target_r]
            out_map = row_obj.setdefault("out", {})
            prov_map = row_obj.setdefault("prov", {})

            for c_off, raw_v in enumerate(raw_row):
                if c_off >= len(col_slice):
                    break
                ck = col_slice[c_off]
                c_def = schema_by_key.get(ck)
                if not c_def or c_def.get("virtual") or c_def.get("formula_col"):
                    skipped += 1
                    continue
                if sheet_name == "基本信息" and ck == "地形类型":
                    skipped += 1
                    continue

                old_val = out_map.get(ck)
                cur_pv = prov_map.get(ck) or {}
                if (
                    cell_display_status(old_val, cur_pv) == "conflict"
                    or cur_pv.get("status") == "conflict"
                    or cur_pv.get("require_explicit_choice")
                ):
                    skipped += 1
                    continue

                new_val = self._coerce(raw_v)
                if new_val is None and old_val in (None, ""):
                    continue

                pv_copy = copy.deepcopy(cur_pv) if cur_pv else make_prov("extract", machine_value=old_val)
                machine_val = pv_copy.get("machine_value", old_val)
                pv_copy.setdefault("review_basis", _review_basis(old_val, pv_copy))
                new_pv = append_revision(
                    pv_copy,
                    action="batch_paste",
                    old_val=old_val,
                    new_val=new_val,
                    note=f"批量粘贴（原值：{machine_val if machine_val not in (None, '') else '空'}）",
                )
                new_pv["method"] = "manual"
                new_pv["status"] = "confirmed"
                new_pv["flag"] = None
                new_pv["conf"] = 1.0
                new_pv.pop("require_explicit_choice", None)
                new_pv["note"] = f"批量粘贴（原值：{machine_val if machine_val not in (None, '') else '空'}）"

                out_map[ck] = new_val
                prov_map[ck] = new_pv
                updated += 1
                touched_rows.add(target_r)
                touched_cols.add(ck)

                if sheet_name == "基本信息":
                    r_pid = str(row_obj.get("project_id") or "").strip()
                    if ck in BASIC_PROJECT_COLS and r_pid:
                        basic_proj_sync.append((r_pid, ck, new_val, copy.deepcopy(new_pv)))
                    elif ck in TERRAIN_COLS and r_pid:
                        basic_terrain_pids.add(r_pid)

        if sheet_name == "基本信息":
            meta = sd.setdefault("meta", {})
            projects = meta.get("projects") if isinstance(meta.get("projects"), dict) else {}
            for r_pid, ck, val_s, pv_s in basic_proj_sync:
                for other_r in rows:
                    if other_r.get("project_id") == r_pid:
                        other_r.setdefault("out", {})[ck] = val_s
                        other_r.setdefault("prov", {})[ck] = copy.deepcopy(pv_s)
                if r_pid in projects:
                    if ck in BASIC_PROJECT_FIELD_MAP:
                        fn = BASIC_PROJECT_FIELD_MAP[ck]
                        projects[r_pid][fn] = (
                            str(val_s or "").strip()
                            if fn in ("project_name", "voltage_kv", "design_stage", "province")
                            else val_s
                        )
                    else:
                        pdefs = projects[r_pid].setdefault("project_defaults", {})
                        if val_s in (None, ""):
                            pdefs.pop(ck, None)
                        else:
                            pdefs[ck] = val_s
            for r_pid in basic_terrain_pids:
                if r_pid in projects:
                    tb = projects[r_pid].setdefault("terrain_blocks", _normalize_terrain_blocks())
                    first_r = next((rr for rr in rows if rr.get("project_id") == r_pid), None)
                    if first_r:
                        for tc in TERRAIN_COLS:
                            tb.setdefault("架线地形", _empty_terrain_row())[tc] = (first_r.get("out") or {}).get(tc)
                    for other_r in rows:
                        if other_r.get("project_id") == r_pid:
                            for tc in TERRAIN_COLS:
                                other_r.setdefault("out", {})[tc] = tb["架线地形"].get(tc)
                            other_r["out"]["平地（%）"] = _compute_flat_pct(other_r["out"])

        if updated > 0 or added_rows > 0:
            if sheet_name in ("基本信息", *PROJECT_LINKED_SHEETS, *PROJECT_OWNERSHIP_SHEETS):
                self.sync_project_metadata_and_links()
            self.revisions.append({
                "sheet": sheet_name,
                "row": start_r,
                "line_no": start_r + 1,
                "anchor": f"粘贴 {len(touched_rows) or len(matrix)}行×{len(touched_cols) or 1}列",
                "column": start_col_s,
                "old": f"原{len(rows) - added_rows}行",
                "value": f"更新{updated}格" + (f" · 新增{added_rows}行" if added_rows else ""),
                "kind": "批量粘贴",
                "time": datetime.now().strftime("%H:%M:%S"),
            })
            self.revisions = self.revisions[-500:]
            self.bump_revision()

        return {
            "changed": bool(updated > 0 or added_rows > 0),
            "sheet": sheet_name,
            "updated": updated,
            "added_rows": added_rows,
            "skipped": skipped,
            "rows_affected": len(touched_rows),
            "cols_affected": len(touched_cols),
        }

    def batch_confirm_column(self, sheet_name: str, col_key: str, *, project_id=None) -> dict:
        """P1#6：按列批量签认非冲突待核项（严格跳过 conflict / require_explicit_choice / guardrail_ok=False）。"""
        sc = self.schema(sheet_name)
        schema_by_key = {c["key"]: c for c in sc["columns"]}
        col_s = str(col_key or "").strip()
        if col_s.startswith("__meta__:"):
            raw_mk = col_s.split(":", 1)[1].strip()
            meta_alias = {
                "发电机转供": "generator_transfer",
                "generator_transfer": "generator_transfer",
                "在线监测装置": "online_monitors",
                "online_monitors": "online_monitors",
                "地形比例": "terrain_blocks",
                "terrain_blocks": "terrain_blocks",
            }
            meta_key = meta_alias.get(raw_mk, raw_mk)
            pid_f = str(project_id or "").strip()
            if pid_f.lower() == "all":
                pid_f = ""
            res_meta = self.update_meta(
                sheet_name,
                meta_key,
                None,
                action="confirm",
                project_id=pid_f or None,
            )
            changed_meta = bool(res_meta.get("changed", True))
            return {
                "changed": changed_meta,
                "sheet": sheet_name,
                "column": col_s,
                "meta_key": meta_key,
                "confirmed": 1 if changed_meta else 0,
                "skipped_conflict": 0,
            }
        if col_s not in schema_by_key:
            raise ValueError(f"字段不存在：{sheet_name}.{col_s}")
        if schema_by_key[col_s].get("virtual"):
            raise ValueError(f"只读虚拟列不支持批量签认：{sheet_name}.{col_s}")

        sd = self.get_sheet(sheet_name)
        rows = sd["rows"]
        pid_filter = str(project_id or "").strip()
        if pid_filter.lower() == "all":
            pid_filter = ""

        def _is_guarded(val, pv) -> bool:
            if not isinstance(pv, dict):
                return False
            if pv.get("status") == "conflict" or cell_display_status(val, pv) == "conflict":
                return True
            if pv.get("require_explicit_choice"):
                return True
            if pv.get("guardrail_ok") is False:
                return True
            return False

        def _confirm_one(row_obj) -> dict:
            om = row_obj.setdefault("out", {})
            pm = row_obj.setdefault("prov", {})
            val = om.get(col_s)
            cur_pv = copy.deepcopy(pm.get(col_s)) or make_prov("extract", machine_value=val)
            cur_pv.setdefault("review_basis", _review_basis(val, cur_pv))
            new_pv = append_revision(
                cur_pv,
                action="batch_confirm",
                old_val=val,
                new_val=val,
                note="按列批量签认无误",
            )
            new_pv["status"] = "confirmed"
            new_pv["flag"] = None
            new_pv["conf"] = 1.0
            new_pv.pop("require_explicit_choice", None)
            note_txt = str(new_pv.get("note") or "")
            if "已人工确认" not in note_txt:
                new_pv["note"] = (note_txt + " · 已人工确认").lstrip(" ·")
            pm[col_s] = new_pv
            return new_pv

        confirmed = 0
        skipped_conflict = 0

        if sheet_name == "基本信息" and col_s in BASIC_PROJECT_COLS:
            # 工程级合并列按 project_id 原子签认并同步该工程所有子行
            by_pid: dict[str, list[dict]] = {}
            for r_idx, r in enumerate(rows):
                pid = str(r.get("project_id") or "").strip() or f"__row_{r_idx}"
                if pid_filter and pid != pid_filter:
                    continue
                by_pid.setdefault(pid, []).append(r)

            for pid, grp in by_pid.items():
                if any(_is_guarded((r.get("out") or {}).get(col_s), (r.get("prov") or {}).get(col_s)) for r in grp):
                    skipped_conflict += 1
                    continue
                has_pending = any(
                    cell_display_status((r.get("out") or {}).get(col_s), (r.get("prov") or {}).get(col_s))
                    in ("pending", "ai_pending")
                    for r in grp
                )
                if not has_pending:
                    continue
                # 以首个非空或首行作为同步基准，确保同工程子行状态与值一致
                canon_row = next((r for r in grp if (r.get("out") or {}).get(col_s) not in (None, "")), grp[0])
                canon_val = (canon_row.get("out") or {}).get(col_s)
                new_pv = _confirm_one(canon_row)
                for r in grp:
                    if r is canon_row:
                        continue
                    r.setdefault("out", {})[col_s] = canon_val
                    r.setdefault("prov", {})[col_s] = copy.deepcopy(new_pv)
                confirmed += 1
        else:
            for r in rows:
                if pid_filter and str(r.get("project_id") or "").strip() != pid_filter:
                    continue
                val = (r.get("out") or {}).get(col_s)
                pv = (r.get("prov") or {}).get(col_s)
                if _is_guarded(val, pv):
                    skipped_conflict += 1
                    continue
                ds = cell_display_status(val, pv)
                if ds in ("pending", "ai_pending"):
                    _confirm_one(r)
                    confirmed += 1

        if confirmed > 0:
            if sheet_name == "基本信息":
                self.sync_project_metadata_and_links()
            self.revisions.append({
                "sheet": sheet_name,
                "row": 0,
                "line_no": 1,
                "anchor": f"按列签认({confirmed}项)",
                "column": col_s,
                "old": "待复核",
                "value": f"已签认 {confirmed} 项",
                "kind": "批量签认",
                "time": datetime.now().strftime("%H:%M:%S"),
            })
            self.revisions = self.revisions[-500:]
            self.bump_revision()

        return {
            "changed": confirmed > 0,
            "sheet": sheet_name,
            "column": col_s,
            "confirmed": confirmed,
            "skipped_conflict": skipped_conflict,
        }

    def _log_rev(self, sheet, row_idx, row_obj, col_key, old_val, new_val, kind, batch_id: str = ""):
        out = row_obj.get("out") or {}
        anchor = out.get("杆塔号") or out.get("基础型号") or out.get("材料名称") or out.get("线路段名称") or f"第{row_idx + 1}行"
        rec = {
            "sheet": sheet,
            "row": row_idx,
            "line_no": row_idx + 1,
            "anchor": str(anchor)[:30],
            "column": col_key,
            "old": old_val,
            "value": new_val,
            "kind": kind,
            "time": datetime.now().strftime("%H:%M:%S"),
        }
        if batch_id:
            rec["batch_id"] = batch_id
        self.revisions.append(rec)
        self.revisions = self.revisions[-500:]

    @staticmethod
    def _coerce(value):
        if isinstance(value, str):
            s = value.strip()
            if s == "":
                return None
            try:
                f = float(s)
                return int(f) if f == int(f) else f
            except ValueError:
                return s
        return value

    def to_dict(self):
        out = {
            "version": 1,
            "sheets": self.sheets,
            "revisions": self.revisions,
            "excluded_gantries": self.excluded_gantries,
            "batch_history": self.batch_history,
            "revision": self.revision,
        }
        if self.signoff_note:
            out["signoff_note"] = self.signoff_note
        return out

    def load_dict(self, data: dict):
        self.reset()
        if not isinstance(data, dict):
            return
        for name, val in (data.get("sheets") or {}).items():
            if name in self.sheets and isinstance(val, dict):
                self.sheets[name] = {
                    "rows": list(val.get("rows") or []),
                    "missing_source": str(val.get("missing_source") or ""),
                    "source_files": list(val.get("source_files") or []),
                    "meta": dict(val.get("meta") or {}),
                }
        self.revisions = list(data.get("revisions") or [])
        self.excluded_gantries = list(data.get("excluded_gantries") or [])
        self.batch_history = list(data.get("batch_history") or [])
        self.signoff_note = str(data.get("signoff_note") or "").strip()
        if any((self.sheets[s].get("rows") or []) for s in SHEET_ORDER):
            self.sync_project_metadata_and_links()
        self.bump_revision()
        self.revision = int(data.get("revision", self.revision))

    @classmethod
    def from_dict(cls, data: dict) -> "ProjectTiziStore":
        store = cls()
        store.load_dict(data)
        return store
