# -*- coding: utf-8 -*-
"""《杆塔明细表》属性关系：以《电气部分杆塔明细表》为主资料（P10），结构配置表/电阻率推导为备选（P20）。

对应实现方案 3.3 节：
- tower.ground_model / tower.ground_depth_m（K、M 列）：P10 电气塔位表逐塔读取，覆盖按电阻率推导的候选；
- tower.ground_length_m / tower.ground_galvanized_t（L、N 列）：以已裁决的完整接地型号查《防雷接地装置图》
  材料表，A 后缀取括号内总重；
- tower.crossing.*（O:S 列）：电气塔位表档距位置的「被交叉跨（穿）越物」，归属大号塔，按母版下拉枚举映射；
- tower.no / tower.model / tower.angle_deg：与结构配置表互校，不一致标待核并保留双方候选。

扫描件经 OCR 读取，识别值都经过格式与图册校验；校验不过时不改写原值，只标待核。
"""
from __future__ import annotations

import re

from ..extractors.electrical_tower import main_crossing, normalize_tower_no
from ..extractors.grounding import lookup_ground_spec
from ..harness.store import is_human_protected
from ..provenance import make_evidence, make_prov

SHEET = "杆塔明细表"
REL_GROUND = "tower.ground_model"
REL_CROSSING = "tower.crossing"
COL_MODEL = "杆塔型号"
COL_ANGLE = "线路转角度数（耐张），直线塔不填"
COL_WEIGHT = "杆塔.全重(t)"
COL_ROOT = "基础正面根开（m）"
COL_GM, COL_GL, COL_GD, COL_GW = ("接地装置.型号", "接地装置.长度（m）", "接地装置.埋深（m）",
                                  "接地装置.常规接地镀锌接地材料重量（t）")
COL_HS_FLAG = "是否含高强钢"
COL_HS_GRADE = "高强钢型号"
COL_GH_TYPE = "水平接地体.类型"
COL_GH_AGENT = "水平接地体.是否使用降阻剂"
COL_GV_TYPE = "垂直接地体.类型"
COL_GV_COUNT = "垂直接地体.根数"
COL_TRENCH_W = "槽宽（m）"
COL_GMOD_EXCAV = "接地模块土方开挖量（m³）"
_NORMAL_GROUND_DEFAULTS = (
    (COL_GH_TYPE, "一般接地体", ""),
    (COL_GH_AGENT, "否", ""),
    (COL_GV_TYPE, "土", ""),
    (COL_GV_COUNT, 0, ""),
    (COL_TRENCH_W, 0.4, "m"),
    (COL_GMOD_EXCAV, 0, "m³"),
)
CROSS_COLS = ("交叉跨越.障碍物种类", "交叉跨越.电压等级", "交叉跨越.回路类型", "交叉跨越.跨越方式", "交叉跨越.跨越数量")


def _norm_model(s) -> str:
    return re.sub(r"\s+", "", str(s or "")).upper().replace("—", "-").replace("一", "-")


def models_agree(structural, electrical) -> bool:
    """电气表常省略系列前缀（如「GFJ2」对「2E1Y7-GFJ2」），按末段对齐也视为一致。"""
    a, b = _norm_model(structural), _norm_model(electrical)
    if not a or not b:
        return False
    return a == b or a.endswith("-" + b) or b.endswith("-" + a)


def _ev(rec: dict, role: str, bbox_key: str, raw: str):
    return make_evidence(role, rec.get("rel") or "", page=rec.get("page"), bbox=rec.get(bbox_key), raw_text=raw)


def _relation_prov(relation_key: str, **kw):
    prov = make_prov(**kw)
    prov["relation_key"] = relation_key
    return prov


