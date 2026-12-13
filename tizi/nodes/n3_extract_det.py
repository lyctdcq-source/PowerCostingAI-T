# -*- coding: utf-8 -*-
"""N3: hybrid_extract — N3-S(Tier 1/2 Text LLM 语义理解填表与归类) + N3-D(确定性大表无损落表) + N3-F(Tier 3 异形页逐页提取)。"""
from __future__ import annotations

import os
import time
from typing import Any

from ..grid_parser import GridCellExtractor
from ..harness.confidence import calibrate_confidence
from ..harness.runtime import safe_stream_emit
from ..harness.store import save_store_to_workspace
from ..provenance import make_evidence, make_prov
from ..schemas.state import GraphState
from . import NodeContext


def _build_llm_hooks(ctx: NodeContext) -> dict[str, Any]:
    """构造注入 Pipeline/Extractors 的 L2 语义工具回调（保持 extractors 零 gateway 静态依赖）。"""
    if ctx.gateway is None or not ctx.gateway.text_configured:
        return {}

    def _basic_info_hook(pages, rel):
        ctx.emit("ticker", stage="workbook_basic", text="正在调用大模型理解《施工图设计说明书》并语义填表《基本信息》…")
        res = ctx.registry.invoke(
            "llm_extract_basic_info",
            workspace=ctx.workspace,
            tracer=ctx.tracer,
            pages=pages,
            rel_path=rel,
            gateway=ctx.gateway,
            cache_dir=ctx.cache_dir,
        )
        return res.data if (res.ok and isinstance(res.data, dict)) else None

    def _materials_hook(unique_items, notes_excerpt):
        ctx.emit("ticker", stage="workbook_tower_mat", text=f"正在调用大模型归类 {len(unique_items)} 条去重物资与串型口径…")
        res = ctx.registry.invoke(
            "llm_classify_materials_and_strings",
            workspace=ctx.workspace,
            tracer=ctx.tracer,
            unique_items=unique_items,
            notes_excerpt=notes_excerpt,
            gateway=ctx.gateway,
            cache_dir=ctx.cache_dir,
        )
        return res.data if (res.ok and isinstance(res.data, dict)) else None

    def _survey_hook(descriptions):
        ctx.emit("ticker", stage="workbook_str_fdn", text="正在调用大模型语义归一复杂岩土工程描述…")
        res = ctx.registry.invoke(
            "llm_normalize_survey_soils",
            workspace=ctx.workspace,
            tracer=ctx.tracer,
            descriptions=descriptions,
            gateway=ctx.gateway,
            cache_dir=ctx.cache_dir,
        )
        return res.data if (res.ok and isinstance(res.data, dict)) else None

    def _crossing_hook(pages, rel):
        ctx.emit("ticker", stage="workbook_tower_mat", text="正在调用大模型语义识别重要交叉跨越与工法…")
        res = ctx.registry.invoke(
            "llm_extract_crossings",
            workspace=ctx.workspace,
            tracer=ctx.tracer,
            pages=pages,
            rel_path=rel,
            gateway=ctx.gateway,
            cache_dir=ctx.cache_dir,
        )
        return res.data if (res.ok and isinstance(res.data, dict)) else None

    return {
        "basic_info": _basic_info_hook,
        "materials": _materials_hook,
        "survey": _survey_hook,
        "crossing": _crossing_hook,
    }


