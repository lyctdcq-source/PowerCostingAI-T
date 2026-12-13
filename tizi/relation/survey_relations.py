# -*- coding: utf-8 -*-
"""《勘测信息一览表》云南 2021 占地引擎、四级行政区划融合与毫秒级 DAG 增量重算器。

严格遵循《云南省输变电工程建设场地征用及清理费建设预算编制与计算规定（2021年版）（试行）》：
1. 永久占地（施工图预算阶段）：严格采用表7.1逐基公式
   `[正面根开 + 主柱宽 + 2m] × [侧面根开 + 主柱宽 + 2m] ÷ 666.67`（亩，4位小数，status="pending"），
   缺参数时严禁静默降级套用表1.1估概算参考指标（云南 2021 第 3.1.1.3 条红线）；
2. 临时占地：采用表2.1 / 表7.2 定额指标（35kV=0.92、110kV=1.40、220kV=2.56、500kV=3.13 亩/基）；
3. 单基多附着物面积封顶守恒：单基跨青苗/挂果林木/非挂果林木强制满足
   `∑(临时) ≤ 表2.1单基指标`、`∑(永久) ≤ 表7.1单基面积`；
4. 全程尊重 `is_human_protected()`，绝不覆写人工精修单元格，200+ 基重算耗时 < 50ms；
5. 提供显式触发的 `sync_forest_temp_to_v(store)`（将林木临时占地同步至 V 列以防漏计森林植被恢复费）。
"""
from __future__ import annotations

import math
import re
import time
from typing import Any

from ..aux_rules import load_aux_rules
from ..harness.store import is_human_protected
from ..provenance import make_evidence, make_prov

# 云南常见镇/街道 → [(州/市, 县/区), ...] 反查（支持同名乡镇多候选上下文消歧）
_YUNNAN_TOWN_TO_PARENTS: dict[str, list[tuple[str, str]]] = {
    "晋城街道": [("昆明市", "晋宁区")],
    "昆阳街道": [("昆明市", "晋宁区")],
    "宝峰街道": [("昆明市", "晋宁区")],
    "上蒜镇": [("昆明市", "晋宁区")],
    "六街镇": [("昆明市", "晋宁区")],
    "二街镇": [("昆明市", "晋宁区")],
    "双河彝族乡": [("昆明市", "晋宁区")],
    "夕阳彝族乡": [("昆明市", "晋宁区")],
    "七甸街道": [("昆明市", "呈贡区")],
    "汤池街道": [("昆明市", "宜良县")],
    "阳宗镇": [("昆明市", "宜良县")],
    "狗街镇": [("昆明市", "宜良县")],
    "匡远街道": [("昆明市", "宜良县")],
    "海口街道": [("昆明市", "西山区")],
    "凤麓街道": [("玉溪市", "澄江市")],
    "右所镇": [("玉溪市", "澄江市")],
    "龙街街道": [("玉溪市", "澄江市")],
    "九村镇": [("玉溪市", "澄江市")],
    # 云南典型重名乡镇（无上下文时严禁直接 confirmed，必须标 pending 提示重名歧义）
    "海口镇": [("昆明市", "西山区"), ("玉溪市", "澄江市")],
    "大庄镇": [("红河州", "开远市"), ("楚雄州", "双柏县")],
    "龙街镇": [("玉溪市", "澄江市"), ("楚雄州", "元谋县")],
    "新街镇": [("曲靖市", "会泽县"), ("红河州", "元阳县"), ("玉溪市", "元江县")],
    "旧城镇": [("玉溪市", "澄江市"), ("昭通市", "绥江县")],
    "太平镇": [("昆明市", "安宁市"), ("保山市", "施甸县"), ("红河州", "个旧市")],
    "板桥镇": [("保山市", "隆阳区"), ("曲靖市", "陆良县"), ("昆明市", "石林县")],
    "金山镇": [("楚雄州", "禄丰市"), ("昆明市", "禄劝县")],
    "新华乡": [("保山市", "腾冲市"), ("大理州", "鹤庆县"), ("丽江市", "宁蒗县")],
    "大坪镇": [("红河州", "元阳县"), ("临沧市", "镇康县")],
}
_YUNNAN_TOWN_TO_PARENT: dict[str, tuple[str, str]] = {
    k: v[0] for k, v in _YUNNAN_TOWN_TO_PARENTS.items() if len(v) == 1
}

_ATTACHMENT_SLOT_GROUPS = (
    ("青苗.种类", "青苗.占地面积（亩）", "青苗.占地类型", "青苗"),
    ("挂果类林木.种类", "挂果类林木.占地面积（亩）", "挂果类林木.占地类型", "挂果类林木"),
    ("非挂果类林木.种类", "非挂果类林木.占地面积（亩）", "非挂果类林木.占地类型", "非挂果类林木"),
)

_SURVEY_DEFAULT_COLS_V_AG = (
    "临时占地林地面积",
    "挖土方式",
    "接地土质类型",
    "排水沟土质类型",
    "尖峰及施工基面土质类型",
    "挡土墙土质类型",
    "护坡土质类型",
    "湿陷性黄土",
    "实际弃土距离.人运",
    "实际弃土距离.汽运",
    "实际取土距离.人运",
    "实际取土距离.汽运",
)


# 统一由 tizi.aux_rules.load_aux_rules 提供 mtime_ns 热加载与完整内置兜底


def _to_float(v: Any) -> float | None:
    if v in (None, ""):
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:\.\d+)?", str(v).replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _norm_kv_key(voltage_kv: Any) -> str:
    s = str(voltage_kv or "").strip()
    m = re.search(r"(\d+)", s)
    if not m:
        return ""
    return f"{int(m.group(1))}kV"


def is_feasibility_or_prelim_stage(design_stage: str) -> bool:
    """判定是否为可研估算 / 初设概算阶段（施工图/施设/施工图预算返回 False）。"""
    s = str(design_stage or "").strip()
    if not s:
        return False
    if any(k in s for k in ("施工图", "施设", "竣工")):
        return False
    return any(k in s for k in ("可研", "可行性研究", "估算", "初设", "初步设计", "概算"))


def is_construction_stage(design_stage: str) -> bool:
    """判定是否为施工图（施设）阶段（默认未注明时按施工图预算严格口径处理）。"""
    return not is_feasibility_or_prelim_stage(design_stage)