def apply_electrical_tower_relation(store, elec: dict, ground_lib: dict | None = None, ground_rel: str = "") -> dict:
    """把电气塔位表事实并入《杆塔明细表》。返回统计报告。"""
    towers = (elec or {}).get("towers") or {}
    rows = (store.get_sheet(SHEET) or {}).get("rows") or []
    rep = {"rows": len(rows), "matched": 0, "missing_in_elec": [], "only_in_elec": [],
           "model_agree": 0, "model_mismatch": [], "ground_set": 0, "ground_changed": 0, "ground_unverified": [],
           "depth_set": 0, "angle_agree": 0, "angle_mismatch": [], "angle_filled": 0,
           "crossing_rows": 0, "crossing_multi": 0, "manual_kept": 0}
    if not towers or not rows:
        return rep
    seen = set()
    for row in rows:
        out, prov = row.setdefault("out", {}), row.setdefault("prov", {})
        tno = normalize_tower_no(out.get("杆塔号")) or str(out.get("杆塔号") or "")
        rec = towers.get(tno)
        if not rec:
            rep["missing_in_elec"].append(tno)
            continue
        seen.add(tno)
        rep["matched"] += 1

        # 1) 型号互校（结构配置表为文字层，保留其值；不一致标待核）
        if rec.get("model"):
            if models_agree(out.get(COL_MODEL), rec["model"]):
                rep["model_agree"] += 1
                pv = prov.get(COL_MODEL)
                if isinstance(pv, dict):
                    pv.setdefault("evidences", []).append(_ev(rec, "电气部分杆塔明细表（型号互校一致）", "model_bbox", rec.get("model_raw", "")))
            elif (prov.get(COL_MODEL) or {}).get("method") != "manual":
                rep["model_mismatch"].append(tno)
                cur = out.get(COL_MODEL)
                prov[COL_MODEL] = _relation_prov(
                    "tower.model", method="extract", conf=0.6, status="pending", machine_value=cur,
                    note=f"结构配置表为 {cur}，电气塔位表识别为 {rec['model']}（呼高 {rec.get('nominal_height')}m），请核对",
                    evidences=[*((prov.get(COL_MODEL) or {}).get("evidences") or []),
                               _ev(rec, "电气部分杆塔明细表", "model_bbox", rec.get("model_raw", ""))],
                    conflict_candidates=[{"label": f"结构配置表：{cur}", "value": cur},
                                         {"label": f"电气塔位表：{rec['model']}", "value": rec["model"]}])

        # 2) 接地型号/埋深（P10）→ 长度/重量查表
        gm_prov = prov.get(COL_GM) or {}
        if gm_prov.get("method") == "manual":
            rep["manual_kept"] += 1
        elif rec.get("ground_model"):
            gm = rec["ground_model"]
            spec = lookup_ground_spec(ground_lib or {}, gm)
            old = out.get(COL_GM)
            ev_gm = _ev(rec, "电气部分杆塔明细表·接地装置型号", "ground_bbox", rec.get("ground_raw", gm))
            evs = [ev_gm]
            if spec:
                evs.append(make_evidence("防雷接地装置图·材料表", ground_rel, page=spec["page"], bbox=spec["bbox"],
                                         raw_text=f"{gm}：接地体长度 {spec['length_m']}m，总重 {spec['weight_kg']}kg"))
            changed = old not in (None, "") and str(old) != gm
            is_ocr = bool(rec.get("from_ocr"))
            corroborated = bool(spec) and (not is_ocr or (old not in (None, "") and str(old) == gm))
            note = "按电气部分杆塔明细表（主资料）读取"
            if changed:
                note += f"；原按土壤电阻率推导为 {old}，已以主资料更正"
                rep["ground_changed"] += 1
            if not spec:
                note += "；该型号未在《防雷接地装置图》常规圆钢库中查到，已清空推导长度与重量，请人工核对"
                rep["ground_unverified"].append(f"{tno}:{gm}")
            out[COL_GM] = gm
            gm_status = "confirmed" if corroborated else ("ocr_pending" if (spec and is_ocr) else "pending")
            prov[COL_GM] = _relation_prov(
                REL_GROUND, method="extract",
                conf=0.93 if corroborated else (0.82 if spec else 0.6),
                status=gm_status, machine_value=gm,
                note=note, evidences=evs,
            )
            rep["ground_set"] += 1
            if spec and spec.get("length_m") is not None:
                out[COL_GL] = spec["length_m"]
                prov[COL_GL] = _relation_prov(
                    "tower.ground_length_m", method="multi_join_lookup",
                    conf=0.95 if gm_status == "confirmed" else 0.84,
                    status=gm_status, unit="m",
                    machine_value=spec["length_m"], note="按接地型号查防雷接地装置图「接地体Φ12镀锌圆钢·长度」",
                    formula_trace=f"{gm} → {spec['module']} 第{spec['band']}档 → 长度 {spec['length_m']:g} m", evidences=evs)
            else:
                # Q14 / ERR-4.5：非标接地型号查无图册时同步清空常规圆钢推导长度
                out[COL_GL] = None
                prov[COL_GL] = _relation_prov(
                    "tower.ground_length_m", method="multi_join_lookup", conf=0.0, status="pending", unit="m",
                    machine_value=None, note=f"接地型号 {gm} 未命中常规圆钢图册，已清空推导长度待人工核填", evidences=evs)
            if spec and spec.get("weight_kg") is not None:
                wt_t = round(spec["weight_kg"] / 1000.0, 4)
                out[COL_GW] = wt_t
                pick = "括号内（A 后缀双引下线）" if spec["with_a"] else "括号外"
                prov[COL_GW] = _relation_prov(
                    "tower.ground_galvanized_t", method="multi_join_lookup",
                    conf=0.95 if gm_status == "confirmed" else 0.84,
                    status=gm_status, unit="t",
                    machine_value=wt_t, note=f"按接地型号查防雷接地装置图「总重」行，取{pick}值",
                    formula_trace=f"{gm} → 总重 {spec['weight_kg']:g} kg ÷ 1000 = {wt_t:g} t", evidences=evs)
            else:
                out[COL_GW] = None
                prov[COL_GW] = _relation_prov(
                    "tower.ground_galvanized_t", method="multi_join_lookup", conf=0.0, status="pending", unit="t",
                    machine_value=None, note=f"接地型号 {gm} 未命中常规圆钢图册，已清空推导镀锌重待人工核填", evidences=evs)
            if rec.get("ground_depth") is not None:
                out[COL_GD] = rec["ground_depth"]
                prov[COL_GD] = _relation_prov(
                    "tower.ground_depth_m", method="extract",
                    conf=0.84 if is_ocr else 0.93,
                    status="ocr_pending" if is_ocr else "confirmed", unit="m",
                    machine_value=rec["ground_depth"], note="按电气部分杆塔明细表（主资料）读取埋深",
                    evidences=[_ev(rec, "电气部分杆塔明细表·埋深", "depth_bbox", rec.get("depth_raw", ""))])
                rep["depth_set"] += 1
            # AW:BB 接地默认值：命中常规圆钢库时置标准默认值；未命中图册（非常规型号）时撤回 AW「一般接地体」并标 pending
            if spec:
                for gcol, gval, gunit in _NORMAL_GROUND_DEFAULTS:
                    if (prov.get(gcol) or {}).get("method") != "manual":
                        out[gcol] = gval
                        prov[gcol] = _relation_prov(
                            "tower.ground_defaults", method="constant", conf=0.95, status="confirmed",
                            unit=gunit, machine_value=gval, note="常规接地装置模板默认值",
                        )
            else:
                if (prov.get(COL_GH_TYPE) or {}).get("method") != "manual":
                    out[COL_GH_TYPE] = None
                    prov[COL_GH_TYPE] = _relation_prov(
                        "tower.ground_horiz_type", method="derive", conf=0.0, status="pending",
                        machine_value=None,
                        note=f"接地型号 {gm} 未命中常规圆钢图册，严禁盲填「一般接地体」，请人工核选水平接地体类型",
                        evidences=evs,
                    )
        elif rec.get("ground_unrecognized"):
            # Q14 / ERR-4.5：如 NA105(ECH2-ST)、NA115~123(ECG-ST1/2)，写入识别原词标 pending，同步清空圆钢推导长度与重量
            raw_gm = str(rec["ground_unrecognized"]).strip()
            rep["ground_unverified"].append(f"{tno}:{raw_gm}")
            ev_unrec = _ev(rec, "电气部分杆塔明细表·特殊/待核接地", "ground_bbox", raw_gm)
            old_gm = out.get(COL_GM)
            out[COL_GM] = raw_gm
            prov[COL_GM] = _relation_prov(
                REL_GROUND, method="extract", conf=0.55, status="pending", machine_value=raw_gm,
                note=(
                    f"电气塔位表识别接地装置为「{raw_gm}」（特殊成套/生态接地或非常规代号"
                    + (f"，原电阻率反推 {old_gm} 已撤回" if old_gm else "")
                    + "），请对照清册核对"
                ),
                evidences=[ev_unrec],
            )
            for clr_col, clr_rel, clr_unit in (
                (COL_GL, "tower.ground_length_m", "m"),
                (COL_GW, "tower.ground_galvanized_t", "t"),
            ):
                if (prov.get(clr_col) or {}).get("method") != "manual":
                    out[clr_col] = None
                    prov[clr_col] = _relation_prov(
                        clr_rel, method="multi_join_lookup", conf=0.0, status="pending", unit=clr_unit,
                        machine_value=None,
                        note=f"该塔为特殊/待核接地「{raw_gm}」，已清空常规圆钢推导值防止张冠李戴，请人工核填",
                        evidences=[ev_unrec],
                    )
            if (prov.get(COL_GH_TYPE) or {}).get("method") != "manual":
                out[COL_GH_TYPE] = None
                prov[COL_GH_TYPE] = _relation_prov(
                    "tower.ground_horiz_type", method="derive", conf=0.0, status="pending",
                    machine_value=None,
                    note=f"该塔为特殊/未识别接地「{raw_gm}」，严禁盲填「一般接地体」，请人工核选水平接地体类型",
                    evidences=[ev_unrec],
                )
            if rec.get("ground_depth") is not None and (prov.get(COL_GD) or {}).get("method") != "manual":
                out[COL_GD] = rec["ground_depth"]
                prov[COL_GD] = _relation_prov(
                    "tower.ground_depth_m", method="extract", conf=0.75, status="pending", unit="m",
                    machine_value=rec["ground_depth"], note=f"特殊接地「{raw_gm}」同行埋深候选，请核对",
                    evidences=[_ev(rec, "电气部分杆塔明细表·埋深", "depth_bbox", rec.get("depth_raw", ""))],
                )
            elif (prov.get(COL_GD) or {}).get("method") != "manual":
                out[COL_GD] = None
                prov[COL_GD] = _relation_prov(
                    "tower.ground_depth_m", method="extract", conf=0.0, status="pending", unit="m",
                    machine_value=None, note=f"特殊接地「{raw_gm}」未提取到明确埋深，留空待人工核填",
                    evidences=[ev_unrec],
                )

        # 3) 转角互校/补缺
        if rec.get("angle") is not None:
            cur = out.get(COL_ANGLE)
            ev_a = _ev(rec, "电气部分杆塔明细表·转角度数", "angle_bbox", rec.get("angle_raw", ""))
            if isinstance(cur, (int, float)):
                if abs(float(cur) - rec["angle"]) <= 0.02:
                    rep["angle_agree"] += 1
                    if isinstance(prov.get(COL_ANGLE), dict):
                        prov[COL_ANGLE].setdefault("evidences", []).append(ev_a)
                elif int(float(cur)) == int(rec["angle"]):
                    # 度数一致、分秒不同：多为扫描件识别误差，保留文字层结构表值，仅留痕
                    rep.setdefault("angle_ocr_minor", []).append(tno)
                    if isinstance(prov.get(COL_ANGLE), dict):
                        ev_a["raw_text"] = f"{ev_a.get('raw_text', '')}（OCR 分秒存疑，以结构配置表为准）"[:160]
                        prov[COL_ANGLE].setdefault("evidences", []).append(ev_a)
                elif (prov.get(COL_ANGLE) or {}).get("method") != "manual":
                    rep["angle_mismatch"].append(tno)
                    base = dict(prov.get(COL_ANGLE) or {})
                    base.update(status="pending", note=f"结构配置表 {cur}° 与电气塔位表 {rec['angle_text']}（{rec['angle']}°）不一致，请核对",
                                conflict_candidates=[{"label": f"结构配置表：{cur}°", "value": cur},
                                                     {"label": f"电气塔位表：{rec['angle']}°", "value": rec["angle"]}])
                    base.setdefault("evidences", []).append(ev_a)
                    prov[COL_ANGLE] = base
            elif cur in (None, ""):
                out[COL_ANGLE] = rec["angle"]
                prov[COL_ANGLE] = _relation_prov("tower.angle_deg", method="extract", conf=0.85, status="pending", unit="°",
                                                 machine_value=rec["angle"], note=f"结构配置表无转角，按电气塔位表 {rec['angle_text']} 补入",
                                                 evidences=[ev_a])
                rep["angle_filled"] += 1

        # 4) 交叉跨越（O:S）
        crossings = rec.get("crossings") or []
        items = [it for c in crossings for it in c["items"]]
        if items and not any((prov.get(c) or {}).get("method") == "manual" for c in CROSS_COLS):
            main = main_crossing(items)
            multi = len(items) > 1
            # 按风险优先级排序保存完整同塔多跨越明细，供导出标准版自动展开同塔号续行（防漏计跨越定额）
            ordered_items = [main] + [it for it in items if it is not main]
            row["crossing_items"] = [
                {
                    "obstacle": it["obstacle"],
                    "voltage": it.get("voltage") or None,
                    "circuit": it.get("circuit") or None,
                    "method": it["method"],
                    "count": int(it.get("count") or 1),
                    "raw": it.get("raw") or "",
                }
                for it in ordered_items
            ]
            evs = [make_evidence(f"电气部分杆塔明细表·跨越（档距 {c['span']}）", c.get("rel") or "",
                                 page=c["page"], bbox=c["bbox"], raw_text=c["text"]) for c in crossings]
            detail = "；".join(f"{it['raw']} → {it['obstacle']}{it['voltage'] or ''}×{it['count']}（{it['method']}）" for it in items)
            note = "按电气部分杆塔明细表档距跨越归属大号塔"
            if multi:
                note += f"；同塔 {len(items)} 项跨越，导出时自动展开续行（主行显示最高风险项）"
                rep["crossing_multi"] += 1
            values = (main["obstacle"], main["voltage"], main.get("circuit") or None, main["method"], main["count"])
            is_ocr_cross = bool(rec.get("from_ocr")) or any(bool(c.get("from_ocr")) for c in crossings)
            ambig_method = bool(main.get("method_ambiguous")) or any(bool(it.get("method_ambiguous")) for it in items)
            for col, val in zip(CROSS_COLS, values):
                out[col] = val
                col_note = note
                if col == "交叉跨越.回路类型" and main["obstacle"] == "高压电力线" and not val:
                    col_note += "；资料未注明被跨电力线回路数，请补充"
                if col == "交叉跨越.跨越方式" and ambig_method:
                    col_note += "；原文仅写带电/跨越而未写明脚手架或索道，请核认跨越方式"
                # Q14：所有 OCR 跨越提取与未注明具体架体/回路项严禁标 confirmed
                need_pending = (
                    is_ocr_cross
                    or multi
                    or (col == "交叉跨越.跨越方式" and ambig_method)
                    or (col == "交叉跨越.回路类型" and main["obstacle"] == "高压电力线" and not val)
                )
                st_c = ("ocr_pending" if is_ocr_cross else "pending") if need_pending else "confirmed"
                prov[col] = _relation_prov(
                    REL_CROSSING, method="extract", conf=0.80 if need_pending else 0.90,
                    status=st_c,
                    machine_value=val, note=col_note, formula_trace=detail, evidences=evs,
                )
            rep["crossing_rows"] += 1
    rep["only_in_elec"] = sorted(k for k in towers if k not in seen and not re.search(r"\D0$", k))
    return rep


