# -*- coding: utf-8 -*-
"""《全线杆塔型式一览图》与《第三卷 钢管杆结构图》提取器——沟通记录 4.5–4.7（图 13–15）。

1. 《全线杆塔型式一览图》每列一种塔型：
   - 图形底部两塔脚间的水平尺寸线即基础正面根开（mm，写入母版时 ÷1000 换算为 m）；
   - 图下表格依次为「铁塔型号 / 呼称高 H(m) / 铁塔耗钢(t) / 备注」；
   - 先利用矢量水平尺寸线精确定位数字上沿避免尺寸线粘连，无矢量线时降级局部去横线识别。
2. 《第三卷 杆塔结构图（钢管杆部分）》第 2 页总图：
   - 「地脚螺栓配置表」按呼高给出钢管杆「根径(mm)」（写入基础正面根开 m）；
   - 「构件明细表」底部给出按呼高「塔重(kg)」或「总重合计(kg)」（÷1000 换算为 t）。
"""
from __future__ import annotations

import os
import re

import pymupdf

from .. import ocr_layout

_DASHES = str.maketrans({
    "一": "-", "—": "-", "–": "-", "－": "-", "‐": "-", "−": "-",
    "丫": "Y", "日": "B", "·": ".", "，": ".", "．": ".",
})
_DIGIT_FIX = str.maketrans({"O": "0", "Q": "0", "o": "0", "I": "1", "l": "1", "g": "9", "S": "5"})


def normalize_base_model(raw: str) -> str | None:
    s = str(raw or "").replace("引", "B1").replace("」", "J").translate(_DASHES).upper().replace(" ", "")
    s = re.sub(r"-{2,}", "-", s)
    s = re.sub(r"(?<=[A-Z0-9])I(?=[A-Z0-9-]|$)", "1", s)
    s = re.sub(r"(?<=[JZ])L(?=$|-)", "1", s)
    s = re.sub(r"(?<=[0-9])O|O(?=[0-9])", "0", s)
    s = re.sub(r"-CF([JZ]\d*)$", r"-GF\1", s)
    s = re.sub(r"-CJD$", "-GJD", s)
    s = re.sub(r"-JC$", "-JG", s)
    if not re.fullmatch(r"[A-Z0-9]{1,6}(?:-[A-Z0-9]{1,8}){0,3}", s) or not re.search(r"[JZ]", s):
        return None
    return s


def _range_or_slash(text: str, unit: str = ""):
    """解析区间 '15-42m' / '15.9-26.7' 或离散斜杠值 '27m/30m'。"""
    s = str(text or "").translate(_DASHES).upper().replace(" ", "")
    s = re.sub(r"(?<=[0-9.])O|O(?=[0-9.])", "0", s)
    pat = rf"(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?){unit}" if unit else r"(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)(?:[MT])?$"
    m = re.search(pat, s)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        if lo <= hi:
            return (lo, hi), None
    if "/" in s:
        vals = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", s)]
        if len(vals) >= 2:
            return (min(vals), max(vals)), vals
    m1 = re.fullmatch(rf"(\d+(?:\.\d+)?){unit}", s) if unit else None
    if m1:
        v = float(m1.group(1))
        return (v, v), [v]
    return None, None


def _center(ln):
    return (ln["x0"] + ln["x1"]) / 2.0, (ln["y0"] + ln["y1"]) / 2.0


def _collect_dim_segments(page) -> list[tuple[float, float, float]]:
    """收集页面下部（塔脚根开标注带）的水平矢量尺寸线 (x0, x1, y)。"""
    h = page.rect.height
    segs = []
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001
        return segs
    for d in drawings:
        for it in d.get("items") or []:
            if it[0] == "l":
                p1, p2 = it[1], it[2]
                if abs(p1.y - p2.y) < 0.35 and abs(p2.x - p1.x) >= 25.0 and h * 0.50 <= p1.y <= h * 0.72:
                    segs.append((min(p1.x, p2.x), max(p1.x, p2.x), float(p1.y)))
    return segs