def _run_n3f_irregular_fallback(ctx: NodeContext, state: GraphState, store, raw_profiles: dict[str, Any]) -> int:
    """Tier 3（N3-F）：当主表解析为空/极稀疏、N2 自检失败或处于 llm_full_pages 模式时，按页将异形表文本块交 LLM 逐页提取。"""
    if ctx.gateway is None or not ctx.gateway.text_configured:
        return 0
    tower_rows = (store.get_sheet("杆塔明细表") or {}).get("rows") or []
    struct_lp = raw_profiles.get("struct") if isinstance(raw_profiles, dict) else None
    lp_failed = isinstance(struct_lp, dict) and struct_lp.get("source") == "vlm_learned" and not struct_lp.get("sanity_passed")
    force_full = (state.get("llm_mode") or ctx.gateway.llm_mode) == "llm_full_pages"
    if tower_rows and not lp_failed and not force_full:
        return 0

    catalog = ctx.workspace.read_json(state.get("catalog_uri") or "01_catalog/catalog.json", default={}) or {}
    sources_list = ((catalog.get("sources_cfg") or {}).get("sources")) or []
    prim = next((s for s in sources_list if s.get("id") == "primary" or s.get("role") == "主数据源"), None)
    if not prim or not prim.get("path"):
        return 0
    folder = state.get("folder") or ctx.folder
    pdf_path = prim["path"] if os.path.isabs(prim["path"]) else os.path.join(folder, prim["path"])
    if not os.path.isfile(pdf_path):
        return 0

    rel = str(prim.get("path") or os.path.basename(pdf_path)).replace("\\", "/")
    # ERR-3.3：严格对齐《杆塔明细表》V2 标准 Schema 字段名
    target_fields = [
        "杆塔号",
        "杆塔型号",
        "呼称高",
        "杆塔.全重(t)",
        "线路转角度数（耐张），直线塔不填",
        "基础正面根开（m）",
    ]
    existing_ids = {str((r.get("out") or {}).get("杆塔号") or "").strip().upper() for r in tower_rows}
    prev_ctx: list[dict[str, Any]] = []
    added_rows: list[dict[str, Any]] = []

    # 限制异形页逐页提取上限为 8 页防失控
    for p_idx in range(8):
        try:
            grid = GridCellExtractor.extract_page(pdf_path, p_idx, cache_dir=ctx.cache_dir)
        except Exception:  # noqa: BLE001
            break
        raw_rows = [r for r in (grid.get("rows") or []) if r.get("texts")]
        if not raw_rows:
            continue
        page_rows = [
            {"row_id": f"P{p_idx + 1}_R{i + 1:02d}", "texts": r.get("texts") or []}
            for i, r in enumerate(raw_rows[:60])
        ]
        res = ctx.registry.invoke(
            "llm_extract_irregular_page",
            workspace=ctx.workspace,
            tracer=ctx.tracer,
            target_sheet="杆塔明细表",
            target_fields=target_fields,
            page_no=p_idx + 1,
            page_rows=page_rows,
            prev_context=prev_ctx,
            gateway=ctx.gateway,
            cache_dir=ctx.cache_dir,
        )
        prev_ctx = page_rows[-2:]
        if not res.ok or not isinstance(res.data, dict):
            continue
        from .. import transform as _tf
        from ..store import SHEET_SCHEMAS as _SS

        valid_v2_cols = {c["key"] for c in _SS["杆塔明细表"]["columns"]}
        for rec in (res.data.get("records") or []):
            if not rec.get("grounded", False):
                continue
            fields = rec.get("fields") or {}
            tid = str(fields.get("杆塔号") or "").strip().upper()
            if not tid or tid in existing_ids:
                continue
            existing_ids.add(tid)
            cal_conf, cal_status = calibrate_confidence(
                source="llm_page_extract", chk_corroborated=False,
                model_self_conf=float(rec.get("self_conf") or 0.8),
            )
            ev = make_evidence("Tier 3 异形页逐页提取(LLM)", rel, page=p_idx + 1, raw_text=str(rec.get("raw_quote") or tid)[:120])
            out_r: dict[str, Any] = {"杆塔号": tid, "基数": 1}
            prov_r: dict[str, Any] = {
                "杆塔号": make_prov("llm_page_extract", conf=cal_conf, status=cal_status, machine_value=tid, evidences=[ev]),
                "基数": make_prov("constant", conf=0.95, status=cal_status, machine_value=1, evidences=[ev]),
            }
            call_h_val = None
            ttype_val = str(fields.get("杆塔型号") or "").strip()
            for fk, fv in fields.items():
                if fk == "杆塔号" or fv in (None, ""):
                    continue
                if fk == "呼称高":
                    try:
                        call_h_val = float(str(fv).strip())
                    except ValueError:
                        call_h_val = None
                    # Q08：缺塔头高时严禁拿呼称高冒充 杆塔.全高（m）
                    out_r["杆塔.全高（m）"] = None
                    prov_r["杆塔.全高（m）"] = make_prov(
                        "llm_page_extract", conf=0.0, status="pending", unit="m",
                        machine_value=None, note=f"异形页提取呼称高 {fv}m，缺塔头高参数留空待核", evidences=[ev],
                    )
                    continue
                if fk == "线路转角度数（耐张），直线塔不填":
                    fv_conv = _tf.angle_tension_only(fv, ttype_val)
                    out_r[fk] = fv_conv
                    prov_r[fk] = make_prov(
                        "llm_page_extract", conf=cal_conf if fv_conv is not None else 0.9,
                        status=cal_status if fv_conv is not None else "pending", unit="°",
                        machine_value=fv_conv, note="Tier 3 异形页 LLM 提取转角，待 N7 核对", evidences=[ev],
                    )
                    continue
                if fk in valid_v2_cols:
                    out_r[fk] = fv
                    prov_r[fk] = make_prov(
                        "llm_page_extract", conf=cal_conf, status=cal_status,
                        machine_value=fv, note="Tier 3 异形页 LLM 逐页提取，待 N7 核对",
                        evidences=[ev],
                    )
            added_rows.append({"row_id": tid, "call_height": call_h_val, "out": out_r, "prov": prov_r})

    if added_rows:
        merged = list(tower_rows) + added_rows
        store.set_sheet("杆塔明细表", merged, source_files=[rel])
    return len(added_rows)


