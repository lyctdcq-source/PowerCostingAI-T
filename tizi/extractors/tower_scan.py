"""扫描一览图和钢管杆构件表。识别实测单元格，交由只读工具验证表头和量纲。"""

import itertools
import re
import unicodedata
from pathlib import Path


def _norm(text):
    return (
        unicodedata.normalize("NFKC", str(text))
        .replace(" ", "")
        .replace("~", "-")
        .strip()
        .upper()
    )


def _series(raw, unit):
    value = _norm(raw)
    if not re.fullmatch(
        rf"\d+(?:\.\d+)?(?:{unit})?(?:[-/]\d+(?:\.\d+)?(?:{unit})?)?", value
    ):
        return None
    return [float(x) for x in re.split("[-/]", value.replace(unit, ""))], "-" in value


def _single_total(block):
    """单呼高钢管杆总图。螺栓配置表呼高须与立面标注相同。"""
    from ..mcp.engineering import valid_box

    cells = block.get("cells")
    model = _norm(block.get("model"))
    if (
        not isinstance(cells, list)
        or len(cells) != 6
        or not all(isinstance(c, dict) and valid_box(c) for c in cells)
        or not re.fullmatch(r"\d[A-Z]\d[YZ]\d-(?:GF[JZ]\d|GJD)", model)
    ):
        return []
    header, nominal, elevation, title, kg, number = [c["bbox"] for c in cells]
    if not (
        header[3] <= nominal[1] < elevation[1]
        and header[0] <= nominal[0] < nominal[2] <= header[2]
        and title[2] <= number[0] < number[2] <= kg[0]
        and all(abs(title[j] - cell[j]) <= 2 for cell in (number, kg) for j in (1, 3))
    ):
        return []
    label, height, view, total, unit, weight = [_norm(c.get("text")) for c in cells]
    if (
        not re.fullmatch(r"\d{1,3}(?:\.\d+)?", height)
        or label != "呼高(M)"
        or view != f"{float(height):g}M"
        or total.rstrip(":") != "总重合计"
        or unit != "KG"
        or not re.fullmatch(r"\d+(?:\.\d+)?", weight)
    ):
        return []
    h, tonnes = float(height), round(float(weight) / 1000, 6)
    if not (5 <= h <= 150 and 3 <= tonnes <= 120):
        return []
    return [
        {
            "model": model,
            "raw": block["model"],
            "page": block["page"],
            "rel": block["document"],
            "height_range_m": [h, h],
            "weight_range_t": [tonnes, tonnes],
            "points": [(h, tonnes)],
            "model_bbox": None,
            "weight_bbox": cells[-1]["bbox"],
            "cells": cells,
            "from_ocr": True,
            "scan_grid": True,
        }
    ]