def calc_yn2021_permanent_area_mu(
    front_root_m: float | None,
    pillar_width_m: float | None,
    side_root_m: float | None = None,
    *,
    rules_cfg: dict | None = None,
) -> tuple[float | None, str]:
    """云南 2021 表7.1 永久占地面积公式（亩）：
    `[正面根开(m) + 主柱宽(m) + 2m] × [侧面根开(m) + 主柱宽(m) + 2m] ÷ 666.67`
    """
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    yn = cfg.get("yunnan_2021") or {}
    margin = float(yn.get("permanent_margin_per_axis_m", 2.0))
    sq_m_per_mu = float(yn.get("sq_m_per_mu", 666.67))

    fr = _to_float(front_root_m)
    pw = _to_float(pillar_width_m)
    sr = _to_float(side_root_m)

    missing = []
    if fr is None or fr <= 0:
        missing.append("杆塔正面根开(m)")
    if pw is None or pw <= 0:
        missing.append("基础主柱宽(m)")
    if missing:
        return None, f"缺少{'与'.join(missing)}"

    side_eff = sr if (sr is not None and sr > 0) else fr
    area_m2 = (fr + pw + margin) * (side_eff + pw + margin)
    area_mu = round(area_m2 / sq_m_per_mu, 4)
    side_note = "" if (sr is not None and sr > 0) else "（方形塔侧面根开=正面根开）"
    trace = (
        f"[({fr:g} + {pw:g} + {margin:g}) × ({side_eff:g} + {pw:g} + {margin:g})] "
        f"÷ {sq_m_per_mu:g} = {area_mu:.4f} 亩{side_note}"
    )
    return area_mu, trace


def get_yn2021_temp_area_mu(voltage_kv: Any, *, rules_cfg: dict | None = None) -> float | None:
    """云南 2021 附件1 表2.1 / 附录C 表7.2 单基临时占地指标（亩/基）。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    tbl = (cfg.get("yunnan_2021") or {}).get("table_2_1_temp_mu") or {}
    kv_key = _norm_kv_key(voltage_kv)
    val = tbl.get(kv_key)
    return round(float(val), 4) if val is not None else None


def get_yn2021_perm_ref_area_mu(
    voltage_kv: Any,
    circuit_type: str = "单回路",
    is_tension: bool = False,
    *,
    rules_cfg: dict | None = None,
) -> float | None:
    """云南 2021 附件1 表1.1 永久占地估概算参考指标（仅限可研估算/初设概算阶段！）。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    tbl = (cfg.get("yunnan_2021") or {}).get("table_1_1_permanent_ref_mu") or {}
    kv_key = _norm_kv_key(voltage_kv)
    sub = tbl.get(kv_key)
    if not isinstance(sub, dict):
        return None
    is_double = any(k in str(circuit_type or "") for k in ("双回", "四回", "多回"))
    c_lbl = "双回路" if is_double else "单回路"
    t_lbl = "耐张" if is_tension else "直线"
    val = sub.get(f"{c_lbl}{t_lbl}")
    return round(float(val), 4) if val is not None else None


def _is_tension_tower(tower_out: dict) -> bool:
    angle = _to_float(tower_out.get("线路转角度数（耐张），直线塔不填"))
    if angle is not None and angle > 0:
        return True
    mdl = str(tower_out.get("杆塔型号") or "").upper()
    if re.search(r"-(?:J|DJ|GJ|SJ|ZDJ|GFJ|NJ|SDJ)\d*", mdl):
        return True
    return False


def _extract_pillar_width_from_lib_row(lib_out: dict, gravity_col: str) -> tuple[float | None, str]:
    """从《基础库》单行按优先级提取 1 只基础主柱宽度(m)：灌注桩桩径 → 原状土直径 → 重力式配置列(默认立柱宽L列)。"""
    if not isinstance(lib_out, dict):
        return None, ""
    pile_d = _to_float(lib_out.get("灌注桩.桩直径(m)"))
    if pile_d is not None and pile_d > 0:
        return pile_d, f"灌注桩.桩直径={pile_d:g}m"
    orig_d = _to_float(lib_out.get("原状土.基础直径(m)"))
    if orig_d is not None and orig_d > 0:
        return orig_d, f"原状土.基础直径={orig_d:g}m"
    g_col = gravity_col or "重力式.立柱宽(m)"
    grav_v = _to_float(lib_out.get(g_col))
    if grav_v is not None and grav_v > 0:
        return grav_v, f"{g_col}={grav_v:g}m"
    return None, ""


def _resolve_tower_pillar_width(
    tid: str,
    fdn_det_by_tid: dict[str, dict],
    fdn_lib_by_model: dict[str, dict],
    gravity_col: str,
) -> tuple[float | None, str]:
    det = fdn_det_by_tid.get(tid)
    if not det:
        return None, ""
    det_out = det.get("out") if isinstance(det.get("out"), dict) else det
    widths: list[tuple[str, str, float, str]] = []
    for leg in ("A", "B", "C", "D"):
        m_raw = str(det_out.get(f"基础型号.{leg}腿") or "").replace("（", "(").replace("）", ")").strip().upper()
        if not m_raw:
            continue
        base_m = m_raw.split("(", 1)[0].strip()
        lib_row = fdn_lib_by_model.get(m_raw) or fdn_lib_by_model.get(base_m)
        if not lib_row:
            continue
        lib_out = lib_row.get("out") if isinstance(lib_row.get("out"), dict) else lib_row
        w_val, w_src = _extract_pillar_width_from_lib_row(lib_out, gravity_col)
        if w_val is not None and w_val > 0:
            widths.append((leg, m_raw, w_val, w_src))
    if not widths:
        return None, ""
    unique_ws = sorted({round(w, 4) for _, _, w, _ in widths})
    if len(unique_ws) == 1:
        w_col = widths[0][3] or "主柱宽"
        return unique_ws[0], f"{widths[0][1]}·{w_col}={unique_ws[0]:g}m"
    mean_w = round(sum(w for _, _, w, _ in widths) / len(widths), 4)
    detail = "/".join(f"{lg}:{m}({w:g}m)" for lg, m, w, _ in widths)
    return mean_w, f"四腿均值({detail})={mean_w:g}m"