def make_n3_extract_det(ctx: NodeContext):
    def n3_deterministic_extract(state: GraphState) -> dict[str, Any]:
        t0 = time.perf_counter()
        llm_on = bool(ctx.gateway and ctx.gateway.text_configured)
        title = "大模型语义理解 + 确定性混合 9 表提取" if llm_on else "本地确定性快车道 9 表首轮提取"
        safe_stream_emit({"kind": "node_start", "node": "n3_extract_det", "title": title})
        ctx.emit("node_start", node="n3_extract_det", title=title)

        # 读取 N2 版式学习产物并强制执行 §F.4.3 自检守门（未通过 5 行自检的 VLM 版式严禁放行至 N3）
        raw_profiles = ctx.workspace.read_json(
            state.get("layout_profiles_uri") or "01_catalog/layout_profiles.json",
            default={},
        ) or {}
        valid_profiles: dict[str, Any] = {}
        for k, lp in raw_profiles.items():
            if not isinstance(lp, dict):
                continue
            if lp.get("source") == "vlm_learned" and not lp.get("sanity_passed"):
                continue
            # 本地同义词快车道证明原表已是标准表头，保留 Pipeline 原生二维多级表头树（如 A/B/C/D 四腿坐标）
            if lp.get("institute_hint") == "local_synonym_match":
                continue
            valid_profiles[k] = lp

        if ctx.pipeline is not None:
            ctx.pipeline.layout_profiles = valid_profiles
            ctx.pipeline.llm_hooks = _build_llm_hooks(ctx)
            ctx.pipeline.step2_parse()
            ctx.pipeline.step3_mapping()
            ctx.pipeline.step4_rules()
            ctx.store = ctx.pipeline.store

        store = ctx.ensure_store()
        n3f_added = _run_n3f_irregular_fallback(ctx, state, store, raw_profiles)
        store_uri = save_store_to_workspace(store, ctx.workspace)
        summaries = store.sheet_summaries()
        ready_cnt = sum(1 for s in summaries if s.get("ready"))

        elapsed = int((time.perf_counter() - t0) * 1000)
        llm_calls = int(getattr(ctx.gateway, "text_calls_used", 0) or 0) if ctx.gateway else 0
        if ctx.tracer:
            ctx.tracer.log_node(
                "n3_extract_det", "done", elapsed_ms=elapsed,
                sheets_ready=ready_cnt, llm_calls=llm_calls, n3f_added=n3f_added,
            )
        summary = f"混合提取完成：{ready_cnt}/9 表就绪" + (f"（大模型语义调用 {llm_calls} 次）" if llm_calls else "")
        if n3f_added:
            summary += f" · 异形页兜底补提 {n3f_added} 基"
        safe_stream_emit({"kind": "node_done", "node": "n3_extract_det", "elapsed_ms": elapsed, "summary": summary})
        ctx.emit("node_done", node="n3_extract_det", elapsed_ms=elapsed, summary=summary)

        return {
            "current_node": "n3_extract_det",
            "store_uri": store_uri,
            "llm_mode": getattr(ctx.gateway, "llm_mode", "deterministic_only") if ctx.gateway else "deterministic_only",
            "metrics": {"n3_ms": elapsed, "sheets_ready": ready_cnt, "llm_text_calls": llm_calls, "n3f_added": n3f_added},
        }

    return n3_deterministic_extract