def parse_grid(block):
    """只读 MCP 入口。只接受相邻同列且带定位的表格。"""
    from ..mcp.engineering import valid_box
    from .tower_overview import normalize_base_model

    if not isinstance(block, dict) or block.get("kind") not in (
        "pole",
        "overview",
        "single_pole",
    ):
        return []
    if (
        not isinstance(block.get("document"), str)
        or not block["document"].strip()
        or type(block.get("page")) != int
        or block["page"] < 1
    ):
        return []
    if block["kind"] == "single_pole":
        return _single_total(block)
    rows = block.get("rows") or []
    pole = block.get("kind") == "pole"
    if not isinstance(rows, list) or len(rows) != (2 if pole else 3):
        return []
    if not all(
        isinstance(row, list)
        and 2 <= len(row) == len(rows[0]) <= 24
        and all(isinstance(c, dict) and valid_box(c) for c in row)
        for row in rows
    ):
        return []
    labels = [_norm(row[0].get("text")) for row in rows]
    if pole:
        if labels != ["呼高(M)", "塔重(KG)"]:
            return []
    elif (
        labels[0] not in ("铁塔型号", "杆塔型号")
        or labels[1] not in ("呼称高H(M)", "呼称高(M)")
        or labels[2] not in ("铁塔耗钢(T)", "杆塔耗钢(T)")
    ):
        return []
    for row in rows:
        if any(abs(c["bbox"][1] - row[0]["bbox"][1]) > 2 for c in row) or any(
            a["bbox"][2] > b["bbox"][0] for a, b in itertools.pairwise(row)
        ):
            return []
    result = []
    for index, col in enumerate(zip(*rows)):
        if any(
            a["bbox"][3] > b["bbox"][1]
            or max(abs(a["bbox"][j] - b["bbox"][j]) for j in (0, 2)) > 2
            or b["bbox"][1] - a["bbox"][3] > 6
            for a, b in itertools.pairwise(col)
        ):
            return []
        if index == 0:
            continue
        raw = block.get("model") if pole else col[0].get("text")
        model = _norm(raw)
        model = re.sub(r"^V3(?=\d[A-Z]\dY\d)", "V3-", model)
        model = re.sub(r"(?<=Y\d)(?=[JZ]\d$)", "-", model)
        if pole and not re.search(r"-(?:GF[JZ]\d|GJD)$", model):
            continue
        if not normalize_base_model(model) or not re.fullmatch(
            r"(?:V\d+-)?\d[A-Z]\d[YZ]\d-(?:J[DG0-9]|Z\d|GF[JZ]\d|GJD)", model
        ):
            continue
        height = _series(col[-2].get("text"), "M")
        weight = _series(col[-1].get("text"), "KG" if pole else "T")
        if (
            not height
            or not weight
            or height[1] != weight[1]
            or len(height[0]) != len(weight[0])
        ):
            continue
        hs, ws = height[0], weight[0]
        if pole:
            ws = [round(w / 1000, 6) for w in ws]
        if not (5 <= min(hs) <= max(hs) <= 150 and 3 <= min(ws) <= max(ws) <= 120):
            continue
        if len(hs) > 1 and (hs[0] >= hs[1] or ws[0] >= ws[1]):
            continue
        result.append(
            {
                "model": model,
                "raw": raw,
                "page": block["page"],
                "rel": block["document"],
                "height_range_m": [hs[0], hs[-1]],
                "weight_range_t": [ws[0], ws[-1]],
                "points": [] if height[1] else list(zip(hs, ws)),
                "model_bbox": col[0]["bbox"] if not pole else None,
                "weight_bbox": col[-1]["bbox"],
                "cells": list(col),
                "from_ocr": True,
                "scan_grid": True,
            }
        )
    if pole and len(result) != len(rows[0]) - 1:
        return []
    if pole and result:
        # 同页多列是同一型号的不同呼高。跨页重名仍交给 scan 排除。
        points = [point for rec in result for point in rec["points"]]
        if len(points) != len(result) or any(
            h >= next_h or w >= next_w
            for (h, w), (next_h, next_w) in itertools.pairwise(points)
        ):
            return []
        return [
            dict(
                result[0],
                points=points,
                height_range_m=[points[0][0], points[-1][0]],
                weight_range_t=[points[0][1], points[-1][1]],
                columns={str(h): rec["cells"] for (h, _), rec in zip(points, result)},
            )
        ]
    return result


