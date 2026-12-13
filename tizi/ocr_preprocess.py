# -*- coding: utf-8 -*-
"""纯 Pillow 零 numpy 图像前处理模块：工程红章清理、SHX 窄体细笔画增强与大图分片裁剪。

设计原则：
1. 100% 兼容 build_secure.py 的 `EXCLUDES = ['pandas', 'numpy', 'matplotlib', 'scipy']`，
   在无 numpy 环境下仅依赖 Pillow 稳定运行；
2. 复用根目录 `local_ocr.py:92-236` 经生产验证的 RGB 红通道差分 + 网格连通域聚类 + 纸张底色替换算法，
   并支持 `enable_hsv_boost=True` 叠加 HSV 高饱和红/洋红通道增强应对暗红/偏紫老旧印章，
   同时严格保留印章压盖下的黑色碳粉文字笔画；
3. 提供 CAD 窄体 SHX 细笔画增强（对比度、轻度笔画增粗与白边保护）与 `<=1500px` 重叠分片裁剪。
"""
from __future__ import annotations

import colorsys
from typing import Any, Optional

from PIL import Image, ImageChops, ImageEnhance, ImageFilter


def _load_root_detect_and_clean_stamps():
    """惰性加载根目录 local_ocr.detect_and_clean_stamps（不强制引入 pypdfium2 失败崩溃）。"""
    try:
        import local_ocr  # type: ignore[import-not-found]

        fn = getattr(local_ocr, "detect_and_clean_stamps", None)
        if callable(fn):
            return fn
    except Exception:  # noqa: BLE001
        pass
    return None


def _is_black_toner_pixel(r: int, g: int, b: int) -> bool:
    """判定是否为黑色/深灰碳粉文字笔画：低亮度且通道差小，去章时必须保护不得擦除。"""
    mx = max(r, g, b)
    mn = min(r, g, b)
    if mx <= 88 and (mx - mn) <= 26:
        return True
    if mx <= 115 and (r - g) < 12 and (r - b) < 12:
        return True
    return False


def _is_hsv_red_magenta_stamp(r: int, g: int, b: int) -> bool:
    """纯 Python HSV 高饱和红/暗红/洋红印章像素判定（应对扫描偏色/暗紫公章）。"""
    if _is_black_toner_pixel(r, g, b):
        return False
    if r < 72:
        return False
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    h_deg = h * 360.0
    in_red_magenta = (h_deg <= 24.0) or (h_deg >= 305.0)
    return in_red_magenta and s >= 0.24 and v >= 0.28 and (r - g) >= 14