def _find_model_entry(mapping: dict, ttype: str):
    if not mapping or not ttype:
        return None
    norm = _norm_model(ttype)
    if norm in mapping:
        return mapping[norm]
    for k, v in mapping.items():
        if models_agree(norm, k):
            return v
    return None


def scan_weight_reference(row, models, anomalous):
    """返回图面参考。耗钢区间不等于含接腿的单基全重。"""
    key = _norm_model(row["out"].get(COL_MODEL))
    model = models.get(key)
    if not model or not model.get("scan_grid"):
        return dict(status="missing",reason="未找到完整塔型对应图")
    height = row.get("call_height")
    cells = model["cells"]
    if type(height) in (int,float):
        cells = model.get("columns",{}).get(str(float(height)),cells)
    evidence = make_evidence("钢管杆构件表" if model.get("by_height") else "杆塔一览图",
                             model["rel"],page=model["page"],bbox=cells[-1]["bbox"],
                             raw_text=" | ".join(c["text"] for c in cells),engine="tower_grid")
    evidence["cells"] = cells
    ref = dict(evidence=evidence,model=key,height=height,skill_id=model["skill_id"])
    if type(height) not in (int,float) or height<=0:
        return dict(ref,status="no_height",reason="缺本行呼称高，禁止按全高匹配")
    lo,hi = model["height_range_m"]
    if key in anomalous or not lo<=height<=hi:
        return dict(ref,status="blocked",reason="同系耗钢异常或超出呼高范围，需核实单塔图")
    points = model["discrete_weights"]
    if points:
        value = points.get(height,points.get(str(float(height))))
        if value is None:
            return dict(ref,status="blocked",reason="无对应呼高档位，不外推")
        return dict(ref,status="discrete",weight_t=value,
                    reason=f"图面呼高 {height:g} m 对应 {value:g} t，待核接腿与附件范围")
    low,high = model["weight_range_t"]
    return dict(ref,status="range",range_t=[low,high],
                reason=f"图面呼高 {lo:g}–{hi:g} m，耗钢 {low:g}–{high:g} t，需补单塔重量表")