def _blocks(page, document, model, recognize):
    import cv2 as cv
    import numpy as np
    import pymupdf

    w, h = page.rect.width, page.rect.height
    if not (700 < w <= 2200 and 450 < h <= 1600):
        return
    clip = (w * 0.72, 0, w, h * 0.61) if model else (0, h * 0.42, w, h * 0.82)
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(4, 4), colorspace=pymupdf.csGRAY, clip=pymupdf.Rect(clip)
    )
    im = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
    mask = (im < 190).astype("uint8") * 255
    lines = np.zeros_like(mask)
    for size in ((300, 1), (1, 42)) if model else ((500, 1), (1, 140)):
        lines |= cv.morphologyEx(
            mask, cv.MORPH_OPEN, cv.getStructuringElement(cv.MORPH_RECT, size)
        )
    stats = cv.connectedComponentsWithStats(
        255 - cv.dilate(lines, np.ones((5, 5), np.uint8)), connectivity=4
    )[2][1:]
    bands = {}
    for x, y, c, d, area in sorted(stats.tolist(), key=lambda b: b[1]):
        if c > (75 if model else 220) and 35 < d < 150 and area > 0.96 * c * d:
            bands.setdefault(next((i for i in bands if abs(i - y) <= 4), y), []).append(
                (x, y, c, d)
            )
    # A2 单呼高图纸最后一行是横跨全表的总重，按字段切分以免 OCR 吞掉中间数字。
    if model and bands and abs(w - 1695) < 1 and abs(h - 1202) < 1:
        last = bands[max(bands)]
        if len(last) == 1 and last[0][2] > 1500 and last[0][3] > 100:
            y = round((pix.y + last[0][1] + last[0][3] / 2) / 4) - 11
            boxes = [
                [614, 106, 662, 126],
                [616, 132, 651, 149],
                [319, 1104, 368, 1129],
                [1270, y, 1420, y + 22],
                [1500, y, 1600, y + 22],
                [1420, y, 1500, y + 22],
            ]

            def read_region(box):
                tile = page.get_pixmap(
                    matrix=pymupdf.Matrix(6, 6),
                    colorspace=pymupdf.csGRAY,
                    clip=pymupdf.Rect(box),
                )
                part = np.frombuffer(tile.samples, np.uint8).reshape(
                    tile.height, tile.width
                )
                a, b, u, v = cv.boundingRect((part < 165).astype("uint8"))
                if not u or not v:
                    return
                crop = cv.copyMakeBorder(
                    part[b : b + v, a : a + u],
                    6,
                    6,
                    7,
                    7,
                    cv.BORDER_CONSTANT,
                    value=255,
                )
                return cv.cvtColor(crop, cv.COLOR_GRAY2BGR)

            images = [read_region(box) for box in boxes]
            if any(im is None for im in images):
                return
            cells = [
                {"text": text, "score": float(score), "bbox": box}
                for box, (text, score) in zip(boxes, recognize(images)[0], strict=True)
            ]
            # 标注靠近比例尺横线，读数含噪时缩小裁切区域重读，不删除数字或小数点。
            if not re.fullmatch(r"\d{1,3}M", _norm(cells[2]["text"])):
                box = [320, 1105, 365, 1120]
                image = read_region(box)
                if image is not None:
                    text, score = recognize([image])[0][0]
                    cells[2] = {"text": text, "score": float(score), "bbox": box}
            yield {
                "kind": "single_pole",
                "model": model,
                "document": document,
                "page": page.number + 1,
                "cells": cells,
            }
            return
    count = 2 if model else 3
    rows = [sorted(b) for b in bands.values() if 2 <= len(b) <= 24]
    if len(rows) < count:
        return
    rows = rows[-2:] if model else rows[:3]
    images, refs = [], []
    grid = []
    for row in rows:
        cells = []
        for x, y, c, d in row:
            cell = {
                "text": "",
                "bbox": [
                    (pix.x + x) / 4,
                    (pix.y + y) / 4,
                    (pix.x + x + c) / 4,
                    (pix.y + y + d) / 4,
                ],
            }
            cells.append(cell)
            part = im[y : y + d, x : x + c]
            a, b, u, v = cv.boundingRect((part < 165).astype("uint8"))
            if u and v:
                crop = cv.copyMakeBorder(
                    part[b : b + v, a : a + u],
                    6,
                    6,
                    7,
                    7,
                    cv.BORDER_CONSTANT,
                    value=255,
                )
                images.append(cv.cvtColor(crop, cv.COLOR_GRAY2BGR))
                refs.append(cell)
        grid.append(cells)
    if not images:
        return
    for cell, (value, score) in zip(refs, recognize(images)[0], strict=True):
        cell.update(text=value, score=float(score))
    yield {
        "kind": "pole" if model else "overview",
        "model": model,
        "document": document,
        "page": page.number + 1,
        "rows": grid,
    }


def scan(items, pole=False):
    import pymupdf

    from ..mcp import get_mcp_bridge
    from ..ocr_structured import StructuredOcrRouter
    from ..skills.loader import build_skill_context_for_prompt

    bridge = get_mcp_bridge()
    tools = {
        t["name"]
        for t in bridge.list_tools("powercosting_domain")
        if t.get("read_only")
    }
    tool = "mcp__powercosting_domain__tower_weight_lookup"
    skill = build_skill_context_for_prompt(
        "塔重匹配", sheet_name="杆塔明细表", available_tools=tools
    )
    if tool not in tools or "power-tower-weight" not in skill["matched_skill_ids"]:
        return {}
    recognize = StructuredOcrRouter(mcp_bridge=bridge).foundation_grid_recognizer()
    if not callable(recognize):
        return {}
    models, conflicts = {}, set()
    for item in items:
        path = Path(item.get("path") or "")
        if not path.is_file():
            continue
        match = re.search(r"([A-Z0-9]+-(?:GF[JZ]\d|GJD))钢管杆", path.name.upper())
        if pole and not match:
            continue
        with pymupdf.open(path) as doc:
            for i in [1] if pole and len(doc) > 1 else [] if pole else range(len(doc)):
                for block in _blocks(
                    doc[i],
                    item.get("rel") or path.name,
                    match[1] if pole else None,
                    recognize,
                ):
                    reply = bridge.call_tool(
                        tool,
                        {"target": {"mode": "drawing_grid"}, "rows": [block]},
                        offline_mode=True,
                    )
                    for rec in (
                        (reply.data or {}).get("candidates", []) if reply.ok else []
                    ):
                        key = rec["model"]
                        if key in models:
                            conflicts.add(key)
                            continue
                        points = rec.pop("points")
                        rec["discrete_weights"] = dict(points)
                        rec["skill_id"] = "power-tower-weight"
                        if pole:
                            rec.update(
                                by_height={k: {"weight_t": v} for k, v in points},
                                wt_bbox=rec["weight_bbox"],
                            )
                        models[key] = rec
    return {k: v for k, v in models.items() if k not in conflicts}
