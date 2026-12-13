"""导出基础材料复核清单。只读 Store，清单不作为导入文件或人工签发。"""
import csv
from pathlib import Path


def _safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _write(path, header, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows([_safe(v) for v in row] for row in rows)


def export_review(store, out_dir):
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    lib = store.get_sheet("基础库") or {}
    meta = (lib.get("meta") or {}).get("detail_parse") or {}
    borrowed = set(meta.get("base_reference_models") or [])
    fields = ("基础.砼量(m³)", "基础钢筋量（kg）.HRB400", "基础钢筋量（kg）.HPB300")
    materials, towers, missing = [], [], []
    for row in lib.get("rows") or []:
        out, prov = row.get("out") or {}, row.get("prov") or {}
        model = out.get("基础型号")
        for field in fields:
            p = prov.get(field) or {}
            evidence = [e for e in p.get("evidences") or [] if "佐证" not in str(e.get("relation_tag"))]
            for ev in evidence or [{}]:
                materials.append([model, "是" if model in borrowed else "", field, out.get(field),
                                  p.get("status"), ev.get("source_field"), ev.get("raw_text"),
                                  ev.get("file"), ev.get("page"), ev.get("bbox"), ev.get("ocr_score"),
                                  " / ".join(ev.get("unit_readings") or []), ev.get("unit_bbox"),
                                  p.get("formula_trace"), p.get("note")])
    totals = ("基础总砼量(参考m³)", "基础总钢筋(参考kg)")
    for row in (store.get_sheet("基础明细表") or {}).get("rows") or []:
        out, prov = row.get("out") or {}, row.get("prov") or {}
        identity = [row.get("project_id"), out.get("线路段名称"), out.get("杆塔号")]
        legs = {k: out.get(f"基础型号.{k}腿") for k in "ABCD"}
        columns = [prov.get(k) or {} for k in totals]
        towers.append([*identity, *legs.values(), *(out.get(k) for k in totals),
                       *(p.get("status") for p in columns), *(p.get("formula_trace") for p in columns)])
        for leg in sorted(set().union(*(p.get("missing_legs") or [] for p in columns))):
            missing.append([*identity, leg, legs.get(leg), "、".join(
                k for k,p in zip(totals, columns) if leg in (p.get("missing_legs") or []))])
    header = ["工程ID", "线路段", "杆塔号"]
    _write(dest/"基础材料复核.csv", ["基础型号", "需核母图", "目标列", "目标值（同一型号同列勿累加）",
           "状态", "原分项", "原读", "相对图纸", "页", "PDF框", "OCR得分", "表头与上标复读",
           "单位框", "算式", "说明"], materials)
    _write(dest/"逐塔复算.csv", [*header, "A腿", "B腿", "C腿", "D腿", *totals, "砼状态", "钢筋状态",
                             "砼算式", "钢筋算式"], towers)
    _write(dest/"缺参腿位.csv", [*header, "腿", "基础型号", "影响列"], missing)
    return {"source_rows":len(materials), "towers":len(towers), "missing_legs":len(missing)}


def nine_sheet_review(store, checks):
    # 与 N7 复用同一门禁和队列，避免把 AI 待核叠加到待核总数。
    from collections import Counter
    from tizi.harness.store import evaluate_export_gate
    from tizi.nodes.n7_hitl_gate import review_items

    gate = evaluate_export_gate(store, checks=checks, include_aux_sheets=True)
    items = review_items(store, gate, include_aux_sheets=True)
    counts = Counter((item["sheet"], item["priority"]) for item in items)
    rows = []
    for summary in store.sheet_summaries():
        row = {k: summary[k] for k in ("name", "rows", "pending", "ai_pending", "conflict", "coverage")}
        row.update({p: counts[row["name"], p] for p in ("P0", "P1", "P2")})
        row["source_missing"] = bool(summary.get("missing_source"))
        rows.append(row)
    return {"sheets": rows, "allowed": gate.allowed, "priorities": dict(Counter(i["priority"] for i in items))}
