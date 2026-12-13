# -*- coding: utf-8 -*-
"""升级版 T2 表格几何还原引擎：框线网格优先（GridCellExtractor）+ 行带聚类兜底（BandClusterExtractor）+ 合并表头树（HeaderTreeBuilder）。

核心解决《设备材料清册》《勘察一览表》《串型汇总表》中的三大难点：
1. 单元格内多行折行不再被 3.5pt y 聚类拆成多条残缺行；
2. 序号/分类列垂直居中或纵向合并单元格自动识别并继承，零错行、零漏字；
3. 合并双层/三层表头自动拼出复合列名，消除同名子列歧义。
"""
import hashlib
import re

from . import cache


def _cluster_coords(vals, tol=2.8):
    if not vals:
        return []
    s = sorted(vals)
    groups = [[s[0]]]
    for v in s[1:]:
        if v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [round(sum(g) / len(g), 2) for g in groups]


def _join_cell_words(words):
    """按视觉阅读顺序拼接单格内的多行文字，中文间不插多余空格，英文/数字词间保留空格。"""
    if not words:
        return ""
    ws = sorted(words, key=lambda w: (round(w[1] / 3.5), w[0]))
    lines = []
    cur = []
    for w in ws:
        if cur and abs(((w[1] + w[3]) / 2.0) - ((cur[-1][1] + cur[-1][3]) / 2.0)) > 4.2:
            lines.append(cur)
            cur = []
        cur.append(w)
    if cur:
        lines.append(cur)

    parts = []
    for ln in lines:
        ln.sort(key=lambda w: w[0])
        buf = ""
        for idx, w in enumerate(ln):
            tok = str(w[4]).strip()
            if not tok:
                continue
            if idx > 0 and buf:
                prev = buf[-1]
                nxt = tok[0]
                if prev.isascii() and prev.isalnum() and nxt.isascii() and nxt.isalnum():
                    if w[0] - ln[idx - 1][2] > 1.8:
                        buf += " "
            buf += tok
        if buf:
            parts.append(buf)
    return "".join(parts) if all(not p.isascii() for p in parts) else " ".join(parts)


def _has_h_sep(h_lines, y_target, x0, x1, y_tol=3.2):
    """检查在 y_target 处是否存在覆盖 [x0, x1] 至少 45% 宽度的水平分隔线。"""
    span = max(x1 - x0, 1.0)
    covered = 0.0
    for y, lx0, lx1 in h_lines:
        if abs(y - y_target) <= y_tol:
            ov = min(x1, lx1) - max(x0, lx0)
            if ov > 0:
                covered += ov
    return (covered / span) >= 0.45


def _has_v_sep(v_lines, x_target, y0, y1, x_tol=3.2):
    """检查在 x_target 处是否存在覆盖 [y0, y1] 至少 45% 高度的竖直分隔线。"""
    span = max(y1 - y0, 1.0)
    covered = 0.0
    for x, ly0, ly1 in v_lines:
        if abs(x - x_target) <= x_tol:
            ov = min(y1, ly1) - max(y0, ly0)
            if ov > 0:
                covered += ov
    return (covered / span) >= 0.45


