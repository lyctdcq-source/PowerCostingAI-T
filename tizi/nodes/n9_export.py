# -*- coding: utf-8 -*-
"""N9: dual_track_export — 院标 13-Sheet 双轨导出与经人工确认的企业长期记忆沉淀。"""
from __future__ import annotations

import time
from typing import Any

from ..harness.runtime import safe_stream_emit
from ..harness.store import is_human_protected
from ..schemas.layout import LayoutProfile
from ..schemas.state import GraphState
from ..tools.excel_export import workbook_revision
from . import NodeContext


def _promote_confirmed_knowledge(ctx: NodeContext) -> dict[str, int]:
    """仅沉淀经 HITL 人工确认的条目至 DATA/tizi/enterprise_memory/，绝不将未经复核的 VLM 版式或默认兜底写入长期记忆。"""
    if ctx.memory is None:
        return {"foundations": 0, "towers": 0, "layouts": 0}
    store = ctx.ensure_store()
    promoted_fdn = 0
    promoted_twr = 0
    promoted_lp = 0

    fdn_rows = (store.get_sheet("基础库") or {}).get("rows") or []
    for r in fdn_rows:
        out = r.get("out") or {}
        provs = r.get("prov") or {}
        model = str(out.get("基础型号") or "").strip().upper()
        conc = out.get("基础.砼量(m³)")
        pv_conc = provs.get("基础.砼量(m³)")
        if model and conc not in (None, "") and is_human_protected(pv_conc):
            pv_type = provs.get("基础类型") or {}
            pv_grade = provs.get("混凝土标号") or {}
            confirmed_type = out.get("基础类型") if (pv_type.get("status") == "confirmed" or is_human_protected(pv_type)) else None
            confirmed_grade = out.get("混凝土标号") if (pv_grade.get("status") == "confirmed" or is_human_protected(pv_grade)) else ""
            ctx.memory.promote_foundation(
                model,
                {
                    "type": confirmed_type,
                    "concrete_m3": conc,
                    "hrb400_kg": out.get("基础钢筋量（kg）.HRB400"),
                    "hpb300_kg": out.get("基础钢筋量（kg）.HPB300"),
                    "concrete_grade": confirmed_grade,
                },
                human_confirmed=True,
                concrete_grade=str(confirmed_grade or ""),
            )
            promoted_fdn += 1

    # 沉淀经人工确认的非标杆塔重量/全高至企业塔型补充库
    seen_towers: set[str] = set()
    twr_rows = (store.get_sheet("杆塔明细表") or {}).get("rows") or []
    for r in twr_rows:
        out = r.get("out") or {}
        provs = r.get("prov") or {}
        tt = str(out.get("杆塔型号") or "").strip().upper()
        wt = out.get("杆塔.全重(t)")
        pv_wt = provs.get("杆塔.全重(t)")
        if tt and tt not in seen_towers and wt not in (None, "") and is_human_protected(pv_wt):
            ctx.memory.promote_tower_param(
                tt,
                {
                    "weight_t": wt,
                    "height_m": out.get("杆塔.全高（m）"),
                    "tower_category": out.get("杆塔类型"),
                },
                human_confirmed=True,
            )
            seen_towers.add(tt)
            promoted_twr += 1

    # 仅沉淀显式标记为 human_confirmed=True 的跨院版式模板（严禁未经人工确认的 VLM 表头直接污染长期记忆）
    lp_map = ctx.workspace.read_json("01_catalog/layout_profiles.json", default={}) or {}
    for _, raw_lp in lp_map.items():
        if (
            isinstance(raw_lp, dict)
            and raw_lp.get("source") == "vlm_learned"
            and raw_lp.get("sanity_passed")
            and raw_lp.get("human_confirmed") is True
        ):
            try:
                lp = LayoutProfile.model_validate(raw_lp)
                ctx.memory.promote_layout_profile(lp, human_confirmed=True)
                promoted_lp += 1
            except Exception:  # noqa: BLE001
                continue

    return {"foundations": promoted_fdn, "towers": promoted_twr, "layouts": promoted_lp}


def make_n9_export(ctx: NodeContext):
    def n9_dual_track_export(state: GraphState) -> dict[str, Any]:
        t0 = time.perf_counter()
        safe_stream_emit({"kind": "node_start", "node": "n9_export", "title": "生成正式提资 Excel（标准版 + 复核版）"})
        ctx.emit("node_start", node="n9_export", title="生成正式提资 Excel（标准版 + 复核版）")

        store = ctx.ensure_store()
        checks = list(ctx.pipeline.workbook_checks or []) if ctx.pipeline is not None else []
        all_decisions = ctx.workspace.read_jsonl("07_hitl/human_decisions.jsonl")
        exp_opts = ctx.workspace.read_json("07_hitl/export_options.json", default={}) or {}
        inc_aux = bool(exp_opts.get("include_aux_sheets", True))
        split_proj = bool(exp_opts.get("split_by_project", True))
        signoff_note = str(
            state.get("signoff_note")
            or getattr(store, "signoff_note", "")
            or ""
        ).strip()

        exp_dir = ctx.workspace.resolve_safe("11_exports")
        res = ctx.registry.invoke(
            "tizi_excel_export",
            workspace=ctx.workspace,
            tracer=ctx.tracer,
            store=store,
            checks=checks,
            out_dir=exp_dir,
            human_decisions=all_decisions,
            approved=bool(state.get("hitl_approved")) and state.get("approved_revision") == workbook_revision(store, checks),
            allow_draft_skip_unconfirmed=bool(state.get("allow_draft_skip", False)),
            split_by_project=split_proj,
            include_aux_sheets=inc_aux,
            signoff_note=signoff_note,
        )
        if not res.ok:
            return {
                "current_node": "n9_export",
                "status": "paused_hitl",
                "hitl_approved": False,
                "export_warnings": [res.summary],
            }

        data = res.data or {}
        names = list(data.get("names") or [])

        promoted = {"foundations": 0, "towers": 0, "layouts": 0}
        if state.get("promote_memory") and not state.get("allow_draft_skip"):
            promoted = _promote_confirmed_knowledge(ctx)

        elapsed = int((time.perf_counter() - t0) * 1000)
        manifest_extra = {"status": "ready", "last_node": "n9_export", "exports": names, "promoted_memory": promoted}
        if signoff_note:
            manifest_extra["signoff_note"] = signoff_note
        ctx.workspace.update_manifest(**manifest_extra)
        if ctx.tracer:
            ctx.tracer.log_node("n9_export", "done", elapsed_ms=elapsed, exports=names, promoted=promoted)
        summary = res.summary
        safe_stream_emit({"kind": "node_done", "node": "n9_export", "elapsed_ms": elapsed, "summary": summary})
        ctx.emit("node_done", node="n9_export", elapsed_ms=elapsed, summary=summary)

        return {
            "current_node": "n9_export",
            "status": "ready",
            "export_files": names,
            "signoff_note": signoff_note,
            "metrics": {
                "n9_ms": elapsed,
                "promoted_foundations": promoted.get("foundations", 0),
                "promoted_towers": promoted.get("towers", 0),
                "promoted_layouts": promoted.get("layouts", 0),
            },
        }

    return n9_dual_track_export