def _pick_root_mm(lines: list[dict] | None) -> tuple[int | None, list[float] | None]:
    if not lines:
        return None, None
    best = None
    for ln in lines:
        s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", str(ln.get("text") or "").strip())
        m = re.fullmatch(r"(\d{4,5})(?:\.0+)?", s)
        if m and 3000 <= int(m.group(1)) <= 20000:
            bbox = [round(ln["x0"], 1), round(ln["y0"], 1), round(ln["x1"], 1), round(ln["y1"], 1)]
            if best is None or ln["y0"] > best[1][1]:
                best = (int(m.group(1)), bbox)
    return best if best else (None, None)


def parse_tower_overview_pdf(pdf_path: str, rel_path: str = "", *, cache_dir=None) -> dict:
    """解析《全线杆塔型式一览图》，返回 {"models": {base_model: {...}}, "available": bool, "reason": str}。"""
    if not ocr_layout.available():
        from .tower_scan import scan
        models = scan([{"path":pdf_path,"rel":rel_path}])
        return {"models":models,"available":bool(models),"reason":"" if models else "未取得可核验的一览图表格"}
    with pymupdf.open(pdf_path) as doc:
        pages = list(range(doc.page_count))
        dim_segs_by_page = {p: _collect_dim_segments(doc[p]) for p in pages}
    ocr = ocr_layout.ocr_pdf_pages(pdf_path, pages, dpi=300, cache_dir=cache_dir)

    columns = []
    for p in pages:
        lines = ocr.get(p) or []
        hsegs = dim_segs_by_page.get(p) or []
        for label in [ln for ln in lines if "铁塔型号" in ln["text"] or "杆塔型号" in ln["text"]]:
            ly = _center(label)[1]
            cells = []
            for ln in lines:
                cx, cy = _center(ln)
                if ln is label or abs(cy - ly) > 12.0 or ln["x0"] < label["x1"]:
                    continue
                mdl = normalize_base_model(ln["text"])
                if mdl:
                    cells.append({"model": mdl, "raw": ln["text"], "cx": cx, "line": ln})
            cells.sort(key=lambda c: c["cx"])
            if not cells:
                continue
            xs = [c["cx"] for c in cells]
            step = (xs[-1] - xs[0]) / (len(xs) - 1) if len(xs) > 1 else 198.0
            for i, c in enumerate(cells):
                x0 = (xs[i - 1] + c["cx"]) / 2.0 if i else c["cx"] - step / 2.0
                x1 = (xs[i + 1] + c["cx"]) / 2.0 if i + 1 < len(xs) else c["cx"] + step / 2.0
                below = sorted(
                    [ln for ln in lines if x0 <= _center(ln)[0] <= x1 and 8.0 < _center(ln)[1] - ly < 60.0],
                    key=lambda ln: _center(ln)[1],
                )
                h_rng, h_list = None, None
                w_rng, w_list = None, None
                for ln in below:
                    dy = _center(ln)[1] - ly
                    if dy < 27.0 and h_rng is None:
                        h_rng, h_list = _range_or_slash(ln["text"], "M")
                        if h_rng is None:
                            h_rng, h_list = _range_or_slash(ln["text"], "")
                    elif 24.0 <= dy < 52.0 and w_rng is None:
                        w_rng, w_list = _range_or_slash(ln["text"], "T")
                        if w_rng is None:
                            w_rng, w_list = _range_or_slash(ln["text"], "")
                discrete_wt = {}
                if h_list and w_list and len(h_list) == len(w_list):
                    discrete_wt = {round(float(h), 1): round(float(w), 3) for h, w in zip(h_list, w_list)}

                is_pole = bool(re.search(r"(GF[JZ]|GJD)", c["model"]))
                cand = [
                    s for s in hsegs
                    if s[0] >= x0 - 4.0 and s[1] <= x1 + 4.0
                    and 2.0 <= label["y0"] - s[2] <= 42.0
                    and (s[1] - s[0]) < (x1 - x0) * 0.94
                ]
                seg = max(cand, key=lambda s: (round(s[2], 1), s[1] - s[0])) if cand else None
                columns.append({
                    "page": p, "model": c["model"], "raw": c["raw"],
                    "x0": x0, "x1": x1, "label_y": label["y0"], "ly": ly, "is_pole": is_pole,
                    "seg": seg,
                    "height_range_m": h_rng, "weight_range_t": w_rng, "discrete_weights": discrete_wt,
                    "h_list": h_list,
                    "model_bbox": [round(c["line"]["x0"], 1), round(c["line"]["y0"], 1),
                                   round(c["line"]["x1"], 1), round(c["line"]["y1"], 1)],
                })

    # 耗钢区间局部高分辨率复核：300DPI 整页偶发窄体粘连/丢字（如 V3-2E1Y5-J4「15·3一引·1t」、V3-1B2Y7-J2「1一21·5」），
    # 仅对缺失或下界 < 3.0t 的异常列裁切 600DPI 单元格精读（零硬编码）
    wt_retry_idx = [
        i for i, c in enumerate(columns)
        if c["weight_range_t"] is None or (c["weight_range_t"] and c["weight_range_t"][0] < 3.0)
    ]
    if wt_retry_idx:
        wt_regions = [
            (columns[i]["page"], (columns[i]["x0"] + 32.0, columns[i]["ly"] + 30.0,
                                  columns[i]["x1"] - 32.0, columns[i]["ly"] + 56.0))
            for i in wt_retry_idx
        ]
        wt_retry_ocr = ocr_layout.ocr_pdf_regions(pdf_path, wt_regions, dpi=600, preprocess=None, cache_dir=cache_dir)
        for i, wlines in zip(wt_retry_idx, wt_retry_ocr):
            for wl in (wlines or []):
                wr, wl_vals = _range_or_slash(wl["text"], "T")
                if wr is None:
                    wr, wl_vals = _range_or_slash(wl["text"], "")
                if wr is not None and wr[0] >= 3.0:
                    columns[i]["weight_range_t"] = wr
                    hl = columns[i].get("h_list")
                    if hl and wl_vals and len(hl) == len(wl_vals):
                        columns[i]["discrete_weights"] = {
                            round(float(h), 1): round(float(w), 3) for h, w in zip(hl, wl_vals)
                        }
                    break

    # 第一轮：对存在矢量水平尺寸线的角钢塔列，在尺寸线上方紧贴裁切（彻底避开横线粘连）
    vec_idx = [i for i, c in enumerate(columns) if c["seg"] and not c["is_pole"]]
    vec_regions = [
        (columns[i]["page"], (columns[i]["seg"][0] + 5.0, columns[i]["seg"][2] - 10.0,
                              columns[i]["seg"][1] - 5.0, columns[i]["seg"][2] - 0.35))
        for i in vec_idx
    ]
    vec_ocr = ocr_layout.ocr_pdf_regions(pdf_path, vec_regions, dpi=600, preprocess="dim", cache_dir=cache_dir)
    root_hits: dict[int, tuple[int, list[float]]] = {}
    for i, lines in zip(vec_idx, vec_ocr):
        val, bbox = _pick_root_mm(lines)
        if val is not None:
            root_hits[i] = (val, bbox)

    # 第一轮半：对仍未命中的矢量尺寸线列略微内缩两侧斜材边距重试（如 V3-2E1Y7-Z1 窄根开塔脚）
    retry_vec_idx = [i for i in vec_idx if i not in root_hits and (columns[i]["seg"][1] - columns[i]["seg"][0]) > 20.0]
    if retry_vec_idx:
        retry_regions = [
            (columns[i]["page"], (columns[i]["seg"][0] + 6.4, columns[i]["seg"][2] - 10.0,
                                  columns[i]["seg"][1] - 6.4, columns[i]["seg"][2] - 0.35))
            for i in retry_vec_idx
        ]
        retry_ocr = ocr_layout.ocr_pdf_regions(pdf_path, retry_regions, dpi=600, preprocess="dim", cache_dir=cache_dir)
        for i, lines in zip(retry_vec_idx, retry_ocr):
            val, bbox = _pick_root_mm(lines)
            if val is not None:
                root_hits[i] = (val, bbox)

    # 第二轮兜底：未检出单段矢量尺寸线或首轮未命中的角钢塔列，在列中心去横线识别
    fb_idx = [i for i, c in enumerate(columns) if i not in root_hits and not c["is_pole"]]
    if fb_idx:
        fb_regions = []
        for i in fb_idx:
            c = columns[i]
            mid = (c["x0"] + c["x1"]) / 2.0
            fb_regions.append((c["page"], (mid - 26.0, c["label_y"] - 28.0, mid + 26.0, c["label_y"] - 4.5)))
        fb_ocr = ocr_layout.ocr_pdf_regions(pdf_path, fb_regions, dpi=550, preprocess="dim_line", cache_dir=cache_dir)
        for i, lines in zip(fb_idx, fb_ocr):
            val, bbox = _pick_root_mm(lines)
            if val is not None:
                root_hits[i] = (val, bbox)

    models: dict[str, dict] = {}
    for idx, c in enumerate(columns):
        rec = {
            "model": c["model"], "raw": c["raw"], "page": c["page"] + 1, "rel": rel_path,
            "height_range_m": c["height_range_m"], "weight_range_t": c["weight_range_t"],
            "discrete_weights": c["discrete_weights"], "model_bbox": c["model_bbox"],
            "from_ocr": True,
        }
        if idx in root_hits:
            rec["root_open_mm"], rec["root_bbox"] = root_hits[idx]
        if c["model"] not in models or ("root_open_mm" in rec and "root_open_mm" not in models[c["model"]]):
            models[c["model"]] = rec
    return {"models": models, "available": bool(ocr), "reason": "" if ocr else "OCR 无结果"}