class GridCellExtractor:
    """Tier-1 框线网格精确切分器。"""

    @staticmethod
    def extract_page(path, page_idx: int, cache_dir=None):
        """提取单页所有框线表格区域，返回行列表与表外标题文本。

        每行格式：
          {
            "page": page_idx + 1,
            "y0": float, "y1": float,
            "bbox": [x0, y0, x1, y1],
            "cells": [{"x0", "x1", "y0", "y1", "text", "col_idx", "merged_from_above": bool}, ...],
            "texts": [str, ...],
          }
        """
        doc = cache.get_doc_features(path, cache_dir=cache_dir)
        pg = doc["pages"][page_idx]
        words = pg["words"]
        draws = cache.get_page_drawings(path, page_idx)
        h_lines = draws["h_lines"]
        v_lines = draws["v_lines"]

        # 过滤过短装饰线（页眉细线等保留宽线）
        long_h = [ln for ln in h_lines if (ln[2] - ln[1]) >= 25.0]
        long_v = [ln for ln in v_lines if (ln[2] - ln[1]) >= 10.0]

        ys = _cluster_coords([ln[0] for ln in long_h], tol=2.8)
        xs = _cluster_coords([ln[0] for ln in long_v], tol=2.8)

        if len(ys) < 2 or len(xs) < 3:
            return BandClusterExtractor.extract_page(pg, page_idx)

        table_x0, table_x1 = xs[0], xs[-1]
        table_y0, table_y1 = ys[0], ys[-1]

        # 收集表外（表格上方或中间非网格区）标题行文本，供状态机切换工程名/章节
        above_words = [w for w in words if (w[1] + w[3]) / 2.0 < table_y0 + 1.0]
        below_words = [w for w in words if (w[1] + w[3]) / 2.0 > table_y1 - 1.0]
        pre_lines = _words_to_text_lines(above_words)
        post_lines = _words_to_text_lines(below_words)

        # 按行带提取原始网格带，按 banner 分割独立表块并在每个表块内部构建原子列栅格（ERR-2.4：防止横向合并导致右侧列号左移坍缩）
        raw_bands = []
        for ri in range(len(ys) - 1):
            ry0, ry1 = ys[ri], ys[ri + 1]
            if (ry1 - ry0) < 6.0:
                continue
            active_xs = [x for x in xs if _has_v_sep(long_v, x, ry0, ry1)]
            band_words = [
                w for w in words
                if ry0 - 1.5 <= ((w[1] + w[3]) / 2.0) <= ry1 + 1.5
                and table_x0 - 5.0 <= ((w[0] + w[2]) / 2.0) <= table_x1 + 5.0
            ]
            raw_bands.append((ry0, ry1, active_xs, band_words))

        # 将连续有竖线的行带分组为表块，为每个表块建立高频原子列边界 block_xs
        blocks = []
        cur_blk = []
        for b in raw_bands:
            if len(b[2]) < 2:
                if cur_blk:
                    blocks.append(("table", cur_blk))
                    cur_blk = []
                blocks.append(("banner", [b]))
            else:
                cur_blk.append(b)
        if cur_blk:
            blocks.append(("table", cur_blk))

        grid_rows = []
        first_hdr_rows = []
        pure_float_rx = re.compile(r"^-?\d+\.\d+$")

        for bkind, b_items in blocks:
            if bkind == "banner":
                ry0, ry1, _, band_words = b_items[0]
                if band_words:
                    inter_lines = _words_to_text_lines(band_words)
                    grid_rows.append({
                        "kind": "banner",
                        "page": page_idx + 1,
                        "y0": ry0, "y1": ry1,
                        "bbox": [table_x0, ry0, table_x1, ry1],
                        "lines": inter_lines,
                        "text": " ".join(inter_lines),
                        "cells": [],
                        "texts": [],
                    })
                continue

            # 统计本表块内各全局竖线 xs 的出现频次，构建本表块原子列栅格 block_xs
            n_b = len(b_items)
            x_counts = {}
            for _, _, axs, _ in b_items:
                for ax in axs:
                    x_counts[ax] = x_counts.get(ax, 0) + 1
            min_freq = 1 if n_b <= 3 else max(2, int(n_b * 0.22))
            block_xs = sorted(x for x, cnt in x_counts.items() if cnt >= min_freq)
            if len(block_xs) < 2:
                block_xs = sorted({ax for _, _, axs, _ in b_items for ax in axs})

            prev_row_cells_by_x = {}  # (x0, x1) -> (text, start_slot_idx)
            blk_rows = []

            for ry0, ry1, active_xs, band_words in b_items:
                # 先提取当前行真实物理单元格 (cx0, cx1, txt)
                phys_cells = []
                new_prev = {}
                for ci in range(len(active_xs) - 1):
                    cx0, cx1 = active_xs[ci], active_xs[ci + 1]
                    if (cx1 - cx0) < 4.0:
                        continue
                    cwords = [
                        w for w in band_words
                        if cx0 - 1.5 <= ((w[0] + w[2]) / 2.0) <= cx1 + 1.5
                    ]
                    txt = _join_cell_words(cwords)
                    merged_above = False
                    # 计算该物理格对应的起始原子列槽位
                    slot_start = sum(1 for bx in block_xs[:-1] if bx < cx0 - 3.2)
                    if not txt and not _has_h_sep(long_h, ry0, cx0, cx1):
                        # ERR-2.4：纵向合并继承仅限左侧分组/序号/型号列（slot <= 4），且禁止在数值列跨断线向下继承纯小数
                        for (px0, px1), (ptxt, pslot) in prev_row_cells_by_x.items():
                            if abs(px0 - cx0) <= 5.0 and abs(px1 - cx1) <= 5.0 and ptxt:
                                if slot_start <= 4 or not pure_float_rx.match(ptxt.strip()):
                                    txt = ptxt
                                    merged_above = True
                                break
                    if txt:
                        new_prev[(cx0, cx1)] = (txt, slot_start)
                    phys_cells.append((cx0, cx1, txt, merged_above))
                prev_row_cells_by_x = new_prev

                # 将物理单元格投射到本表块原子列栅格 block_xs（横向合并格按 col_span 展开占位，右侧列索引恒定不左移）
                n_slots = max(1, len(block_xs) - 1)
                slot_cells = [None] * n_slots
                for cx0, cx1, txt, merged_above in phys_cells:
                    covered_slots = [
                        si for si in range(n_slots)
                        if (min(cx1, block_xs[si + 1]) - max(cx0, block_xs[si])) > min(4.0, (block_xs[si + 1] - block_xs[si]) * 0.45)
                    ]
                    if not covered_slots:
                        continue
                    s0 = covered_slots[0]
                    span_k = len(covered_slots)
                    slot_cells[s0] = {
                        "col_idx": s0,
                        "col_span": span_k,
                        "x0": cx0, "x1": cx1, "y0": ry0, "y1": ry1,
                        "bbox": [round(cx0, 1), round(ry0, 1), round(cx1, 1), round(ry1, 1)],
                        "text": txt,
                        "merged_from_above": merged_above,
                    }
                    for s_cont in covered_slots[1:]:
                        sx0, sx1 = block_xs[s_cont], block_xs[s_cont + 1]
                        slot_cells[s_cont] = {
                            "col_idx": s_cont,
                            "col_span": 0,
                            "spanned_from": s0,
                            "x0": sx0, "x1": sx1, "y0": ry0, "y1": ry1,
                            "bbox": [round(sx0, 1), round(ry0, 1), round(sx1, 1), round(ry1, 1)],
                            "text": "",
                            "merged_from_above": False,
                        }

                row_cells = []
                for si in range(n_slots):
                    if slot_cells[si] is not None:
                        row_cells.append(slot_cells[si])
                    else:
                        sx0, sx1 = block_xs[si], block_xs[si + 1]
                        row_cells.append({
                            "col_idx": si,
                            "col_span": 1,
                            "x0": sx0, "x1": sx1, "y0": ry0, "y1": ry1,
                            "bbox": [round(sx0, 1), round(ry0, 1), round(sx1, 1), round(ry1, 1)],
                            "text": "",
                            "merged_from_above": False,
                        })

                if any(c["text"] for c in row_cells):
                    r_obj = {
                        "kind": "row",
                        "page": page_idx + 1,
                        "y0": ry0, "y1": ry1,
                        "bbox": [round(active_xs[0], 1), round(ry0, 1), round(active_xs[-1], 1), round(ry1, 1)],
                        "cells": row_cells,
                        "texts": [c["text"] for c in row_cells],
                    }
                    grid_rows.append(r_obj)
                    blk_rows.append(r_obj)

            if not first_hdr_rows and blk_rows:
                # 取首块前 1~2 行表头构建合并复合列名树（HeaderTreeBuilder）
                cand_hdr = []
                for br in blk_rows[:3]:
                    joined_br = "".join(br["texts"])
                    if any(k in joined_br for k in ("序号", "编号", "杆塔", "塔号", "名称", "型号", "单位", "数量", "土质", "备注")):
                        cand_hdr.append(br)
                    elif cand_hdr:
                        break
                first_hdr_rows = cand_hdr or blk_rows[:1]

        return {
            "mode": "grid",
            "page": page_idx + 1,
            "pre_lines": pre_lines,
            "post_lines": post_lines,
            "composite_headers": HeaderTreeBuilder.build(first_hdr_rows) if first_hdr_rows else [],
            "rows": grid_rows,
        }

    @staticmethod
    def extract_page_with_pdfplumber(path, page_idx: int, cache_dir=None):
        """Tier 1 可选 pdfplumber 辅助提取；未安装 pdfplumber 或无命中表时静默回退 PyMuPDF GridCellExtractor。"""
        try:
            import pdfplumber  # type: ignore[import-not-found]
        except Exception:  # noqa: BLE001
            return GridCellExtractor.extract_page(path, page_idx, cache_dir=cache_dir)

        try:
            with pdfplumber.open(path) as pdoc:
                if page_idx < 0 or page_idx >= len(pdoc.pages):
                    return GridCellExtractor.extract_page(path, page_idx, cache_dir=cache_dir)
                ppg = pdoc.pages[page_idx]
                found = ppg.find_tables() or []
                if not found:
                    return GridCellExtractor.extract_page(path, page_idx, cache_dir=cache_dir)

                grid_rows = []
                first_hdr_rows = []
                for tbl in found:
                    raw_rows = tbl.extract() or []
                    row_objs = getattr(tbl, "rows", None) or []
                    blk_rows = []
                    for ri, vals in enumerate(raw_rows):
                        r_boxes = row_objs[ri].cells if ri < len(row_objs) else []
                        row_cells = []
                        for ci, v in enumerate(vals):
                            txt = re.sub(r"\s+", " ", str(v or "")).strip()
                            cb = r_boxes[ci] if ci < len(r_boxes) and r_boxes[ci] is not None else None
                            if cb:
                                x0, y0, x1, y1 = (round(float(c), 1) for c in cb)
                            else:
                                x0, y0, x1, y1 = float(ci * 60), float(ri * 20), float((ci + 1) * 60), float((ri + 1) * 20)
                            row_cells.append({
                                "col_idx": ci,
                                "col_span": 1,
                                "x0": x0, "x1": x1, "y0": y0, "y1": y1,
                                "bbox": [x0, y0, x1, y1],
                                "text": txt,
                                "merged_from_above": False,
                            })
                        if any(c["text"] for c in row_cells):
                            r_bbox = [
                                min(c["x0"] for c in row_cells),
                                min(c["y0"] for c in row_cells),
                                max(c["x1"] for c in row_cells),
                                max(c["y1"] for c in row_cells),
                            ]
                            r_obj = {
                                "kind": "row",
                                "page": page_idx + 1,
                                "y0": r_bbox[1],
                                "y1": r_bbox[3],
                                "bbox": r_bbox,
                                "cells": row_cells,
                                "texts": [c["text"] for c in row_cells],
                            }
                            grid_rows.append(r_obj)
                            blk_rows.append(r_obj)
                    if not first_hdr_rows and blk_rows:
                        first_hdr_rows = blk_rows[:1]
                if not grid_rows:
                    return GridCellExtractor.extract_page(path, page_idx, cache_dir=cache_dir)
                return {
                    "mode": "pdfplumber",
                    "page": page_idx + 1,
                    "pre_lines": [],
                    "post_lines": [],
                    "composite_headers": HeaderTreeBuilder.build(first_hdr_rows) if first_hdr_rows else [],
                    "rows": grid_rows,
                }
        except Exception:  # noqa: BLE001
            return GridCellExtractor.extract_page(path, page_idx, cache_dir=cache_dir)