def apply_tower_overview_relation(
    store,
    overview: dict | None = None,
    steel_poles: dict | None = None,
    call_heights: dict[str, float] | None = None,
    root_tables: dict | None = None,
) -> dict:
    """按《基础正面根开表》（P10）、《全线杆塔型式一览图》及《第三卷 钢管杆结构图》回填正面根开（m）与缺项全重（t）。"""
    ov_models = (overview or {}).get("models") or {}
    pole_models = steel_poles or {}
    rt_models = root_tables or {}
    rows = (store.get_sheet(SHEET) or {}).get("rows") or []
    rep = {
        "rows": len(rows),
        "root_filled": 0,
        "root_table_filled": 0,
        "pole_root_filled": 0,
        "weight_filled": 0,
        "weight_extrapolated": 0,
        "weight_scan": {},
        "pole_weight_updated": 0,
        "missing_root_models": [],
    }
    has_scan = any(r.get("scan_grid") for m in (ov_models,pole_models) for r in m.values())
    if not rows or (not ov_models and not pole_models and not rt_models):
        return rep

    # 预扫描同塔系呼高-耗钢单调性，拦截高塔反比同系低塔轻的 OCR 残损异常（如 2E1Y5-Z4，Q08）
    anomalous_models = set()
    series_buckets: dict[str, list[tuple[str, float, float]]] = {}
    for mk, mv in ov_models.items():
        hr = mv.get("height_range_m")
        wr = mv.get("weight_range_t")
        if not hr or not wr:
            continue
        m_ser = re.match(r"^((?:V\d+-)?[12][A-Z0-9]+-[JZ])\d*$", _norm_model(mk))
        if m_ser:
            series_buckets.setdefault(m_ser.group(1), []).append((_norm_model(mk), float(hr[0]), float(wr[0])))
    for _, entries in series_buckets.items():
        entries.sort(key=lambda t: t[1])
        for i in range(1, len(entries)):
            if entries[i][1] > entries[i - 1][1] + 2.0 and entries[i][2] < entries[i - 1][2] - 0.5:
                anomalous_models.add(entries[i][0])

    missing_models = set()
    ch_map = call_heights or {}
    for row in rows:
        out, prov = row.setdefault("out", {}), row.setdefault("prov", {})
        tno = normalize_tower_no(out.get("杆塔号")) or str(out.get("杆塔号") or "")
        ttype = str(out.get(COL_MODEL) or "").strip()
        is_pole = out.get("杆塔类型") == "钢管杆" or bool(re.search(r"(GF[JZ]|GJD)", ttype, re.I))
        is_uneven_legs = (out.get("是否高低腿") == "是")
        call_h = ch_map.get(tno)
        if call_h is None and row.get("call_height") is not None:
            call_h = float(row["call_height"])
        if call_h is None:
            m_ch = re.search(r"(\d+(?:\.\d+)?)\s*m", str((prov.get("杆塔.全高（m）") or {}).get("formula_trace") or ""))
            if m_ch:
                call_h = float(m_ch.group(1))

        ov_rec = _find_model_entry(ov_models, ttype)
        rt_rec = _find_model_entry(rt_models, ttype) if not is_pole else None
        pole_rec = _find_model_entry(pole_models, ttype) if is_pole else None
        pole_h_spec = (pole_rec.get("by_height") or {}).get(round(call_h, 1)) if (pole_rec and call_h is not None) else None

        # 1) 基础正面根开（m）：Q10 必须取《基础跟开表》第 2 列「基础正面半根开×2」，禁缺呼高时拿 max_root_mm 冒充
        if (prov.get(COL_ROOT) or {}).get("method") != "manual":
            if pole_rec:
                rmm = (pole_h_spec or {}).get("root_open_mm")
                if rmm is None and pole_rec.get("default_root_mm") is not None:
                    if call_h is None or len(pole_rec.get("by_height") or {}) <= 1:
                        rmm = pole_rec.get("default_root_mm")
                if rmm is not None:
                    rm = round(float(rmm) / 1000.0, 3)
                    out[COL_ROOT] = rm
                    ev = make_evidence("钢管杆结构图·根径", pole_rec.get("rel") or "",
                                       page=pole_rec.get("page"), bbox=pole_rec.get("bolt_bbox"),
                                       raw_text=f"{ttype} 呼高{call_h or '-'}m 根径 {rmm:g}mm")
                    st_pr = "ocr_pending" if pole_rec.get("from_ocr") else "confirmed"
                    prov[COL_ROOT] = _relation_prov(
                        "tower.root_opening_m", method="extract", conf=0.86 if pole_rec.get("from_ocr") else 0.94,
                        status=st_pr, unit="m",
                        machine_value=rm, note="按《第三卷 钢管杆结构图》总图地脚螺栓配置表读取根径并 mm→m 换算",
                        formula_trace=f"{ttype}（呼高 {call_h or '-'}m）根径 {rmm:g} mm ÷ 1000 = {rm:g} m",
                        evidences=[ev],
                    )
                    rep["root_filled"] += 1
                    rep["pole_root_filled"] += 1
            elif rt_rec and call_h is not None and round(call_h, 1) in (rt_rec.get("by_height") or {}):
                by_h = rt_rec.get("by_height") or {}
                rmm = by_h.get(round(call_h, 1))
                if rmm is not None:
                    rm = round(float(rmm) / 1000.0, 3)
                    out[COL_ROOT] = rm
                    ev = make_evidence(
                        "基础正面根开表", rt_rec.get("rel") or "",
                        page=rt_rec.get("page") or 1, bbox=rt_rec.get("bbox"),
                        raw_text=f"{rt_rec['model']} 呼高{call_h:g}m 基础正面根开 {rmm:g}mm",
                    )
                    is_fdn_col = rt_rec.get("is_fdn_col", True)
                    need_pend = is_uneven_legs or (not is_fdn_col) or bool(rt_rec.get("from_ocr"))
                    st_rt = "pending" if (is_uneven_legs or not is_fdn_col) else ("ocr_pending" if rt_rec.get("from_ocr") else "confirmed")
                    note_rt = "按结构卷《基础跟开表》第 2 列（基础正面半根开×2）按呼称高查取并 mm→m 换算"
                    if is_uneven_legs:
                        note_rt += "；该塔四腿不等高（高低腿），当前按最长腿 -0.0m 填候选，请人工核认"
                    elif not is_fdn_col:
                        note_rt += "；跟开表仅检出单列数据，请照图核对是否为基础正面半根开"
                    prov[COL_ROOT] = _relation_prov(
                        "tower.root_opening_m", method="extract", conf=0.84 if need_pend else 0.96,
                        status=st_rt, unit="m", machine_value=rm,
                        note=note_rt,
                        formula_trace=f"{rt_rec['model']}（呼高 {call_h:g}m）基础正面根开 {rmm:g} mm ÷ 1000 = {rm:g} m",
                        evidences=[ev],
                    )
                    rep["root_filled"] += 1
                    rep["root_table_filled"] += 1
            elif ov_rec and ov_rec.get("root_open_mm") is not None:
                rmm = ov_rec["root_open_mm"]
                rm = round(float(rmm) / 1000.0, 3)
                out[COL_ROOT] = rm
                ev = make_evidence("全线杆塔型式一览图·正面根开", ov_rec.get("rel") or "",
                                   page=ov_rec.get("page"), bbox=ov_rec.get("root_bbox") or ov_rec.get("model_bbox"),
                                   raw_text=f"{ov_rec['model']} 根开 {rmm}mm")
                # Q10：回退《全线杆塔型式一览图》最大呼高根开时一律标 pending
                prov[COL_ROOT] = _relation_prov(
                    "tower.root_opening_m", method="extract", conf=0.72, status="pending", unit="m",
                    machine_value=rm,
                    note=f"未命中《基础跟开表》呼高 {call_h or '-'}m 精确档，回退《全线杆塔型式一览图》塔脚根开候选，请对照跟开表复核",
                    formula_trace=f"{ov_rec['model']} 一览图根开候选 {rmm} mm ÷ 1000 = {rm:g} m",
                    evidences=[ev],
                )
                rep["root_filled"] += 1
            elif ttype:
                missing_models.add(ttype)
                if out.get(COL_ROOT) is None:
                    prov[COL_ROOT] = _relation_prov(
                        "tower.root_opening_m", method="extract", conf=0.0, status="pending", unit="m",
                        machine_value=None,
                        note=f"未查到塔型 {ttype}（呼高 {call_h or '-'}m）对应的基础正面根开（严禁拿最大呼高根开冒充），留空待人工补录",
                    )

        # 2) 杆塔全重（t）：Q08 优先级 本工程单基明细 -> 钢管杆总图 -> 一览图区间线性内插（禁外推、禁负接腿斜率折重、拦截反轻异常）
        weight_prov = prov.get(COL_WEIGHT) or {}
        if is_human_protected(weight_prov) or weight_prov.get("status") in ("confirmed","manual","conflict","vlm_verified"):
            continue
        previous_review = weight_prov.pop("drawing_review", None)
        if previous_review:
            weight_prov["evidences"] = [
                ev for ev in weight_prov.get("evidences") or [] if ev.get("engine") != "tower_grid"
            ]
            if weight_prov.get("note") == previous_review.get("reason"):
                weight_prov["note"] = ""
        source = pole_rec or ov_rec
        if has_scan and (not source or source.get("scan_grid")):
            # 同号塔可能属于不同线路段，扫描数据只按本行的呼称高和完整塔型定位。
            candidate = scan_weight_reference(row, pole_models if is_pole else ov_models, anomalous_models)
            current = out.get(COL_WEIGHT)
            if current not in (None, ""):
                if candidate["status"] != "discrete" or type(current) not in (int, float):
                    continue
                value = candidate["weight_t"]
                if abs(current - value) <= 1e-7:
                    candidate.update(status="agree", reason="图面分档与待核重量一致，仍需核对附件范围")
                else:
                    candidate.update(status="mismatch",
                                     reason=f"现值 {current:g} t 与呼高 {candidate['height']:g} m 图面 {value:g} t 不符，请核对档位")
            status = candidate["status"]
            counts = rep["weight_scan"]
            counts[status] = counts.get(status,0)+1
            weight_prov = prov.setdefault(COL_WEIGHT,{})
            weight_prov["drawing_review"] = candidate
            if candidate.get("evidence"):
                weight_prov.setdefault("evidences", []).append(candidate["evidence"])
            if current in (None, ""):
                weight_prov["note"] = candidate["reason"]
            continue
        else:
            if pole_rec:
                pwt = (pole_h_spec or {}).get("weight_t")
                if pwt is None and pole_rec.get("default_weight_t") is not None:
                    if call_h is None or len(pole_rec.get("by_height") or {}) <= 1:
                        pwt = pole_rec.get("default_weight_t")
                if pwt is not None:
                    was_missing = out.get(COL_WEIGHT) is None
                    out[COL_WEIGHT] = pwt
                    ev = make_evidence("钢管杆结构图·构件明细表总重", pole_rec.get("rel") or "",
                                       page=pole_rec.get("page"), bbox=pole_rec.get("wt_bbox"),
                                       raw_text=f"{ttype} 呼高{call_h or '-'}m 塔重 {pwt:g}t")
                    st_pw = "ocr_pending" if pole_rec.get("from_ocr") else "confirmed"
                    prov[COL_WEIGHT] = _relation_prov(
                        "tower.total_weight_t", method="extract", conf=0.86 if pole_rec.get("from_ocr") else 0.95,
                        status=st_pw, unit="t",
                        machine_value=pwt, note="按《第三卷 钢管杆结构图》总图构件明细表读取单基总重",
                        formula_trace=f"{ttype}（呼高 {call_h or '-'}m）总重 = {pwt:g} t",
                        evidences=[ev],
                    )
                    if was_missing:
                        rep["weight_filled"] += 1
                    rep["pole_weight_updated"] += 1
            if ov_rec and call_h is not None and out.get(COL_WEIGHT) is None:
                ov_key = _norm_model(ov_rec.get("model"))
                disc = ov_rec.get("discrete_weights") or {}
                h_rng = ov_rec.get("height_range_m")
                w_rng = ov_rec.get("weight_range_t")
                if ov_key in anomalous_models:
                    ev_anom = make_evidence(
                        "全线杆塔型式一览图·耗钢异常拦截", ov_rec.get("rel") or "",
                        page=ov_rec.get("page"), bbox=ov_rec.get("model_bbox"),
                        raw_text=f"{ov_rec['model']} 呼高区间 {h_rng} 耗钢区间 {w_rng}（高塔反轻异常）",
                    )
                    prov[COL_WEIGHT] = _relation_prov(
                        "tower.total_weight_t", method="interval", conf=0.0, status="pending", unit="t",
                        machine_value=None,
                        note=f"检测到同系高塔 {ov_rec['model']} 识别耗钢区间 {w_rng} 反低于低呼高塔型，疑似图面/OCR 异常，已拦截留空待人工核实",
                        formula_trace=f"{ov_rec['model']} 耗钢反轻异常 → None",
                        evidences=[ev_anom],
                    )
                else:
                    wt_interp = disc.get(round(call_h, 1))
                    is_exact_disc = wt_interp is not None
                    trace = ""
                    if is_exact_disc:
                        trace = f"{ov_rec['model']} 呼高 {call_h:g}m → 一览图离散档位精确命中 {wt_interp:g} t（零插值/零外推）"
                    elif h_rng and w_rng:
                        h0, h1 = h_rng
                        w0, w1 = w_rng
                        if h0 <= call_h <= h1 and h1 > h0 and 3.0 <= w0 <= w1 <= 120.0:
                            slope = (w1 - w0) / (h1 - h0)
                            wt_interp = round(w0 + slope * (call_h - h0), 2)
                            trace = f"{ov_rec['model']} 呼高 {call_h:g}m 在 [{h0:g},{h1:g}]m 内线性插值 = {wt_interp:g} t"
                        elif h0 == h1 == call_h and 3.0 <= w0 <= 120.0:
                            wt_interp = round(w0, 2)
                            is_exact_disc = True
                            trace = f"{ov_rec['model']} 呼高 {call_h:g}m 精确对应耗钢 = {wt_interp:g} t"
                        elif call_h > h1 or call_h < h0:
                            ev_over = make_evidence(
                                "全线杆塔型式一览图·呼高越界核查", ov_rec.get("rel") or "",
                                page=ov_rec.get("page"), bbox=ov_rec.get("model_bbox"),
                                raw_text=f"{ov_rec['model']} 常规呼高区间 {h0:g}~{h1:g}m（{w0:g}~{w1:g}t），本基呼高 {call_h:g}m",
                            )
                            # 受控线性斜率参考外推：同塔型须存在 >=2 个呼高-耗钢点、斜率正且合理、越界 <= 15m，且一律标 pending 绝不标 confirmed
                            extrap_pts = sorted((float(k), float(v)) for k, v in disc.items() if 3.0 <= float(v) <= 120.0)
                            if len(extrap_pts) >= 2 and extrap_pts[-1][0] > extrap_pts[0][0]:
                                eh0, ew0 = extrap_pts[0]
                                eh1, ew1 = extrap_pts[-1]
                            else:
                                eh0, ew0, eh1, ew1 = h0, w0, h1, w1
                            delta_h = (call_h - eh1) if call_h > eh1 else (eh0 - call_h)
                            slope_ex = ((ew1 - ew0) / (eh1 - eh0)) if (eh1 > eh0 and 3.0 <= ew0 < ew1 <= 120.0) else None
                            cand_ex = round(ew0 + slope_ex * (call_h - eh0), 2) if slope_ex is not None else None
                            if (
                                slope_ex is not None
                                and 0.05 <= slope_ex <= 3.0
                                and 0.0 < delta_h <= 15.0
                                and cand_ex is not None
                                and 3.0 <= cand_ex <= 150.0
                            ):
                                out[COL_WEIGHT] = cand_ex
                                prov[COL_WEIGHT] = _relation_prov(
                                    "tower.total_weight_t", method="interval_extrapolate", conf=0.70, status="pending", unit="t",
                                    machine_value=cand_ex,
                                    note=f"呼高斜率参考外推，请核对单塔图（{ov_rec['model']} 常规区间 {eh0:g}~{eh1:g}m / {ew0:g}~{ew1:g}t，本基呼高 {call_h:g}m）",
                                    formula_trace=f"{ov_rec['model']} 斜率 ({ew1:g}-{ew0:g})/({eh1:g}-{eh0:g})={slope_ex:.3f}t/m → {call_h:g}m 外推参考 {cand_ex:g} t",
                                    evidences=[ev_over],
                                )
                                rep["weight_filled"] += 1
                                rep["weight_extrapolated"] += 1
                            else:
                                prov[COL_WEIGHT] = _relation_prov(
                                    "tower.total_weight_t", method="interval", conf=0.0, status="pending", unit="t",
                                    machine_value=None,
                                    note=f"呼称高 {call_h:g}m 超出一览图常规区间 [{h0:g}, {h1:g}]m，且不满足受控斜率外推条件，请核查单塔结构图",
                                    formula_trace=f"{call_h:g}m ∉ [{h0:g}, {h1:g}]m（无法安全外推）",
                                    evidences=[ev_over],
                                )
                    if wt_interp is not None:
                        out[COL_WEIGHT] = wt_interp
                        ev = make_evidence("全线杆塔型式一览图·铁塔耗钢", ov_rec.get("rel") or "",
                                           page=ov_rec.get("page"), bbox=ov_rec.get("model_bbox"),
                                           raw_text=trace)
                        # 提升 2（#53）：仅当非 OCR 确定性文字层 + 精确呼高离散命中（零插值）+ 通过单调性检验 + 经材料清册总量闭环吻合时才允许安全升格
                        can_promote_wt = bool(
                            is_exact_disc
                            and not ov_rec.get("from_ocr")
                            and ov_rec.get("material_corroborated") is True
                        )
                        wt_st = "confirmed" if can_promote_wt else ("ocr_pending" if ov_rec.get("from_ocr") else "pending")
                        wt_method = "overview_exact_verified" if can_promote_wt else ("extract" if is_exact_disc else "interval")
                        wt_note = (
                            "由本工程《全线杆塔型式一览图》精确命中呼高离散档（零插值/单调性核验/材料清册总量闭环通过）"
                            if can_promote_wt
                            else (
                                "精确命中本工程《全线杆塔型式一览图》离散呼高档（零插值，矢量OCR或清册待复核），请确认"
                                if is_exact_disc
                                else "备选来源：按本工程《全线杆塔型式一览图》呼高线性内插（未做斜率折重），请复核"
                            )
                        )
                        prov[COL_WEIGHT] = _relation_prov(
                            "tower.total_weight_t", method=wt_method,
                            conf=0.95 if can_promote_wt else (0.86 if is_exact_disc else 0.82),
                            status=wt_st, unit="t",
                            machine_value=wt_interp,
                            note=wt_note,
                            formula_trace=trace, evidences=[ev],
                        )
                        rep["weight_filled"] += 1

    rep["missing_root_models"] = sorted(missing_models)
    return rep


