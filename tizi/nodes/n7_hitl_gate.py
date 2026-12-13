# -*- coding: utf-8 -*-
"""N7: hitl_review_gate — 生成三级待审队列（P0/P1/P2，无截断分页友好）并调用 LangGraph interrupt() 持久化挂起。"""
from __future__ import annotations

import time
from typing import Any

from ..harness.runtime import interrupt, safe_stream_emit
from ..harness.store import CORE_SHEETS, SHEET_ORDER, SHEET_SCHEMAS, evaluate_export_gate, is_human_protected
from ..schemas.hitl import ReviewQueueItem
from ..schemas.state import GraphState
from . import NodeContext


def build_review_queue(ctx: NodeContext, *, include_aux_sheets: bool = True) -> list[dict[str, Any]]:
    store = ctx.ensure_store()
    prior_decisions = ctx.workspace.read_jsonl("07_hitl/human_decisions.jsonl")
    gate = evaluate_export_gate(
        store,
        human_decisions=prior_decisions,
        checks=ctx.pipeline.workbook_checks if ctx.pipeline else [],
        include_aux_sheets=include_aux_sheets,
    )

    return review_items(store, gate, include_aux_sheets=include_aux_sheets)


def review_items(store, gate, *, include_aux_sheets=True):
    items: list[dict[str, Any]] = [x.model_dump() for x in gate.p0_blocking]
    items.extend(x.model_dump() for x in gate.p1_unconfirmed)

    # 追加 P2 提示级缺源项（如缺源工作表或仍为空白的待核字段，完整保留每张表的缺项，分页由展示端处理）
    seen_ids = {it["item_id"] for it in items}
    for sname in (SHEET_ORDER if include_aux_sheets else CORE_SHEETS):
        sd = store.get_sheet(sname) or {}
        if sd.get("missing_source"):
            iid = f"P2-SRC-{sname}"
            if iid not in seen_ids:
                items.append(ReviewQueueItem(
                    item_id=iid,
                    priority="P2",
                    sheet=sname,
                    row_idx=None,
                    col_key="*",
                    entity_id=sname,
                    status="missing_source",
                    calibrated_conf=0.0,
                    reason=str(sd.get("missing_source")),
                ).model_dump())
                seen_ids.add(iid)

        sc = SHEET_SCHEMAS[sname]
        check_cols = [c["key"] for c in sc["columns"] if not c.get("virtual")]
        for r_idx, r in enumerate(sd.get("rows") or []):
            out = r.get("out") or {}
            provs = r.get("prov") or {}
            entity_id = str(
                out.get("杆塔号") or out.get("基础型号") or out.get("线路段名称") or f"R{r_idx + 1}"
            )
            for col in check_cols:
                pv = provs.get(col) or {}
                if is_human_protected(pv):
                    continue
                if pv.get("status") == "pending" and out.get(col) in (None, ""):
                    iid = f"P2-{sname}-{r_idx}-{col}"
                    p1_id = f"P1-{sname}-{r_idx}-{col}"
                    if iid not in seen_ids and p1_id not in seen_ids:
                        items.append(ReviewQueueItem(
                            item_id=iid,
                            priority="P2",
                            sheet=sname,
                            row_idx=r_idx,
                            col_key=col,
                            entity_id=entity_id,
                            current_value=out.get(col),
                            status="pending",
                            calibrated_conf=float(pv.get("conf") or 0.0),
                            reason=str(pv.get("note") or "缺主数据源或越界未外推，留空待人工核补"),
                        ).model_dump())
                        seen_ids.add(iid)
    return items


def make_n7_hitl_gate(ctx: NodeContext):
    def n7_hitl_review_gate(state: GraphState) -> dict[str, Any]:
        t0 = time.perf_counter()
        safe_stream_emit({"kind": "node_start", "node": "n7_hitl_gate", "title": "人工复核闸门（HITL）"})
        ctx.emit("node_start", node="n7_hitl_gate", title="人工复核闸门（HITL）")

        exp_opts = ctx.workspace.read_json("07_hitl/export_options.json", default={}) or {}
        inc_aux = bool(exp_opts.get("include_aux_sheets", True))

        queue = build_review_queue(ctx, include_aux_sheets=inc_aux)
        p0_cnt = sum(1 for x in queue if x["priority"] == "P0")
        p1_cnt = sum(1 for x in queue if x["priority"] == "P1")
        p2_cnt = sum(1 for x in queue if x["priority"] == "P2")

        queue_payload = {
            "session_id": state.get("session_id") or ctx.workspace.session_id,
            "p0_count": p0_cnt,
            "p1_count": p1_cnt,
            "p2_count": p2_cnt,
            "items": queue,
        }
        queue_uri = ctx.workspace.write_json("07_hitl/review_queue.json", queue_payload)
        ctx.workspace.update_manifest(status="paused_hitl", review_queue_uri=queue_uri, p0_count=p0_cnt, p1_count=p1_cnt)

        intr_payload = {
            "node": "n7_hitl_gate",
            "review_queue_uri": queue_uri,
            "p0_count": p0_cnt,
            "p1_count": p1_cnt,
            "p2_count": p2_cnt,
            "message": f"待人工审核：P0 阻断 {p0_cnt} 项、P1 待确认 {p1_cnt} 项、P2 留空提示 {p2_cnt} 项",
        }
        safe_stream_emit({"kind": "hitl_interrupt", **intr_payload})
        ctx.emit("hitl_interrupt", **intr_payload)
        if ctx.tracer:
            ctx.tracer.log_node("n7_hitl_gate", "paused", elapsed_ms=int((time.perf_counter() - t0) * 1000), p0=p0_cnt, p1=p1_cnt)

        resume_payload = interrupt(intr_payload)

        decisions: list[dict[str, Any]] = []
        approved = False
        promote_mem = False
        allow_draft_skip = False
        signoff_note = ""
        if isinstance(resume_payload, dict):
            decisions = list(resume_payload.get("decisions") or [])
            approved = bool(resume_payload.get("approve_export", True))
            promote_mem = bool(resume_payload.get("promote_memory", False))
            allow_draft_skip = bool(resume_payload.get("allow_draft_skip", False))
            signoff_note = str(resume_payload.get("signoff_note") or "").strip()
            if "include_aux_sheets" in resume_payload or "split_by_project" in resume_payload or signoff_note:
                merged_opts = dict(exp_opts)
                if "include_aux_sheets" in resume_payload:
                    merged_opts["include_aux_sheets"] = bool(resume_payload.get("include_aux_sheets", False))
                if "split_by_project" in resume_payload:
                    merged_opts["split_by_project"] = bool(resume_payload.get("split_by_project", True))
                if signoff_note:
                    merged_opts["signoff_note"] = signoff_note
                ctx.workspace.write_json("07_hitl/export_options.json", merged_opts)
        elif isinstance(resume_payload, list):
            decisions = list(resume_payload)
            approved = True

        return {
            "current_node": "n7_hitl_gate",
            "review_queue_uri": queue_uri,
            "hitl_decisions": decisions,
            "hitl_approved": approved,
            "promote_memory": promote_mem,
            "allow_draft_skip": allow_draft_skip,
            "signoff_note": signoff_note,
            "status": "running",
        }

    return n7_hitl_review_gate
