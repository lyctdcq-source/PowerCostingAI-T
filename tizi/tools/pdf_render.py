# -*- coding: utf-8 -*-
"""Tool: pdf_crop_render — 高清局部裁切（内置 +8% 安全边距与方向性 +20% 截断自外扩）。"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Optional

import pymupdf

from ..harness.registry import register_tool
from ..harness.workspace import TiziWorkspace
from ..schemas.base import ErrorCode, SideEffectLevel, ToolResult

DEFAULT_MARGIN_RATIO = 0.08
EXPAND_STEP_RATIO = 0.20

def _mask_titleblock_overlap(
    pix: pymupdf.Pixmap,
    clip_bbox: list[float],
    page_width: float,
    page_height: float,
    scale: float,
) -> bytes:
    """发往外部 VLM 前自动遮罩与右下角工程图签/专用章重叠的敏感像素区域，同时收窄遮罩避免误抹右上/中右材料汇总表（ERR-2.6）。"""
    tb_x0, tb_y0 = page_width * 0.72, page_height * 0.83
    cx0, cy0, cx1, cy1 = clip_bbox
    if cy1 <= page_height * 0.84:
        return pix.tobytes("png")
    ix0, iy0 = max(cx0, tb_x0), max(cy0, tb_y0)
    ix1, iy1 = min(cx1, page_width), min(cy1, page_height)
    # 若整张裁切本身就是专门截取图签栏（>80% 面积在图签内）则跳过，否则遮罩右下角图签重叠区
    clip_area = max(1.0, (cx1 - cx0) * (cy1 - cy0))
    inter_area = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    if inter_area <= 0.0 or (inter_area / clip_area) >= 0.85:
        return pix.tobytes("png")
    try:
        import io
        from PIL import Image, ImageDraw
        im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        px0 = max(0, int((ix0 - cx0) * scale))
        py0 = max(0, int((iy0 - cy0) * scale))
        px1 = min(im.width, int((ix1 - cx0) * scale))
        py1 = min(im.height, int((iy1 - cy0) * scale))
        if px1 > px0 and py1 > py0:
            ImageDraw.Draw(im).rectangle([px0, py0, px1, py1], fill=(255, 255, 255))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return pix.tobytes("png")


def compute_expanded_bbox(
    bbox: Optional[list[float]],
    page_width: float,
    page_height: float,
    *,
    margin_ratio: float = DEFAULT_MARGIN_RATIO,
    expand_level: int = 0,
    expand_direction: str = "all",
) -> list[float]:
    """按工程规范 §F.4.3 计算含安全边距与截断外扩后的裁切框（严禁越出页面边界）。"""
    if not bbox or len(bbox) != 4:
        return [0.0, 0.0, round(page_width, 1), round(page_height, 1)]
    x0, y0, x1, y1 = [float(v) for v in bbox]
    bw = max(20.0, x1 - x0)
    bh = max(20.0, y1 - y0)

    # 基础 +8% 四周安全边距
    mx = bw * margin_ratio
    my = bh * margin_ratio
    nx0, ny0, nx1, ny1 = x0 - mx, y0 - my, x1 + mx, y1 + my

    # 截断自外扩：每递增 1 级按指定方向外扩 +20%
    if expand_level > 0:
        ex = bw * EXPAND_STEP_RATIO * expand_level
        ey = bh * EXPAND_STEP_RATIO * expand_level
        d = (expand_direction or "all").lower()
        if d in ("all", "left"):
            nx0 -= ex
        if d in ("all", "right"):
            nx1 += ex
        if d in ("all", "top"):
            ny0 -= ey
        if d in ("all", "bottom"):
            ny1 += ey

    return [
        round(max(0.0, nx0), 1),
        round(max(0.0, ny0), 1),
        round(min(page_width, nx1), 1),
        round(min(page_height, ny1), 1),
    ]


@register_tool(
    "pdf_crop_render",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="04_ocr_crops",
    description="将 PDF 指定区域按 185~260 dpi 裁切为 PNG 并写入 04_ocr_crops/（默认含 +8% 安全边距）",
)
def pdf_crop_render(
    *,
    workspace: Optional[TiziWorkspace] = None,
    pdf_path: str,
    doc_id: str = "",
    page: int = 0,
    bbox: Optional[list[float]] = None,
    dpi: int = 220,
    expand_level: int = 0,
    expand_direction: str = "all",
    margin_ratio: float = DEFAULT_MARGIN_RATIO,
) -> ToolResult[dict[str, Any]]:
    if not pdf_path or not os.path.isfile(pdf_path):
        return ToolResult(ok=False, code=ErrorCode.INVALID_INPUT, summary=f"PDF 不存在：{pdf_path}", recoverable=False)

    dpi_val = max(120, min(300, int(dpi)))
    doc = pymupdf.open(pdf_path)
    try:
        if page < 0 or page >= len(doc):
            return ToolResult(ok=False, code=ErrorCode.INVALID_INPUT, summary=f"页码超出范围：{page}", recoverable=False)
        pg = doc[int(page)]
        pw, ph = float(pg.rect.width), float(pg.rect.height)
        clip_bbox = compute_expanded_bbox(
            bbox, pw, ph,
            margin_ratio=margin_ratio,
            expand_level=int(expand_level),
            expand_direction=expand_direction,
        )
        rect = pymupdf.Rect(*clip_bbox)
        # 控制最大像素长边 <= 1568px
        scale = dpi_val / 72.0
        longest_px = max(rect.width, rect.height) * scale
        if longest_px > 1568.0 and longest_px > 0:
            scale = 1568.0 / max(rect.width, rect.height)
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=rect, alpha=False)
        png_bytes = _mask_titleblock_overlap(pix, clip_bbox, pw, ph, scale)
        px_size = [int(pix.width), int(pix.height)]
    finally:
        doc.close()

    sig = hashlib.sha256(f"{pdf_path}|{page}|{clip_bbox}|{dpi_val}".encode("utf-8")).hexdigest()[:10]
    safe_id = re.sub(r"[^A-Za-z0-9_\-]+", "_", doc_id or Path(pdf_path).stem)[:32]
    rel_uri = f"04_ocr_crops/{safe_id}_p{int(page) + 1}_{sig}.png"

    abs_path = ""
    if workspace is not None:
        rel_uri = workspace.write_bytes(rel_uri, png_bytes)
        abs_path = str(workspace.resolve_safe(rel_uri))

    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data={
            "png_uri": rel_uri,
            "abs_path": abs_path,
            "pixel_size": px_size,
            "pdf_bbox": clip_bbox,
            "page": int(page),
            "expand_level": int(expand_level),
        },
        artifact_uri=rel_uri,
        summary=f"裁切完成：{rel_uri} ({px_size[0]}x{px_size[1]}px)",
    )


def render_table_strips(
    pdf_path: str,
    page_idx: int = 0,
    *,
    rows_per_strip: int = 15,
    target_dpi: int = 220,
    header_ratio: float = 0.14,
    workspace: Optional[TiziWorkspace] = None,
    doc_id: str = "",
    max_strips: int = 8,
) -> list[dict[str, Any]]:
    """大幅面扫描表「锁定表头 + N 行高清分带滑窗」切片器（提升 3 · 保持等效 >= 220 DPI，防止整页压缩失真）。

    将单页顶部表头区域与下方每 `rows_per_strip` 行数据条带分别以 `target_dpi` 渲染并纵向无损拼接，
    保证每张切片均携带完整表头且不触发整页长边 1568px 降采样。
    """
    import io
    import math
    from PIL import Image

    if not pdf_path or not os.path.isfile(pdf_path):
        return []
    dpi_val = max(180, min(320, int(target_dpi)))
    rps = max(5, int(rows_per_strip))
    strips: list[dict[str, Any]] = []

    with pymupdf.open(pdf_path) as doc:
        if page_idx < 0 or page_idx >= len(doc):
            return []
        pg = doc[int(page_idx)]
        pw, ph = float(pg.rect.width), float(pg.rect.height)
        if pw <= 0 or ph <= 0:
            return []

        hdr_y0 = round(ph * 0.02, 1)
        hdr_y1 = round(ph * max(0.08, min(0.26, float(header_ratio))), 1)
        body_y1 = round(ph * 0.97, 1)

        # 尝试按行距估算全页有效数据行数（标准 A3/A2 工程明细表每行约 18~28pt）
        body_h = max(20.0, body_y1 - hdr_y1)
        est_row_h = max(16.0, min(36.0, ph / 30.0))
        est_rows = max(1, int(round(body_h / est_row_h)))
        n_strips = max(1, min(int(max_strips), math.ceil(est_rows / float(rps))))

        scale = dpi_val / 72.0
        hdr_bbox = [0.0, hdr_y0, round(pw, 1), hdr_y1]
        hdr_pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=pymupdf.Rect(*hdr_bbox), alpha=False)
        hdr_im = Image.frombytes("RGB", [hdr_pix.width, hdr_pix.height], hdr_pix.samples)

        band_step = body_h / float(n_strips)
        overlap_pt = min(6.0, band_step * 0.08)
        safe_id = re.sub(r"[^A-Za-z0-9_\-]+", "_", doc_id or Path(pdf_path).stem)[:32]

        for si in range(n_strips):
            sy0 = round(max(hdr_y1, hdr_y1 + si * band_step - (overlap_pt if si > 0 else 0.0)), 1)
            sy1 = round(min(body_y1, hdr_y1 + (si + 1) * band_step + (overlap_pt if si < n_strips - 1 else 0.0)), 1)
            strip_bbox = [0.0, sy0, round(pw, 1), sy1]
            bpix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=pymupdf.Rect(*strip_bbox), alpha=False)
            masked_bytes = _mask_titleblock_overlap(bpix, strip_bbox, pw, ph, scale)
            body_im = Image.open(io.BytesIO(masked_bytes)).convert("RGB")

            comp_w = max(hdr_im.width, body_im.width)
            comp_h = hdr_im.height + body_im.height
            canvas = Image.new("RGB", (comp_w, comp_h), (255, 255, 255))
            canvas.paste(hdr_im, (0, 0))
            canvas.paste(body_im, (0, hdr_im.height))

            buf = io.BytesIO()
            canvas.save(buf, format="PNG", compress_level=1)
            png_bytes = buf.getvalue()

            sig = hashlib.sha256(f"{pdf_path}|{page_idx}|strip{si}|{strip_bbox}|{dpi_val}".encode("utf-8")).hexdigest()[:10]
            rel_uri = f"04_ocr_crops/{safe_id}_p{int(page_idx) + 1}_s{si + 1}_{sig}.png"
            abs_path = ""
            if workspace is not None:
                rel_uri = workspace.write_bytes(rel_uri, png_bytes)
                abs_path = str(workspace.resolve_safe(rel_uri))

            strips.append({
                "strip_index": si,
                "total_strips": n_strips,
                "page": int(page_idx),
                "dpi": dpi_val,
                "header_bbox": hdr_bbox,
                "strip_bbox": strip_bbox,
                "pdf_bbox": strip_bbox,
                "pixel_size": [int(comp_w), int(comp_h)],
                "png_uri": rel_uri,
                "abs_path": abs_path,
                "png_bytes": png_bytes if workspace is None else None,
            })

    return strips