ONLINE_MONITOR_COMPONENTS = (
    "蓄电池",
    "电源控制器",
    "太阳能板",
    "数据采集器 导线",
    "数据采集器 杆塔",
    "数据集中器",
    "系统联调",
)
_MON_INCLUDE_RE = re.compile(r"(监测装置|测装置|故障精确定位|故障定位装置|多物理量集成)", re.IGNORECASE)
_MON_EXCLUDE_RE = re.compile(r"(避雷器|接地装置|防坠|铁塔|光缆接头)")


def _norm_monitor_name(raw_name: str) -> str:
    s = re.sub(r"\s+", "", str(raw_name or ""))
    # 修正清册常见漏字笔误（如「山火测装置」→「山火监测装置」、「交跨图像测装置」→「图像监测装置」）
    if "山火" in s and "监测" not in s:
        s = s.replace("山火测装置", "山火监测装置")
    if "图像" in s and "监测" not in s:
        s = s.replace("图像测装置", "图像监测装置")
    if "图像监测装置" in s:
        return "架空输电线路图像监测装置"
    if "山火监测装置" in s:
        return "架空输电线路山火监测装置"
    if "覆冰监测装置" in s:
        return "架空输电线路覆冰监测装置"
    if "多物理量" in s:
        return "输电线路多物理量集成监测装置"
    if "故障" in s and "定位" in s:
        return "输电线路故障精确定位装置"
    return s


