# -*- coding: utf-8 -*-
"""N5: revisit_planner — 按影响权重 Top-K + 预算护栏规划局部视觉重访任务清单。"""
from __future__ import annotations

import logging
import os
import time
from typing import Any

from ..harness.runtime import safe_stream_emit
from ..schemas.conflict import RevisitTask
from ..schemas.state import GraphState
from ..store import SHEET_SCHEMAS
from ..tools.cv_layout import build_visual_index_for_targets
from . import NodeContext

_LOG = logging.getLogger(__name__)
_N5_INDEX_MAX_SECONDS = 15.0


def make_n5_plan_revisit(ctx: NodeContext):
    def n5_revisit_planner(state: GraphState) -> dict[str, Any]:
        t0 = time.perf_counter()
        next_round = int(state.get("revisit_round") or 0) + 1
        crops_used = max(int(state.get("vlm_crops_used") or 0), len(state.get("tried_crops") or []))
        max_crops = int(state.get("max_vlm_crops") or 24)
        budget_left = max(0, max_crops - crops_used)

        safe_stream_emit({"kind": "node_start", "node": "n5_plan_revisit", "title": f"规划第 {next_round} 轮定向视觉重访"})
        ctx.emit("node_start", node="n5_plan_revisit", title=f"规划第 {next_round} 轮定向视觉重访")

        if budget_left <= 0 or ctx.gateway is None or not ctx.gateway.configured:
            return {
                "current_node": "n5_plan_revisit",
                "revisit_round": next_round,
                "revisit_tasks": [],
                "is_converged": True,
            }

        report = ctx.workspace.read_json(state.get("chk_report_uri") or "06_constraints/chk_round_0.json", default={}) or {}
        vis_idx = ctx.workspace.read_json(state.get("visual_index_uri") or "01_catalog/visual_index.json", default={}) or {}
        catalog = ctx.workspace.read_json(state.get("catalog_uri") or "01_catalog/catalog.json", default={}) or {}
        folder = state.get("folder") or ctx.folder

        vis_entities = vis_idx.get("entities") or {}
        detail_docs = catalog.get("detail_docs") or []
        store = ctx.ensure_store()
        manual_empty_lib = (
            bool(SHEET_SCHEMAS.get("基础库", {}).get("manual_template_only"))
            and len((store.get_sheet("基础库") or {}).get("rows") or []) == 0
        )
        lib_meta_n5 = (store.get_sheet("基础库") or {}).get("meta") or {}
        known_missing_models = {
            str(m or "").strip().replace("（", "(").replace("）", ")").upper()
            for m in (lib_meta_n5.get("missing_detail_models") or [])
            if str(m or "").strip()
        }

        def _is_known_no_detail(g: dict[str, Any]) -> bool:
            if str(g.get("sheet") or "") != "基础库" or not known_missing_models:
                return False
            mc = str(g.get("model_code") or g.get("entity_id") or "").strip().replace("（", "(").replace("）", ")").upper()
            return bool(mc) and (mc in known_missing_models or mc.split("(")[0].strip() in known_missing_models)

        skipped_missing_detail_models: list[str] = []
        skipped_seen: set[str] = set()
        raw_gaps: list[dict[str, Any]] = []
        for g in (report.get("revisitable_gaps") or []):
            if (
                manual_empty_lib
                and (str(g.get("sheet") or "") == "基础库" or str(g.get("chk_code") or "") in ("CHK-08", "CHK-10"))
            ):
                continue
            # 已知清册内无基础详图的型号（如 WK1055）必然扫不到，直接转 N7 人工，避免对 88 份详图空扫 ~80s
            if _is_known_no_detail(g):
                mc_disp = str(g.get("model_code") or g.get("entity_id") or "").strip()
                mc_key = mc_disp.replace("（", "(").replace("）", ")").upper()
                if mc_key and mc_key not in skipped_seen:
                    skipped_seen.add(mc_key)
                    skipped_missing_detail_models.append(mc_disp or mc_key)
                continue
            raw_gaps.append(g)

        if skipped_missing_detail_models:
            _LOG.info(
                "n5_plan_revisit: 跳过 %d 个已知无详图基础型号（%s）：已知无详图，转 N7 人工",
                len(skipped_missing_detail_models),
                ", ".join(skipped_missing_detail_models),
            )
            if ctx.tracer:
                ctx.tracer.log_node(
                    "n5_plan_revisit",
                    "skip_missing_detail",
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    round_index=next_round,
                    skipped_models=skipped_missing_detail_models,
                    count=len(skipped_missing_detail_models),
                    note="已知无详图，转 N7 人工",
                )

        # 按需懒建视觉索引（Lazy Indexing）：先按待重访目标的 expected_role 预过滤 detail_docs，
        # 彻底避免查找塔型全高/根开时误扫 60+ 份基础详图造成数十秒空耗
        def _docs_for_role(docs: list[dict[str, Any]], expected_role: str) -> list[dict[str, Any]]:
            matched_docs: list[dict[str, Any]] = []
            for d in docs or []:
                role = str(d.get("doc_role") or "").strip()
                if role:
                    if role == expected_role:
                        matched_docs.append(d)
                    continue
                nm = str(d.get("name") or d.get("rel") or "")
                if expected_role == "tower_profile":
                    if any(k in nm for k in ("杆塔", "型式", "一览", "钢管杆", "根开", "跟开")) and "基础" not in nm:
                        matched_docs.append(d)
                elif expected_role == "foundation_detail":
                    if any(k in nm for k in ("基础", "桩", "详图", "结构图")) and "型式一览" not in nm:
                        matched_docs.append(d)
            return matched_docs

        missing_by_role: dict[str, set[str]] = {}
        for g in raw_gaps:
            m_code = str(g.get("model_code") or g.get("entity_id") or "").strip().upper()
            if not m_code or m_code in vis_entities:
                continue
            g_sheet = str(g.get("sheet") or "")
            g_role = "foundation_detail" if g_sheet == "基础库" else "tower_profile"
            missing_by_role.setdefault(g_role, set()).add(m_code)

        index_timed_out = False
        if missing_by_role and detail_docs:
            idx_t0 = time.perf_counter()
            for exp_role, role_models in missing_by_role.items():
                remaining_s = _N5_INDEX_MAX_SECONDS - (time.perf_counter() - idx_t0)
                if remaining_s <= 0:
                    index_timed_out = True
                    _LOG.warning(
                        "n5_plan_revisit: 视觉索引构建触发 %.1fs 耗时护栏，跳过剩余角色 %s",
                        _N5_INDEX_MAX_SECONDS,
                        exp_role,
                    )
                    break
                role_docs = _docs_for_role(detail_docs, exp_role)
                if not role_docs:
                    continue
                vis_idx = build_visual_index_for_targets(
                    role_docs,
                    role_models,
                    workspace=ctx.workspace,
                    cache_dir=ctx.cache_dir,
                    existing_index=vis_idx,
                    max_seconds=remaining_s,
                )
                vis_entities = vis_idx.get("entities") or {}
                if vis_idx.get("timed_out"):
                    index_timed_out = True
                    break
            if index_timed_out and ctx.tracer:
                ctx.tracer.log_node(
                    "n5_plan_revisit",
                    "warn",
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    round_index=next_round,
                    timed_out=True,
                    max_seconds=_N5_INDEX_MAX_SECONDS,
                    note=f"视觉索引构建超过 {_N5_INDEX_MAX_SECONDS:g}s 护栏已提前终止，按已命中索引继续规划",
                )

        # 跨轮去重：已尝试过且不再需要外扩的 (lookup_key, doc_rel, page) 绝不重复裁图
        tried_pairs: set[tuple[str, str, int]] = set()
        tried_models: set[str] = set()
        for x in state.get("tried_crops") or []:
            lk = str(x.get("model_code") or x.get("entity_id") or "").upper()
            dr = str(x.get("doc_rel") or "")
            pg_i = int(x.get("page") or 0)
            if lk:
                tried_pairs.add((lk, dr, pg_i))
                if not x.get("need_expand_crop"):
                    tried_models.add(lk)

        # 按 model_code 合并同一轮内同型号多实体（如 NA23/NA38/NA43 同属 V3-2E1Y9-J3），避免重复 VLM 调用
        grouped_by_model: dict[str, dict[str, Any]] = {}
        ordered_keys: list[str] = []
        batch_cap = min(budget_left, 12)

        for gap in raw_gaps:
            entity_id = str(gap.get("entity_id") or "").upper()
            lookup_key = str(gap.get("model_code") or entity_id or "").upper()
            if not lookup_key:
                continue

            sheet = str(gap.get("sheet") or "")
            expected_role = "foundation_detail" if sheet == "基础库" else "tower_profile"
            raw_hits = vis_entities.get(lookup_key) or []
            role_hits = [h for h in raw_hits if h.get("doc_role") in (expected_role, "")]
            cand_role_docs = [d for d in detail_docs if d.get("doc_role") == expected_role]

            doc_rel = ""
            doc_path = ""
            page = 0
            bbox = None

            # 仅挑选 visual_index 中明确命中该实体型号且未尝试过的页面（ERR-1.3：严禁未命中时盲抓首份图纸第 0 页张冠李戴）
            picked_hit = next(
                (h for h in role_hits if (lookup_key, str(h.get("doc_rel") or ""), int(h.get("page") or 0)) not in tried_pairs),
                None,
            )
            if picked_hit is None:
                continue
            doc_rel = str(picked_hit.get("doc_rel") or "")
            doc_path = str(picked_hit.get("doc_path") or os.path.join(folder, doc_rel))
            page = int(picked_hit.get("page") or 0)
            bbox = picked_hit.get("bbox")

            if not doc_path or not os.path.isfile(doc_path):
                continue

            if lookup_key not in grouped_by_model:
                if len(ordered_keys) >= batch_cap:
                    continue
                schema_id = "foundation_detail" if sheet == "基础库" else "tower_profile"
                rows_list = list(gap.get("target_rows") or ([] if gap.get("row_idx") is None else [int(gap["row_idx"])]))
                task = RevisitTask(
                    task_id=f"rev{next_round}_{lookup_key}",
                    conflict_id=str(gap.get("conflict_id") or ""),
                    chk_code=str(gap.get("chk_code") or ""),
                    sheet=sheet,
                    row_idx=rows_list[0] if rows_list else None,
                    entity_id=entity_id or lookup_key,
                    model_code=lookup_key,
                    target_rows=rows_list,
                    target_schema_id=schema_id,
                    doc_rel=doc_rel,
                    page=page,
                    bbox=bbox,
                    missing_fields=list(gap.get("missing_fields") or []),
                    constraint_hints=str(gap.get("impact_weight") or gap.get("reason") or ""),
                    round_index=next_round,
                )
                td = task.model_dump()
                td["doc_path"] = doc_path
                grouped_by_model[lookup_key] = td
                ordered_keys.append(lookup_key)
            else:
                grp = grouped_by_model[lookup_key]
                r_idx = gap.get("row_idx")
                if r_idx is not None and int(r_idx) not in grp["target_rows"]:
                    grp["target_rows"].append(int(r_idx))
                for mf in (gap.get("missing_fields") or []):
                    if mf not in grp["missing_fields"]:
                        grp["missing_fields"].append(mf)

        planned = [grouped_by_model[k] for k in ordered_keys]

        elapsed = int((time.perf_counter() - t0) * 1000)
        summary = f"规划 {len(planned)} 项局部视觉重访（剩余裁图预算 {budget_left}）"
        if skipped_missing_detail_models:
            summary += f"；跳过 {len(skipped_missing_detail_models)} 型已知无详图基础转 N7 人工"
        if ctx.tracer:
            ctx.tracer.log_node(
                "n5_plan_revisit",
                "done",
                elapsed_ms=elapsed,
                planned=len(planned),
                skipped_missing_detail=len(skipped_missing_detail_models),
                index_timed_out=index_timed_out,
                round_index=next_round,
            )
        safe_stream_emit({"kind": "node_done", "node": "n5_plan_revisit", "elapsed_ms": elapsed, "summary": summary})
        ctx.emit("node_done", node="n5_plan_revisit", elapsed_ms=elapsed, summary=summary)

        return {
            "current_node": "n5_plan_revisit",
            "revisit_round": next_round,
            "revisit_tasks": planned,
            "vlm_crops_used": crops_used + len(planned),
        }

    return n5_revisit_planner
