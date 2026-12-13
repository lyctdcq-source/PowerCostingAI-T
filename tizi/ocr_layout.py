# -*- coding: utf-8 -*-
"""离线版面 OCR（Windows WinRT OcrEngine）：返回带像素坐标的词与行，供扫描表格按行列解析。

- 不联网、不调用在线模型；一次 PowerShell 进程批量识别多页，避免冷启动。
- 结果按「PDF 内容哈希 + 页码 + dpi + 版本」缓存为 JSON，重复提资不重复识别。
- 非 Windows 或 OCR 不可用时返回空结果，调用方需降级处理。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

try:
    import pymupdf
except ImportError:  # PyMuPDF < 1.24 兼容
    import fitz as pymupdf  # type: ignore[no-redef]

OCR_LAYOUT_VERSION = "winrt-layout-v1"
_SHARED_OCR_ROOT = Path(__file__).resolve().parent.parent / "runtime" / "ocr_cache"


def engine_cache_version(engine: str = "winrt") -> str:
    """按解析引擎隔离缓存版本键（WinRT 保留原 winrt-layout-v1，新引擎用 `{engine}-layout-v2`）。"""
    eng = re.sub(r"[^a-z0-9_-]+", "-", str(engine or "winrt").strip().lower()).strip("-")
    if eng in ("", "winrt", "winrt_ocr", "windows_ocr"):
        return OCR_LAYOUT_VERSION
    return f"{eng}-layout-v2"

_PS_SCRIPT = r"""
param([string]$ListFile)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $m = $asTaskGeneric.MakeGenericMethod($type); $t = $m.Invoke($null, @($op)); $t.Wait(); $t.Result }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { exit 2 }
foreach ($pair in (Get-Content -Encoding UTF8 $ListFile)) {
    if (-not $pair) { continue }
    $parts = $pair -split '\|', 2
    $img = $parts[0]; $out = $parts[1]
    try {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($img)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $stream.Dispose()
        $lines = @()
        foreach ($line in $res.Lines) {
            $words = @()
            foreach ($w in $line.Words) {
                $r = $w.BoundingRect
                $words += [pscustomobject]@{ t = $w.Text; x = [math]::Round($r.X, 1); y = [math]::Round($r.Y, 1); w = [math]::Round($r.Width, 1); h = [math]::Round($r.Height, 1) }
            }
            $lines += [pscustomobject]@{ words = $words }
        }
        ConvertTo-Json -InputObject @{ ok = $true; lines = $lines } -Depth 6 -Compress | Set-Content -Encoding UTF8 $out
    } catch {
        ConvertTo-Json -InputObject @{ ok = $false; lines = @() } -Compress | Set-Content -Encoding UTF8 $out
    }
}
"""


def available() -> bool:
    return sys.platform.startswith("win")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _cache_paths(cache_dir, filename: str) -> list[Path]:
    paths: list[Path] = []
    if cache_dir:
        p = Path(cache_dir) / "ocr_layout" / filename
        paths.append(p)
    paths.append(_SHARED_OCR_ROOT / filename)
    return paths


def _read_cached_json(paths: list[Path]):
    for p in paths:
        if p.is_file():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
    return None


def _write_cached_json(paths: list[Path], payload) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    for p in paths:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        except OSError:
            pass


def _normalize_lines(raw_lines: list, scale: float, origin: tuple[float, float]) -> list[dict]:
    """把像素坐标换算为 PDF 点坐标，并生成行文本（中文按无空格拼接）。"""
    out = []
    ox, oy = origin
    for ln in raw_lines or []:
        words = ln.get("words") or []
        if isinstance(words, dict):
            words = [words]
        norm = []
        for w in words:
            x0 = ox + float(w["x"]) / scale
            y0 = oy + float(w["y"]) / scale
            norm.append({
                "t": str(w.get("t") or ""),
                "x0": round(x0, 2), "y0": round(y0, 2),
                "x1": round(x0 + float(w["w"]) / scale, 2),
                "y1": round(y0 + float(w["h"]) / scale, 2),
            })
        if not norm:
            continue
        out.append({
            "text": "".join(w["t"] for w in norm),
            "words": norm,
            "x0": min(w["x0"] for w in norm), "y0": min(w["y0"] for w in norm),
            "x1": max(w["x1"] for w in norm), "y1": max(w["y1"] for w in norm),
        })
    return out


def _run_batch(pairs: list[tuple[str, str]], td: str, timeout: int, *, max_workers: int = 4) -> bool:
    """运行离线 WinRT OCR 批次；条目 >= 8 时分片并行启动多个独立 PowerShell OcrEngine 进程，将 66 张基础详图耗时压降 3× 以上。"""
    if not pairs:
        return True
    script = os.path.join(td, "ocr.ps1")
    Path(script).write_text(_PS_SCRIPT, encoding="utf-8-sig")

    def _exec_chunk(chunk_idx: int, chunk: list[tuple[str, str]]) -> bool:
        list_file = os.path.join(td, f"list_{chunk_idx}.txt")
        Path(list_file).write_text("\n".join(f"{img}|{out}" for img, out in chunk), encoding="utf-8")
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, "-ListFile", list_file],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return True

    n_workers = min(max(1, int(max_workers)), max(1, len(pairs) // 4)) if len(pairs) >= 8 else 1
    if n_workers <= 1:
        return _exec_chunk(0, pairs)

    chunks: list[list[tuple[str, str]]] = [[] for _ in range(n_workers)]
    for idx, pair in enumerate(pairs):
        chunks[idx % n_workers].append(pair)
    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        futs = [pool.submit(_exec_chunk, ci, ch) for ci, ch in enumerate(chunks) if ch]
        return any(f.result() for f in futs)


def _read_result(out: str):
    try:
        data = json.loads(Path(out).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not data.get("ok"):
        return None
    raw = data.get("lines") or []
    return [raw] if isinstance(raw, dict) else raw


_LUT_DARK205 = [255 if v < 205 else 0 for v in range(256)]
_LUT_DARK175 = [255 if v < 175 else 0 for v in range(256)]


def _contiguous_runs(idxs: list[int]) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    for i in idxs:
        if runs and i == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], i)
        else:
            runs.append((i, i))
    return runs


def _erase_long_rules_pillow(im, *, horizontal: bool, vertical: bool) -> None:
    """纯 Pillow C 级实现（不依赖 numpy，打包安全，ERR-2.6）：擦除贯穿整幅的表格横/竖框线，
    但保留与框线交叉且 ±3px 邻域仍为墨迹的字符笔画（与原逐像素判定完全等价）。

    判定口径（均基于未修改的原始灰度 g）：
      - 横线行：该行灰度 <205 的像素占比 > 80%；竖线列：该列占比 > 82%；
      - 线上像素仅当上下（或左右）各 3px 处灰度均 <175 时保留，否则置白；贴边 3px 内的线整行置白。
    """
    from PIL import Image, ImageChops

    w, h = im.size
    g = im.convert("L")
    dark = g.point(_LUT_DARK205)
    dark175 = g.point(_LUT_DARK175)
    white = (255, 255, 255)
    box = Image.Resampling.BOX

    def _erase(lo: int, hi: int, *, is_row: bool) -> None:
        extent = h if is_row else w
        span = w if is_row else h
        v_lo, v_hi = max(lo, 3), min(hi, extent - 4)
        # 贴边无法做双侧邻域判定的行/列：整条置白（等价于原实现）
        for a, b in ((lo, min(hi, v_lo - 1)), (max(lo, v_hi + 1), hi)):
            if a <= b:
                im.paste(white, (0, a, span, b + 1) if is_row else (a, 0, b + 1, span))
        if v_lo > v_hi:
            return
        if is_row:
            m_up = dark175.crop((0, v_lo - 3, w, v_hi - 2))
            m_dn = dark175.crop((0, v_lo + 3, w, v_hi + 4))
            region = (0, v_lo, w, v_hi + 1)
        else:
            m_up = dark175.crop((v_lo - 3, 0, v_hi - 2, h))
            m_dn = dark175.crop((v_lo + 3, 0, v_hi + 4, h))
            region = (v_lo, 0, v_hi + 1, h)
        keep = ImageChops.multiply(m_up, m_dn)
        im.paste(white, region, mask=ImageChops.invert(keep))

    h_runs: list[tuple[int, int]] = []
    v_runs: list[tuple[int, int]] = []
    if horizontal:
        row_mean = dark.resize((1, h), box).tobytes()
        h_runs = _contiguous_runs([y for y, v in enumerate(row_mean) if v > 204])
    if vertical:
        col_mean = dark.resize((w, 1), box).tobytes()
        v_runs = _contiguous_runs([x for x, v in enumerate(col_mean) if v > 209])
    for lo, hi in h_runs:
        _erase(lo, hi, is_row=True)
    for lo, hi in v_runs:
        _erase(lo, hi, is_row=False)


def _preprocess_crop(pix, mode: str | None) -> tuple[object | None, tuple[float, float], tuple[float, float]]:
    """对小字号 CAD 尺寸或表格局部做向量化几何预处理，返回 (PIL.Image|None, (sx, sy), (pad_x, pad_y))。"""
    if not mode:
        return None, (1.0, 1.0), (0.0, 0.0)
    try:
        from PIL import Image
    except ImportError:
        return None, (1.0, 1.0), (0.0, 0.0)
    w, h = int(pix.width), int(pix.height)
    n_ch = int(getattr(pix, "n", 3) or 3)
    if n_ch == 1:
        im = Image.frombytes("L", [w, h], pix.samples).convert("RGB")
    elif n_ch >= 4:
        im = Image.frombytes("RGBA" if n_ch == 4 else "RGB", [w, h], pix.samples).convert("RGB")
    else:
        im = Image.frombytes("RGB", [w, h], pix.samples)
    if mode in ("dim_line", "grid") and h > 6 and w > 6:
        _erase_long_rules_pillow(im, horizontal=True, vertical=(mode == "grid"))
    if mode == "grid":
        sx, sy = 1.6, 1.3
        # 黑白工程图的三个通道一致，只需做一次双三次插值。彩色印章保留原色。
        red, green, blue = im.split()
        if red == green == blue:
            im = red
        im2 = im.resize((max(1, int(w * sx)), max(1, int(h * sy))), Image.Resampling.BICUBIC)
        return im2.convert("RGB") if im2.mode == "L" else im2, (sx, sy), (0.0, 0.0)
    # "dim" / "dim_line"：拉宽窄体 CAD 单线字并加白边，避免小字号数字被版面检测忽略
    sx, sy = 1.8, 1.2
    pad_x, pad_y = 120, 120
    im2 = im.resize((max(1, int(w * sx)), max(1, int(h * sy))), Image.Resampling.BICUBIC)
    canvas = Image.new("RGB", (im2.width + pad_x * 2, im2.height + pad_y * 2), (255, 255, 255))
    canvas.paste(im2, (pad_x, pad_y))
    return canvas, (sx, sy), (float(pad_x), float(pad_y))


def _normalize_region_lines(raw_lines: list, scale: float, origin: tuple[float, float],
                            stretch: tuple[float, float], pad: tuple[float, float]) -> list[dict]:
    sx, sy = stretch
    px_off, py_off = pad
    ox, oy = origin
    out = []
    for ln in raw_lines or []:
        words = ln.get("words") or []
        if isinstance(words, dict):
            words = [words]
        norm = []
        for w in words:
            x0 = ox + (float(w["x"]) - px_off) / (scale * sx)
            y0 = oy + (float(w["y"]) - py_off) / (scale * sy)
            norm.append({
                "t": str(w.get("t") or ""),
                "x0": round(x0, 2), "y0": round(y0, 2),
                "x1": round(x0 + float(w["w"]) / (scale * sx), 2),
                "y1": round(y0 + float(w["h"]) / (scale * sy), 2),
            })
        if not norm:
            continue
        out.append({
            "text": "".join(w["t"] for w in norm),
            "words": norm,
            "x0": min(w["x0"] for w in norm), "y0": min(w["y0"] for w in norm),
            "x1": max(w["x1"] for w in norm), "y1": max(w["y1"] for w in norm),
        })
    return out


def ocr_pdf_regions(pdf_path: str, regions: list[tuple[int, tuple[float, float, float, float]]], *,
                    dpi: int = 600, preprocess: str | None = None,
                    cache_dir=None, timeout: int = 600, engine: str = "winrt") -> list[list[dict] | None]:
    """识别 PDF 局部区域（小字号尺寸标注等），返回与 regions 等长的行列表，坐标为 PDF 点。"""
    if not regions:
        return []
    ver_key = engine_cache_version(engine)
    digest = _sha256(pdf_path)
    results: list[list[dict] | None] = [None] * len(regions)
    todo = []
    tag = f"{preprocess or 'raw'}-v2"
    for i, (page, rect) in enumerate(regions):
        key = hashlib.sha1(f"{page}:{','.join(f'{v:.1f}' for v in rect)}:{dpi}:{tag}".encode()).hexdigest()[:16]
        cpaths = _cache_paths(cache_dir, f"{digest[:24]}_r{key}_{ver_key}.json")
        cached = _read_cached_json(cpaths)
        if cached is not None:
            results[i] = cached
            continue
        todo.append((i, page, rect, cpaths))
    if not todo or not available():
        return results
    scale = dpi / 72.0
    with tempfile.TemporaryDirectory(prefix="tizi_ocr_") as td, pymupdf.open(pdf_path) as doc:
        pairs, meta = [], []
        for i, page, rect, cpaths in todo:
            img, out = os.path.join(td, f"r{i}.png"), os.path.join(td, f"r{i}.json")
            pix = doc[page].get_pixmap(dpi=dpi, clip=pymupdf.Rect(*rect))
            pil_im, stretch, pad = _preprocess_crop(pix, preprocess)
            if pil_im is not None:
                pil_im.save(img)
            else:
                pix.save(img)
            pairs.append((img, out))
            meta.append((i, rect, cpaths, out, stretch, pad))
        if not _run_batch(pairs, td, timeout):
            return results
        for i, rect, cpaths, out, stretch, pad in meta:
            raw = _read_result(out)
            if raw is None:
                continue
            lines = _normalize_region_lines(raw, scale, (rect[0], rect[1]), stretch, pad)
            results[i] = lines
            _write_cached_json(cpaths, lines)
    return results


def ocr_multi_pdf_regions(
    tasks: list[tuple[str, int, tuple[float, float, float, float]]],
    *,
    dpi: int = 520,
    preprocess: str | None = "grid",
    cache_dir=None,
    timeout: int = 600,
    engine: str = "winrt",
) -> list[list[dict] | None]:
    """跨多份单页详图批量识别局部区域（仅启动 1 次 PowerShell 进程），共享 SHA-256 缓存。"""
    if not tasks:
        return []
    ver_key = engine_cache_version(engine)
    results: list[list[dict] | None] = [None] * len(tasks)
    digests: dict[str, str] = {}
    todo = []
    tag = f"{preprocess or 'raw'}-v2"
    for i, (pdf_path, page, rect) in enumerate(tasks):
        if pdf_path not in digests:
            digests[pdf_path] = _sha256(pdf_path)
        digest = digests[pdf_path]
        key = hashlib.sha1(f"{page}:{','.join(f'{v:.1f}' for v in rect)}:{dpi}:{tag}".encode()).hexdigest()[:16]
        cpaths = _cache_paths(cache_dir, f"{digest[:24]}_r{key}_{ver_key}.json")
        cached = _read_cached_json(cpaths)
        if cached is not None:
            results[i] = cached
            continue
        todo.append((i, pdf_path, page, rect, cpaths))
    if not todo or not available():
        return results
    scale = dpi / 72.0
    with tempfile.TemporaryDirectory(prefix="tizi_mocr_") as td:
        def _render_one(item):
            i, pdf_path, page, rect, cpaths = item
            img, out = os.path.join(td, f"m{i}.png"), os.path.join(td, f"m{i}.json")
            with pymupdf.open(pdf_path) as doc:
                pix = doc[page].get_pixmap(dpi=dpi, clip=pymupdf.Rect(*rect))
            pil_im, stretch, pad = _preprocess_crop(pix, preprocess)
            if pil_im is not None:
                pil_im.save(img, compress_level=1)
            else:
                pix.save(img)
            return (img, out), (i, rect, cpaths, out, stretch, pad)

        pairs, meta = [], []
        if len(todo) >= 4:
            with ThreadPoolExecutor(max_workers=min(4, len(todo))) as pool:
                for p_pair, m_item in pool.map(_render_one, todo):
                    pairs.append(p_pair)
                    meta.append(m_item)
        else:
            for item in todo:
                p_pair, m_item = _render_one(item)
                pairs.append(p_pair)
                meta.append(m_item)
        if not _run_batch(pairs, td, timeout):
            return results
        for i, rect, cpaths, out, stretch, pad in meta:
            raw = _read_result(out)
            if raw is None:
                continue
            lines = _normalize_region_lines(raw, scale, (rect[0], rect[1]), stretch, pad)
            results[i] = lines
            _write_cached_json(cpaths, lines)
    return results


def ocr_pdf_pages(
    pdf_path: str,
    pages: list[int],
    *,
    dpi: int = 250,
    cache_dir=None,
    timeout: int = 600,
    engine: str = "winrt",
) -> dict[int, list[dict]]:
    """识别 PDF 指定页（0 起算），返回 {page: [line...]}，行与词坐标为 PDF 点。"""
    if not pages:
        return {}
    ver_key = engine_cache_version(engine)
    digest = _sha256(pdf_path)
    results: dict[int, list[dict]] = {}
    todo = []
    for p in pages:
        cpaths = _cache_paths(cache_dir, f"{digest[:24]}_p{p}_d{dpi}_{ver_key}.json")
        cached = _read_cached_json(cpaths)
        if cached is not None:
            results[p] = cached
            continue
        todo.append((p, cpaths))
    if not todo or not available():
        return results

    scale = dpi / 72.0
    with tempfile.TemporaryDirectory(prefix="tizi_ocr_") as td:
        def _render_pg(item):
            p, cpaths = item
            img = os.path.join(td, f"p{p}.png")
            with pymupdf.open(pdf_path) as doc:
                doc[p].get_pixmap(dpi=dpi).save(img)
            return (p, cpaths, img, os.path.join(td, f"p{p}.json"))

        if len(todo) >= 4:
            with ThreadPoolExecutor(max_workers=min(4, len(todo))) as pool:
                pairs = list(pool.map(_render_pg, todo))
        else:
            pairs = [_render_pg(it) for it in todo]
        if not _run_batch([(img, out) for _, _, img, out in pairs], td, timeout):
            return results
        for p, cpaths, _, out in pairs:
            raw = _read_result(out)
            if raw is None:
                continue
            lines = _normalize_lines(raw, scale, (0.0, 0.0))
            results[p] = lines
            _write_cached_json(cpaths, lines)
    return results


def ocr_pdf_page_structured(
    pdf_path: str,
    page_index: int,
    *,
    clip_bbox_pdf: list[float] | None = None,
    dpi: int = 300,
    preferred_engine: str = "auto",
    mcp_bridge=None,
    clean_stamp: bool = True,
    table_mode: str = "auto",
    prefer_vector: bool = True,
    cache_dir=None,
):
    """可选路由入口：衔接 `StructuredOcrRouter` 并按引擎隔离磁盘缓存。"""
    from .ocr_structured import StructuredOcrRouter
    from .schemas.structured_doc import StructuredPageResult

    ver_key = engine_cache_version(preferred_engine)
    digest = _sha256(pdf_path)
    clip_tag = ",".join(f"{float(v):.1f}" for v in clip_bbox_pdf) if clip_bbox_pdf else "full"
    ckey = hashlib.sha1(f"{page_index}:{clip_tag}:{dpi}:{table_mode}:{int(clean_stamp)}".encode()).hexdigest()[:16]
    cpaths = _cache_paths(cache_dir, f"{digest[:24]}_s{ckey}_{ver_key}.json")
    cached = _read_cached_json(cpaths)
    if isinstance(cached, dict):
        try:
            return StructuredPageResult.model_validate(cached)
        except Exception:  # noqa: BLE001
            pass

    router = StructuredOcrRouter(mcp_bridge=mcp_bridge, preferred_engine=preferred_engine)
    res = router.parse_pdf_page(
        pdf_path,
        page_index=int(page_index),
        clip_bbox_pdf=clip_bbox_pdf,
        dpi=dpi,
        clean_stamp=clean_stamp,
        table_mode=table_mode,
        prefer_vector=prefer_vector,
    )
    # 按实际落盘引擎名再写一份精确分桶缓存
    real_cpaths = _cache_paths(cache_dir, f"{digest[:24]}_s{ckey}_{engine_cache_version(res.engine)}.json")
    _write_cached_json(real_cpaths, res.model_dump())
    return res