class BandClusterExtractor:
    """Tier-2 无框线投影带聚类兜底（供无框线扫描/文字表格页使用）。"""

    @staticmethod
    def extract_page(pg: dict, page_idx: int):
        words = pg.get("words") or []
        if not words:
            return {"mode": "band", "page": page_idx + 1, "pre_lines": [], "post_lines": [], "rows": []}
        ws = sorted(words, key=lambda w: ((w[1] + w[3]) / 2.0, w[0]))
        lines = []
        cur = []
        for w in ws:
            yc = (w[1] + w[3]) / 2.0
            if cur and abs(yc - cur[-1][0]) > 4.2:
                lines.append([x[1] for x in cur])
                cur = []
            cur.append((yc, w))
        if cur:
            lines.append([x[1] for x in cur])

        rows = []
        for ln in lines:
            ln.sort(key=lambda w: w[0])
            # 按横向间隙 > 12pt 拆单元格
            segs = [[ln[0]]]
            for w in ln[1:]:
                if w[0] - segs[-1][-1][2] > 12.0:
                    segs.append([w])
                else:
                    segs[-1].append(w)
            cells = []
            for idx, seg in enumerate(segs):
                x0 = min(w[0] for w in seg)
                y0 = min(w[1] for w in seg)
                x1 = max(w[2] for w in seg)
                y1 = max(w[3] for w in seg)
                cells.append({
                    "col_idx": idx,
                    "x0": x0, "x1": x1, "y0": y0, "y1": y1,
                    "bbox": [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)],
                    "text": _join_cell_words(seg),
                    "merged_from_above": False,
                })
            rows.append({
                "kind": "row",
                "page": page_idx + 1,
                "y0": min(c["y0"] for c in cells),
                "y1": max(c["y1"] for c in cells),
                "bbox": [round(min(c["x0"] for c in cells), 1), round(min(c["y0"] for c in cells), 1),
                         round(max(c["x1"] for c in cells), 1), round(max(c["y1"] for c in cells), 1)],
                "cells": cells,
                "texts": [c["text"] for c in cells],
            })
        return {"mode": "band", "page": page_idx + 1, "pre_lines": [], "post_lines": [], "rows": rows}


