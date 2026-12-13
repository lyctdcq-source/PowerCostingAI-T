# -*- coding: utf-8 -*-
"""N4: constraint_validator — CHK-01~08 跨表守恒校核 + 收敛自动印证升级 + N4-D 大模型专家归因诊断。"""
from __future__ import annotations

import time
from typing import Any

from ..harness.runtime import safe_stream_emit
from ..harness.store import save_store_to_workspace
from ..schemas.state import GraphState
from ..store import SHEET_SCHEMAS
from . import NodeContext


def _is_check_passed(c: dict[str, Any]) -> bool:
    """兼容 workbook_checks（布尔 ok 字段）与测试/工具结构（status='ok'|'pass'|'skip'）。"""
    if c.get("ok") is True:
        return True
    if c.get("ok") is False:
        return False
    return str(c.get("status") or "").lower() in ("ok", "pass", "skip")


def _record_aggregate_checks(store, checks: list[dict[str, Any]]) -> int:
    """Record aggregate corroboration on explicitly listed inputs (preserving pending status for human review)."""
    count = 0
    for check in checks:
        if not check.get("ok") or check.get("kind") in ("incomplete", "missing_baseline", "skipped_manual_lib"):
            continue
        code = check.get("code")
        for participant in check.get("participants") or []:
            rows = store.get_sheet(participant["sheet"])["rows"]
            if not (0 <= int(participant["row_idx"]) < len(rows)):
                continue
            prov = (rows[int(participant["row_idx"])].get("prov") or {}).get(participant["col_key"])
            if prov is not None and prov.get("status") in ("llm_pending", "vlm_pending", "ocr_pending"):
                evidence = prov.setdefault("aggregate_checks", [])
                if code not in evidence:
                    evidence.append(code)
                    count += 1
    return count