def resolve_tower_pillar_width(
    tower_id: str,
    foundation_rows: list[dict] | dict[str, dict],
    foundation_lib_rows: list[dict] | dict[str, dict],
    rules_cfg: dict | None = None,
) -> tuple[float | None, str]:
    """公开稳定接口（供 `CHK-16` 与 `recalc_survey_land_area` 共享单一真源）：
    按塔号联查《基础明细表》与《基础库》，读取 `rules_cfg["survey"]["gravity_pillar_width_col"]`
    提取该塔四腿基础主柱宽（m）及溯源说明。兼容传入原始行列表或预索引字典。
    """
    tid = str(tower_id or "").strip().upper()
    if not tid or not foundation_rows or not foundation_lib_rows:
        return None, ""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    gravity_col = str((cfg.get("survey") or {}).get("gravity_pillar_width_col") or "重力式.立柱宽(m)")

    if isinstance(foundation_rows, dict):
        fdn_det_by_tid = {str(k).strip().upper(): v for k, v in foundation_rows.items() if v}
    else:
        fdn_det_by_tid = {}
        for fr in foundation_rows or []:
            if not isinstance(fr, dict):
                continue
            fo = fr.get("out") if isinstance(fr.get("out"), dict) else fr
            t_k = str(fo.get("杆塔号") or fr.get("row_id") or "").strip().upper()
            if t_k:
                fdn_det_by_tid[t_k] = fr

    if isinstance(foundation_lib_rows, dict):
        fdn_lib_by_model = {
            str(k).replace("（", "(").replace("）", ")").strip().upper(): v
            for k, v in foundation_lib_rows.items() if v
        }
    else:
        fdn_lib_by_model = {}
        for lr in foundation_lib_rows or []:
            if not isinstance(lr, dict):
                continue
            lo = lr.get("out") if isinstance(lr.get("out"), dict) else lr
            mdl = str(lo.get("基础型号") or lr.get("row_id") or "").replace("（", "(").replace("）", ")").strip().upper()
            if not mdl:
                continue
            fdn_lib_by_model[mdl] = lr
            base_m = str(lr.get("base_model") or mdl.split("(", 1)[0]).strip().upper()
            if base_m and base_m not in fdn_lib_by_model:
                fdn_lib_by_model[base_m] = lr

    return _resolve_tower_pillar_width(tid, fdn_det_by_tid, fdn_lib_by_model, gravity_col)


def _distribute_capped_area(total_cap: float, count: int) -> list[float]:
    """将单基上限面积均匀分配给 count 项附着物，严格保证 `sum(out) <= total_cap` 且保留 4 位小数。"""
    if count <= 0 or total_cap <= 0:
        return [0.0 for _ in range(max(0, count))]
    if count == 1:
        return [round(total_cap, 4)]
    unit = math.floor((total_cap / count) * 10000.0 + 1e-9) / 10000.0
    out = [unit for _ in range(count)]
    rem = round(total_cap - sum(out), 4)
    # 将舍入尾差加到首项，同时严格保证总和 <= total_cap
    if rem > 0 and round(sum(out) + rem, 4) <= round(total_cap, 4):
        out[0] = round(out[0] + rem, 4)
    return out


