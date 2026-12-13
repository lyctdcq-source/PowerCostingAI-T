"""受信任本地环境的可选复读。只向子进程交付裁片或限定页，不传业务环境变量。"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from ..mcp.engineering import valid_box


def local_pdf(root, rel):
    if not root or not rel or Path(rel).is_absolute():
        return None
    root = Path(root).resolve()
    path = (root / rel).resolve()
    if path.is_relative_to(root) and path.suffix.lower() == ".pdf" and path.is_file():
        return path


def select_cells(rows, root):
    cells = {}
    for row in rows:
        for p in (row.get("prov") or {}).values():
            for ev in p.get("evidences") or []:
                if ev.get("engine") != "rapid_onnx_grid" or not local_pdf(root, ev.get("file")):
                    continue
                page = ev.get("page")
                if type(page) is not int or page < 1:
                    continue
                field = ev.get("source_field")
                candidates = [(field, ev.get("bbox"), ev.get("raw_text"), ev.get("unit"))]
                if field == "concrete_m3" and ev.get("unit_readings"):
                    candidates.append(("concrete_header", ev.get("unit_bbox"), ev["unit_readings"][0], ""))
                for key, box, raw, unit in candidates:
                    if not key or not valid_box({"bbox":box}) or box[2]-box[0]>500 or box[3]-box[1]>160:
                        continue
                    cells[ev["file"], page, tuple(box), key] = dict(
                        document=ev["file"], page=page, field=key, bbox=box, raw=raw, unit=unit, model=ev.get("ocr_model"),
                        exponent_reads=ev["unit_readings"][1:] if key=="concrete_header" else [])
    return list(cells.values())


def invoke(kind, folder, count):
    prefix = Path(sys.prefix)
    override = os.getenv("TIZI_"+kind.upper()+"_ENV")
    if not override and (prefix.name != "power_ai" or getattr(sys, "frozen", False)):
        raise FileNotFoundError("请配置本地复核环境")
    env = Path(override) if override else prefix.with_name(
        "power_ai_review_paddle" if kind == "paddle" else "power_ai_review")
    exe = env / "bin/python"
    if not exe.is_absolute() or not exe.is_file():
        raise FileNotFoundError("缺本地复核环境")
    cfg = dict(PATH=os.defpath, HOME=str(folder), TMPDIR=str(folder), OMP_NUM_THREADS="1",
               OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", HF_HUB_OFFLINE="1",
               MINERU_TELEMETRY_DISABLED="1", PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="True")
    subprocess.run([str(exe), "-I", str(Path(__file__).resolve().with_name("_reader_worker.py")),
                    kind, str(count)], cwd=folder, env=cfg, timeout=420 if kind=="paddle" else 180, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    target = folder / "result.json"
    if target.stat().st_size > 4_000_000:
        raise ValueError("复读输出超限")
    return json.loads(target.read_text(encoding="utf-8"))


def paired(cell, text, score):
    def reading(raw, engine, model):
        result = dict(cell, engine=engine, model=model, raw=raw, value=raw)
        if cell["field"] == "concrete_header":
            match = re.search(r"m([23²³])", str(raw).replace(" ", ""))
            result.update(value="混凝土" if "混凝" in str(raw) else "", unit=match[0] if match else "")
        return result
    first = reading(cell["raw"], "rapid_onnx_grid", cell.get("model") or os.getenv("TIZI_RAPID_MODEL_ID", "unknown"))
    second = reading(text, "paddleocr", "PP-OCRv5_mobile_rec")
    second.pop("exponent_reads", None)
    second["score"] = score
    return [first, second]


def reread(cells, root):
    import cv2 as cv
    import numpy as np
    import pymupdf
    kept = []
    cached_page = display = None
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for cell in cells[:500]:
            path = local_pdf(root, cell["document"])
            if not path:
                continue
            # 同页几种材料共用只读显示列表，不重复解释整张矢量图。
            key = (path,cell["page"])
            if cached_page != key:
                with pymupdf.open(path) as doc:
                    if cell["page"] > len(doc):
                        continue
                    display = doc[cell["page"]-1].get_displaylist()
                    cached_page = key
            pix = display.get_pixmap(matrix=pymupdf.Matrix(4,4), clip=pymupdf.Rect(cell["bbox"]),
                                     colorspace=pymupdf.csGRAY, alpha=False)
            if not pix.width or not pix.height:
                continue
            im = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height,pix.width)
            x,y,w,h = cv.boundingRect((im<165).astype("uint8"))
            if w < 5 or h < 8:
                continue
            crop = cv.copyMakeBorder(im[y:y+h,x:x+w],6,6,7,7,cv.BORDER_CONSTANT,value=255)
            if cv.imwrite(str(folder / f"{len(kept)}.png"), crop):
                kept.append(cell)
        if not kept:
            return []
        predictions = invoke("paddle", folder, len(kept))
        return [paired(c,*pred) for c,pred in zip(kept, predictions, strict=True)]


def read_note(root, catalog):
    import pymupdf
    note = (catalog.get("aux_sources") or {}).get("struct_note") or {}
    rel = note.get("rel")
    path = local_pdf(root, rel)
    if not path:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with pymupdf.open(path) as doc, pymupdf.open() as sample:
            n = min(len(doc), 16)
            sample.insert_pdf(doc, from_page=0, to_page=n-1)
            sample.save(folder / "source.pdf")
        return [dict(b, document=rel) for b in invoke("mineru", folder, n)]