class HeaderTreeBuilder:
    """多行合并表头归一化工具：按空间覆盖关系拼出标准复合列名。"""

    @staticmethod
    def build(header_rows: list):
        if not header_rows:
            return []
        if len(header_rows) == 1:
            return [re.sub(r"\s+", "", c["text"]) for c in header_rows[0]["cells"]]
        bottom = header_rows[-1]["cells"]
        top_layers = header_rows[:-1]
        names = []
        for bc in bottom:
            xc = (bc["x0"] + bc["x1"]) / 2.0
            parts = []
            for layer in top_layers:
                for tc in layer["cells"]:
                    if tc["x0"] - 2.0 <= xc <= tc["x1"] + 2.0:
                        t = re.sub(r"\s+", "", tc["text"])
                        if t and t not in parts:
                            parts.append(t)
                        break
            bt = re.sub(r"\s+", "", bc["text"])
            if bt and bt not in parts:
                parts.append(bt)
            names.append(".".join(parts))
        return names


def _words_to_text_lines(words):
    if not words:
        return []
    ws = sorted(words, key=lambda w: ((w[1] + w[3]) / 2.0, w[0]))
    lines = []
    cur = []
    for w in ws:
        yc = (w[1] + w[3]) / 2.0
        if cur and abs(yc - cur[-1][0]) > 4.5:
            lines.append(_join_cell_words([x[1] for x in cur]))
            cur = []
        cur.append((yc, w))
    if cur:
        lines.append(_join_cell_words([x[1] for x in cur]))
    return [ln for ln in lines if ln]