def _clean_pole_float(raw: str) -> float | None:
    """严格清理钢管杆表数值：剥离千分位逗号、统一小数点，并仅对 CAD 窄体 '1.'→'t' 粘连（如 2443t2→24431.2）做受控修复。"""
    s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", str(raw or "").strip())
    s = s.replace("·", ".").replace("．", ".")
    s = re.sub(r"(?<=\d)，(?=\d{1,2}(?:\D|$))", ".", s)
    s = re.sub(r"(?<=\d)t(?=\d)", "1.", s)
    m = re.fullmatch(r"\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _norm_call_h(v: float | None) -> float | None:
    if v is None:
        return None
    if 12.0 <= v <= 65.0:
        return round(v, 1)
    # 兼容 CAD SHX 单点小数点丢失（如 24.0→240、27.0→270、30.0→300，处于完全不重叠的 10× 物理区段）
    if 120.0 <= v <= 650.0 and abs(v - round(v)) < 1e-6 and int(round(v)) % 5 == 0:
        return round(v / 10.0, 1)
    return None


def _norm_pole_root_mm(v: float | None) -> float | None:
    if v is None:
        return None
    if 600.0 <= v <= 3500.0:
        return round(v, 1)
    # 兼容 CAD 小数点丢失（如 1600.0→16000、1800.0→18000、1548.9→15489，处于完全不重叠的 10× 物理区段）
    if 6000.0 <= v <= 35000.0 and abs(v - round(v)) < 1e-6:
        return round(v / 10.0, 1)
    return None


def _norm_pole_wt_kg(v: float | None) -> float | None:
    if v is None:
        return None
    if 5000.0 <= v <= 85000.0:
        return round(v, 1)
    # 兼容 CAD 1 位小数点丢失（如 28404.9→284049、29738.2→297382，处于完全不重叠的 10× 物理区段）
    if 100000.0 <= v <= 850000.0 and abs(v - round(v)) < 1e-6:
        return round(v / 10.0, 1)
    return None


def _extract_pole_bottom_weights(lines: list[dict] | None) -> list[tuple[float, float]]:
    """从构件明细表底行抽取塔重(kg)列表 [(x0, weight_kg), ...]。

    优先锚定「总重合计 / 重合计 / 塔重」标签所在行及下方，彻底隔绝上方爬梯长度 40400mm 误入塔重。
    """
    all_lines = sorted(lines or [], key=lambda x: (_center(x)[1], x["x0"]))
    anchor_ys = [
        ln["y0"] for ln in all_lines
        if any(k in str(ln.get("text") or "") for k in ("总重合计", "重合计", "总重合", "塔重"))
    ]
    min_wt_y = (max(anchor_ys) - 6.0) if anchor_ys else None
    wt_kg_vals: list[tuple[float, float, float]] = []
    for ln in all_lines:
        if min_wt_y is not None and ln["y0"] < min_wt_y:
            continue
        txt = str(ln.get("text") or "")
        if any(k in txt for k in ("杆节", "横担", "爬梯", "Q355", "Q420", "边形")):
            continue
        v = _norm_pole_wt_kg(_clean_pole_float(txt))
        if v is not None and v >= 15000.0:
            wt_kg_vals.append((ln["x0"], ln["y0"], v))
    if not wt_kg_vals:
        return []
    max_y = max(y for _, y, _ in wt_kg_vals)
    return sorted([(x, v) for x, y, v in wt_kg_vals if abs(y - max_y) <= 10.0], key=lambda t: t[0])


def parse_steel_pole_pdfs(pole_items: list[dict], *, cache_dir=None) -> dict[str, dict]:
    """解析《第三卷 杆塔结构图（钢管杆部分）》各册第 2 页总图，提取根径(mm)与单基总重(t)。

    返回 {base_model: {"model": ..., "by_height": {27.0: {"root_open_mm": ..., "weight_t": ...}}, ...}}
    """
    if pole_items and not ocr_layout.available():
        from .tower_scan import scan
        return scan(pole_items,pole=True)
    if not pole_items:
        return {}
    out: dict[str, dict] = {}
    for item in pole_items:
        path = item.get("path") or ""
        rel = item.get("rel") or ""
        name = item.get("name") or os.path.basename(path)
        if not path or not os.path.isfile(path):
            continue
        m_mdl = re.search(r"([A-Z0-9]+-(?:GF[JZ]\d*|GJD))", name.upper())
        base_model = m_mdl.group(1) if m_mdl else None
        if not base_model:
            continue
        with pymupdf.open(path) as doc:
            if doc.page_count < 2:
                continue
            pg_idx = 1  # 第 2 页为「钢管杆总图」
            w_pt, h_pt = doc[pg_idx].rect.width, doc[pg_idx].rect.height
        bolt_rect = (w_pt * 0.35, h_pt * 0.075, w_pt * 0.455, h_pt * 0.16)
        wt_rect = (w_pt * 0.74, h_pt * 0.25, w_pt * 0.98, h_pt * 0.43)
        # 优先 350DPI+grid 识别构件表塔重（避开 450DPI 窄体 '4'→'春' 失真），地脚螺栓表保持 450DPI+grid
        bolt_res = ocr_layout.ocr_pdf_regions(
            path, [(pg_idx, bolt_rect)], dpi=450, preprocess="grid", cache_dir=cache_dir,
        )
        bolt_lines = (bolt_res[0] or [])
        wt_res_350 = ocr_layout.ocr_pdf_regions(
            path, [(pg_idx, wt_rect)], dpi=350, preprocess="grid", cache_dir=cache_dir,
        )
        wt_lines = (wt_res_350[0] or [])

        # 1) 地脚螺栓配置表：按行聚类提取 (呼高m, 根径mm)
        by_height: dict[float, dict] = {}
        row_groups: list[list[dict]] = []
        for ln in sorted(bolt_lines, key=lambda x: _center(x)[1]):
            if any(k in ln["text"] for k in ("呼高", "根径", "分布圆", "规格", "配置表")):
                continue
            cy = _center(ln)[1]
            if row_groups and abs(_center(row_groups[-1][0])[1] - cy) <= 8.0:
                row_groups[-1].append(ln)
            else:
                row_groups.append([ln])
        default_root = None
        for rg in row_groups:
            rg.sort(key=lambda x: x["x0"])
            nums = [(_clean_pole_float(x["text"]), x) for x in rg]
            nums = [(v, x) for v, x in nums if v is not None]
            if not nums:
                continue
            ch = _norm_call_h(nums[0][0])
            if ch is not None:
                by_height.setdefault(ch, {})
            root_cand = next((_norm_pole_root_mm(v) for v, _ in nums[1:] if _norm_pole_root_mm(v) is not None), None)
            if root_cand is None and len(nums) == 1:
                root_cand = _norm_pole_root_mm(nums[0][0])
            if root_cand is not None:
                default_root = root_cand
                if ch is not None:
                    by_height[ch]["root_open_mm"] = root_cand

        # 若地脚螺栓表部分呼高缺根径（如单行被网格吞掉），补充 450DPI 无预处理重试
        if not by_height or any("root_open_mm" not in v for v in by_height.values()):
            bolt_raw = ocr_layout.ocr_pdf_regions(
                path, [(pg_idx, bolt_rect)], dpi=450, preprocess=None, cache_dir=cache_dir,
            )
            r_groups2: list[list[dict]] = []
            for ln in sorted(bolt_raw[0] or [], key=lambda x: _center(x)[1]):
                if any(k in ln["text"] for k in ("呼高", "根径", "分布圆", "规格", "配置表")):
                    continue
                cy = _center(ln)[1]
                if r_groups2 and abs(_center(r_groups2[-1][0])[1] - cy) <= 8.0:
                    r_groups2[-1].append(ln)
                else:
                    r_groups2.append([ln])
            for rg in r_groups2:
                rg.sort(key=lambda x: x["x0"])
                nums = [(_clean_pole_float(x["text"]), x) for x in rg]
                nums = [(v, x) for v, x in nums if v is not None]
                if not nums:
                    continue
                ch = _norm_call_h(nums[0][0])
                if ch is not None:
                    by_height.setdefault(ch, {})
                root_cand = next((_norm_pole_root_mm(v) for v, _ in nums[1:] if _norm_pole_root_mm(v) is not None), None)
                if root_cand is not None:
                    default_root = default_root or root_cand
                    if ch is not None and "root_open_mm" not in by_height[ch]:
                        by_height[ch]["root_open_mm"] = root_cand

        # 2) 构件明细表底部：提取「总重合计」或按呼高并列的「塔重(kg)」；列数不足时回退 450DPI
        heights_sorted = sorted(by_height.keys())
        bottom_wts = _extract_pole_bottom_weights(wt_lines)
        if not bottom_wts or (heights_sorted and len(bottom_wts) != len(heights_sorted)):
            wt_res_450 = ocr_layout.ocr_pdf_regions(
                path, [(pg_idx, wt_rect)], dpi=450, preprocess="grid", cache_dir=cache_dir,
            )
            cand_450 = _extract_pole_bottom_weights(wt_res_450[0] or [])
            if len(cand_450) == len(heights_sorted) or (not bottom_wts and cand_450):
                bottom_wts = cand_450
        if not bottom_wts:
            raw_wt_res = ocr_layout.ocr_pdf_regions(
                path, [(pg_idx, wt_rect)], dpi=450, preprocess=None, cache_dir=cache_dir,
            )
            bottom_wts = _extract_pole_bottom_weights(raw_wt_res[0] or [])

        # 按最底部同一行提取 1 个（单呼高总重）或与呼高数严格等长的并列塔重（严禁列数不等时盲取 bottom_wts[-1] 张冠李戴）
        default_wt_t = None
        if bottom_wts:
            if len(bottom_wts) == len(heights_sorted) and heights_sorted:
                for ch, (_, wkg) in zip(heights_sorted, bottom_wts):
                    by_height[ch]["weight_t"] = round(wkg / 1000.0, 3)
                if len(bottom_wts) == 1:
                    default_wt_t = round(bottom_wts[0][1] / 1000.0, 3)
            elif len(bottom_wts) == 1 and len(heights_sorted) <= 1:
                default_wt_t = round(bottom_wts[0][1] / 1000.0, 3)
                for ch in heights_sorted:
                    by_height[ch]["weight_t"] = default_wt_t

        out[base_model] = {
            "model": base_model,
            "page": pg_idx + 1,
            "rel": rel,
            "bolt_bbox": [round(v, 1) for v in bolt_rect],
            "wt_bbox": [round(v, 1) for v in wt_rect],
            "by_height": by_height,
            "default_root_mm": default_root if len(by_height) <= 1 else None,
            "default_weight_t": default_wt_t,
            "from_ocr": True,
        }
    return out
