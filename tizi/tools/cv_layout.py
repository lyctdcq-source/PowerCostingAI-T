# -*- coding: utf-8 -*-
"""Tool: cv_layout_segment — 对 T3 矢量详图/T0 扫描件切分图框、材料表与图签，生成 visual_index.json。"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

from ..harness import cache as h_cache
from ..harness.registry import register_tool
from ..harness.workspace import TiziWorkspace
from ..schemas.base import ErrorCode, SideEffectLevel, ToolResult

_LOG = logging.getLogger(__name__)

# 匹配基础型号（含 WZ1055 / WK1065 / GZZ24140 / L3232 大板基础，兼容紧邻中文字符无空格场景 ERR-1.4）与常见塔型代号
_ENTITY_MODEL_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"(?:WZ|WK|TW|GZZ|GZ|LH|TJ|YS|QG|DB|BF)[A-Z0-9]{2,8}(?:\([0-9.]+\))?"
    r"|L\d{4}(?:\([0-9.]+\))?"
    r"|(?:V\d+-)?[125][A-Z][A-Z0-9]{1,5}-[A-Z]{1,4}\d{1,3}"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def _bbox_iou(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != 4 or len(b) != 4:
        return 0.0
    ix0 = max(float(a[0]), float(b[0]))
    iy0 = max(float(a[1]), float(b[1]))
    ix1 = min(float(a[2]), float(b[2]))
    iy1 = min(float(a[3]), float(b[3]))
    iw = max(0.0, ix1 - ix0)
    ih = max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(1e-6, (float(a[2]) - float(a[0])) * (float(a[3]) - float(a[1])))
    area_b = max(1e-6, (float(b[2]) - float(b[0])) * (float(b[3]) - float(b[1])))
    return inter / max(1e-6, area_a + area_b - inter)


def _map_layout_kind(raw_kind: str) -> str:
    k = str(raw_kind or "").strip().lower()
    if k in ("table", "param_table", "material_table"):
        return "param_table"
    if k in ("title_block", "titleblock", "footer", "header"):
        return "title_block"
    if k in ("figure", "diagram", "image"):
        return "diagram"
    return k or "param_table"


def _fuse_layout_regions(
    regions: list[dict[str, Any]],
    layout_regions: list[dict[str, Any]],
    page_idx: int,
    *,
    iou_threshold: float = 0.5,
) -> list[dict[str, Any]]:
    """将 RapidLayout / StructuredOcrRouter 检测出的 table/title_block 框与现网 CV 框做 IoU 融合。"""
    if not layout_regions:
        return regions
    fused = [dict(r) for r in regions]
    extra_idx = 0
    for lr in layout_regions:
        if not isinstance(lr, dict):
            continue
        lb = lr.get("bbox") or lr.get("bbox_pdf")
        if not isinstance(lb, (list, tuple)) or len(lb) != 4:
            continue
        lb_clean = [round(float(x), 1) for x in lb]
        mapped_kind = _map_layout_kind(str(lr.get("kind") or ""))
        if mapped_kind not in ("param_table", "title_block"):
            continue
        best_i = -1
        best_iou = 0.0
        for i, rg in enumerate(fused):
            if rg.get("kind") != mapped_kind:
                continue
            ov = _bbox_iou(rg.get("bbox") or [], lb_clean)
            if ov > best_iou:
                best_iou = ov
                best_i = i
        if best_i >= 0 and best_iou >= iou_threshold:
            fused[best_i]["bbox"] = lb_clean
            fused[best_i]["engine"] = str(lr.get("engine") or "rapid_layout")
            fused[best_i]["fused_iou"] = round(best_iou, 3)
        elif mapped_kind == "param_table":
            extra_idx += 1
            fused.append({
                "region_id": f"p{page_idx + 1}_param_table_rl{extra_idx}",
                "kind": "param_table",
                "page": page_idx,
                "bbox": lb_clean,
                "text_snippet": "(rapid_layout_table)",
                "engine": str(lr.get("engine") or "rapid_layout"),
                "conf": float(lr.get("conf", 0.88)),
            })
    return fused


def segment_page_regions(
    pdf_path: str,
    page_idx: int,
    *,
    cache_dir: Optional[str] = None,
    include_drawings: bool = True,
    doc_feat: Optional[dict[str, Any]] = None,
    ocr_router: Any = None,
    layout_regions: Optional[list[dict[str, Any]]] = None,
    use_layout_engine: bool = False,
) -> dict[str, Any]:
    """基于矢量框线聚簇与文字锚点定位图签栏（title_block）、材料表（param_table）与主图区（diagram）。

    可选融合 `StructuredOcrRouter` / `RapidLayout` 的 table 与 title_block 检测框；缺失时 100% 沿用现网 CV 分割。
    """
    doc = doc_feat if doc_feat is not None else h_cache.get_doc_features(pdf_path, cache_dir=cache_dir)
    if page_idx < 0 or page_idx >= doc["n_pages"]:
        raise IndexError(f"页码超出范围：{page_idx}")
    pg = doc["pages"][page_idx]
    w = float(pg.get("width") or 842.0)
    h = float(pg.get("height") or 595.0)
    words = pg.get("words") or []

    regions: list[dict[str, Any]] = []

    # 1) 右下角图签栏（CAD 工程图国际/国标通用位置：右下 28%×18%）
    tb_bbox = [round(w * 0.68, 1), round(h * 0.78, 1), round(w * 0.99, 1), round(h * 0.99, 1)]
    tb_words = [str(wd[4]) for wd in words if wd[0] >= tb_bbox[0] - 20 and wd[1] >= tb_bbox[1] - 20]
    regions.append({
        "region_id": f"p{page_idx + 1}_title_block",
        "kind": "title_block",
        "page": page_idx,
        "bbox": tb_bbox,
        "text_snippet": " ".join(tb_words)[:180],
    })

    # 2) 材料表 / 参数表定位：通过关键词（材料表/工程量/砼/钢筋/混凝土/单基重）或密集网格框线聚簇
    table_anchors = [
        wd for wd in words
        if any(k in str(wd[4]) for k in ("材料表", "工程量", "混凝土", "砼", "钢筋", "HRB", "HPB", "单基重", "塔重", "基础尺寸"))
    ]
    if table_anchors:
        ax0 = max(0.0, min(wd[0] for wd in table_anchors) - w * 0.06)
        ay0 = max(0.0, min(wd[1] for wd in table_anchors) - h * 0.05)
        ax1 = min(w, max(wd[2] for wd in table_anchors) + w * 0.28)
        ay1 = min(h, max(wd[3] for wd in table_anchors) + h * 0.25)
        regions.append({
            "region_id": f"p{page_idx + 1}_param_table",
            "kind": "param_table",
            "page": page_idx,
            "bbox": [round(ax0, 1), round(ay0, 1), round(ax1, 1), round(ay1, 1)],
            "text_snippet": " ".join(str(wd[4]) for wd in table_anchors[:15])[:180],
        })
    elif include_drawings:
        draws = h_cache.get_page_drawings(pdf_path, page_idx)
        h_lines = draws.get("h_lines") or []
        v_lines = draws.get("v_lines") or []
        if len(h_lines) >= 4 and len(v_lines) >= 3:
            # 纯矢量无字层详图：全幅扫描局部表格横线聚簇（排除整页外图框边线与右下角图签栏，消除 0.45*w 硬截断）
            table_hs = [
                ln for ln in h_lines
                if w * 0.10 <= (ln[2] - ln[1]) <= w * 0.80
                and not (ln[0] > h * 0.78 and ln[1] > w * 0.62)
            ] or h_lines
            clusters: list[list[tuple[float, float, float]]] = []
            for seg in sorted(table_hs, key=lambda s: (s[1] + s[2]) / 2.0):
                cx = (seg[1] + seg[2]) / 2.0
                placed = False
                for cl in clusters:
                    cl_cx = sum((x[1] + x[2]) / 2.0 for x in cl) / len(cl)
                    if abs(cx - cl_cx) <= w * 0.24:
                        cl.append(seg)
                        placed = True
                        break
                if not placed:
                    clusters.append([seg])
            best_cl = max(clusters, key=len)
            hx0 = max(0.0, min(ln[1] for ln in best_cl) - 6.0)
            hx1 = min(w, max(ln[2] for ln in best_cl) + 6.0)
            hy0 = max(0.0, min(ln[0] for ln in best_cl) - 12.0)
            hy1 = min(h, max(ln[0] for ln in best_cl) + 12.0)
            regions.append({
                "region_id": f"p{page_idx + 1}_param_table",
                "kind": "param_table",
                "page": page_idx,
                "bbox": [round(hx0, 1), round(hy0, 1), round(hx1, 1), round(hy1, 1)],
                "text_snippet": "(vector_table_region)",
            })

    # 3) 主图区（整图裁剪去白边，用于 VLM 宏观确认或扫描页直读）
    regions.append({
        "region_id": f"p{page_idx + 1}_diagram",
        "kind": "diagram",
        "page": page_idx,
        "bbox": [round(w * 0.02, 1), round(h * 0.02, 1), round(w * 0.98, 1), round(h * 0.98, 1)],
        "text_snippet": (pg.get("text") or "")[:180],
    })

    # 3b) 可选融合 StructuredOcrRouter / RapidLayout 的表格与图签框（缺失或异常时 100% 保留现网 CV 结果）
    ext_layout = list(layout_regions) if layout_regions else []
    if not ext_layout and (ocr_router is not None or use_layout_engine):
        try:
            router = ocr_router
            if router is None:
                from ..ocr_structured import StructuredOcrRouter

                router = StructuredOcrRouter()
            if hasattr(router, "detect_layout_regions"):
                ext_layout = list(router.detect_layout_regions(pdf_path, page_idx) or [])
        except Exception as exc:  # noqa: BLE001
            _LOG.debug("RapidLayout region fusion skipped for %s p%d: %s", pdf_path, page_idx, exc)
            ext_layout = []
    if ext_layout:
        regions = _fuse_layout_regions(regions, ext_layout, page_idx, iou_threshold=0.5)

    # 4) 提取本页命中的实体型号（基础型号 / 杆塔型号）
    full_text = str(pg.get("text") or "")
    entities = sorted({m.group(0).upper() for m in _ENTITY_MODEL_RE.finditer(full_text)})

    return {
        "page": page_idx,
        "size": [round(w, 1), round(h, 1)],
        "entities": entities,
        "regions": regions,
    }


def _expand_target_tokens(target_models: set[str] | list[str]) -> set[str]:
    """展开目标型号的标准化匹配词（含括号基型与 GZ↔GZZ 别名）。"""
    tokens: set[str] = set()
    for m in target_models or []:
        t = str(m or "").strip().replace("（", "(").replace("）", ")").upper()
        if not t:
            continue
        tokens.add(t)
        base = t.split("(", 1)[0].strip()
        if base:
            tokens.add(base)
        for cand in (t, base):
            if not cand:
                continue
            if cand.startswith("GZZ"):
                tokens.add("GZ" + cand[3:])
            elif cand.startswith("GZ"):
                tokens.add("GZZ" + cand[2:])
    return tokens


def _pdf_text_layer_hits_any(
    pdf_path: str,
    tokens: set[str],
    *,
    max_pages: int = 200,
    deadline: Optional[float] = None,
) -> tuple[bool, bool]:
    """PyMuPDF 文本层廉价预检：仅读文本层（零渲染、零 get_drawings、零 OCR），判断 PDF 是否包含任一目标型号。

    Returns:
        (matched, timed_out)
    """
    if not tokens or not pdf_path or not os.path.isfile(pdf_path):
        return False, False
    if deadline is not None and time.perf_counter() > deadline:
        return False, True
    try:
        import pymupdf as fitz  # type: ignore
    except Exception:  # noqa: BLE001
        try:
            import fitz  # type: ignore
        except Exception:  # noqa: BLE001
            return False, False
    doc = None
    try:
        doc = fitz.open(pdf_path)
        n_pg = min(len(doc), max(1, int(max_pages)))
        for i in range(n_pg):
            if deadline is not None and time.perf_counter() > deadline:
                return False, True
            txt = (doc[i].get_text("text") or "").replace("（", "(").replace("）", ")").upper()
            if txt and any(tok in txt for tok in tokens):
                return True, False
        return False, False
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("PyMuPDF text precheck failed for %s: %s", pdf_path, exc)
        return False, False
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:  # noqa: BLE001
                pass


def _segment_pdf_fast_text(
    pdf_path: str,
    *,
    max_pages: int = 200,
    deadline: Optional[float] = None,
) -> Optional[tuple[list[dict[str, Any]], bool]]:
    """单趟 PyMuPDF 轻量切分（仅一次 get_text('words')，零渲染、零 get_drawings、零磁盘 JSON 重复读）。"""
    try:
        import pymupdf as fitz  # type: ignore
    except Exception:  # noqa: BLE001
        try:
            import fitz  # type: ignore
        except Exception:  # noqa: BLE001
            return None
    doc = None
    pages_seg: list[dict[str, Any]] = []
    timed_out = False
    try:
        doc = fitz.open(pdf_path)
        n_pg = min(len(doc), max(1, int(max_pages)))
        for i in range(n_pg):
            if deadline is not None and time.perf_counter() > deadline:
                timed_out = True
                break
            pg = doc[i]
            rect = pg.rect
            w = float(rect.width or 842.0)
            h = float(rect.height or 595.0)
            words = pg.get_text("words") or []
            full_text = " ".join(str(wd[4]) for wd in words)

            regions: list[dict[str, Any]] = []
            tb_bbox = [round(w * 0.68, 1), round(h * 0.78, 1), round(w * 0.99, 1), round(h * 0.99, 1)]
            tb_words = [str(wd[4]) for wd in words if wd[0] >= tb_bbox[0] - 20 and wd[1] >= tb_bbox[1] - 20]
            regions.append({
                "region_id": f"p{i + 1}_title_block",
                "kind": "title_block",
                "page": i,
                "bbox": tb_bbox,
                "text_snippet": " ".join(tb_words)[:180],
            })
            table_anchors = [
                wd for wd in words
                if any(k in str(wd[4]) for k in ("材料表", "工程量", "混凝土", "砼", "钢筋", "HRB", "HPB", "单基重", "塔重", "基础尺寸"))
            ]
            if table_anchors:
                ax0 = max(0.0, min(wd[0] for wd in table_anchors) - w * 0.06)
                ay0 = max(0.0, min(wd[1] for wd in table_anchors) - h * 0.05)
                ax1 = min(w, max(wd[2] for wd in table_anchors) + w * 0.28)
                ay1 = min(h, max(wd[3] for wd in table_anchors) + h * 0.25)
                regions.append({
                    "region_id": f"p{i + 1}_param_table",
                    "kind": "param_table",
                    "page": i,
                    "bbox": [round(ax0, 1), round(ay0, 1), round(ax1, 1), round(ay1, 1)],
                    "text_snippet": " ".join(str(wd[4]) for wd in table_anchors[:15])[:180],
                })
            regions.append({
                "region_id": f"p{i + 1}_diagram",
                "kind": "diagram",
                "page": i,
                "bbox": [round(w * 0.02, 1), round(h * 0.02, 1), round(w * 0.98, 1), round(h * 0.98, 1)],
                "text_snippet": full_text[:180],
            })
            entities = sorted({m.group(0).upper() for m in _ENTITY_MODEL_RE.finditer(full_text)})
            pages_seg.append({
                "page": i,
                "size": [round(w, 1), round(h, 1)],
                "entities": entities,
                "regions": regions,
            })
        return pages_seg, timed_out
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("_segment_pdf_fast_text failed for %s: %s", pdf_path, exc)
        return None
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:  # noqa: BLE001
                pass


def build_visual_index_for_docs(
    docs: list[dict[str, Any]],
    *,
    workspace: Optional[TiziWorkspace] = None,
    cache_dir: Optional[str] = None,
    max_pages_per_doc: int = 200,
    deadline: Optional[float] = None,
    include_drawings: bool = True,
) -> dict[str, Any]:
    """为 T3 详图与 T0 扫描分册建立实体型号 -> (doc_rel, page, param_table_bbox) 视觉索引。"""
    entity_index: dict[str, list[dict[str, Any]]] = {}
    doc_summaries: list[dict[str, Any]] = []
    timed_out = False

    for d in docs or []:
        if deadline is not None and time.perf_counter() > deadline:
            timed_out = True
            break
        pdf_path = str(d.get("path") or "")
        rel = str(d.get("rel") or os.path.basename(pdf_path)).replace("\\", "/")
        if not pdf_path or not os.path.isfile(pdf_path):
            continue
        cached = h_cache.get_visual_index_cache(pdf_path, cache_dir) if cache_dir else None
        if cached is None:
            pages_seg: list[dict[str, Any]] = []
            doc_timed_out = False
            fast_res = (
                _segment_pdf_fast_text(pdf_path, max_pages=max_pages_per_doc, deadline=deadline)
                if not include_drawings
                else None
            )
            if fast_res is not None:
                pages_seg, doc_timed_out = fast_res
                if doc_timed_out:
                    timed_out = True
            else:
                feat = h_cache.get_doc_features(pdf_path, cache_dir=cache_dir)
                n_pg = min(int(feat.get("n_pages") or 0), max_pages_per_doc)
                for i in range(n_pg):
                    if deadline is not None and time.perf_counter() > deadline:
                        doc_timed_out = True
                        timed_out = True
                        break
                    pages_seg.append(
                        segment_page_regions(
                            pdf_path,
                            i,
                            cache_dir=cache_dir,
                            include_drawings=include_drawings,
                            doc_feat=feat,
                        )
                    )
            # 同时从文件名中提取型号线索（例如 "WZ1055基础详图.pdf"）
            fname_entities = sorted({m.group(0).upper() for m in _ENTITY_MODEL_RE.finditer(Path(pdf_path).stem)})
            cached = {"rel": rel, "n_pages": len(pages_seg), "fname_entities": fname_entities, "pages": pages_seg}
            if cache_dir and not doc_timed_out:
                h_cache.set_visual_index_cache(pdf_path, cache_dir, cached)

        doc_summaries.append({"rel": rel, "doc_role": str(d.get("doc_role") or ""), "n_pages": cached.get("n_pages", 0)})
        total_pg = int(cached.get("n_pages") or 0)
        fname_ents = set(cached.get("fname_entities") or [])
        for pg in cached.get("pages") or []:
            param_region = next((r for r in pg["regions"] if r["kind"] == "param_table"), None) or pg["regions"][-1]
            pg_ents = set(pg.get("entities") or [])
            # ERR-1.6：仅对单/双页独立详图或本页无文字实体的扫描图附着文件名型号，禁止向多页合订本无关页广播
            ents = (pg_ents | fname_ents) if (total_pg <= 2 or not pg_ents) else pg_ents
            for ent in ents:
                entity_index.setdefault(ent, []).append({
                    "doc_rel": rel,
                    "doc_path": pdf_path,
                    "doc_role": str(d.get("doc_role") or ""),
                    "page": pg["page"],
                    "bbox": param_region["bbox"],
                    "kind": param_region["kind"],
                })
        if timed_out:
            break

    payload = {
        "docs": doc_summaries,
        "lazy": False,
        "entity_count": len(entity_index),
        "entities": entity_index,
        "timed_out": timed_out,
    }
    if workspace is not None:
        workspace.write_json("01_catalog/visual_index.json", payload)
    return payload


def build_lazy_visual_manifest(
    docs: list[dict[str, Any]],
    *,
    workspace: Optional[TiziWorkspace] = None,
) -> dict[str, Any]:
    """N2 懒建视觉索引占位清单：零 PDF 渲染、零 get_drawings 开销，待 N5 按缺失型号惰性建索引。"""
    doc_summaries: list[dict[str, Any]] = []
    for d in docs or []:
        pdf_path = str(d.get("path") or "")
        rel = str(d.get("rel") or os.path.basename(pdf_path)).replace("\\", "/")
        if not pdf_path:
            continue
        doc_summaries.append({
            "rel": rel,
            "doc_role": str(d.get("doc_role") or ""),
            "n_pages": int(d.get("pages") or 0),
        })
    payload = {
        "docs": doc_summaries,
        "lazy": True,
        "entity_count": 0,
        "entities": {},
    }
    if workspace is not None:
        workspace.write_json("01_catalog/visual_index.json", payload)
    return payload


def build_visual_index_for_targets(
    docs: list[dict[str, Any]],
    target_models: set[str] | list[str],
    *,
    workspace: Optional[TiziWorkspace] = None,
    cache_dir: Optional[str] = None,
    existing_index: Optional[dict[str, Any]] = None,
    max_pages_per_doc: int = 200,
    max_seconds: float = 15.0,
) -> dict[str, Any]:
    """按需惰性视觉索引（Lazy Indexing）：仅对命中目标缺失型号（或角色为塔型一览图）的极少数详图建图框索引并增量合并。

    针对 foundation_detail 增加 PyMuPDF 文本层廉价预检（目标型号未出现则不渲染、不解析矢量图元、不 OCR），
    并施加整轮总耗时护栏（默认 15s 超时终止并记录 warn）。
    """
    t0 = time.perf_counter()
    deadline = (t0 + float(max_seconds)) if (max_seconds is not None and float(max_seconds) > 0) else None
    targets_up = {str(m or "").strip().replace("（", "(").replace("）", ")").upper() for m in (target_models or []) if str(m or "").strip()}
    target_tokens = _expand_target_tokens(targets_up)
    base = dict(existing_index or {})
    entity_index: dict[str, list[dict[str, Any]]] = {
        k: list(v) for k, v in (base.get("entities") or {}).items()
    }
    indexed_rels: set[str] = {
        str(h.get("doc_rel") or "")
        for hits in entity_index.values()
        for h in hits
        if h.get("doc_rel")
    }
    selected_matched_docs: list[dict[str, Any]] = []
    selected_fallback_docs: list[dict[str, Any]] = []
    precheck_skipped_docs = 0
    timed_out = False
    indexed_now = 0

    if targets_up:
        for d in docs or []:
            if deadline is not None and time.perf_counter() > deadline:
                timed_out = True
                break
            rel = str(d.get("rel") or d.get("name") or "").replace("\\", "/")
            if rel in indexed_rels:
                continue
            stem_up = Path(str(d.get("name") or rel)).stem.replace("（", "(").replace("）", ")").upper()
            role = str(d.get("doc_role") or "")
            # 命中文件名型号前缀（含括号基型与 GZ↔GZZ 别名）
            matched = any(tok in stem_up for tok in target_tokens)
            if role == "foundation_detail":
                if matched:
                    selected_matched_docs.append(d)
                else:
                    is_omnibus_detail = not _ENTITY_MODEL_RE.search(stem_up)
                    if is_omnibus_detail:
                        pdf_path = str(d.get("path") or "")
                        text_hit, pre_to = _pdf_text_layer_hits_any(
                            pdf_path,
                            target_tokens,
                            max_pages=max_pages_per_doc,
                            deadline=deadline,
                        )
                        if pre_to:
                            timed_out = True
                            break
                        if text_hit:
                            selected_fallback_docs.append(d)
                        else:
                            precheck_skipped_docs += 1
                    else:
                        precheck_skipped_docs += 1
            elif matched:
                selected_matched_docs.append(d)
            elif role == "tower_profile" and any("-" in t for t in targets_up):
                pdf_path = str(d.get("path") or "")
                text_hit, pre_to = _pdf_text_layer_hits_any(
                    pdf_path,
                    target_tokens,
                    max_pages=max_pages_per_doc,
                    deadline=deadline,
                )
                if pre_to:
                    timed_out = True
                    break
                if text_hit:
                    selected_fallback_docs.append(d)
                else:
                    precheck_skipped_docs += 1

    selected_docs = selected_matched_docs + selected_fallback_docs

    if selected_docs and not timed_out:
        for d in selected_docs:
            if deadline is not None and time.perf_counter() > deadline:
                timed_out = True
                break
            delta = build_visual_index_for_docs(
                [d],
                workspace=None,
                cache_dir=cache_dir,
                max_pages_per_doc=max_pages_per_doc,
                deadline=deadline,
                include_drawings=False,
            )
            indexed_now += 1
            for ent, hits in (delta.get("entities") or {}).items():
                cur = entity_index.setdefault(ent, [])
                seen_sig = {(h.get("doc_rel"), h.get("page")) for h in cur}
                for h in hits:
                    sig = (h.get("doc_rel"), h.get("page"))
                    if sig not in seen_sig:
                        cur.append(h)
                        seen_sig.add(sig)
            if delta.get("timed_out"):
                timed_out = True
                break

    elapsed_s = round(time.perf_counter() - t0, 3)
    if timed_out:
        _LOG.warning(
            "build_visual_index_for_targets exceeded %.1fs guardrail (elapsed=%.3fs, indexed=%d/%d, precheck_skipped=%d); stopping early",
            float(max_seconds),
            elapsed_s,
            indexed_now,
            len(selected_docs),
            precheck_skipped_docs,
        )

    doc_summaries = list(base.get("docs") or [])
    if not doc_summaries:
        doc_summaries = [
            {
                "rel": str(d.get("rel") or d.get("name") or "").replace("\\", "/"),
                "doc_role": str(d.get("doc_role") or ""),
                "n_pages": int(d.get("pages") or 0),
            }
            for d in (docs or [])
        ]

    payload = {
        "docs": doc_summaries,
        "lazy": True,
        "indexed_docs_count": len(indexed_rels) + indexed_now,
        "precheck_skipped_docs": precheck_skipped_docs,
        "timed_out": timed_out,
        "elapsed_s": elapsed_s,
        "entity_count": len(entity_index),
        "entities": entity_index,
    }
    if workspace is not None:
        workspace.write_json("01_catalog/visual_index.json", payload)
    return payload


@register_tool(
    "cv_layout_segment",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="03_cv_segments",
    description="对 T3 矢量图/扫描件切分图框、材料表区与图签栏并落盘区域 bbox",
)
def cv_layout_segment(
    *,
    workspace: Optional[TiziWorkspace] = None,
    pdf_path: str,
    doc_id: str = "",
    page: int = 0,
    cache_dir: Optional[str] = None,
) -> ToolResult[dict[str, Any]]:
    if not pdf_path or not os.path.isfile(pdf_path):
        return ToolResult(ok=False, code=ErrorCode.INVALID_INPUT, summary=f"PDF 不存在：{pdf_path}", recoverable=False)
    seg = segment_page_regions(pdf_path, int(page), cache_dir=cache_dir)
    uri = None
    if workspace is not None:
        safe_id = re.sub(r"[^A-Za-z0-9_\-]+", "_", doc_id or Path(pdf_path).stem)[:40]
        uri = workspace.write_json(f"03_cv_segments/{safe_id}_p{int(page) + 1}_regions.json", seg)
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data=seg,
        artifact_uri=uri,
        summary=f"切分完成：第 {int(page) + 1} 页 {len(seg['regions'])} 个区域，命中 {len(seg['entities'])} 个型号线索",
    )