def _build_basic_project_maps(store, segment_registry=None):
    """从《基本信息》与可选 LineSegmentRegistry 构建 线路段/工程名 → (project_id, project_name) 索引。"""
    seg_to_proj: dict[str, tuple[str, str]] = {}
    base_to_proj: dict[str, tuple[str, str]] = {}
    proj_names: dict[str, str] = {}
    ordered_pids: list[str] = []

    basic_rows = (store.get_sheet("基本信息") or {}).get("rows") or [] if store is not None else []
    for idx, br in enumerate(basic_rows, 1):
        bo = br.get("out") or {}
        pid = str(br.get("project_id") or "").strip()
        if not pid:
            sp_idx = br.get("sub_project_idx")
            pid = f"proj_{sp_idx}" if sp_idx is not None else f"proj_{idx}"
        pname = str(bo.get("单项工程名称") or "").strip()
        sname = str(bo.get("线路段名称") or "").strip()
        if pid not in proj_names:
            proj_names[pid] = pname
            ordered_pids.append(pid)
        elif pname and not proj_names[pid]:
            proj_names[pid] = pname
        if sname:
            seg_to_proj[sname] = (pid, proj_names[pid])
            sbase = sname.split("·")[0].strip()
            if sbase and sbase not in base_to_proj:
                base_to_proj[sbase] = (pid, proj_names[pid])

    if segment_registry is not None:
        for s in getattr(segment_registry, "segments", ()) or ():
            pid = str(s.get("project_id") or "").strip()
            pname = str(s.get("project_name") or "").strip()
            sname = str(s.get("name") or "").strip()
            if pid and pid not in proj_names:
                proj_names[pid] = pname
                ordered_pids.append(pid)
            if sname and pid and sname not in seg_to_proj:
                seg_to_proj[sname] = (pid, proj_names.get(pid, pname))
                sbase = sname.split("·")[0].strip()
                if sbase and sbase not in base_to_proj:
                    base_to_proj[sbase] = (pid, proj_names.get(pid, pname))

    return seg_to_proj, base_to_proj, proj_names, ordered_pids


def _resolve_project_for_row(
    seg_name: str,
    explicit_pid: str,
    seg_to_proj: dict,
    base_to_proj: dict,
    proj_names: dict,
    ordered_pids: list[str],
    segment_registry=None,
) -> tuple[str, str]:
    pid = str(explicit_pid or "").strip()
    if pid:
        return (pid, proj_names.get(pid, ""))
    s = str(seg_name or "").strip()
    if s:
        if segment_registry is not None and hasattr(segment_registry, "project_for_segment"):
            r_pid, r_pname = segment_registry.project_for_segment(s)
            if r_pid:
                return (r_pid, r_pname or proj_names.get(r_pid, ""))
        if s in seg_to_proj:
            return seg_to_proj[s]
        s_base = s.split("·")[0].strip()
        if s_base in base_to_proj:
            return base_to_proj[s_base]
        sub_hits = {pair[0]: pair for k, pair in seg_to_proj.items() if k and (k in s or s in k)}
        if len(sub_hits) == 1:
            return next(iter(sub_hits.values()))
        name_hits = {p: (p, pn) for p, pn in proj_names.items() if pn and (pn in s or s in pn)}
        if len(name_hits) == 1:
            return next(iter(name_hits.values()))
    if len(ordered_pids) == 1:
        only = ordered_pids[0]
        return (only, proj_names.get(only, ""))
    return ("", "")


