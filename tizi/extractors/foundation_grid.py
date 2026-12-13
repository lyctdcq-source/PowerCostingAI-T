"""识别有线材料汇总区。只生成带实测框的单源候选，禁止从合计反填缺项。"""
from __future__ import annotations

import re
from decimal import Decimal


class GridConflict(ValueError):
    """已识别汇总区，但单位、字段或守恒有冲突，不可降级为按位置猜数。"""


def decode_summary(rows, boxes, exponents=()):
    if (len(rows) not in (4, 5) or list(map(len, rows)) != [3]+[5]*(len(rows)-2)+[3]
            or rows[0][0] != "汇总" or rows[-1][0] not in ("合计", "总计")):
        raise GridConflict("表格缺少唯一汇总区或合计行")
    header = rows[0][1]
    if not re.fullmatch(r"混凝土?[（(]m[23³²]?[\)）]", header):
        raise GridConflict("混凝土表头或单位缺失")
    if exponents:
        if list(exponents) != ["3", "3"]:
            raise GridConflict("体积单位上标复读有分歧")
    elif not re.search(r"m[3³][)）]", header):
        raise GridConflict("未核实体积单位")
    if not re.fullmatch(r"钢材[（(]kg[)）]", rows[0][2], re.I):
        raise GridConflict("钢材单位不明")
    if (rows[1][0] not in ("基础", "桩体", "本体") or rows[1][1] not in ("C25","C30","C35")
            or rows[1][3] != "HRB400" or rows[2][3] != "HPB300"):
        raise GridConflict("本体或钢筋牌号与表格不匹配")
    sources = {}
    def number(key, row, col):
        raw = rows[row][col]
        if not re.fullmatch(r"\d{1,7}(?:\.\d{1,3})?", raw):
            raise GridConflict(f"第 {row+1} 行第 {col+1} 列数值缺失或粘连")
        sources[key] = {"raw_text": raw, "bbox": boxes[row][col],
                        "cell_ref": {"table_id": "material_summary", "row": row, "col": col}}
        return Decimal(raw)

    body = number("concrete_m3", 1, 2)
    hrb = number("hrb400_kg", 1, 4)
    hpb = number("hpb300_kg", 2, 4)
    last = len(rows)-1
    total = number("total_concrete_m3", last, 1)
    steel = number("steel_total_kg", last, 2)
    other = cushion = Decimal(0)
    if len(rows) == 5:
        if rows[3][3] not in ("其他钢材", "其它钢材") or any(rows[2][:3]+rows[3][:3]):
            raise GridConflict("附加混凝土或钢材列不明确")
        other = number("other_steel_kg", 3, 4)
    elif rows[2][0] == "垫层":
        try:
            cushion = number("cushion_concrete_m3", 2, 2)
        except GridConflict:
            cushion = None
    elif any(rows[2][:3]):
        raise GridConflict("附加混凝土类别不明")
    if body <= 0 or total < body or (cushion is not None and abs(total-body-cushion) > Decimal("0.02")):
        raise GridConflict("本体与混凝土合计不闭合")
    if steel <= 0 or abs(steel-hrb-hpb-other) > Decimal("0.02"):
        raise GridConflict("各牌号与钢材合计不闭合")
    return {
        "concrete_m3": float(body), "cushion_concrete_m3": None if cushion is None else float(cushion),
        "cushion_unreadable": cushion is None, "concrete_grade": rows[1][1],
        "total_concrete_m3": float(total), "hrb400_kg": float(hrb), "hrb500_kg": None,
        "hpb300_kg": float(hpb), "other_steel_kg": float(other), "steel_total_kg": float(steel),
        "steel_conserved": True, "unit_readings": [header, *exponents],
        "unit_bbox": boxes[0][1], "field_sources": sources, "raw_grid": rows,
        "cell_bboxes": {k: v["bbox"] for k,v in sources.items()},
    }


