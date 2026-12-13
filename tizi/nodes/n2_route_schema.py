# -*- coding: utf-8 -*-
"""N2: hybrid_route_and_schema_learn — 载体分级 + 混合路由 + 跨设计院表头一次性学习 + T3 视觉索引。"""
from __future__ import annotations

import os
import time
from typing import Any

from .. import cache as feat_cache
from ..harness.runtime import safe_stream_emit
from ..schemas.state import GraphState
from ..tools.cv_layout import build_lazy_visual_manifest, build_visual_index_for_docs
from . import NodeContext


def find_first_table_page(pdf_path: str, *, cache_dir: str | None = None, max_scan: int = 25) -> int:
    """自动跳过封面、目录与编制说明页，定位首个真实结构化表格页（0-based）。"""
    try:
        doc = feat_cache.get_doc_features(pdf_path, cache_dir=cache_dir)
        pages = doc.get("pages") or []
        hdr_kws = ("杆塔号", "塔号", "序号", "材料名称", "设备名称", "电阻率", "推荐", "呼称高", "土质", "地层")
        for idx, pg in enumerate(pages[:max_scan]):
            txt = str(pg.get("text") or "")
            head_txt = txt[:160]
            # ERR-1.6：多行卷册目录页常超过 220 字符，不应仅在 chars < 220 时跳过目录/封面
            if any(skip_kw in head_txt for skip_kw in ("图纸目录", "卷册目录", "总目录", "目录表")):
                continue
            if "封面" in head_txt and int(pg.get("chars") or 0) < 260:
                continue
            if "目录" in head_txt and (txt.count("...") + txt.count("…") >= 3) and not any(
                k in txt for k in ("杆塔号", "塔号", "呼称高")
            ):
                continue
            kw_hits = sum(1 for k in hdr_kws if k in txt)
            if kw_hits >= 2 and (int(pg.get("n_words") or 0) >= 12 or int(pg.get("chars") or 0) >= 35):
                return idx
    except Exception:  # noqa: BLE001
        pass
    return 0


