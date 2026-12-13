# -*- coding: utf-8 -*-
"""阶段一：载体判定（基于 PageFeatureCache，杜绝全页 get_drawings 性能陷阱）。

使用页级 words / chars / ink_bytes（内容流字节）与最大图片像素判定载体类型，
并支持识别「混合型图纸」（例如防雷接地装置图：既有矢量线条又有参数表文字层）。
"""
from . import cache

PIPELINE = {
    "N0_NATIVE": "原生电子表格/文档直读（零 OCR 误差最高优先级）",
    "N1_CAD_DXF": "原生 CAD DXF 矢量直提（ACAD_TABLE / 散碎线段网格重建 / 图签 / 尺寸）",
    "N1_CAD_DWG": "原生 CAD DWG 经本机 ODA File Converter 转 DXF 后矢量直提",
    "T0": "整页 OCR",
    "T1": "段落抽取 + 正则",
    "T2": "列边界 / 框线网格还原",
    "T3": "矢量图纸（局部框选 / 离线 OCR）",
    "T4": "区域裁切 + OCR",
    "T2+T0": "图文混排表格（文字层提取 + 扫描续页 OCR）",
    "T2+T3": "混合型图纸（文字参数表自动提取 + 矢量图框选）",
}

_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".tif", ".tiff")


def probe(path, cache_dir=None):
    """返回每页平均的 chars / words / ink_kb / draws_pg（估算值，不调用昂贵 get_drawings）。

    对 `.dxf`/`.dwg` CAD 载体与独立扫描图像（`.png/.jpg/.tif`）直接走专用轻量探查，
    严禁误送 PyMuPDF 打开报错。
    """
    low = str(path or "").lower()
    if low.endswith(".dxf"):
        from .extractors.cad_dxf import probe_dxf
        info = probe_dxf(str(path))
        return {
            "pages": 1,
            "chars_pg": 0.0,
            "words_pg": 0.0,
            "draws_pg": 0.0,
            "ink_kb_pg": round((info.get("size") or 0) / 1024.0, 1),
            "big_img_px": 0,
            "text_pages": 0,
            "scan_pages": 0,
            "scan_page_indices": [],
            "vector_pages": 1,
            "garbled_ratio": 0.0,
            "format": "dxf",
            "cad_format": "dxf",
            "is_cad": True,
            "binary_dxf": bool(info.get("binary_dxf")),
            "ezdxf_available": bool(info.get("ezdxf_available")),
            "tables": int(info.get("tables") or 0),
            "dimensions": int(info.get("dimensions") or 0),
            "titleblock": info.get("titleblock") or {},
            "error": info.get("error"),
        }
    if low.endswith(".dwg"):
        import os
        from .extractors.cad_oda import detect_local_oda_converter
        oda = detect_local_oda_converter()
        fsize = os.path.getsize(path) if path and os.path.isfile(path) else 0
        return {
            "pages": 1,
            "chars_pg": 0.0,
            "words_pg": 0.0,
            "draws_pg": 0.0,
            "ink_kb_pg": round(fsize / 1024.0, 1),
            "big_img_px": 0,
            "text_pages": 0,
            "scan_pages": 0,
            "scan_page_indices": [],
            "vector_pages": 1,
            "garbled_ratio": 0.0,
            "format": "dwg",
            "cad_format": "dwg",
            "is_cad": True,
            "oda_available": bool(oda.get("available")),
            "oda_exe_path": str(oda.get("exe_path") or ""),
            "oda_version": str(oda.get("version") or ""),
            "oda_guide_url": str(oda.get("guide_url") or ""),
            "oda_message": str(oda.get("message") or ""),
        }
    if low.endswith(_IMAGE_EXTS):
        import os
        ext = os.path.splitext(low)[1].lstrip(".")
        big_px = 2_000_000
        try:
            from PIL import Image
            with Image.open(path) as im:
                big_px = max(1_000_000, int(im.width) * int(im.height))
        except Exception:  # noqa: BLE001
            pass
        return {
            "pages": 1,
            "chars_pg": 0.0,
            "words_pg": 0.0,
            "draws_pg": 0.0,
            "ink_kb_pg": 0.0,
            "big_img_px": big_px,
            "text_pages": 0,
            "scan_pages": 1,
            "scan_page_indices": [0],
            "vector_pages": 0,
            "garbled_ratio": 0.0,
            "format": ext,
            "is_image": True,
        }

    doc = cache.get_doc_features(path, cache_dir=cache_dir)
    pages = doc["pages"]
    n = max(len(pages), 1)
    chars = sum(p["chars"] for p in pages)
    words = sum(p.get("eff_n_words", p["n_words"]) for p in pages)
    ink_kb = sum(p["ink_bytes"] for p in pages) / 1024.0
    max_img = max((p["big_img_px"] for p in pages), default=0)
    # 估算矢量复杂度指标（每 KB 约对应若干路径，仅供展示与阈值判定）
    est_draws = round((ink_kb / n) * 2.0, 1)
    text_pages = sum(1 for p in pages if p.get("eff_n_words", p["n_words"]) >= 40)
    scan_page_indices = [
        p["page"] for p in pages
        if p.get("is_scanned") or (p.get("eff_n_words", p["n_words"]) <= 5 and p["big_img_px"] >= 1_000_000)
    ]
    vector_pages = sum(1 for p in pages if p["ink_bytes"] >= 50 * 1024 and p["big_img_px"] < 1_000_000)
    garbled_ratio = round(max((float(p.get("garbled_ratio") or 0.0) for p in pages), default=0.0), 4)
    return {
        "pages": len(pages),
        "chars_pg": round(chars / n, 1),
        "words_pg": round(words / n, 1),
        "draws_pg": est_draws,
        "ink_kb_pg": round(ink_kb / n, 1),
        "big_img_px": max_img,
        "text_pages": text_pages,
        "scan_pages": len(scan_page_indices),
        "scan_page_indices": scan_page_indices,
        "vector_pages": vector_pages,
        "garbled_ratio": garbled_ratio,
    }