def _summary_boxes(image):
    import cv2 as cv
    import numpy as np

    height, width = image.shape
    mask = cv.threshold(image, 185, 255, cv.THRESH_BINARY_INV)[1]
    lines = np.zeros_like(mask)
    for size in ((max(width//12,1), 1), (1, max(height//9,1))):
        lines |= cv.morphologyEx(mask, cv.MORPH_OPEN, cv.getStructuringElement(cv.MORPH_RECT, size))
    lines = cv.dilate(lines, np.ones((3,3), np.uint8))
    stats = cv.connectedComponentsWithStats(255-lines, connectivity=4)[2][1:]
    rows = []
    for x,y,w,h,area in sorted(stats.tolist(), key=lambda b: b[1]):
        if w < width*.03 or h < height*.055 or area < .95*w*h or y+h >= height-1:
            continue
        if not rows or y-rows[-1][0][1] > 4:
            rows.append([])
        rows[-1].append((x,y,w,h))
    for n in (5,4):
        if [len(r) for r in rows[-n:]] == [3]+[5]*(n-2)+[3]:
            part = [sorted(row) for row in rows[-n:]]
            # 汇总格必须纵向覆盖本体与各分项，分项横向对齐。
            x,y,w,h = part[0][0]
            if abs(y+h-part[-1][0][1]) <= 10 and all(
                abs(b[0]-a[0]) <= 6 for row in part[2:-1] for a,b in zip(part[1],row)
            ):
                return part
    return []


def _unit_digit(header):
    import cv2 as cv

    stats = cv.connectedComponentsWithStats((header < 150).astype("uint8"), connectivity=8)[2]
    glyphs = sorted(b for b in stats[1:].tolist() if b[4] > 12)
    if len(glyphs) < 3:
        return None
    m, digit, bracket = glyphs[-3:]
    x,y,w,h,_ = digit
    if not (x >= m[0]+m[2]-1 and x+w <= bracket[0] and y < m[1]
            and h < bracket[3]*.62 and y+h < m[1]+m[3]):
        return None
    return header[y:y+h, x:x+w]


def read_grid(path, page, clip, recognize):
    """有线表先裁取底部汇总区。按实际像素原点反算，不把行估框当作单元格框。"""
    import cv2 as cv
    import numpy as np
    import pymupdf

    rect = pymupdf.Rect(clip)
    rect.y0 = max(rect.y0, rect.y1-134)
    if rect.width < 120 or rect.width > 750 or rect.height < 60:
        return None
    with pymupdf.open(path) as doc:
        pix = doc[page].get_pixmap(matrix=pymupdf.Matrix(4,4), clip=rect, colorspace=pymupdf.csGRAY)
    im = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height,pix.width)
    cells = _summary_boxes(im)
    if not cells:
        return None
    crops, keys, boxes = [], [], []
    for i,row in enumerate(cells):
        boxes.append([])
        for j,(x,y,w,h) in enumerate(row):
            boxes[-1].append([(pix.x+x)/4,(pix.y+y)/4,(pix.x+x+w)/4,(pix.y+y+h)/4])
            piece = im[y:y+h,x:x+w]
            if i == len(cells)-1 and j == 2:
                # 去掉图框伸入合计格的孤立边线，只移除右边缘的长横线。
                piece = piece.copy()
                for a,b,c,d,area in cv.connectedComponentsWithStats((piece < 165).astype("uint8"))[2][1:]:
                    if a > w*.8 and a+c >= w-1 and c > d*3:
                        piece[b:b+d,a:a+c] = 255
            a,b,c,d = cv.boundingRect((piece<165).astype("uint8"))
            if c < 5 or d < 8:
                continue
            crop = cv.copyMakeBorder(piece[b:b+d,a:a+c],6,6,7,7,cv.BORDER_CONSTANT,value=255)
            crops.append(cv.cvtColor(crop, cv.COLOR_GRAY2BGR))
            keys.append((i,j))
    x,y,w,h = cells[0][1]
    digit = _unit_digit(im[y:y+h,x:x+w])
    if digit is not None:
        for pad in (1,3):
            crop = cv.copyMakeBorder(digit,pad,pad,4,4,cv.BORDER_CONSTANT,value=255)
            crops.append(cv.cvtColor(crop, cv.COLOR_GRAY2BGR))
    if not keys:
        return None
    predictions, _ = recognize(crops)
    if len(predictions) != len(crops):
        raise GridConflict("识别结果与格数不等")
    values = [[""]*len(row) for row in cells]
    for (i,j),(txt,score) in zip(keys,predictions):
        values[i][j] = str(txt).strip()
    if values[0][0] != "汇总" and "混凝" not in values[0][1]:
        return None
    exps = [str(t).strip() for t,_ in predictions[len(keys):]]
    info = decode_summary(values, boxes, exps)
    session = getattr(getattr(recognize, "session", None), "session", None)
    model_file = getattr(session, "_model_path", None)
    for source in info["field_sources"].values():
        if isinstance(model_file, str) and model_file.endswith(".onnx"):
            from pathlib import Path
            source["ocr_model"] = Path(model_file).stem.removesuffix("_infer")
        ref = source["cell_ref"]
        source["score"] = float(predictions[keys.index((ref["row"],ref["col"]))][1])
    lines = [{"text": v,"x0": x0,"y0": y0,"x1": x1,"y1": y1}
             for row, coords in zip(values,boxes) for v,(x0,y0,x1,y1) in zip(row,coords) if v]
    return info, lines