def apply_tower_high_strength_relation(
    store,
    per_project_struct_bench: dict | None = None,
    *,
    segment_registry=None,
) -> dict:
    """按单项工程《结构设备材料表》实提钢材牌号，逐塔精准填报 AQ（是否含高强钢）与 AR（高强钢型号）。

    - 角钢塔 / 钢管塔 / 钢管杆严格按各自材质分流（如 Q420B 角钢塔 → 是 / Q420；Q235B/Q355B 钢管杆 → 否 / None），
      严禁将角钢塔的高强钢属性盲目复制到钢管杆！
    - 混凝土杆固定为 否 / None。
    - 保留人工已修订格（method == 'manual'）。
    """
    rows = (store.get_sheet(SHEET) or {}).get("rows") or []
    rep = {
        "rows": len(rows),
        "high_strength_yes": 0,
        "high_strength_no": 0,
        "high_strength_pending": 0,
        "manual_kept": 0,
    }
    if not rows:
        return rep

    bench = per_project_struct_bench
    if bench is None:
        struct_meta = (store.get_sheet("结构设备材料表") or {}).get("meta") or {}
        bench = struct_meta.get("per_project_struct_bench") or {}
    bench = bench if isinstance(bench, dict) else {}

    seg_to_proj, base_to_proj, proj_names, ordered_pids = _build_basic_project_maps(store, segment_registry=segment_registry)

    # 当清册未拆分工程或仅单工程时构造一致全局回退（仅当所有工程结论一致或仅 1 工程）
    def _unanimous_global(flag_key: str, grade_key: str):
        flags = [v.get(flag_key) for v in bench.values() if isinstance(v, dict) and v.get(flag_key) is not None]
        if not flags:
            return None, None, []
        if len(set(flags)) == 1:
            grades_all = []
            hs_grade = None
            for v in bench.values():
                if not isinstance(v, dict):
                    continue
                for g in (v.get("angle_steel_grades" if "angle" in flag_key else "pole_steel_grades") or []):
                    if g not in grades_all:
                        grades_all.append(g)
                if v.get(grade_key) == "Q420":
                    hs_grade = "Q420"
                elif v.get(grade_key) and not hs_grade:
                    hs_grade = v.get(grade_key)
            return flags[0], hs_grade, grades_all
        return None, None, []

    glob_ang_hs, glob_ang_grade, glob_ang_grades = _unanimous_global("angle_has_high_strength", "angle_high_strength_grade")
    glob_pole_hs, glob_pole_grade, glob_pole_grades = _unanimous_global("pole_has_high_strength", "pole_high_strength_grade")

    for row in rows:
        out, prov = row.setdefault("out", {}), row.setdefault("prov", {})
        aq_manual = (prov.get(COL_HS_FLAG) or {}).get("method") == "manual"
        ar_manual = (prov.get(COL_HS_GRADE) or {}).get("method") == "manual"
        if aq_manual and ar_manual:
            rep["manual_kept"] += 1
            continue

        ttype = str(out.get(COL_MODEL) or "").strip()
        t_kind = str(out.get("杆塔类型") or "").strip()
        if not t_kind:
            t_kind = "钢管杆" if re.search(r"(GF[JZ]|GJD|钢管杆)", ttype, re.I) else "角钢塔"

        if t_kind == "混凝土杆":
            if not aq_manual:
                out[COL_HS_FLAG] = "否"
                prov[COL_HS_FLAG] = _relation_prov(
                    "tower.high_strength_steel", method="derive", conf=0.98, status="confirmed",
                    machine_value="否", note="混凝土杆不含高强钢",
                )
            if not ar_manual:
                out[COL_HS_GRADE] = None
                prov[COL_HS_GRADE] = _relation_prov(
                    "tower.high_strength_grade", method="derive", conf=1.0, status="empty",
                    machine_value=None, note="混凝土杆不含高强钢，型号留空",
                )
            rep["high_strength_no"] += 1
            continue

        pid, _pname = _resolve_project_for_row(
            out.get("线路段名称") or "",
            row.get("project_id") or "",
            seg_to_proj,
            base_to_proj,
            proj_names,
            ordered_pids,
            segment_registry=segment_registry,
        )
        pb = bench.get(pid) if (pid and pid in bench) else None
        if pb is None and out.get("线路段名称"):
            pb = bench.get(str(out.get("线路段名称")).strip())

        is_pole = (t_kind == "钢管杆")
        is_tubular = (t_kind == "钢管塔")

        if pb is not None:
            if is_pole:
                has_hs = pb.get("pole_has_high_strength")
                hs_grade = pb.get("pole_high_strength_grade")
                grades = pb.get("pole_steel_grades") or []
            elif is_tubular and pb.get("pole_has_high_strength") is not None:
                has_hs = pb.get("pole_has_high_strength")
                hs_grade = pb.get("pole_high_strength_grade")
                grades = pb.get("pole_steel_grades") or []
            else:
                has_hs = pb.get("angle_has_high_strength")
                hs_grade = pb.get("angle_high_strength_grade")
                grades = pb.get("angle_steel_grades") or []
        else:
            if is_pole:
                has_hs, hs_grade, grades = glob_pole_hs, glob_pole_grade, glob_pole_grades
            else:
                has_hs, hs_grade, grades = glob_ang_hs, glob_ang_grade, glob_ang_grades

        grades_str = "/".join(grades) if grades else ""
        if has_hs is True:
            if not aq_manual:
                out[COL_HS_FLAG] = "是"
                prov[COL_HS_FLAG] = _relation_prov(
                    "tower.high_strength_steel", method="derive", conf=0.95, status="confirmed",
                    machine_value="是",
                    note=f"按本单项工程《结构设备材料表》{t_kind}材质（{grades_str or hs_grade or '含高强钢'}）判定含高强钢",
                )
            if not ar_manual:
                out[COL_HS_GRADE] = hs_grade
                prov[COL_HS_GRADE] = _relation_prov(
                    "tower.high_strength_grade", method="derive",
                    conf=0.95 if hs_grade else 0.0,
                    status="confirmed" if hs_grade else "pending",
                    machine_value=hs_grade,
                    note=(
                        f"按本单项工程《结构设备材料表》{t_kind}钢材牌号（{grades_str or hs_grade}）映射为 {hs_grade}"
                        if hs_grade
                        else "清册标明含高强钢但未写明具体牌号（Q345/Q390/Q420），请人工核选"
                    ),
                )
            rep["high_strength_yes"] += 1
        elif has_hs is False:
            if not aq_manual:
                out[COL_HS_FLAG] = "否"
                prov[COL_HS_FLAG] = _relation_prov(
                    "tower.high_strength_steel", method="derive", conf=0.95, status="confirmed",
                    machine_value="否",
                    note=f"按本单项工程《结构设备材料表》{t_kind}材质（{grades_str or 'Q235/Q355'}）判定不含高强钢",
                )
            if not ar_manual:
                out[COL_HS_GRADE] = None
                prov[COL_HS_GRADE] = _relation_prov(
                    "tower.high_strength_grade", method="derive", conf=1.0, status="empty",
                    machine_value=None,
                    note=f"{t_kind}不含高强钢，高强钢型号留空",
                )
            rep["high_strength_no"] += 1
        else:
            if not aq_manual:
                out[COL_HS_FLAG] = None
                prov[COL_HS_FLAG] = _relation_prov(
                    "tower.high_strength_steel", method="derive", conf=0.0, status="pending",
                    machine_value=None,
                    note=f"本单项工程清册未明确{t_kind}钢材牌号，待人工核认是否含高强钢",
                )
            if not ar_manual:
                out[COL_HS_GRADE] = None
                prov[COL_HS_GRADE] = _relation_prov(
                    "tower.high_strength_grade", method="derive", conf=0.0, status="empty",
                    machine_value=None,
                    note="待核认是否含高强钢后填报",
                )
            rep["high_strength_pending"] += 1

    return rep