def recalc_survey_land_area(
    store,
    *,
    project_id: str | None = None,
    target_towers: list[str] | set[str] | tuple[str, ...] | None = None,
    rules_cfg: dict | None = None,
) -> dict[str, Any]:
    """毫秒级 DAG 增量重算《勘测信息一览表》云南 2021 永久/临时占地面积（亩）。

    - 支持 `target_towers` 精准增量重算指定杆塔（如手工编辑青苗/林木种类或占地类型后触发）；
    - 严格遵守单基跨 `F/J/N` 面积封顶守恒：`∑(临时) ≤ 表2.1`、`∑(永久) ≤ 表7.1`；
    - 施工图预算阶段缺根开或主柱宽时严禁静默降级表1.1，置 `None + pending`；
    - 严格尊重 `is_human_protected()`，绝不覆盖人工修订单元格。
    """
    t0 = time.perf_counter()
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    survey_cfg = cfg.get("survey") or {}
    gravity_col = str(survey_cfg.get("gravity_pillar_width_col") or "重力式.立柱宽(m)")
    yn_cfg = cfg.get("yunnan_2021") or {}
    formula_ver = str(yn_cfg.get("version") or "yn_2021_trial")

    survey_sheet = store.get_sheet("勘测信息一览表") or {}
    survey_rows = survey_sheet.get("rows") or []
    if not survey_rows:
        return {
            "ok": True,
            "updated_rows": 0,
            "updated_towers": 0,
            "skipped_human": 0,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "formula_version": formula_ver,
        }

    target_set: set[str] | None = None
    if target_towers is not None:
        target_set = {str(t or "").strip().upper() for t in target_towers if str(t or "").strip()}
        if not target_set:
            return {
                "ok": True,
                "updated_rows": 0,
                "updated_towers": 0,
                "skipped_human": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "formula_version": formula_ver,
            }

    # O(1) 索引构建：《基本信息》《杆塔明细表》《基础明细表》《基础库》
    basic_rows = (store.get_sheet("基本信息") or {}).get("rows") or []
    def pid_of(row):
        return str(row.get("project_id") or "").strip()

    basic_by_seg, basic_by_pid = {}, {}
    for br in basic_rows:
        bo = br.get("out") or {}
        seg = str(bo.get("线路段名称") or "").strip()
        pid = pid_of(br)
        if seg:
            basic_by_seg.setdefault((pid, seg), bo)
        basic_by_pid.setdefault(pid, bo)
    sole_pid = next(iter(basic_by_pid)) if len(basic_by_pid) == 1 else ""

    # 跨电压等级的单项工程可有同号塔。仅在唯一工程时补全空 project_id。
    def index_rows(sheet, column):
        index = {}
        for r in (store.get_sheet(sheet) or {}).get("rows") or []:
            key = str((r.get("out") or {}).get(column) or "").strip().upper()
            if key:
                bucket = index.setdefault(pid_of(r) or sole_pid, {})
                if column == "基础型号":
                    key = key.replace("（", "(").replace("）", ")")
                    bucket.setdefault(str(r.get("base_model") or key.split("(", 1)[0]).strip().upper(), r)
                bucket[key] = r
        return index

    towers = index_rows("杆塔明细表", "杆塔号")
    details = index_rows("基础明细表", "杆塔号")
    libraries = index_rows("基础库", "基础型号")
    groups = {}
    for idx, row in enumerate(survey_rows):
        pid = pid_of(row) or sole_pid
        if project_id and pid != str(project_id):
            continue
        out = row.get("out") or {}
        tid = str(row.get("tower_id") or out.get("杆塔号") or "").strip().upper()
        if tid and (target_set is None or tid in target_set):
            groups.setdefault((pid, tid), []).append((idx, row))

    survey_meta_stage = str((survey_sheet.get("meta") or {}).get("design_stage") or "").strip()
    updated_rows_set: set[int] = set()
    updated_towers = 0
    skipped_human = 0

    for (t_pid, tid), indexed_rows in groups.items():
        t_rec = towers.get(t_pid, {}).get(tid) or {}
        t_out = t_rec.get("out") or {}
        t_seg = str(t_out.get("线路段名称") or "").strip()
        b_out = basic_by_seg.get((t_pid, t_seg)) or basic_by_pid.get(t_pid) or basic_by_pid.get("") or {}

        province = str(b_out.get("省份和地区") or "").strip()
        if (province and "云南" not in province) or (not b_out and len(basic_by_pid) > 1):
            # 切换区域后不得复用先前自动推导的云南占地结果。
            for r_idx, row in indexed_rows:
                for _, area_col, _, _ in _ATTACHMENT_SLOT_GROUPS:
                    pv = (row.get("prov") or {}).get(area_col) or {}
                    if pv.get("method") == "derive" and not is_human_protected(pv):
                        row["out"][area_col] = None
                        row["prov"][area_col] = make_prov("derive", status="pending",
                            conf=0, machine_value=None, note="当前地区不适用云南占地规则，待补充当地依据")
                        updated_rows_set.add(r_idx)
            continue
        voltage_kv = b_out.get("电压等级") or ""
        circuit_type = str(b_out.get("回路类型") or "单回路")
        design_stage = str(b_out.get("设计阶段") or survey_meta_stage or "施工图预算")
        is_prelim = is_feasibility_or_prelim_stage(design_stage)

        # 收集该塔所有需要计算的临时 / 永久附着物槽位（同时清理已清空种类的非人工推导旧值）
        temp_slots: list[tuple[int, dict, str, str]] = []
        perm_slots: list[tuple[int, dict, str, str]] = []
        tower_touched = False
        for r_idx, row in indexed_rows:
            out = row.setdefault("out", {})
            prov = row.setdefault("prov", {})
            for kind_col, area_col, occ_col, grp_lbl in _ATTACHMENT_SLOT_GROUPS:
                has_kind = bool(str(out.get(kind_col) or "").strip())
                occ = str(out.get(occ_col) or "").strip()
                if not has_kind:
                    pv_a = prov.get(area_col)
                    if out.get(area_col) is not None and not is_human_protected(pv_a) and (pv_a or {}).get("method") == "derive":
                        out[area_col] = None
                        prov[area_col] = make_prov(
                            "derive", conf=0.0, status="empty", unit="亩",
                            machine_value=None, note="附着物种类已清空，同步清零机器推导占地面积",
                        )
                        updated_rows_set.add(r_idx)
                        tower_touched = True
                    continue
                if occ == "临时":
                    temp_slots.append((r_idx, row, area_col, grp_lbl))
                elif occ == "永久":
                    perm_slots.append((r_idx, row, area_col, grp_lbl))

        if not temp_slots and not perm_slots:
            if tower_touched:
                updated_towers += 1
            continue

        # 1) 临时占地面积重算（表2.1 单基封顶守恒）
        if temp_slots:
            temp_cap = get_yn2021_temp_area_mu(voltage_kv, rules_cfg=cfg)
            human_temp_sum = 0.0
            editable_temp: list[tuple[int, dict, str, str]] = []
            for slot in temp_slots:
                r_idx, row, area_col, grp_lbl = slot
                pv = (row.get("prov") or {}).get(area_col)
                if is_human_protected(pv):
                    skipped_human += 1
                    hv = _to_float((row.get("out") or {}).get(area_col))
                    if hv is not None and hv > 0:
                        human_temp_sum += hv
                else:
                    editable_temp.append(slot)

            if editable_temp:
                if temp_cap is not None:
                    avail = max(0.0, round(temp_cap - human_temp_sum, 4))
                    shares = _distribute_capped_area(avail, len(editable_temp))
                    total_slots_n = len(temp_slots)
                    for (r_idx, row, area_col, grp_lbl), share_v in zip(editable_temp, shares):
                        out = row.setdefault("out", {})
                        prov = row.setdefault("prov", {})
                        out[area_col] = share_v
                        split_txt = (
                            f"（单基共 {total_slots_n} 项临时附着物，封顶分摊 ≤ {temp_cap:g} 亩）"
                            if total_slots_n > 1 else ""
                        )
                        trace = (
                            f"云南2021表2.1({_norm_kv_key(voltage_kv)}={temp_cap:g}亩)"
                            + (f" ÷ {total_slots_n} = {share_v:.4f} 亩" if total_slots_n > 1 else f" = {share_v:.4f} 亩")
                        )
                        prov[area_col] = make_prov(
                            "derive",
                            conf=0.90,
                            status="pending",
                            unit="亩",
                            machine_value=share_v,
                            note=f"云南2021表2.1临时占地指标（{_norm_kv_key(voltage_kv)}单基上限{temp_cap:g}亩）{split_txt}，待外业复核",
                            formula_trace=trace,
                            evidences=(prov.get(area_col) or {}).get("evidences") or [],
                        )
                        updated_rows_set.add(r_idx)
                        tower_touched = True
                else:
                    for r_idx, row, area_col, grp_lbl in editable_temp:
                        out = row.setdefault("out", {})
                        prov = row.setdefault("prov", {})
                        out[area_col] = None
                        prov[area_col] = make_prov(
                            "derive",
                            conf=0.0,
                            status="pending",
                            unit="亩",
                            machine_value=None,
                            note="缺少电压等级（35/110/220/500kV），无法查云南2021表2.1临时占地指标",
                            formula_trace="缺电压等级 → None",
                        )
                        updated_rows_set.add(r_idx)
                        tower_touched = True

        # 2) 永久占地面积重算（施工图严守表7.1，缺参禁降级表1.1；可研/初设查表1.1）
        if perm_slots:
            human_perm_sum = 0.0
            editable_perm: list[tuple[int, dict, str, str]] = []
            for slot in perm_slots:
                r_idx, row, area_col, grp_lbl = slot
                pv = (row.get("prov") or {}).get(area_col)
                if is_human_protected(pv):
                    skipped_human += 1
                    hv = _to_float((row.get("out") or {}).get(area_col))
                    if hv is not None and hv > 0:
                        human_perm_sum += hv
                else:
                    editable_perm.append(slot)

            if editable_perm:
                perm_cap: float | None = None
                perm_trace = ""
                perm_note_head = ""

                if is_prelim:
                    is_tens = _is_tension_tower(t_out)
                    perm_cap = get_yn2021_perm_ref_area_mu(voltage_kv, circuit_type, is_tens, rules_cfg=cfg)
                    if perm_cap is not None:
                        perm_trace = (
                            f"云南2021表1.1({_norm_kv_key(voltage_kv)}/"
                            f"{'双回路' if '双回' in circuit_type else '单回路'}/"
                            f"{'耐张' if is_tens else '直线'}) = {perm_cap:.4f} 亩"
                        )
                        perm_note_head = f"{design_stage}阶段按云南2021表1.1估概算参考指标计算"
                    else:
                        perm_note_head = f"{design_stage}阶段缺少电压等级，无法查表1.1参考指标"
                else:
                    front_root = _to_float(t_out.get("基础正面根开（m）"))
                    side_root = _to_float(t_out.get("基础侧面根开（m）") or (t_rec.get("meta") or {}).get("side_root_m"))
                    pillar_w, pillar_src = _resolve_tower_pillar_width(
                        tid, details.get(t_pid, {}), libraries.get(t_pid) or libraries.get("", {}), gravity_col)
                    perm_cap, calc_desc = calc_yn2021_permanent_area_mu(
                        front_root, pillar_w, side_root, rules_cfg=cfg,
                    )
                    if perm_cap is not None:
                        perm_trace = f"{calc_desc}（{pillar_src}）"
                        perm_note_head = "云南2021表7.1施工图逐基公式计算（严格÷666.67转亩）"
                    else:
                        perm_trace = f"施工图预算阶段{calc_desc} → None（严禁降级表1.1）"
                        perm_note_head = (
                            f"施工图预算阶段{calc_desc}；按云南2021第3.1.1.3条严禁静默降级套用表1.1估概算指标，请补全根开或基础库主柱宽后重算"
                        )

                total_perm_n = len(perm_slots)
                if perm_cap is not None:
                    avail_p = max(0.0, round(perm_cap - human_perm_sum, 4))
                    shares_p = _distribute_capped_area(avail_p, len(editable_perm))
                    for (r_idx, row, area_col, grp_lbl), share_v in zip(editable_perm, shares_p):
                        out = row.setdefault("out", {})
                        prov = row.setdefault("prov", {})
                        out[area_col] = share_v
                        split_txt = (
                            f"（单基共 {total_perm_n} 项永久附着物，封顶分摊 ≤ {perm_cap:.4f} 亩）"
                            if total_perm_n > 1 else ""
                        )
                        trace_i = (
                            f"{perm_trace} ÷ {total_perm_n} = {share_v:.4f} 亩"
                            if total_perm_n > 1 else perm_trace
                        )
                        prov[area_col] = make_prov(
                            "derive",
                            conf=0.92,
                            status="pending",
                            unit="亩",
                            machine_value=share_v,
                            note=f"{perm_note_head}{split_txt}，待人工复核",
                            formula_trace=trace_i,
                            evidences=(prov.get(area_col) or {}).get("evidences") or [],
                        )
                        updated_rows_set.add(r_idx)
                        tower_touched = True
                else:
                    for r_idx, row, area_col, grp_lbl in editable_perm:
                        out = row.setdefault("out", {})
                        prov = row.setdefault("prov", {})
                        out[area_col] = None
                        prov[area_col] = make_prov(
                            "derive",
                            conf=0.0,
                            status="pending",
                            unit="亩",
                            machine_value=None,
                            note=perm_note_head,
                            formula_trace=perm_trace,
                            evidences=(prov.get(area_col) or {}).get("evidences") or [],
                        )
                        updated_rows_set.add(r_idx)
                        tower_touched = True

        if tower_touched:
            updated_towers += 1

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "updated_rows": len(updated_rows_set),
        "updated_towers": updated_towers,
        "skipped_human": skipped_human,
        "elapsed_ms": elapsed_ms,
        "formula_version": formula_ver,
    }