def _detect_and_clean_stamps_pure_pillow(
    pil_img: Image.Image,
    *,
    sensitive: bool = False,
    enable_hsv_boost: bool = False,
    keep_black_toner: bool = True,
) -> tuple[list[list[float]], Image.Image]:
    """与 local_ocr.py:92-236 同源的纯 Pillow RGB 差分 + 网格连通域红章检测与清理算法。"""
    rgb = pil_img.convert("RGB")
    w0, h0 = rgb.size
    if w0 <= 0 or h0 <= 0:
        return [], rgb

    thumb_scale = min(1.0, 680.0 / max(1, max(w0, h0)))
    tw = max(32, int(round(w0 * thumb_scale)))
    th = max(32, int(round(h0 * thumb_scale)))
    small = rgb.resize((tw, th), Image.Resampling.BILINEAR)
    raw = small.tobytes()

    min_rg = 8 if sensitive else 11
    min_rb = 6 if sensitive else 9
    cell = max(5, min(tw, th) // 72)
    counts: dict[tuple[int, int], int] = {}

    for y in range(th):
        row_off = y * tw * 3
        gy = y // cell
        for x in range(tw):
            idx = row_off + x * 3
            r, g, b = raw[idx], raw[idx + 1], raw[idx + 2]
            hit_rgb = r >= 88 and g <= 232 and (r - g) >= min_rg and (r - b) >= min_rb
            hit_hsv = enable_hsv_boost and _is_hsv_red_magenta_stamp(r, g, b)
            if hit_rgb or hit_hsv:
                key = (x // cell, gy)
                counts[key] = counts.get(key, 0) + 1

    active = {k for k, n in counts.items() if n >= 2}
    if not active:
        return [], rgb

    visited: set[tuple[int, int]] = set()
    stamps: list[list[float]] = []
    min_comp_px = 12 if sensitive else 16

    for start in active:
        if start in visited:
            continue
        comp = []
        stack = [start]
        visited.add(start)
        while stack:
            cx, cy = stack.pop()
            comp.append((cx, cy))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    nb = (cx + dx, cy + dy)
                    if nb in active and nb not in visited:
                        visited.add(nb)
                        stack.append(nb)
        total_px = sum(counts[c] for c in comp)
        if total_px < min_comp_px:
            continue

        gx0 = min(c[0] for c in comp) * cell
        gy0 = min(c[1] for c in comp) * cell
        gx1 = min(tw, (max(c[0] for c in comp) + 1) * cell)
        gy1 = min(th, (max(c[1] for c in comp) + 1) * cell)

        pad = max(cell * 2, int(0.022 * min(tw, th)))
        sx0, sy0 = max(0, gx0 - pad), max(0, gy0 - pad)
        sx1, sy1 = min(tw - 1, gx1 + pad), min(th - 1, gy1 + pad)
        rx0, ry0, rx1, ry1 = gx0, gy0, gx1, gy1
        for yy in range(sy0, sy1 + 1):
            roff = yy * tw * 3
            for xx in range(sx0, sx1 + 1):
                i = roff + xx * 3
                r, g, b = raw[i], raw[i + 1], raw[i + 2]
                hit_grow = (r >= 82 and g <= 235 and (r - g) >= 6 and (r - b) >= 5) or (
                    enable_hsv_boost and _is_hsv_red_magenta_stamp(r, g, b)
                )
                if hit_grow:
                    if xx < rx0:
                        rx0 = xx
                    if xx > rx1:
                        rx1 = xx
                    if yy < ry0:
                        ry0 = yy
                    if yy > ry1:
                        ry1 = yy

        u0, v0, u1, v1 = rx0 / tw, ry0 / th, rx1 / tw, ry1 / th
        bw, bh = u1 - u0, v1 - v0
        real_w_px = bw * w0
        real_h_px = bh * h0
        if 0.03 <= bw <= 0.78 and 0.022 <= bh <= 0.65:
            if bw <= 0.34 and 0.45 * real_w_px <= real_h_px < 0.85 * real_w_px:
                need_h = (real_w_px / max(1, h0)) * 0.96
                vc = (v0 + v1) * 0.5
                v0 = max(0.0, vc - need_h * 0.52)
                v1 = min(1.0, vc + need_h * 0.48)
                bh = v1 - v0
            aspect = (bw * w0) / max(1.0, bh * h0)
            if 0.30 <= aspect <= 5.0:
                stamps.append([
                    round(max(0.0, u0 - 0.006), 4),
                    round(max(0.0, v0 - 0.006), 4),
                    round(min(1.0, u1 + 0.006), 4),
                    round(min(1.0, v1 + 0.006), 4),
                ])

    if not stamps:
        return [], rgb

    merged = True
    while merged:
        merged = False
        next_stamps: list[list[float]] = []
        for b in stamps:
            hit = False
            b_area = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
            for m in next_stamps:
                m_area = max(1e-6, (m[2] - m[0]) * (m[3] - m[1]))
                ix = max(0.0, min(b[2], m[2]) - max(b[0], m[0]))
                iy = max(0.0, min(b[3], m[3]) - max(b[1], m[1]))
                if (ix * iy) / min(b_area, m_area) >= 0.45:
                    m[0], m[1] = min(m[0], b[0]), min(m[1], b[1])
                    m[2], m[3] = max(m[2], b[2]), max(m[3], b[3])
                    hit = True
                    merged = True
                    break
            if not hit:
                next_stamps.append(list(b))
        stamps = next_stamps

    cleaned = rgb.copy()
    px = cleaned.load()
    for u0, v0, u1, v1 in stamps:
        x0, y0 = max(0, int(u0 * w0)), max(0, int(v0 * h0))
        x1, y1 = min(w0 - 1, int(u1 * w0)), min(h0 - 1, int(v1 * h0))
        border = []
        step_x = max(1, (x1 - x0) // 16)
        for xx in range(x0, x1 + 1, step_x):
            border.append(px[xx, y0])
            border.append(px[xx, y1])
        border.sort(key=lambda p: p[0] + p[1] + p[2], reverse=True)
        bg = border[len(border) // 4] if border else (255, 255, 255)
        bg_rg = bg[0] - bg[1]
        for yy in range(y0, y1 + 1):
            for xx in range(x0, x1 + 1):
                r, g, b = px[xx, yy]
                if keep_black_toner and _is_black_toner_pixel(r, g, b):
                    continue
                is_rgb_red = r >= 80 and (
                    (r - g) >= 8 or (bg_rg < -12 and (r - g) - bg_rg >= 24 and r > 95)
                )
                is_hsv_red = enable_hsv_boost and _is_hsv_red_magenta_stamp(r, g, b)
                if is_rgb_red or is_hsv_red:
                    px[xx, yy] = bg
    return stamps, cleaned


def clean_engineering_stamp(
    img: Image.Image,
    enable_hsv_boost: bool = False,
    *,
    keep_black_toner: bool = True,
    sensitive: bool = False,
    return_boxes: bool = False,
) -> tuple[Any, ...]:
    """检测并清理工程图纸上的红色/洋红色公章与出图专用章，保留压盖下的黑色碳粉文字。

    默认优先复用根目录 `local_ocr.detect_and_clean_stamps()`（RGB 红通道差分 + 网格连通域），
    并在 `enable_hsv_boost=True` 时叠加 HSV 高饱和红/洋红通道增强。

    返回:
      - 默认: `(cleaned_pil_image, stamp_cleaned: bool)`
      - `return_boxes=True`: `(cleaned_pil_image, stamp_cleaned: bool, stamp_uv_boxes: list[list[float]])`
    """
    rgb = img.convert("RGB")
    stamps: list[list[float]] = []
    cleaned = rgb

    if not enable_hsv_boost:
        root_fn = _load_root_detect_and_clean_stamps()
        if root_fn is not None:
            try:
                stamps, cleaned = root_fn(rgb, sensitive=sensitive)
                # 若要求严格保护黑色碳粉像素，对被覆盖区域复原被误伤的深黑笔画
                if stamps and keep_black_toner:
                    orig_px = rgb.load()
                    dst_px = cleaned.load()
                    w0, h0 = rgb.size
                    for u0, v0, u1, v1 in stamps:
                        x0, y0 = max(0, int(u0 * w0)), max(0, int(v0 * h0))
                        x1, y1 = min(w0 - 1, int(u1 * w0)), min(h0 - 1, int(v1 * h0))
                        for yy in range(y0, y1 + 1):
                            for xx in range(x0, x1 + 1):
                                r, g, b = orig_px[xx, yy]
                                if _is_black_toner_pixel(r, g, b):
                                    dst_px[xx, yy] = (r, g, b)
            except Exception:  # noqa: BLE001
                stamps, cleaned = _detect_and_clean_stamps_pure_pillow(
                    rgb,
                    sensitive=sensitive,
                    enable_hsv_boost=False,
                    keep_black_toner=keep_black_toner,
                )
        else:
            stamps, cleaned = _detect_and_clean_stamps_pure_pillow(
                rgb,
                sensitive=sensitive,
                enable_hsv_boost=False,
                keep_black_toner=keep_black_toner,
            )
    else:
        # 先走基准 RGB 清理，再针对残留暗红/偏紫/洋红印章执行 HSV 增强检测与清理
        stamps, cleaned = _detect_and_clean_stamps_pure_pillow(
            rgb,
            sensitive=sensitive,
            enable_hsv_boost=True,
            keep_black_toner=keep_black_toner,
        )

    cleaned_flag = bool(stamps)
    if return_boxes:
        return cleaned, cleaned_flag, stamps
    return cleaned, cleaned_flag


# 兼容设计文档 §4.1 命名
clean_red_stamp_rgb = clean_engineering_stamp


def enhance_shx_strokes(
    img: Image.Image,
    target_dpi: int = 350,
    *,
    src_dpi: Optional[int] = None,
    dilate_px: int = 1,
    white_border_px: int = 16,
    max_side_limit: int = 4096,
) -> Image.Image:
    """针对 CAD 窄体单线 SHX 字体（如 romans.shx/hztxt.shx）做对比度、轻度暗笔画增粗与白边保护。

    纯 Pillow 实现（零 numpy）：
    1. 若指定 `src_dpi < target_dpi`，按目标 DPI 等比放大（受 `max_side_limit` 约束防 OOM）；
    2. 提升局部对比度并做轻度暗笔画膨胀（`MinFilter` 与原图柔合），修复单像素断笔；
    3. 四周追加纯白边距，避免边界数字被检测模型裁断。
    """
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w <= 0 or h <= 0:
        return rgb

    eff_target = max(150, min(int(target_dpi), 600))
    if src_dpi is not None and src_dpi > 0 and src_dpi < eff_target:
        scale = float(eff_target) / float(src_dpi)
        max_dim = max(w, h)
        if max_dim * scale > max_side_limit:
            scale = float(max_side_limit) / float(max_dim)
        if scale > 1.02:
            rgb = rgb.resize(
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                Image.Resampling.BICUBIC,
            )

    # 1) 对比度与锐度增强（拉大纸底与细笔画灰阶差）
    contrasted = ImageEnhance.Contrast(rgb).enhance(1.35)
    sharpened = ImageEnhance.Sharpness(contrasted).enhance(1.25)

    # 2) 细暗笔画轻度形态学膨胀（取暗色最小值并按 45% 融合，避免过粗导致粘连）
    if dilate_px and dilate_px >= 1 and min(sharpened.size) >= 6:
        ksize = 3 if dilate_px == 1 else min(5, 2 * int(dilate_px) + 1)
        dilated = sharpened.filter(ImageFilter.MinFilter(size=ksize))
        # ImageChops.darker 保留细暗笔画，随后与 sharpened 柔和混合防止 0/8 粘连
        darkened = ImageChops.darker(sharpened, dilated)
        enhanced = Image.blend(sharpened, darkened, alpha=0.45)
    else:
        enhanced = sharpened

    # 3) 白边保护，防止贴边文字/数字被版面检测器丢弃
    pad = max(0, int(white_border_px))
    if pad > 0:
        ew, eh = enhanced.size
        canvas = Image.new("RGB", (ew + pad * 2, eh + pad * 2), (255, 255, 255))
        canvas.paste(enhanced, (pad, pad))
        return canvas
    return enhanced


def tile_large_drawing(
    img: Image.Image,
    max_side: int = 1500,
    overlap: int = 80,
) -> list[dict[str, Any]]:
    """将超大尺寸工程图切分为长宽均 `<= max_side` 的重叠分片，并返回精确像素坐标偏移元数据。

    每个返回项包含：
      - `tile_id`: int (0-based)
      - `row`: int, `col`: int
      - `image`: PIL.Image.Image
      - `offset_x`: int, `offset_y`: int
      - `width`: int, `height`: int
      - `bbox_px`: [x0, y0, x1, y1]
      - `orig_width`: int, `orig_height`: int
    """
    w, h = img.size
    if w <= 0 or h <= 0:
        return []
    ms = max(128, int(max_side))
    ov = max(0, min(int(overlap), ms // 2))

    def _axis_slices(total: int) -> list[tuple[int, int]]:
        if total <= ms:
            return [(0, total)]
        step = max(1, ms - ov)
        ranges: list[tuple[int, int]] = []
        pos = 0
        while pos < total:
            end = min(total, pos + ms)
            ranges.append((pos, end))
            if end >= total:
                break
            pos += step
        return ranges

    xs = _axis_slices(w)
    ys = _axis_slices(h)
    tiles: list[dict[str, Any]] = []
    tid = 0
    for r_idx, (y0, y1) in enumerate(ys):
        for c_idx, (x0, x1) in enumerate(xs):
            crop = img if (x0 == 0 and y0 == 0 and x1 == w and y1 == h) else img.crop((x0, y0, x1, y1))
            tiles.append({
                "tile_id": tid,
                "row": r_idx,
                "col": c_idx,
                "image": crop,
                "offset_x": x0,
                "offset_y": y0,
                "width": x1 - x0,
                "height": y1 - y0,
                "bbox_px": [x0, y0, x1, y1],
                "orig_width": w,
                "orig_height": h,
            })
            tid += 1
    return tiles


__all__ = [
    "clean_engineering_stamp",
    "clean_red_stamp_rgb",
    "enhance_shx_strokes",
    "tile_large_drawing",
]
