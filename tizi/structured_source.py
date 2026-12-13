"""CAD 和独立扫描图主表适配。所有新载体在人工复核前只生成候选。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import re

TOWER_RE = r"^(?:[A-Za-z]{1,5}[-#]?\d+[A-Za-z]?|#?\d+号?)$"


def _load(path):
    if path.suffix.lower() not in (".dxf", ".dwg"):
        from .mcp import get_mcp_bridge
        from .ocr_structured import StructuredOcrRouter
        page = StructuredOcrRouter(mcp_bridge=get_mcp_bridge()).parse_image(path)
        return page, {"kind": "image", "engine": page.engine}
    from .extractors.cad_dxf import extract_cad_dxf
    if path.suffix.lower() == ".dwg":
        from .extractors.cad_oda import convert_dwg_to_dxf
        # 转换不往输入资料目录写临时文件。
        with TemporaryDirectory(prefix="tizi-oda-") as td:
            result = convert_dwg_to_dxf(path, Path(td))
            if not result.get("ok") or not result.get("dxf_path"):
                raise ValueError("DWG 转换失败，请提供对应 DXF 或 PDF")
            bundle = extract_cad_dxf(result["dxf_path"])
        engine = "oda_dxf"
    else:
        bundle = extract_cad_dxf(path)
        engine = "cad_dxf"
    return bundle["page_result"], {
        "kind": "cad", "engine": engine, "titleblock": bundle.get("titleblock") or {},
        "insunits": (bundle.get("header") or {}).get("insunits"),
    }


def read_table(path, template=None, layout=None):
    """探查和解析复用同一选择逻辑。禁止将列位置猜测作为自动映射依据。"""
    from .discover import _norm, match_fields

    path = Path(path)
    page, meta = _load(path)
    options = []
    for table in page.tables:
        grid = table.to_grid_matrix()
        for h, header in enumerate(grid[:4]):
            if h + 1 >= len(grid):
                break
            cols = [dict(label=str(label or "").strip(), key=f"c{i+1}", x0=i, x1=i+1)
                    for i, label in enumerate(header)]
            if layout:
                keys = {}
                for col in layout.get("columns", []):
                    for label in (col.get("label"), col.get("name"), col["key"]):
                        if label:
                            keys[_norm(label)] = col["key"]
                mapping = {i: keys[_norm(c["label"])] for i,c in enumerate(cols) if _norm(c["label"]) in keys}
                if len(set(mapping.values())) != len(mapping) or not mapping:
                    continue
                row_key = layout.get("row_key")
                if row_key and row_key not in mapping.values():
                    continue
                idx = next((i for i,k in mapping.items() if k == row_key), None)
                matches, missing = [], []
            else:
                matches, missing = match_fields(cols, template)
                mt = {m["target"]: m["column"] for m in matches}
                if "杆塔号" not in mt or not ({"杆塔型号", "杆塔类型", "呼称高"} & mt.keys()):
                    continue
                idx = int(mt["杆塔号"][1:]) - 1
                mapping = {i: c["key"] for i,c in enumerate(cols)}
            data = [(r, row) for r,row in enumerate(grid[h+1:], h+1) if any(row)]
            valid = [(r,row) for r,row in data if idx is None or
                     (idx < len(row) and re.fullmatch(TOWER_RE, str(row[idx]).strip()))]
            if not valid or len(valid) * 2 < len(data):
                continue
            score = (len(mapping) if layout else len(matches), len(valid))
            options.append((score, table, cols, mapping, matches, missing, valid, len(data)-len(valid)))
    if not options:
        raise ValueError("未找到含塔号和可识别表头的结构表，请核对图纸或提供对应 PDF")
    options.sort(key=lambda opt: opt[0], reverse=True)
    if len(options) > 1 and options[0][0] == options[1][0]:
        raise ValueError("多张表与杆塔主表匹配度相同，请明确主表")
    _, table, cols, mapping, matches, missing, data, skipped = options[0]
    if not layout:
        return dict(probe=dict(ok=True, columns=cols, row_pattern=TOWER_RE,
                               row_key=next(m["column"] for m in matches if m["target"] == "杆塔号"),
                               rows_per_page=len(data), skipped_rows=skipped, body_top=0),
                    matches=matches, missing=missing, match_score=len(matches))
    region = next((r for r in page.regions if isinstance(r,dict) and r.get("table_id")==table.table_id), {})
    cells = {(c.row, c.col): c for c in table.cells}
    rows = []
    for ri, row in data:
        boxes, refs = {}, {}
        for ci, key in mapping.items():
            cell = cells.get((ri, ci))
            if cell and cell.bbox_pdf:
                boxes[key] = list(cell.bbox_pdf)
            refs[key] = {"table_id": table.table_id, "row": ri, "column": ci,
                         "handles": (region.get("cell_handles") or {}).get(f"{ri},{ci}", [])}
        bounds = None
        if boxes:
            bounds = [(min if i < 2 else max)(b[i] for b in boxes.values()) for i in range(4)]
        rows.append({"page": 0 if meta["kind"] == "cad" else 1, "row_idx":len(rows),
                     "bbox": bounds, "cell_bbox": boxes, "source_file": path.name, "engine": meta["engine"],
                     "titleblock": meta.get("titleblock", {}), "cell_refs": refs,
                     "structured_source": {**meta, "layers": region.get("layers"), "bbox_wcs": region.get("bbox_wcs"),
                                           "skipped_rows": skipped},
                     "cells": {key: row[i] for i,key in mapping.items() if i < len(row)}})
    return rows
