# -*- coding: utf-8 -*-
"""N1: catalog_ingest — 目录扫描、去重、分册定性与规则枚举卡预解析。"""
from __future__ import annotations

import time
from typing import Any

from ..harness.runtime import safe_stream_emit
from ..schemas.state import GraphState
from . import NodeContext


def make_n1_ingest(ctx: NodeContext):
    def n1_catalog_ingest(state: GraphState) -> dict[str, Any]:
        t0 = time.perf_counter()
        folder = state.get("folder") or ctx.folder
        safe_stream_emit({"kind": "node_start", "node": "n1_ingest", "title": "目录探查与去重"})
        ctx.emit("node_start", node="n1_ingest", title="目录探查与去重")

        res = ctx.registry.invoke(
            "pdf_probe_catalog",
            workspace=ctx.workspace,
            tracer=ctx.tracer,
            folder_path=folder,
        )
        if not res.ok:
            return {"status": "error", "current_node": "n1_ingest", "error": res.summary}

        data = res.data or {}
        catalog_uri = data.get("catalog_uri") or res.artifact_uri or "01_catalog/catalog.json"
        enum_card_uri = data.get("enum_card_uri") or "01_catalog/enum_anchor_card.json"

        # 同步旧版 Pipeline step0 状态（若挂载了 Pipeline），保障前端与历史单测兼容
        if ctx.pipeline is not None:
            ctx.pipeline.step0_discover(folder)

        # 透明上报本次提资加载的领域技能包（Stage 1 发现）与只读 MCP 服务状态（WorkBuddy 透明执行轨迹）
        try:
            t_sk = time.perf_counter()
            from ..skills.loader import get_skill_catalog
            sk_list = get_skill_catalog().list_skills()
            sk_ms = max(1, int((time.perf_counter() - t_sk) * 1000))
            if sk_list:
                tot_tok = sum(int(getattr(s, "summary_tokens", 0) or 0) for s in sk_list)
                ctx.emit(
                    "activity",
                    category="skill",
                    stage="discover",
                    title="发现电力造价领域技能包（Stage 1）",
                    target=f"{len(sk_list)} 套 SKILL.md",
                    server="agentskills.io 渐进式加载器",
                    status="done",
                    duration_ms=sk_ms,
                    summary=f"已索引 {len(sk_list)} 套领域技能 · 摘要共 {tot_tok} Tokens（按需触发加载 SOP 正文）",
                    result="；".join(f"{s.name}({s.id}, {s.summary_tokens}t)" for s in sk_list),
                    source="tizi/defaults/skills/",
                )
        except Exception:  # noqa: BLE001
            pass

        try:
            t_mcp = time.perf_counter()
            from ..mcp import get_mcp_bridge
            bridge = get_mcp_bridge()
            srvs = [s for s in bridge.list_servers() if s.get("enabled")]
            mcp_tools = bridge.list_tools()
            mcp_ms = max(1, int((time.perf_counter() - t_mcp) * 1000))
            if srvs:
                srv_desc = "、".join(
                    f"{s.get('display_name') or s.get('id')}({s.get('tool_count', 0)}工具/{s.get('circuit_state', 'CLOSED')})"
                    for s in srvs
                )
                ctx.emit(
                    "activity",
                    category="mcp",
                    stage="discover",
                    title="挂载本地只读 MCP 服务与工具总线",
                    target="powercosting-domain-mcp",
                    server="McpBridgeManager",
                    status="done",
                    duration_ms=mcp_ms,
                    summary=f"已就绪 {len(srvs)} 个服务 · {len(mcp_tools)} 个只读造价工具（离线安全模式）",
                    result=srv_desc,
                    source="tizi/mcp/bridge.py",
                )
        except Exception:  # noqa: BLE001
            pass

        # N1-L：将解析后的目录与前页摘要提交 Text LLM 构建工程全貌语义地图（补强非标准命名分册角色）
        semantic_map_uri = ""
        semantic_roles_cnt = 0
        if ctx.gateway is not None and ctx.gateway.text_configured:
            catalog_obj = ctx.workspace.read_json(catalog_uri, default={}) or {}
            files_list = catalog_obj.get("files") or []
            if files_list:
                ctx.emit("ticker", stage="discover", text="正在调用大模型理解工程全貌与分册业务角色…")
                sm_res = ctx.registry.invoke(
                    "llm_build_project_map",
                    workspace=ctx.workspace,
                    tracer=ctx.tracer,
                    files_info=files_list,
                    folder=folder,
                    gateway=ctx.gateway,
                    cache_dir=ctx.cache_dir,
                )
                if sm_res.ok and isinstance(sm_res.data, dict):
                    semantic_map_uri = sm_res.artifact_uri or "02_semantic/project_semantic_map.json"
                    doc_roles = sm_res.data.get("doc_roles") or []
                    semantic_roles_cnt = len(doc_roles)
                    # 若文件名正则漏检了某些辅助分册或详图角色，利用 N1-L 语义识别结果同步补齐 pipeline.aux_sources 与磁盘 catalog.json（ERR-1.6）
                    aux_map = getattr(ctx.pipeline, "aux_sources", None) if ctx.pipeline is not None else None
                    cat_aux = catalog_obj.get("aux_sources")
                    if not isinstance(cat_aux, dict):
                        cat_aux = {}
                    cat_details = list(catalog_obj.get("detail_docs") or [])
                    existing_detail_rels = {str(d.get("rel") or "") for d in cat_details}
                    catalog_dirty = False
                    rel_to_file = {str(f.get("rel") or f.get("name") or ""): f for f in files_list}
                    backfill_roles = (
                        "manual", "materials", "grounding", "rho", "crossing",
                        "survey", "elec_tower", "tower_overview", "outage", "struct_note",
                    )
                    import os as _os
                    for dr in doc_roles:
                        role = dr.get("role")
                        rel_k = dr.get("rel")
                        fobj = rel_to_file.get(rel_k)
                        if not fobj:
                            continue
                        fpath = fobj.get("path") or (_os.path.join(folder, rel_k) if folder and rel_k else "")
                        if not fpath:
                            continue
                        if role in backfill_roles:
                            entry = {
                                "path": fpath,
                                "rel": rel_k,
                                "name": fobj.get("name") or rel_k,
                                "source": "n1_llm_semantic_map",
                            }
                            if isinstance(aux_map, dict) and role not in aux_map:
                                aux_map[role] = entry
                            if role not in cat_aux:
                                cat_aux[role] = entry
                                catalog_dirty = True
                        elif role in ("foundation_detail", "tower_profile") and rel_k not in existing_detail_rels:
                            cat_details.append({
                                "rel": rel_k,
                                "name": fobj.get("name") or rel_k,
                                "doc_role": role,
                                "pages": int(fobj.get("pages") or 0),
                                "path": fpath,
                                "source": "n1_llm_semantic_map",
                            })
                            existing_detail_rels.add(rel_k)
                            catalog_dirty = True
                    if catalog_dirty:
                        catalog_obj["aux_sources"] = cat_aux
                        catalog_obj["detail_docs"] = cat_details
                        ctx.workspace.write_json(catalog_uri, catalog_obj)

        elapsed = int((time.perf_counter() - t0) * 1000)
        ctx.workspace.update_manifest(
            folder=folder, project=data.get("project", ""), last_node="n1_ingest",
            semantic_map_uri=semantic_map_uri,
        )
        if ctx.tracer:
            ctx.tracer.log_node(
                "n1_ingest", "done", elapsed_ms=elapsed,
                n_files=data.get("n_files", 0), semantic_roles=semantic_roles_cnt,
            )
        summary_txt = res.summary + (f"；N1-L 语义定性 {semantic_roles_cnt} 份分册" if semantic_roles_cnt else "")
        safe_stream_emit({"kind": "node_done", "node": "n1_ingest", "elapsed_ms": elapsed, "summary": summary_txt})
        ctx.emit("node_done", node="n1_ingest", elapsed_ms=elapsed, summary=summary_txt)

        return {
            "current_node": "n1_ingest",
            "catalog_uri": catalog_uri,
            "semantic_map_uri": semantic_map_uri,
            "enum_card_uri": enum_card_uri,
            "metrics": {"n1_ms": elapsed, "n_files": data.get("n_files", 0), "n1_llm_roles": semantic_roles_cnt},
        }

    return n1_catalog_ingest
