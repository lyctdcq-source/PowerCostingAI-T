"""把按关系取得的运距并入主流程《基本信息》，与既有抽取互为复核，而不是另起一份草稿。"""
from __future__ import annotations

import unicodedata

from ..provenance import make_evidence, make_prov
from .catalog import HAUL_CELLS, HUMAN_HAUL, TOWER_FIELD

COLUMNS = {HUMAN_HAUL: "人力运距（km）", "basic.vehicle_haul_km": "汽车运距（km）"}
SHEET = "基本信息"
TOWER_SHEET = "杆塔明细表"


def _evidence(selected, label):
    node = selected["evidence"]
    return make_evidence(label, node["file"], page=node["page"], bbox=node["bbox"], raw_text=selected["quote"])


def merge_haul_into_store(store, result):
    """返回逐字段的并入情况。仅在关系取得经核验候选时改动单元格；其余保留既有结果。

    - 既有无值：写入关系值，状态待核。
    - 值一致：保留，并追加关系证据作第二来源。
    - 值不一致：以关系值（已批准的清册优先口径）为当前值，标冲突，由人工二选一。
    """
    rows = store.get_sheet(SHEET).get("rows") or []
    report = {}
    for attribute in HAUL_CELLS:
        field = result["fields"].get(attribute)
        column = COLUMNS[attribute]
        if not field:
            continue
        selected = field.get("selected")
        if not selected or field.get("status") != "candidate":
            report[attribute] = {"status": field.get("status", "not_found"), "changed": 0}
            continue
        value = float(selected["value"])
        if not rows:
            report[attribute] = {"status": "no_basic_rows", "changed": 0, "value": value, "role": selected["role"]}
            continue
        label = f"关系取数（{selected['role']}）"
        changed = 0
        outcome = "filled"
        for row in rows:
            out, prov = row.setdefault("out", {}), row.setdefault("prov", {})
            legacy = out.get(column)
            evidence = _evidence(selected, label)
            if legacy is None:
                out[column] = value
                prov[column] = make_prov(
                    "relation_ai", conf=0.9, status="pending", unit="km", machine_value=value,
                    note=f"按属性关系在{selected['role']}中取得，请核对原文",
                    formula_trace=f"{selected['quote']} → {value:g} km", evidences=[evidence])
            elif abs(float(legacy) - value) < 1e-9:
                current = prov.get(column) or make_prov("extract", machine_value=legacy, unit="km")
                current.setdefault("evidences", []).append(evidence)
                current["note"] = (current.get("note") or "") + f"；关系取数（{selected['role']}）结果一致"
                prov[column] = current
                outcome = "agree"
                continue
            else:
                candidates = [{"label": f"{label}：{value:g} km", "value": value},
                              {"label": f"原抽取：{float(legacy):g} km", "value": float(legacy)}]
                out[column] = value
                prov[column] = make_prov(
                    "relation_ai", conf=0.5, status="conflict", unit="km", machine_value=value,
                    note=f"关系取数与原抽取不一致（{value:g} 对 {float(legacy):g} km），请二选一",
                    formula_trace=f"{selected['quote']} → {value:g} km", evidences=[evidence],
                    conflict_candidates=candidates)
                outcome = "conflict"
            changed += 1
        report[attribute] = {"status": outcome, "changed": changed, "value": value, "role": selected["role"]}
    return report


def _norm(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def reconcile_towers(store, result, limit=8):
    """用电气塔位表取得的塔号与型号核对主流程《杆塔明细表》。

    型号不一致时保留主流程取值，但标冲突并列出两个候选；塔号只在一侧出现的，只汇报不改表。
    """
    field = result["fields"].get(TOWER_FIELD)
    if not field or not field.get("rows"):
        return None
    rows = store.get_sheet(TOWER_SHEET).get("rows") or []
    main = {}
    for row in rows:
        number = _norm((row.get("out") or {}).get("杆塔号"))
        if number:
            main.setdefault(number, []).append(row)
    report = {"matched": 0, "model_conflict": [], "only_relation": [], "ambiguous": [],
              "unresolved": len(field.get("unresolved", []))}
    seen = set()
    for hit in field["rows"]:
        number = _norm(hit["tower_no"])
        seen.add(number)
        targets = main.get(number)
        if not targets:
            report["only_relation"].append(hit["tower_no"])
        elif len(targets) > 1:
            report["ambiguous"].append(hit["tower_no"])
        elif _norm(targets[0]["out"].get("杆塔型号")) == _norm(hit["model"]):
            report["matched"] += 1
        else:
            row = targets[0]
            current = row["out"].get("杆塔型号")
            row.setdefault("prov", {})["杆塔型号"] = make_prov(
                "relation_ai", conf=0.5, status="conflict", machine_value=current,
                note=f"电气塔位表为 {hit['model']}，主流程为 {current}，请二选一",
                formula_trace=hit["quote"], evidences=[_evidence(hit, "关系取数（电气塔位表）")],
                conflict_candidates=[{"label": f"电气塔位表：{hit['model']}", "value": hit["model"]},
                                     {"label": f"主流程：{current}", "value": current}])
            report["model_conflict"].append(hit["tower_no"])
    report["only_main"] = [rows_[0]["out"].get("杆塔号") for key, rows_ in main.items() if key not in seen]
    for key in ("model_conflict", "only_relation", "only_main", "ambiguous"):
        report[f"{key}_count"] = len(report[key])
        report[key] = report[key][:limit]
    return report