def make_n2_route_schema(ctx: NodeContext):
    def n2_hybrid_route_and_schema_learn(state: GraphState) -> dict[str, Any]:
        t0 = time.perf_counter()
        folder = state.get("folder") or ctx.folder
        safe_stream_emit({"kind": "node_start", "node": "n2_route_schema", "title": "载体分级、跨院版式路由与视觉索引"})
        ctx.emit("node_start", node="n2_route_schema", title="载体分级、跨院版式路由与视觉索引")

        if ctx.pipeline is not None:
            ctx.pipeline.step1_carrier(folder)

        # 透明上报四层解析引擎路由选择与降级状态
        try:
            t_eng = time.perf_counter()
            from ..ocr_structured import get_ocr_engines_status
            eng_st = get_ocr_engines_status()
            eng_ms = max(1, int((time.perf_counter() - t_eng) * 1000))
            active_eng = str(eng_st.get("active_engine") or "pdf_vector_grid")
            engs = eng_st.get("engines") or []
            ready_names = [
                str(e.get("display_name") or e.get("name") or "")
                for e in engs
                if e.get("available") or e.get("builtin_fallback_ready")
            ]
            fallback_note = ""
            rapid_info = next((e for e in engs if e.get("name") == "rapid_onnx"), None)
            if rapid_info and not rapid_info.get("available"):
                fallback_note = "（未装 RapidONNX 离线包，扫描件自动无感降级 WinRT OCR）"
            ctx.emit(
                "activity",
                category="engine",
                stage="carrier",
                title="四层文档与图纸解析引擎路由就绪",
                target=active_eng,
                server="StructuredOcrRouter",
                status="degraded" if fallback_note else "done",
                duration_ms=eng_ms,
                summary=f"主路由：{active_eng} · 可用层 {len(ready_names)} 项{fallback_note}",
                result="已就绪引擎：" + " / ".join(ready_names[:5]),
                source="tizi/ocr_structured.py",
            )
        except Exception:  # noqa: BLE001
            pass

        catalog = ctx.workspace.read_json(state.get("catalog_uri") or "01_catalog/catalog.json", default={}) or {}
        aux = catalog.get("aux_sources") or {}
        detail_docs = catalog.get("detail_docs") or []

        # 1) 按需懒建视觉索引（Lazy Indexing）：N2 仅落盘轻量详图清单（0ms），待 N5 真正需要视觉重访特定缺失型号时再惰性建图框索引
        vis_idx = build_lazy_visual_manifest(
            detail_docs,
            workspace=ctx.workspace,
        )

        # 2) 跨设计院表头指纹匹配 & 按需 VLM 一次性学习（严控 max_vlm_schema_crops 预算）
        layout_profiles: dict[str, Any] = {}
        schema_crops_used = int(state.get("vlm_schema_crops_used") or 0)
        max_schema_crops = int(state.get("max_vlm_schema_crops") or 4)

        schema_targets = []
        sources_list = ((catalog.get("sources_cfg") or {}).get("sources")) or []
        prim_src = next((s for s in sources_list if s.get("id") == "primary" or s.get("role") == "主数据源"), None)
        if prim_src and prim_src.get("path"):
            p_struct = prim_src["path"] if os.path.isabs(prim_src["path"]) else os.path.join(folder, prim_src["path"])
            if os.path.isfile(p_struct):
                schema_targets.append(("struct", "杆塔明细表", p_struct))
        if aux.get("rho") and os.path.isfile(aux["rho"].get("path", "")):
            schema_targets.append(("rho", "土壤电阻率", aux["rho"]["path"]))
        if aux.get("materials") and os.path.isfile(aux["materials"].get("path", "")):
            schema_targets.append(("materials", "设备材料表", aux["materials"]["path"]))
        if aux.get("elec_tower") and os.path.isfile(aux["elec_tower"].get("path", "")):
            schema_targets.append(("elec_tower", "杆塔明细表", aux["elec_tower"]["path"]))

        for doc_key, target_sheet, pdf_path in schema_targets:
            if schema_crops_used >= max_schema_crops:
                break
            first_tbl_page = find_first_table_page(pdf_path, cache_dir=ctx.cache_dir)
            lr = ctx.registry.invoke(
                "vlm_learn_layout_schema",
                workspace=ctx.workspace,
                tracer=ctx.tracer,
                pdf_path=pdf_path,
                doc_id=doc_key,
                target_sheet=target_sheet,
                page=first_tbl_page,
                gateway=ctx.gateway,
                memory=ctx.memory,
                cache_dir=ctx.cache_dir,
            )
            if lr.ok and isinstance(lr.data, dict):
                layout_profiles[doc_key] = lr.data
                if lr.data.get("source") == "vlm_learned":
                    schema_crops_used += 1

        lp_uri = ctx.workspace.write_json("01_catalog/layout_profiles.json", layout_profiles)

        elapsed = int((time.perf_counter() - t0) * 1000)
        if ctx.tracer:
            ctx.tracer.log_node(
                "n2_route_schema", "done", elapsed_ms=elapsed,
                visual_entities=vis_idx.get("entity_count", 0),
                learned_profiles=len(layout_profiles),
            )
        summary = f"视觉索引命中 {vis_idx.get('entity_count', 0)} 个型号，版式映射 {len(layout_profiles)} 项"
        safe_stream_emit({"kind": "node_done", "node": "n2_route_schema", "elapsed_ms": elapsed, "summary": summary})
        ctx.emit("node_done", node="n2_route_schema", elapsed_ms=elapsed, summary=summary)

        return {
            "current_node": "n2_route_schema",
            "visual_index_uri": "01_catalog/visual_index.json",
            "layout_profiles_uri": lp_uri,
            "vlm_schema_crops_used": schema_crops_used,
            "metrics": {"n2_ms": elapsed, "visual_entities": vis_idx.get("entity_count", 0)},
        }

    return n2_hybrid_route_and_schema_learn