def sync_forest_temp_to_v(
    store,
    *,
    project_id: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """显式人工触发动作：将同塔林木临时占地（J 列挂果 + N 列非挂果）合计同步至 V 列「临时占地林地面积」。

    用于防范造价软件按 V 列计取森林植被恢复费时的漏项风险；默认关闭，由用户点击按钮触发。
    """
    survey_sheet = store.get_sheet("勘测信息一览表") or {}
    survey_rows = survey_sheet.get("rows") or []
    groups: dict[str, list[tuple[int, dict]]] = {}
    for idx, row in enumerate(survey_rows):
        if project_id and str(row.get("project_id") or "") != str(project_id):
            continue
        out = row.get("out") or {}
        tid = str(row.get("tower_id") or out.get("杆塔号") or "").strip().upper()
        if not tid:
            continue
        groups.setdefault(tid, []).append((idx, row))

    updated_rows = 0
    updated_towers = 0
    skipped_human = 0

    for tid, indexed_rows in groups.items():
        forest_temp_parts: list[tuple[str, float]] = []
        for _, row in indexed_rows:
            out = row.get("out") or {}
            if str(out.get("挂果类林木.占地类型") or "").strip() == "临时":
                v_f = _to_float(out.get("挂果类林木.占地面积（亩）"))
                if v_f is not None and v_f > 0:
                    forest_temp_parts.append((f"挂果({out.get('挂果类林木.种类') or '林木'})", v_f))
            if str(out.get("非挂果类林木.占地类型") or "").strip() == "临时":
                v_nf = _to_float(out.get("非挂果类林木.占地面积（亩）"))
                if v_nf is not None and v_nf > 0:
                    forest_temp_parts.append((f"非挂果({out.get('非挂果类林木.种类') or '林木'})", v_nf))

        if not forest_temp_parts:
            continue

        total_forest_temp = round(sum(v for _, v in forest_temp_parts), 4)
        first_idx, first_row = indexed_rows[0]
        prov = first_row.setdefault("prov", {})
        cur_pv = prov.get("临时占地林地面积")
        if not overwrite and is_human_protected(cur_pv):
            skipped_human += 1
            continue

        out = first_row.setdefault("out", {})
        out["临时占地林地面积"] = total_forest_temp
        trace = " + ".join(f"{lbl}:{v:g}" for lbl, v in forest_temp_parts) + f" = {total_forest_temp:g} 亩"
        prov["临时占地林地面积"] = make_prov(
            "manual",
            conf=1.0,
            status="confirmed",
            unit="亩",
            machine_value=total_forest_temp,
            note="用户主动触发由林木临时占地面积（J/N列）同步至 V 列（供森林植被恢复费计取核对）",
            formula_trace=trace,
        )
        updated_rows += 1
        updated_towers += 1

    return {
        "ok": True,
        "updated_rows": updated_rows,
        "updated_towers": updated_towers,
        "skipped_human": skipped_human,
    }


def _build_admin_reverse_map(
    rules_cfg: dict | None = None,
) -> tuple[dict[str, str], dict[str, list[tuple[str, str]]], list[str]]:
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    tree = (cfg.get("attachments_dict") or {}).get("yunnan_admin_tree") or {}
    county_to_city: dict[str, str] = {}
    town_to_parents: dict[str, list[tuple[str, str]]] = {
        k: list(v) for k, v in _YUNNAN_TOWN_TO_PARENTS.items()
    }
    cities: list[str] = []
    for city, subs in tree.items():
        city_s = str(city).strip()
        if not city_s:
            continue
        cities.append(city_s)
        for sub in subs or []:
            sub_s = str(sub).strip()
            if not sub_s:
                continue
            if sub_s.endswith(("街道", "镇", "乡")):
                cands = town_to_parents.setdefault(sub_s, [])
                if not any(pc == city_s for pc, _ in cands):
                    cands.append((city_s, ""))
            else:
                county_to_city[sub_s] = city_s
                # 简称兜底（如 晋宁 -> 昆明市）
                short = re.sub(r"(?:区|县|市)$", "", sub_s)
                if len(short) >= 2:
                    county_to_city.setdefault(short, city_s)
    return county_to_city, town_to_parents, cities


_ADMIN_CITY_RE = re.compile(r"([\u4e00-\u9fff]{2,8}(?:市|自治州|州|地区))")
_ADMIN_COUNTY_RE = re.compile(r"([\u4e00-\u9fff]{2,8}(?:区|自治县|县|市))")
_ADMIN_TOWN_RE = re.compile(r"([\u4e00-\u9fff]{2,10}(?:街道办事处|街道|镇|民族乡|彝族乡|回族乡|苗族乡|乡))")
_ADMIN_VILLAGE_RE = re.compile(r"([\u4e00-\u9fff]{2,12}(?:村委会|村民委员会|社区|居委会|行政村|村))")


def _disambiguate_town_parent(
    town_name: str,
    candidates: list[tuple[str, str]],
    *,
    parsed_city: str | None = None,
    parsed_county: str | None = None,
    context_city: str = "",
    context_county: str = "",
) -> tuple[str | None, str | None, bool, list[str], str]:
    """根据已解析或工程/相邻塔上下文消歧同名乡镇。

    返回 `(city, county, is_ambiguous, candidate_labels, ambiguous_note)`。
    """
    if not candidates:
        return parsed_city, parsed_county, False, [], ""
    if len(candidates) == 1:
        p_city, p_county = candidates[0]
        return (parsed_city or p_city or None), (parsed_county or p_county or None), False, [], ""

    def _match_list(pool: list[tuple[str, str]], c_hint: str, co_hint: str) -> list[tuple[str, str]]:
        c_h = str(c_hint or "").strip()
        co_h = str(co_hint or "").strip()
        res = list(pool)
        if co_h:
            co_short = re.sub(r"(?:区|县|市)$", "", co_h)
            narrowed = [
                (pc, pco) for pc, pco in res
                if pco == co_h or (co_short and len(co_short) >= 2 and pco.startswith(co_short))
            ]
            if narrowed:
                res = narrowed
        if c_h and len(res) > 1:
            c_short = re.sub(r"(?:市|自治州|州)$", "", c_h)
            narrowed = [
                (pc, pco) for pc, pco in res
                if pc == c_h or (c_short and len(c_short) >= 2 and pc.startswith(c_short))
            ]
            if narrowed:
                res = narrowed
        elif c_h and not co_h:
            c_short = re.sub(r"(?:市|自治州|州)$", "", c_h)
            narrowed = [
                (pc, pco) for pc, pco in res
                if pc == c_h or (c_short and len(c_short) >= 2 and pc.startswith(c_short))
            ]
            if narrowed:
                res = narrowed
        return res

    # 1) 优先用文本自身显式写出的州/市/县消歧
    if parsed_city or parsed_county:
        m_self = _match_list(candidates, parsed_city or "", parsed_county or "")
        if len(m_self) == 1:
            p_city, p_county = m_self[0]
            return (parsed_city or p_city or None), (parsed_county or p_county or None), False, [], ""

    # 2) 用当前工程或相邻塔已锁定的州/市/县上下文消歧
    if context_city or context_county:
        m_ctx = _match_list(candidates, context_city, context_county)
        if len(m_ctx) == 1:
            p_city, p_county = m_ctx[0]
            return (parsed_city or p_city or None), (parsed_county or p_county or None), False, [], ""

    # 3) 无有效上下文且命中重名乡镇：严禁瞎猜，标记重名歧义交由人工核选
    labels = [f"{pc}{pco}" for pc, pco in candidates]
    note = f"重名乡镇「{town_name}」存在多个归属候选（{' / '.join(labels)}），缺少州/市/县上下文无法唯一确定，请人工核选"
    return parsed_city, parsed_county, True, labels, note


def resolve_admin_hierarchy(
    place_text: str,
    *,
    fallback_city: str = "",
    fallback_county: str = "",
    fallback_town: str = "",
    context_city: str = "",
    context_county: str = "",
    rules_cfg: dict | None = None,
) -> dict[str, Any]:
    """将地名片段（如「晋城街道」「昆明市晋宁区晋城街道东门村」「海口镇」）解析并向上补全四级行政区划。

    支持云南重名乡镇（如「海口镇」既属昆明西山区又属玉溪澄江市）基于工程/相邻塔上下文消歧；
    无上下文且命中重名乡镇时，返回 `ambiguous=True` 与 `ambiguous_note`，不强制硬归属单一市县。
    """
    county_to_city, town_to_parents, cities = _build_admin_reverse_map(rules_cfg)
    raw = re.sub(r"^(?:中国)?(?:云南省?|贵州省?|广东省?|广西壮族自治区|广西|海南省?)", "", str(place_text or "").strip())
    raw = re.sub(r"[\s,，、/]+", "", raw)

    city: str | None = None
    county: str | None = None
    town: str | None = None
    village: str | None = None
    ambiguous = False
    ambiguous_candidates: list[str] = []
    ambiguous_note = ""

    eff_ctx_city = str(context_city or fallback_city or "").strip()
    eff_ctx_county = str(context_county or fallback_county or "").strip()

    rem = raw
    # 1) 优先精确命中云南已知州/市
    for c in sorted(cities, key=len, reverse=True):
        if c in rem:
            city = c
            rem = rem.replace(c, "", 1)
            break
        short_c = re.sub(r"(?:市|自治州|州)$", "", c)
        if len(short_c) >= 2 and rem.startswith(short_c):
            city = c
            rem = rem[len(short_c):]
            break

    # 2) 精确命中云南已知县/市/区
    for cnty in sorted((k for k in county_to_city if k.endswith(("区", "县", "市"))), key=len, reverse=True):
        if cnty in rem:
            county = cnty
            if not city:
                city = county_to_city[cnty]
            rem = rem.replace(cnty, "", 1)
            break

    # 3) 匹配已知镇/街道反查上级州/市/县（支持重名乡镇上下文消歧）
    for t_name, parents in sorted(town_to_parents.items(), key=lambda kv: len(kv[0]), reverse=True):
        if t_name in rem:
            town = t_name
            city, county, ambiguous, ambiguous_candidates, ambiguous_note = _disambiguate_town_parent(
                t_name,
                parents,
                parsed_city=city,
                parsed_county=county,
                context_city=eff_ctx_city,
                context_county=eff_ctx_county,
            )
            rem = rem.replace(t_name, "", 1)
            break

    # 4) 通用正则补全（兼容省外或词典未收录镇/村）
    if not city:
        mc = _ADMIN_CITY_RE.search(rem)
        if mc and mc.group(1) != county:
            cand = mc.group(1)
            if cand in county_to_city:
                county = cand
                city = county_to_city[cand]
            else:
                city = cand
            rem = rem.replace(mc.group(1), "", 1)

    if not county:
        mco = _ADMIN_COUNTY_RE.search(rem)
        if mco:
            cand = mco.group(1)
            if not cand.endswith(("街道", "镇", "乡")):
                county = cand
                if not city and cand in county_to_city:
                    city = county_to_city[cand]
                rem = rem.replace(cand, "", 1)

    if not town:
        mt = _ADMIN_TOWN_RE.search(rem)
        if mt:
            town = mt.group(1).replace("街道办事处", "街道")
            parents = town_to_parents.get(town)
            if parents:
                city, county, ambiguous, ambiguous_candidates, ambiguous_note = _disambiguate_town_parent(
                    town,
                    parents,
                    parsed_city=city,
                    parsed_county=county,
                    context_city=eff_ctx_city,
                    context_county=eff_ctx_county,
                )
            rem = rem.replace(mt.group(1), "", 1)

    if not village:
        mv = _ADMIN_VILLAGE_RE.search(rem)
        if mv:
            village = mv.group(1)

    # 5) 向上/默认兜底补全（重名歧义且未消歧时严禁拿不匹配的兜底市县强填）
    if not ambiguous:
        if not county and fallback_county:
            county = fallback_county
        if not city and county and county in county_to_city:
            city = county_to_city[county]
        if not city and fallback_city:
            city = fallback_city
        if not town and fallback_town:
            town = fallback_town

    return {
        "city": city or None,
        "county": county or None,
        "town": town or None,
        "village": village or None,
        "ambiguous": ambiguous,
        "ambiguous_candidates": ambiguous_candidates,
        "ambiguous_note": ambiguous_note,
    }


def _has_admin_value(adm: dict[str, Any] | None) -> bool:
    if not isinstance(adm, dict):
        return False
    return any(bool(adm.get(k)) for k in ("city", "county", "town", "village"))


def apply_survey_relations(
    store,
    *,
    elec_tower_data: dict | None = None,
    manual_info: dict | None = None,
    rules_cfg: dict | None = None,
) -> dict[str, Any]:
    """统一执行《勘测信息一览表》跨表属性关系：
    1. 融合电气杆塔明细表「经过地名」+ 说明书工程所在地 + 云南行政区划树补全 R~U（支持重名乡镇上下文消歧与 pending 告警）；
    2. 按开关 `survey.fill_default_cols_explicitly` 控制 V..AG（默认留空交由造价软件读内置默认）；
    3. 调用 `recalc_survey_land_area(store)` 重算云南 2021 永久/临时占地面积。
    """
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    survey_cfg = cfg.get("survey") or {}
    fill_explicit_defaults = bool(survey_cfg.get("fill_default_cols_explicitly", False))

    survey_sheet = store.get_sheet("勘测信息一览表") or {}
    survey_rows = survey_sheet.get("rows") or []
    if not survey_rows:
        return {"ok": True, "admin_updated": 0, "defaults_updated": 0, "land_recalc": {"updated_rows": 0, "elapsed_ms": 0.0}}

    elec_towers = (elec_tower_data or {}).get("towers") or {}
    m_info = manual_info or {}
    fb_place_text = str(m_info.get("location_text") or m_info.get("province") or "").strip()
    fb_admin = resolve_admin_hierarchy(
        fb_place_text,
        fallback_city=str(m_info.get("city") or ""),
        fallback_county=str(m_info.get("county") or ""),
        fallback_town=str(m_info.get("town") or ""),
        rules_cfg=cfg,
    )

    # 基础明细表索引（供开启 fill_default_cols_explicitly 时判断排水沟/小平台/挡土墙/护坡是否存在）
    fdn_det_by_tid: dict[str, dict] = {}
    for fr in (store.get_sheet("基础明细表") or {}).get("rows") or []:
        fo = fr.get("out") or {}
        tid = str(fo.get("杆塔号") or "").strip().upper()
        if tid:
            fdn_det_by_tid[tid] = fo

    # 按塔号分组
    groups: list[tuple[str, list[dict]]] = []
    group_map: dict[str, list[dict]] = {}
    for row in survey_rows:
        out = row.get("out") or {}
        tid = str(row.get("tower_id") or out.get("杆塔号") or "").strip().upper()
        if not tid:
            continue
        if tid not in group_map:
            group_map[tid] = []
            groups.append((tid, group_map[tid]))
        group_map[tid].append(row)

    # 预扫描同工程各塔已明确锁定的州/市/县上下文（供前后相邻塔对重名乡镇如「海口镇」双向消歧）
    seg_locked_ctx: dict[str, tuple[str, str]] = {}
    for tid, t_rows in groups:
        seg_key = str(t_rows[0].get("project_id") or "")
        if seg_key in seg_locked_ctx:
            continue
        first_out = t_rows[0].get("out") or {}
        if first_out.get("地点.州（市）") or first_out.get("地点.县（市、区）"):
            seg_locked_ctx[seg_key] = (
                str(first_out.get("地点.州（市）") or ""),
                str(first_out.get("地点.县（市、区）") or ""),
            )
            continue
        elec_rec = elec_towers.get(tid) or {}
        loc_probe = str(elec_rec.get("location_name") or elec_rec.get("place_name") or "").strip()
        if loc_probe:
            adm_probe = resolve_admin_hierarchy(
                loc_probe,
                fallback_city=fb_admin.get("city") or "",
                fallback_county=fb_admin.get("county") or "",
                rules_cfg=cfg,
            )
            if not adm_probe.get("ambiguous") and (adm_probe.get("city") or adm_probe.get("county")):
                seg_locked_ctx[seg_key] = (
                    str(adm_probe.get("city") or ""),
                    str(adm_probe.get("county") or ""),
                )

    admin_updated = 0
    defaults_updated = 0
    last_seg_admin: dict[str, dict[str, Any]] = {}

    for tid, t_rows in groups:
        first_row = t_rows[0]
        first_out = first_row.setdefault("out", {})
        first_prov = first_row.setdefault("prov", {})
        seg_key = str(first_row.get("project_id") or "")

        # 1) R~U 行政区划融合（电气塔位表「经过地名」优先 → 相邻塔继承 → 说明书兜底）
        elec_rec = elec_towers.get(tid) or {}
        loc_name = str(elec_rec.get("location_name") or elec_rec.get("place_name") or "").strip()
        prev_adm = last_seg_admin.get(seg_key) or {}
        locked_c, locked_co = seg_locked_ctx.get(seg_key, ("", ""))
        ctx_city = str(prev_adm.get("city") or locked_c or fb_admin.get("city") or "")
        ctx_county = str(prev_adm.get("county") or locked_co or fb_admin.get("county") or "")

        if loc_name:
            resolved = resolve_admin_hierarchy(
                loc_name,
                fallback_city=fb_admin.get("city") or "",
                fallback_county=fb_admin.get("county") or "",
                context_city=ctx_city,
                context_county=ctx_county,
                rules_cfg=cfg,
            )
            ev_loc = make_evidence(
                "电气部分杆塔明细表·经过地名",
                str(elec_rec.get("rel") or ""),
                page=elec_rec.get("page"),
                bbox=elec_rec.get("location_bbox"),
                raw_text=f"{tid} 经过地名：{loc_name}",
            )
            if resolved.get("ambiguous"):
                src_conf, src_status = 0.55, "pending"
                src_note = str(resolved.get("ambiguous_note") or f"经过地名「{loc_name}」命中重名乡镇，待人工确认")
            else:
                src_conf, src_status = 0.95, "confirmed"
                src_note = f"电气杆塔明细表经过地名「{loc_name}」结合行政区划树补全"
                if resolved.get("city") or resolved.get("county"):
                    last_seg_admin[seg_key] = resolved
        elif seg_key in last_seg_admin and _has_admin_value(last_seg_admin[seg_key]):
            resolved = dict(last_seg_admin[seg_key])
            ev_loc = None
            src_conf, src_status, src_note = 0.82, "pending", "由同工程相邻杆塔经过地名顺延继承，请复核"
        elif _has_admin_value(fb_admin):
            resolved = dict(fb_admin)
            ev_loc = None
            src_conf, src_status, src_note = 0.85, "pending", "由设计说明书工程所在地兜底填充，镇/村待核补"
        else:
            resolved = {}
            ev_loc = None
            src_conf, src_status, src_note = 0.0, "empty", ""

        is_ambig = bool(resolved.get("ambiguous"))
        for col_k, admin_k in (
            ("地点.州（市）", "city"),
            ("地点.县（市、区）", "county"),
            ("地点.镇（街道）", "town"),
            ("地点.村（社区）", "village"),
        ):
            val = resolved.get(admin_k)
            if is_human_protected(first_prov.get(col_k)):
                continue
            if val:
                if not first_out.get(col_k):
                    first_out[col_k] = val
                    first_prov[col_k] = make_prov(
                        "extract" if loc_name else "derive",
                        conf=src_conf,
                        status=src_status,
                        machine_value=val,
                        note=src_note,
                        evidences=[ev_loc] if ev_loc else [],
                    )
                    admin_updated += 1
            elif is_ambig and admin_k in ("city", "county") and not first_out.get(col_k):
                first_out.setdefault(col_k, None)
                first_prov[col_k] = make_prov(
                    "extract" if loc_name else "derive",
                    conf=0.0,
                    status="pending",
                    machine_value=None,
                    note=src_note,
                    evidences=[ev_loc] if ev_loc else [],
                )

        # 2) V..AG 默认值列策略（fill_default_cols_explicitly=False 时保持原生留空，不硬写）
        if not fill_explicit_defaults:
            for r in t_rows:
                ro = r.setdefault("out", {})
                rp = r.setdefault("prov", {})
                for dk in _SURVEY_DEFAULT_COLS_V_AG:
                    if is_human_protected(rp.get(dk)):
                        continue
                    if ro.get(dk) is not None:
                        ro[dk] = None
                        rp[dk] = make_prov(
                            "constant", conf=1.0, status="empty", machine_value=None,
                            note="模板原生留空由造价软件读取内置默认（survey.fill_default_cols_explicitly=false）",
                        )
        else:
            # 显式开启浅表层土质辅助推导：仅取 <= 1.5m 表层主土质，全部标 pending
            shallow_soil = None
            for r in t_rows:
                ro = r.get("out") or {}
                dep = _to_float(ro.get("基础土质.分层深(m)"))
                s_val = ro.get("基础土质.土质类型")
                if s_val and (dep is None or dep <= 1.5):
                    shallow_soil = s_val
                    break
            fdn_out = fdn_det_by_tid.get(tid) or {}
            aux_col_checks = (
                ("接地土质类型", True),
                ("排水沟土质类型", bool(fdn_out.get("排水沟.长度（m）"))),
                ("尖峰及施工基面土质类型", bool(fdn_out.get("尖峰及施工基面.挖土方量(m³)"))),
                ("挡土墙土质类型", bool(fdn_out.get("挡土墙.规格说明"))),
                ("护坡土质类型", bool(fdn_out.get("护坡.面积或方量"))),
            )
            for dk, should_fill in aux_col_checks:
                if not should_fill or not shallow_soil or is_human_protected(first_prov.get(dk)):
                    continue
                first_out[dk] = shallow_soil
                first_prov[dk] = make_prov(
                    "derive", conf=0.80, status="pending", machine_value=shallow_soil,
                    note="显式开启浅表层(≤1.5m)土质辅助推导，待人工确认",
                )
                defaults_updated += 1
            if not is_human_protected(first_prov.get("湿陷性黄土")) and first_out.get("湿陷性黄土") is None:
                first_out["湿陷性黄土"] = "否"
                first_prov["湿陷性黄土"] = make_prov(
                    "constant", conf=0.80, status="pending", machine_value="否",
                    note="南方/云南非黄土区辅助推导默认，待确认",
                )
                defaults_updated += 1

    land_res = recalc_survey_land_area(store, rules_cfg=cfg)
    return {
        "ok": True,
        "admin_updated": admin_updated,
        "defaults_updated": defaults_updated,
        "land_recalc": land_res,
    }