def _build_monitor_payload(grouped: dict[str, dict], comp_explicit: dict[str, dict]) -> dict:
    """将聚合后的设备与组件桶构造成标准 online_monitors 字典结构。"""
    devices = []
    for item in grouped.values():
        trace = " + ".join(item["parts"])
        if len(item["parts"]) > 1:
            trace = f"{trace} = {item['qty']:g}"
        unsplit = bool(item.get("from_unsplit_summary"))
        st_dev = "pending" if unsplit else "confirmed"
        devices.append({
            "device_type": item["device_type"],
            "qty": item["qty"],
            "by_segment": dict(item.get("by_segment") or {}),
            "from_unsplit_summary": unsplit,
            "prov_type": _relation_prov(
                "tower.monitor.type", method="extract", conf=0.95 if not unsplit else 0.72, status=st_dev,
                machine_value=item["device_type"],
                note=(
                    "按《线路设备材料清册》电气材料表提取在线监测装置类型"
                    if not unsplit
                    else "来自清册合册未分线路段汇总，分卷导出时请按单项工程核实归属"
                ),
                evidences=item["evidences"][:4],
            ),
            "prov_qty": _relation_prov(
                "tower.monitor.qty", method="rollup" if len(item["parts"]) > 1 else "extract",
                conf=0.95 if not unsplit else 0.72, status=st_dev, unit="套",
                machine_value=item["qty"],
                note=(
                    "按《线路设备材料清册》电气材料表分线路汇总在线监测装置数量"
                    if not unsplit
                    else "合册未拆分到单项工程的在线监测数量，请人工核实"
                ),
                formula_trace=trace, evidences=item["evidences"][:4],
            ),
        })

    total_qty = sum(d["qty"] for d in devices)
    all_evs = [ev for d in devices for ev in (d["prov_qty"].get("evidences") or [])][:6]
    components = []
    if devices or comp_explicit:
        # Q12 / ERR-4.6：清册未单列 7 类安装组件明细时，BE:BF 数量保持 None + pending，严禁每行填 =SUM(BD) 翻 7~26 倍
        for comp in ONLINE_MONITOR_COMPONENTS:
            c_hit = comp_explicit.get(comp)
            if c_hit:
                c_trace = " + ".join(c_hit["parts"])
                components.append({
                    "component_type": comp,
                    "qty": c_hit["qty"],
                    "by_segment": dict(c_hit["by_segment"]),
                    "explicit": True,
                    "prov": _relation_prov(
                        "tower.monitor.component_qty", method="extract", conf=0.92, status="confirmed",
                        machine_value=c_hit["qty"],
                        note="按材料清册单列的在线监测安装组件明细提取",
                        formula_trace=c_trace,
                        evidences=c_hit["evidences"][:4],
                    ),
                })
            else:
                components.append({
                    "component_type": comp,
                    "qty": None,
                    "by_segment": {},
                    "explicit": False,
                    "prov": _relation_prov(
                        "tower.monitor.component_qty", method="rollup", conf=0.0, status="pending",
                        machine_value=None,
                        note="材料清册未单列 7 类在线监测安装组件明细（如系统联调、数据集中器等严禁按装置总数翻倍填报），留空待人工核填",
                        formula_trace="",
                        evidences=all_evs,
                    ),
                })
    return {
        "devices": devices,
        "components": components,
        "total_device_qty": total_qty,
        "components_itemized": bool(comp_explicit),
    }


def apply_online_monitor_relation(
    store,
    electrical_rows: list[dict],
    *,
    intro_summary: list[dict] | None = None,
    segment_registry=None,
) -> dict:
    """沟通记录 4.15–4.17（图 24–26）：从《电气设备材料表》提取在线监测装置并按单项工程隔离挂载至《杆塔明细表》。

    - 在 `meta["online_monitors_by_project"][project_id]` 中独立保存各单项工程的 `devices` / `components`；
    - 同时保留顶层汇总 `meta["online_monitors"]` 向后兼容。
    """
    seg_to_proj, base_to_proj, proj_names, ordered_pids = _build_basic_project_maps(store, segment_registry=segment_registry)

    grouped: dict[str, dict] = {}
    comp_explicit: dict[str, dict] = {}
    proj_grouped: dict[str, dict[str, dict]] = {pid: {} for pid in ordered_pids}
    proj_comp_explicit: dict[str, dict[str, dict]] = {pid: {} for pid in ordered_pids}

    def _add_comp(target_map: dict, comp_name: str, q_val, seg_lbl: str, evs: list):
        cb = target_map.setdefault(comp_name, {"qty": 0, "parts": [], "evidences": [], "by_segment": {}})
        cb["qty"] += q_val
        cb["parts"].append(f"{seg_lbl}:{q_val:g}")
        cb["by_segment"][seg_lbl] = cb["by_segment"].get(seg_lbl, 0) + q_val
        cb["evidences"].extend(evs)

    def _add_dev(target_map: dict, d_name: str, q_val, seg_lbl: str, evs: list, *, unsplit: bool = False):
        bucket = target_map.setdefault(
            d_name,
            {"device_type": d_name, "qty": 0, "parts": [], "evidences": [], "by_segment": {}, "from_unsplit_summary": unsplit},
        )
        bucket["qty"] += q_val
        bucket["parts"].append(f"{seg_lbl}:{q_val:g}")
        if seg_lbl:
            bucket["by_segment"][seg_lbl] = bucket["by_segment"].get(seg_lbl, 0) + q_val
        bucket["evidences"].extend(evs)
        if unsplit:
            bucket["from_unsplit_summary"] = True

    for er in electrical_rows or []:
        out = er.get("out") or {}
        prov = er.get("prov") or {}
        raw_name = str(out.get("材料名称") or "").strip()
        if not raw_name:
            continue
        qty = out.get("设计用量（不含损耗）")
        if not isinstance(qty, (int, float)) or qty <= 0:
            continue
        seg = str(out.get("线路段名称") or "线路")
        evs = (prov.get("设计用量（不含损耗）") or {}).get("evidences") or []
        q_int = int(qty) if qty == int(qty) else round(float(qty), 2)

        pid, pname = _resolve_project_for_row(
            seg,
            er.get("project_id") or "",
            seg_to_proj,
            base_to_proj,
            proj_names,
            ordered_pids,
            segment_registry=segment_registry,
        )
        if not pid:
            pid = "_unassigned"
        if pid not in proj_names and pname:
            proj_names[pid] = pname
        p_grp = proj_grouped.setdefault(pid, {})
        p_comp = proj_comp_explicit.setdefault(pid, {})

        # 检查清册是否单独列明了 7 类在线监测安装组件明细
        matched_comp = next((c for c in ONLINE_MONITOR_COMPONENTS if c.replace(" ", "") in raw_name.replace(" ", "")), None)
        if matched_comp:
            _add_comp(comp_explicit, matched_comp, q_int, seg, evs)
            _add_comp(p_comp, matched_comp, q_int, seg, evs)
            continue

        if _MON_EXCLUDE_RE.search(raw_name) or not _MON_INCLUDE_RE.search(raw_name):
            continue
        norm_name = _norm_monitor_name(raw_name)
        _add_dev(grouped, norm_name, q_int, seg, evs, unsplit=False)
        _add_dev(p_grp, norm_name, q_int, seg, evs, unsplit=False)

    if not grouped and intro_summary:
        for m in intro_summary:
            dname = _norm_monitor_name(m.get("device_type") or "")
            qty = m.get("qty") or 0
            if dname and qty > 0:
                seg_hint = str(m.get("segment") or "").strip()
                unsplit = not bool(seg_hint)
                evs = [m["ev"]] if m.get("ev") else []
                _add_dev(grouped, dname, qty, seg_hint or "清册汇总", evs, unsplit=unsplit)
                pid, pname = _resolve_project_for_row(
                    seg_hint,
                    m.get("project_id") or "",
                    seg_to_proj,
                    base_to_proj,
                    proj_names,
                    ordered_pids,
                    segment_registry=segment_registry,
                )
                target_pid = pid or "_unassigned"
                if target_pid not in proj_names and pname:
                    proj_names[target_pid] = pname
                _add_dev(
                    proj_grouped.setdefault(target_pid, {}),
                    dname, qty, seg_hint or "清册汇总", evs, unsplit=unsplit,
                )

    top_payload = _build_monitor_payload(grouped, comp_explicit)

    by_project: dict[str, dict] = {}
    all_pids = list(ordered_pids) + [p for p in proj_grouped.keys() if p not in ordered_pids]
    for pid in all_pids:
        if pid == "_unassigned" and not proj_grouped.get(pid) and not proj_comp_explicit.get(pid):
            continue
        p_payload = _build_monitor_payload(proj_grouped.get(pid) or {}, proj_comp_explicit.get(pid) or {})
        by_project[pid] = {
            "project_id": pid,
            "project_name": proj_names.get(pid, ""),
            **p_payload,
        }

    sheet = store.get_sheet(SHEET)
    meta = dict(sheet.get("meta") or {})
    meta["online_monitors"] = top_payload
    meta["online_monitors_by_project"] = by_project
    sheet["meta"] = meta
    return {
        "device_types": len(top_payload["devices"]),
        "total_qty": top_payload["total_device_qty"],
        "components": len(top_payload["components"]),
        "projects_with_monitors": sum(1 for v in by_project.values() if v.get("devices")),
    }
