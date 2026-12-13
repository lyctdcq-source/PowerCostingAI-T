# -*- coding: utf-8 -*-
"""《基础正面根开表 / 基础跟开表》多子表解析器（修复斜柱铁塔按呼称高取根开及 22 基缺根开问题）。

在结构卷《基础跟开表》中，每张图常并排布置 2～3 种塔型的「铁塔半根开、基础半根开表」，
按「呼称高(m) + 接腿级差(-7.0m ~ -0.0m)」给出对应的铁塔半根开(mm)与基础半根开(mm)。
本模块利用离线版面 OCR + 卷册文件名前缀补全，构建 `{base_model: {"by_height": {call_h: root_mm}, "max_root_mm": ...}}`，
为《杆塔明细表》I 列（基础正面根开 m）提供精确的呼高对应正面根开（`2 × 半根开 ÷ 1000`）。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .. import ocr_layout
from .tower_overview import normalize_base_model

_DASHES = str.maketrans({
    "一": "-", "—": "-", "–": "-", "－": "-", "‐": "-", "−": "-",
    "丫": "Y", "日": "B", "·": ".", "，": ".", "．": ".",
})
_DIGIT_FIX = str.maketrans({"O": "0", "Q": "0", "o": "0", "I": "1", "l": "1", "S": "5", "g": "9"})
_SERIES_PREFIX_RE = re.compile(r"(V\d+-[12][A-Z]\d[A-Z]\d)", re.IGNORECASE)
_SUBTABLE_TITLE_RE = re.compile(
    r"((?:V\d+-)?[12][A-Z0-9]{2,6}-[A-Z]{1,3}\d*|[12][A-Z0-9]{1,5}-[JZ][A-Z0-9]*)",
    re.IGNORECASE,
)


def _clean_ocr_title(raw: str, series_hint: str = "") -> str | None:
    s = str(raw or "").translate(_DASHES).upper().replace(" ", "")
    s = s.replace("2EI", "2E1").replace("1BI", "1B1").replace("1B2", "1B2")
    s = re.sub(r"铁.*|基.*|半.*|根.*", "", s).strip("-._")
    # 修复 OCR 漏掉系列中间段或前缀的缩写（如文件名已知 V3-2E1Y7，正文识成 V3-2E1-Z1 / 2E1-ZI）
    if series_hint:
        sh_up = series_hint.upper()
        sh_core = re.sub(r"^V\d+-?", "", sh_up)
        s = re.sub(r"^V3(?=2E|1B)", "V3-", s)
        m_tail = re.search(r"-([JZ][A-Z0-9]{0,2})$", s)
        if m_tail:
            tail = m_tail.group(1).replace("I", "1").replace("L", "1")
            s_core = re.sub(r"^V\d+-?", "", s)
            if sh_core not in s_core and len(sh_core) >= 3 and s_core.startswith(sh_core[:3]):
                s = f"{sh_up}-{tail}"
            elif not s.startswith("V") and s_core.startswith(sh_core):
                s = f"{sh_up}-{tail}"
    return normalize_base_model(s)


def _extract_half_roots(lines: list[dict]) -> list[tuple[float, float, float]]:
    """提取子表区域内干净的 (cy, x0, 半根开_mm) 序列（2000 ~ 8500 mm，严禁汉字硬替为数字）。"""
    vals: list[tuple[float, float, float]] = []
    for ln in lines:
        y = (ln["y0"] + ln["y1"]) / 2.0
        txt = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", str(ln.get("text") or "").strip())
        txt = txt.replace("·", ".").replace("．", ".")
        txt = re.sub(r"(?<=\d)，(?=\d{1,2}(?:\D|$))", ".", txt)
        if re.search(r"[\u4e00-\u9fffA-Za-z]", txt):
            continue
        for m in re.finditer(r"(?<!\d)(\d{4})(?:\.(\d+))?(?!\d)", txt):
            v = float(m.group(1) + ("." + m.group(2) if m.group(2) else ""))
            if 2000.0 <= v <= 8500.0:
                vals.append((y, float(ln["x0"]), v))
    return vals


def _select_foundation_front_half_roots(
    sub_lines: list[dict],
    raw_vals: list[tuple[float, float, float]],
) -> tuple[list[tuple[float, float]], bool]:
    """从子表多列半根开中精准锁定第 2 列「基础正面半根开」（Q10 / ERR-4.6）。

    子表典型列序为：[铁塔正面半根开, (可选: 铁塔对角半根开 ≈ √2×正面), 基础正面半根开, (可选: 基础对角半根开)]。
    基础正面半根开相对铁塔正面半根开仅差基础偏心距 e ∈ [0, 260] mm（比值 ≈ 1.00~1.08），
    而对角半根开比值 ≈ 1.414，据此可 100% 剔除对角列并命中基础正面半根开列。
    返回 ([(y, half_root_mm), ...], is_verified_fdn_col)。
    """
    if not raw_vals:
        return [], False

    # 按 x0 聚簇为独立数据列（列间水平间距通常 >= 25pt，同列抖动 <= 12pt）
    by_x = sorted(raw_vals, key=lambda t: t[1])
    col_clusters: list[list[tuple[float, float, float]]] = []
    for item in by_x:
        if not col_clusters or item[1] - (sum(x[1] for x in col_clusters[-1]) / len(col_clusters[-1])) > 18.0:
            col_clusters.append([item])
        else:
            col_clusters[-1].append(item)

    valid_cols = [c for c in col_clusters if len(c) >= 3]
    if not valid_cols:
        valid_cols = col_clusters
    valid_cols.sort(key=lambda c: sum(x[1] for x in c) / len(c))

    if len(valid_cols) == 1:
        # 仅检出单列时无法区分铁塔半根开与基础半根开，标记 is_verified_fdn_col=False 强制待人工核认
        return [(y, v) for y, _, v in valid_cols[0]], False

    col0 = valid_cols[0]
    med0 = sorted(v for _, _, v in col0)[len(col0) // 2]

    # 检查表头是否显式标注「基础半」/「础半」列中心坐标
    fdn_hdr_xs = [
        (ln["x0"] + ln["x1"]) / 2.0
        for ln in sub_lines
        if any(k in str(ln.get("text") or "") for k in ("基础半", "础半"))
    ]

    best_col = None
    for cand in valid_cols[1:]:
        med_c = sorted(v for _, _, v in cand)[len(cand) // 2]
        ratio = med_c / max(med0, 1.0)
        diff = med_c - med0
        # 剔除 √2 倍对角半根开列（ratio ≈ 1.414）
        if ratio > 1.22:
            continue
        cx_c = sum(x[1] for x in cand) / len(cand)
        if fdn_hdr_xs and any(abs(cx_c - hx) <= 28.0 for hx in fdn_hdr_xs):
            best_col = cand
            break
        if -5.0 <= diff <= 280.0 and best_col is None:
            best_col = cand

    if best_col is not None:
        return [(y, v) for y, _, v in best_col], True
    return [(y, v) for y, _, v in col0], False


def _extract_call_heights(lines: list[dict], x_left: float, x_right: float) -> list[tuple[float, float, float | None]]:
    """提取子表左侧呼称高序列，返回 [(cy, h_lo, h_hi_or_None)]，严禁汉字硬替数字。"""
    hs: list[tuple[float, float, float | None]] = []
    col_limit = x_left + (x_right - x_left) * 0.34
    for ln in lines:
        if ln["x0"] > col_limit:
            continue
        raw = str(ln.get("text") or "").strip().translate(_DASHES)
        raw = re.sub(r"(?<=\d)，(?=\d{1,2}(?:\D|$))", ".", raw)
        # 兼容紧凑型接腿列写法：'27-30m-0.0'
        m_rng = re.match(r"^(\d{2})(?:-(\d{2}))?m-(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
        if m_rng:
            h1 = float(m_rng.group(1))
            h2 = float(m_rng.group(2)) if m_rng.group(2) else None
            leg_off = float(m_rng.group(3))
            if leg_off == 0.0 and 15.0 <= h1 <= 75.0:
                hs.append(((ln["y0"] + ln["y1"]) / 2.0, h1, h2))
            continue
        if "-" in raw or "m" in raw.lower() or re.search(r"[\u4e00-\u9fff]", raw):
            continue
        m = re.fullmatch(r"(\d{2})\.0", raw)
        if m:
            hv = float(m.group(1))
            if 15.0 <= hv <= 75.0:
                hs.append(((ln["y0"] + ln["y1"]) / 2.0, hv, None))

    hs.sort(key=lambda t: t[0])
    dedup: list[tuple[float, float, float | None]] = []
    for y, h1, h2 in hs:
        if not dedup or (h1 > dedup[-1][1] and y > dedup[-1][0] + 6.0):
            dedup.append((y, h1, h2))
    return dedup


def parse_root_opening_pdfs(root_files: list[dict], *, cache_dir=None) -> dict[str, dict]:
    """解析全部《基础跟开表 / 基础根开表》PDF，提取第 2 列「基础正面半根开×2」（禁止拿 max_root_mm 冒充缺失呼高）。"""
    if not root_files or not ocr_layout.available():
        return {}

    models: dict[str, dict] = {}
    for f in root_files:
        path = str(f.get("path") or "")
        name = str(f.get("name") or os.path.basename(path))
        rel = str(f.get("rel") or name).replace("\\", "/")
        if not path or not os.path.isfile(path):
            continue
        if "跟开表" not in name and "根开表" not in name:
            continue

        stem_norm = Path(name).stem.replace("∕", "/").translate(_DASHES)
        m_ser = _SERIES_PREFIX_RE.search(stem_norm)
        series_hint = m_ser.group(1).upper() if m_ser else ""

        ocr = ocr_layout.ocr_pdf_pages(path, [0], dpi=260, cache_dir=cache_dir)
        lines = ocr.get(0) or []
        if not lines:
            continue

        # 定位页面内（排除底部 y > 680pt 图签区）各塔型子表标题锚点，兼容居中排版的跟开表（如 T0201-83）
        anchors: list[dict] = []
        for ln in lines:
            if ln["y0"] > 680.0:
                continue
            txt = ln["text"]
            if not any(k in txt for k in ("根开", "跟开", "半", "-J", "-Z", "一J", "一Z", "丫")):
                continue
            if "基础跟开表" in txt and ln["y0"] > 650.0:
                continue
            m_t = _SUBTABLE_TITLE_RE.search(txt.translate(_DASHES).replace(" ", ""))
            mdl = _clean_ocr_title(m_t.group(1) if m_t else txt, series_hint=series_hint)
            if not mdl:
                continue
            cx = (ln["x0"] + ln["x1"]) / 2.0
            if any(abs(cx - a["cx"]) < 140.0 and a["model"] == mdl for a in anchors):
                continue
            anchors.append({
                "model": mdl,
                "cx": cx,
                "y0": ln["y0"],
                "bbox": [round(ln["x0"], 1), round(ln["y0"], 1), round(ln["x1"], 1), round(ln["y1"], 1)],
            })

        if not anchors:
            parts = [p for p in stem_norm.split("/") if p]
            if len(parts) == 1:
                mdl = _clean_ocr_title(parts[0], series_hint=series_hint)
                if mdl:
                    anchors.append({"model": mdl, "cx": 600.0, "y0": 24.0, "bbox": [100.0, 20.0, 500.0, 40.0]})

        anchors.sort(key=lambda a: a["cx"])
        page_w = max((ln["x1"] for ln in lines), default=1200.0)

        for idx, anc in enumerate(anchors):
            x_left = (anchors[idx - 1]["cx"] + anc["cx"]) / 2.0 if idx > 0 else 10.0
            x_right = (anc["cx"] + anchors[idx + 1]["cx"]) / 2.0 if idx + 1 < len(anchors) else page_w
            sub_lines = [
                ln for ln in lines
                if x_left - 25.0 <= (ln["x0"] + ln["x1"]) / 2.0 <= x_right + 25.0
                and anc["y0"] + 12.0 <= ln["y0"] <= 720.0
            ]
            if not sub_lines:
                continue

            raw_vals = _extract_half_roots(sub_lines)
            if not raw_vals:
                continue
            fdn_col_vals, is_fdn_col = _select_foundation_front_half_roots(sub_lines, raw_vals)
            if not fdn_col_vals:
                continue

            # 同步定位每段末尾 '-0.0m' 最长腿行 y 坐标，避免误跨呼称高分段
            zero_leg_ys = sorted(
                (ln["y0"] + ln["y1"]) / 2.0
                for ln in sub_lines
                if re.search(r"[-一—]0[·．.,，]0\s*m", str(ln.get("text") or ""), re.IGNORECASE)
            )

            call_hs = _extract_call_heights(sub_lines, x_left, x_right)
            by_height: dict[float, float] = {}
            if call_hs:
                for h_idx, (hy, hv, hv_hi) in enumerate(call_hs):
                    if hv_hi is not None:
                        # 如 '27-30m-0.0' 直接在 -0.0m 行给出该呼高范围对应的基础半根开
                        near = [v for y, v in fdn_col_vals if abs(y - hy) <= 6.5]
                        if near:
                            full_mm = round(max(near) * 2.0, 1)
                            cur_h = hv
                            while cur_h <= hv_hi + 0.01:
                                by_height[round(cur_h, 1)] = full_mm
                                cur_h += 3.0
                        continue
                    # 若相邻呼高存在 OCR 漏识断档（如 30.0 -> 39.0 跳过 33.0、36.0），缩紧窗口仅取当前 hy 邻域，绝不跨档串行
                    prev_ok = h_idx > 0 and (hv - call_hs[h_idx - 1][1]) <= 3.5
                    next_ok = (h_idx + 1 < len(call_hs)) and (call_hs[h_idx + 1][1] - hv) <= 3.5
                    y_lo = (call_hs[h_idx - 1][0] + hy) / 2.0 if prev_ok else hy - 28.0
                    y_hi = (hy + call_hs[h_idx + 1][0]) / 2.0 if next_ok else hy + 34.0
                    # 若本段内存在明确的 '-0.0m' 行，优先取该行精确基础半根开
                    z_in_band = [zy for zy in zero_leg_ys if hy - 5.0 <= zy <= y_hi + 4.0]
                    if z_in_band:
                        zy0 = min(z_in_band)
                        near_z = [v for y, v in fdn_col_vals if abs(y - zy0) <= 5.5]
                        if near_z:
                            by_height[round(hv, 1)] = round(near_z[-1] * 2.0, 1)
                            continue
                    band = [v for y, v in fdn_col_vals if y_lo <= y <= y_hi]
                    if band and (prev_ok or h_idx == 0) and (next_ok or h_idx + 1 == len(call_hs)):
                        by_height[round(hv, 1)] = round(max(band) * 2.0, 1)

            mdl = anc["model"]
            prev = models.get(mdl)
            if prev is None:
                models[mdl] = {
                    "model": mdl,
                    "by_height": by_height,
                    "max_root_mm": None,  # Q10：严禁缺呼高时拿 max_root_mm 冒充
                    "is_fdn_col": is_fdn_col,
                    "from_ocr": True,
                    "rel": rel,
                    "page": 1,
                    "bbox": anc["bbox"],
                }
            else:
                prev["by_height"].update(by_height)
                prev["is_fdn_col"] = bool(prev.get("is_fdn_col") and is_fdn_col)

    return models