def make_n4_validate(ctx: NodeContext):
    def n4_constraint_validator(state: GraphState) -> dict[str, Any]:
        t0 = time.perf_counter()
        round_idx = int(state.get("revisit_round") or 0)
        safe_stream_emit({"kind": "node_start", "node": "n4_validate", "title": f"约束校核与智能归因（第 {round_idx} 轮）"})
        ctx.emit("node_start", node="n4_validate", title=f"约束校核与智能归因（第 {round_idx} 轮）")

        store = ctx.ensure_store()
        checks = []
        if ctx.pipeline is not None:
            if round_idx == 0:
                ctx.pipeline.step5_validate()
            else:
                ctx.pipeline.recompute_workbook_checks()
            checks = list(ctx.pipeline.workbook_checks or [])

        # 记录跨表守恒对 AI/OCR 抽取项的印证标记（不越权篡改 status，仍交 N7 人工拍板）
        upgraded = _record_aggregate_checks(store, checks)
        if upgraded > 0:
            save_store_to_workspace(store, ctx.workspace)

        catalog = ctx.workspace.read_json(state.get("catalog_uri") or "01_catalog/catalog.json", default={}) or {}
        vis_idx = ctx.workspace.read_json(state.get("visual_index_uri") or "01_catalog/visual_index.json", default={}) or {}

        res = ctx.registry.invoke(
            "constraint_validator",
            workspace=ctx.workspace,
            tracer=ctx.tracer,
            store=store,
            checks=checks,
            round_index=round_idx,
            visual_index=vis_idx,
            detail_docs=catalog.get("detail_docs") or [],
        )
        data = res.data or {}
        is_converged = bool(data.get("is_converged", True))
        report_uri = data.get("report_uri") or f"06_constraints/chk_round_{round_idx}.json"

        # N4-D：若存在异常/告警校验项，先用本地只读 powercosting-domain-mcp + SKILL.md 补充权威规则依据与 SOP，
        # 若 Text LLM 已配置则一并送入造价专家归因诊断生成修订建议卡
        diagnosis_uri = str(state.get("diagnosis_uri") or "")
        diag_count = 0
        abnormal_checks = [
            c for c in checks
            if not _is_check_passed(c) and c.get("kind") != "skipped_manual_lib"
        ]
        from ..skills.loader import build_skill_context_for_prompt, project_scope, review_weight_rows
        from ..mcp import get_mcp_bridge
        abnormal_checks.sort(key=lambda c: not c.get("required_for_export"))
        chk_codes = list(dict.fromkeys(c["code"] for c in abnormal_checks if c.get("code")))
        scope = project_scope(store)
        domain_rule_citations = []
        skill_context = {}
        weight_reviews = []
        tools = set()
        bridge = None
        from ..store import SHEET_ORDER
        has_rows = any((store.get_sheet(k) or {}).get("rows") for k in SHEET_ORDER)
        if abnormal_checks or has_rows:
            try:
                bridge = get_mcp_bridge()
                tools = {t["name"] for t in bridge.list_tools("powercosting_domain") if t.get("read_only")}
            except Exception:
                ctx.emit("finding", stage="validate", level="warn", text="领域工具目录不可用，保留原校验。")

        review_refs = []
        review_terms = []
        if has_rows:
            from ..skills.professional import run_review
            try:
                professional = run_review(ctx,store,checks,catalog,round_idx,bridge if tools else None)
                review_refs = professional["references"]
                if professional["ocr_counts"].get("conflict"):
                    review_terms.append("读数分歧")
                if professional["sheets"]["基本信息"].get("revision_conflicts"):
                    review_terms.append("图号核验")
            except Exception as exc:
                ctx.emit("finding",stage="validate",level="warn",
                         text=f"专业复核未完成（{type(exc).__name__}），保留原校验。")

        def fetch_rule(args):
            start = time.perf_counter()
            payload = {}
            if bridge:
                try:
                    result = bridge.call_tool("mcp__powercosting_domain__aux_rules_get", args, offline_mode=True)
                    if result.ok and isinstance(result.data, dict):
                        payload = result.data
                except Exception:
                    pass
            loaded = bool(payload.get("rules"))
            ctx.emit("activity", category="mcp", stage="validate", target="aux_rules_get",
                     title="读取校验依据", server="powercosting-domain-mcp", args=args,
                     status="done" if loaded else "blocked", phase="called" if bridge else "skipped",
                     duration_ms=round((time.perf_counter() - start) * 1000, 2),
                     summary="已加载规则，仅作参考" if loaded else "依据未取得，保留原校验",
                     result=payload.get("provenance") or {})
            return payload

        for code in chk_codes:
            payload = fetch_rule({"chk_code": code})
            if payload.get("found") and (payload.get("rules") or {}).get("code") == code:
                domain_rule_citations.append({"code": code, "evidence_id": f"rule:{code}",
                                              "rule": payload["rules"]["rule"], "source": payload["provenance"]})
        if "CHK-06" in chk_codes:
            start = time.perf_counter()
            weight_reviews = review_weight_rows(store)
            if weight_reviews:
                computed = sum(r["status"] == "reference" for r in weight_reviews)
                called = sum(r["called"] for r in weight_reviews)
                ctx.emit("activity", category="mcp", stage="validate", target="kg_calc_unit_weight",
                         title="异常行单重复核", status="done" if computed else "blocked",
                         duration_ms=round((time.perf_counter() - start) * 1000, 2),
                         summary=f"调用 {called} 次 · 已复算 {computed} 行 · 缺参或依据未取得 {len(weight_reviews)-computed} 行，仅供参考",
                         result=weight_reviews)
        if abnormal_checks:
            skill_context = build_skill_context_for_prompt(
                " ".join(chk_codes + review_terms), chk_codes=chk_codes, max_active_skills=4, max_body_chars=4800,
                region=scope.get("region", ""), design_stage=scope.get("design_stage", ""), available_tools=tools)
            ctx.emit("activity", category="skill", stage="validate", target="SKILL.md", phase="discovered",
                     title="发现复核规程", status="done", summary=f"发现 {skill_context['stage1_count']} 套",
                     result=skill_context["skipped"])
            for skill in skill_context["matched_skills"]:
                ctx.emit("activity", category="skill", stage="validate", phase="selected", target=skill["id"],
                         title="选中复核规程", status="done", summary=f"{skill['name']} v{skill['version']}",
                         result=skill)

        survey_count = len((store.get_sheet("勘测信息一览表") or {}).get("rows") or [])
        if survey_count:
            if scope.get("region") in ("云南", "云南省") and scope.get("design_stage") not in ("混合", "", None):
                fetch_rule({"section": "yunnan_2021"})
            coverage = next((c.get("coverage") for c in checks if c.get("code") == "CHK-16"), None)
            labels = {"verified": "已核验", "abnormal": "异常", "missing": "缺参", "not_applicable": "不适用"}
            complete = (isinstance(coverage, dict)
                        and all(type(coverage.get(k)) is int and coverage[k] >= 0 for k in labels)
                        and sum(coverage[k] for k in labels) == survey_count)
            summary = (" · ".join(f"{label} {coverage[key]} 行" for key, label in labels.items())
                       if complete else "尚无完整逐行核验统计")
            ctx.emit("activity", category="check", stage="validate", title="勘测占地核验范围", target="CHK-16",
                     status="done" if complete else "skipped", summary=f"输入 {survey_count} 行 · {summary}",
                     result=coverage if complete else {})
        if abnormal_checks:
            ctx.workspace.write_json(f"06_constraints/domain_round_{round_idx}.json", {
                "scope": scope, "citations": domain_rule_citations, "weight_reviews": weight_reviews,
                "skill_context": {k: v for k, v in skill_context.items() if k != "prompt_block"},
            })

        lib_rows_n4 = (store.get_sheet("基础库") or {}).get("rows") or []
        manual_empty_lib = bool(SHEET_SCHEMAS.get("基础库", {}).get("manual_template_only")) and len(lib_rows_n4) == 0
        if abnormal_checks and ctx.gateway is not None and ctx.gateway.text_configured:
            ctx.emit("ticker", stage="validate", text=f"正在调用大模型对 {len(abnormal_checks)} 项对账偏差做专家归因诊断…")
            fdn_missing = [] if manual_empty_lib else [
                str((r.get("out") or {}).get("基础型号") or "")
                for r in lib_rows_n4
                if (r.get("out") or {}).get("基础.砼量(m³)") in (None, "")
            ][:15]
            diag_ctx = {
                "excluded_gantries": [
                    {"tower_id": g.get("tower_id"), "tower_type": g.get("tower_type")}
                    for g in (getattr(store, "excluded_gantries", None) or [])[:10]
                ],
                "missing_foundation_models": [m for m in fdn_missing if m],
                "p0_count": data.get("p0_count", 0),
                "revisitable_count": data.get("revisitable_count", 0),
                "domain_rule_citations": domain_rule_citations,
                "skill_context": skill_context,
                "weight_reviews": weight_reviews + review_refs,
                "scope": scope,
            }
            d_res = ctx.registry.invoke(
                "llm_diagnose_discrepancies",
                workspace=ctx.workspace,
                tracer=ctx.tracer,
                checks=abnormal_checks,
                context=diag_ctx,
                round_index=round_idx,
                gateway=ctx.gateway,
                cache_dir=ctx.cache_dir,
            )
            if d_res.ok and isinstance(d_res.data, dict):
                diagnosis_uri = d_res.artifact_uri or f"06_constraints/diagnosis_round_{round_idx}.json"
                diag_count = len(d_res.data.get("diagnoses") or [])
                used = d_res.data.get("used_skills") or []
                cited = sum(bool(d.get("evidence_ids")) for d in d_res.data.get("diagnoses") or [])
                ctx.emit("activity", category="skill", stage="validate", title="模型归因", target="N4-D",
                         status="done", phase="injected", summary=f"注入 {len(used)} 套规程，返回 {diag_count} 条建议，{cited} 条附引用，仅供复核",
                         result={"used_skills": used, "usage": d_res.data.get("usage")})
                if d_res.data.get("overall_summary"):
                    ctx.emit(
                        "finding", stage="validate", level="info",
                        text=f"大模型对账诊断：{d_res.data['overall_summary']}",
                    )

        elapsed = int((time.perf_counter() - t0) * 1000)
        if ctx.tracer:
            ctx.tracer.log_node(
                "n4_validate", "done", elapsed_ms=elapsed,
                round_index=round_idx,
                p0_count=data.get("p0_count", 0),
                revisitable=data.get("revisitable_count", 0),
                is_converged=is_converged,
                upgraded_verified=upgraded,
                diagnoses=diag_count,
            )
        summary_txt = res.summary + (f" · 专家归因 {diag_count} 条" if diag_count else "")
        safe_stream_emit({"kind": "node_done", "node": "n4_validate", "elapsed_ms": elapsed, "summary": summary_txt})
        ctx.emit("node_done", node="n4_validate", elapsed_ms=elapsed, summary=summary_txt)

        return {
            "current_node": "n4_validate",
            "chk_report_uri": report_uri,
            "diagnosis_uri": diagnosis_uri,
            "is_converged": is_converged,
            "metrics": {
                f"n4_r{round_idx}_ms": elapsed,
                "p0_count": data.get("p0_count", 0),
                "revisitable_count": data.get("revisitable_count", 0),
                "upgraded_verified": upgraded,
                "n4_diagnoses": diag_count,
            },
        }

    return n4_constraint_validator