def classify(m):
    """页级/区域级混合载体判定（含 CAD DXF/DWG、图文扫描混排页 T2+T0 与 SHX 私用区乱码识别）。"""
    cad_fmt = str(m.get("cad_format") or m.get("format") or "").lower()
    if cad_fmt == "dxf":
        return "N1_CAD_DXF"
    if cad_fmt == "dwg":
        return "N1_CAD_DWG"

    c = m.get("chars_pg") or 0
    w = m.get("words_pg") or 0
    d = m.get("draws_pg") or 0
    ink = m.get("ink_kb_pg") or 0
    big_img = m.get("big_img_px") or 0
    text_pg = m.get("text_pages") or 0
    scan_pg = m.get("scan_pages") or 0
    vec_pg = m.get("vector_pages") or 0
    garbled = m.get("garbled_ratio") or 0.0

    if garbled >= 0.25:
        return "T0"
    if w < 5 and c < 50:
        if big_img >= 1_000_000:
            return "T0"
        return "T3" if (d > 100 or ink >= 50) else "T0"
    if text_pg >= 1 and scan_pg >= 1:
        return "T2+T0"
    if (d > 1000 or ink >= 500) and w < 60:
        return "T3"
    if text_pg >= 1 and vec_pg >= 1 and w >= 60 and ink >= 120:
        return "T2+T3"
    if w >= 60:
        return "T2"
    return "T1"


def inspect(path, cache_dir=None):
    if str(path or "").lower().endswith((".xlsx", ".xlsm", ".xls", ".docx")):
        from .extractors.native_office import probe_native_office
        info = probe_native_office(str(path))
        info["carrier"] = "N0_NATIVE"
        info["pipeline"] = PIPELINE["N0_NATIVE"]
        return info
    m = probe(path, cache_dir=cache_dir)
    m["carrier"] = classify(m)
    m["pipeline"] = PIPELINE.get(m["carrier"], "列边界 / 框线网格还原")
    return m