class StructuredGridAdapter:
    """将统一中间表示 `StructuredTableBlock` 适配为与 `GridCellExtractor` 同构的行列网格载荷。"""

    @staticmethod
    def to_grid_payload(table_block) -> dict:
        """展开 rowspan/colspan 合并单元格并保留精确 `bbox_pdf`，输出同构 `{mode, page, rows, headers, composite_headers, cell_bbox, header_fingerprint}`。"""
        if table_block is None:
            return {
                "mode": "structured_grid",
                "page": 1,
                "pre_lines": [],
                "post_lines": [],
                "headers": [],
                "composite_headers": [],
                "header_fingerprint": "",
                "cell_bbox": {},
                "rows": [],
            }

        cells = list(getattr(table_block, "cells", None) or [])
        n_rows = int(getattr(table_block, "rows", 0) or 0)
        n_cols = int(getattr(table_block, "cols", 0) or 0)
        if cells:
            n_rows = max(n_rows, max(int(c.row) + int(c.rowspan) for c in cells))
            n_cols = max(n_cols, max(int(c.col) + int(c.colspan) for c in cells))

        page_no = int(getattr(table_block, "page_index", 0) or 0) + 1
        t_bbox = list(getattr(table_block, "bbox_pdf", None) or [0.0, 0.0, 0.0, 0.0])
        tx0, ty0, tx1, ty1 = (float(v) for v in t_bbox) if len(t_bbox) == 4 else (0.0, 0.0, 0.0, 0.0)
        col_w = max(1.0, (tx1 - tx0) / max(1, n_cols)) if tx1 > tx0 else 60.0
        row_h = max(1.0, (ty1 - ty0) / max(1, n_rows)) if ty1 > ty0 else 20.0

        # 将单元格放置到 (r, c) 二维栅格，处理 rowspan 纵向继承与 colspan 横向占位
        grid: list[list[dict | None]] = [[None for _ in range(n_cols)] for _ in range(n_rows)]
        cell_bbox_map: dict[str, list[float]] = {}

        for cell in sorted(cells, key=lambda x: (int(x.row), int(x.col))):
            r0 = int(cell.row)
            c0 = int(cell.col)
            rs = max(1, int(cell.rowspan))
            cs = max(1, int(cell.colspan))
            txt = str(cell.text or "").strip()
            cb = list(cell.bbox_pdf) if cell.bbox_pdf else [
                round(tx0 + c0 * col_w, 1),
                round(ty0 + r0 * row_h, 1),
                round(tx0 + (c0 + cs) * col_w, 1),
                round(ty0 + (r0 + rs) * row_h, 1),
            ]
            cx0, cy0, cx1, cy1 = (float(v) for v in cb)
            for dr in range(rs):
                rr = r0 + dr
                if rr >= n_rows:
                    continue
                row_slice_y0 = round(cy0 + (cy1 - cy0) * (dr / rs), 1) if rs > 1 else round(cy0, 1)
                row_slice_y1 = round(cy0 + (cy1 - cy0) * ((dr + 1) / rs), 1) if rs > 1 else round(cy1, 1)
                for dc in range(cs):
                    cc = c0 + dc
                    if cc >= n_cols:
                        continue
                    is_primary_col = (dc == 0)
                    is_merged_above = (dr > 0)
                    if is_primary_col:
                        slot_bbox = [round(cx0, 1), row_slice_y0, round(cx1, 1), row_slice_y1]
                        grid[rr][cc] = {
                            "col_idx": cc,
                            "col_span": cs,
                            "row_span": rs if dr == 0 else 0,
                            "x0": slot_bbox[0],
                            "x1": slot_bbox[2],
                            "y0": slot_bbox[1],
                            "y1": slot_bbox[3],
                            "bbox": slot_bbox,
                            "orig_bbox": [round(cx0, 1), round(cy0, 1), round(cx1, 1), round(cy1, 1)],
                            "text": txt,
                            "merged_from_above": is_merged_above,
                            "header_path": list(cell.header_path or []),
                            "unit": str(cell.unit or ""),
                            "confidence": float(cell.confidence),
                            "engine": str(cell.engine),
                            "stamp_cleaned": bool(cell.stamp_cleaned),
                        }
                        cell_bbox_map[f"{rr},{cc}"] = slot_bbox
                    else:
                        sub_x0 = round(cx0 + (cx1 - cx0) * (dc / cs), 1)
                        sub_x1 = round(cx0 + (cx1 - cx0) * ((dc + 1) / cs), 1)
                        slot_bbox = [sub_x0, row_slice_y0, sub_x1, row_slice_y1]
                        grid[rr][cc] = {
                            "col_idx": cc,
                            "col_span": 0,
                            "spanned_from": c0,
                            "x0": sub_x0,
                            "x1": sub_x1,
                            "y0": row_slice_y0,
                            "y1": row_slice_y1,
                            "bbox": slot_bbox,
                            "text": "",
                            "merged_from_above": False,
                        }
                        cell_bbox_map[f"{rr},{cc}"] = slot_bbox

        grid_rows = []
        for rr in range(n_rows):
            row_cells = []
            for cc in range(n_cols):
                if grid[rr][cc] is not None:
                    row_cells.append(grid[rr][cc])
                else:
                    fx0 = round(tx0 + cc * col_w, 1)
                    fy0 = round(ty0 + rr * row_h, 1)
                    fx1 = round(tx0 + (cc + 1) * col_w, 1)
                    fy1 = round(ty0 + (rr + 1) * row_h, 1)
                    row_cells.append({
                        "col_idx": cc,
                        "col_span": 1,
                        "x0": fx0,
                        "x1": fx1,
                        "y0": fy0,
                        "y1": fy1,
                        "bbox": [fx0, fy0, fx1, fy1],
                        "text": "",
                        "merged_from_above": False,
                    })
            if not row_cells:
                continue
            r_y0 = min(c["y0"] for c in row_cells)
            r_y1 = max(c["y1"] for c in row_cells)
            r_x0 = min(c["x0"] for c in row_cells)
            r_x1 = max(c["x1"] for c in row_cells)
            grid_rows.append({
                "kind": "row",
                "page": page_no,
                "y0": r_y0,
                "y1": r_y1,
                "bbox": [round(r_x0, 1), round(r_y0, 1), round(r_x1, 1), round(r_y1, 1)],
                "cells": row_cells,
                "texts": [c["text"] for c in row_cells],
            })

        # 探测表头行并复用 HeaderTreeBuilder.build() 构造复合表头
        hdr_rows = []
        if grid_rows:
            has_top_span = any(int(c.get("col_span", 1)) > 1 for c in grid_rows[0]["cells"])
            if has_top_span and len(grid_rows) >= 2:
                hdr_rows = grid_rows[:2]
            else:
                for br in grid_rows[:2]:
                    joined = "".join(br["texts"])
                    if any(k in joined for k in ("序号", "编号", "杆塔", "塔号", "名称", "型号", "单位", "数量", "混凝土", "钢筋", "备注")):
                        hdr_rows.append(br)
                    elif hdr_rows:
                        break
                if not hdr_rows:
                    hdr_rows = grid_rows[:1]

        composite_headers = HeaderTreeBuilder.build(hdr_rows) if hdr_rows else []
        fp = hashlib.sha1("|".join(composite_headers).encode("utf-8")).hexdigest()[:16] if composite_headers else ""

        return {
            "mode": "structured_grid",
            "page": page_no,
            "table_id": str(getattr(table_block, "table_id", "")),
            "engine": str(getattr(table_block, "engine", "")),
            "pre_lines": [],
            "post_lines": [],
            "headers": composite_headers,
            "composite_headers": composite_headers,
            "header_fingerprint": fp,
            "cell_bbox": cell_bbox_map,
            "rows": grid_rows,
        }
