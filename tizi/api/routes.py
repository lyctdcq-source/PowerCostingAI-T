# -*- coding: utf-8 -*-
"""Harness 扩展 HTTP 路由分发（含 review-queue / checkpoints / tools / engines / mcp / report / skills）。"""
from __future__ import annotations

import importlib.util
import os
import sys
from typing import Any

from ..tools import list_registered_tools


def _resolve_sid_query(query: dict[str, list[str]]) -> str:
    q1 = lambda key, default="": (query.get(key) or [default])[0]
    return str(q1("sid") or q1("session_id") or "").strip()


def _resolve_sid_body(body: dict[str, Any]) -> str:
    if not isinstance(body, dict):
        return ""
    return str(body.get("sid") or body.get("session_id") or "").strip()


def _fallback_engines_status() -> dict[str, Any]:
    """当 tizi.ocr_structured 尚未就绪或部分依赖缺失时的优雅降级探测。"""
    has_pymupdf = importlib.util.find_spec("pymupdf") is not None or importlib.util.find_spec("fitz") is not None
    has_pdfplumber = importlib.util.find_spec("pdfplumber") is not None
    has_rapid = importlib.util.find_spec("rapidocr") is not None or importlib.util.find_spec("rapidocr_onnxruntime") is not None
    has_ezdxf = importlib.util.find_spec("ezdxf") is not None
    is_win = sys.platform.startswith("win")
    engines = [
        {"id": "pymupdf_vector", "tier": "tier1_vector", "available": has_pymupdf, "version": "", "mode": "inproc", "fallback": "winrt_ocr"},
        {"id": "pdfplumber_vector", "tier": "tier1_vector", "available": has_pdfplumber, "version": "", "mode": "inproc", "fallback": "pymupdf_vector"},
        {"id": "rapid_onnx", "tier": "tier2_onnx", "available": has_rapid, "version": "", "mode": "sidecar_or_inproc", "fallback": "winrt_ocr"},
        {"id": "pp_structure_v3", "tier": "tier3_sidecar", "available": False, "version": "", "mode": "sidecar", "fallback": "rapid_onnx"},
        {"id": "winrt_ocr", "tier": "fallback_winrt", "available": is_win, "version": "winrt-layout-v1", "mode": "inproc", "fallback": ""},
        {"id": "cad_dxf", "tier": "tier0_cad", "available": True, "version": "ezdxf" if has_ezdxf else "pure-python-ascii", "mode": "inproc", "fallback": ""},
    ]
    active = "rapid_onnx" if has_rapid else ("pymupdf_vector" if has_pymupdf else "winrt_ocr")
    return {
        "ok": True,
        "degraded": True,
        "active_engine": active,
        "engines": engines,
    }


def _get_engines_status() -> dict[str, Any]:
    try:
        from ..ocr_structured import get_ocr_engines_status
        res = get_ocr_engines_status()
        if isinstance(res, dict):
            out = dict(res)
            out.setdefault("ok", True)
            return out
    except Exception:  # noqa: BLE001
        pass
    return _fallback_engines_status()


def _get_mcp_bridge_safe():
    try:
        from ..mcp import get_mcp_bridge
        return get_mcp_bridge()
    except Exception:  # noqa: BLE001
        return None


def _load_integrations_flags() -> dict[str, Any]:
    try:
        from ..aux_rules import load_aux_rules
        cfg = load_aux_rules() or {}
        integ = cfg.get("integrations")
        return dict(integ) if isinstance(integ, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _is_mcp_disabled_by_flag(integ: dict[str, Any]) -> bool:
    if integ.get("enable_mcp_bridge") is False:
        return True
    mcp_sec = integ.get("mcp")
    if isinstance(mcp_sec, dict) and mcp_sec.get("enabled") is False:
        return True
    return False


def _is_skills_disabled_by_flag(integ: dict[str, Any]) -> bool:
    if integ.get("enable_skill_md") is False:
        return True
    sk_sec = integ.get("skills")
    if isinstance(sk_sec, dict) and sk_sec.get("enabled") is False:
        return True
    return False


def _is_cad_oda_disabled_by_flag(integ: dict[str, Any]) -> bool:
    if integ.get("enable_cad_dxf") is False:
        return True
    cad_sec = integ.get("cad")
    if isinstance(cad_sec, dict) and (cad_sec.get("enabled") is False or cad_sec.get("allow_dwg_via_local_oda") is False):
        return True
    return False


def _handle_mcp_servers() -> dict[str, Any]:
    integ = _load_integrations_flags()
    disabled_flag = _is_mcp_disabled_by_flag(integ)
    bridge = _get_mcp_bridge_safe()
    if bridge is None:
        out: dict[str, Any] = {
            "ok": True,
            "degraded": True,
            "offline_only": True,
            "servers": [],
            "message": "MCP Bridge 模块尚未就绪，已安全降级",
        }
        if disabled_flag:
            out["disabled_by_flag"] = True
        return out
    try:
        servers = bridge.list_servers()
        offline_only = bool(getattr(bridge, "offline_only", True))
        out = {
            "ok": True,
            "offline_only": offline_only,
            "servers": list(servers) if isinstance(servers, (list, tuple)) else [],
        }
        if disabled_flag:
            out["disabled_by_flag"] = True
        return out
    except Exception as exc:  # noqa: BLE001
        out = {"ok": False, "offline_only": True, "servers": [], "error": str(exc)}
        if disabled_flag:
            out["disabled_by_flag"] = True
        return out


def _handle_mcp_health(body: dict[str, Any]) -> dict[str, Any]:
    bridge = _get_mcp_bridge_safe()
    if bridge is None:
        return {
            "ok": True,
            "degraded": True,
            "results": [],
            "message": "MCP Bridge 模块尚未就绪",
        }
    server_id = str((body or {}).get("server_id") or "").strip() or None
    try:
        res = bridge.check_health(server_id=server_id) if server_id else bridge.check_health()
        if isinstance(res, dict):
            out = dict(res)
            out.setdefault("ok", True)
            if "results" not in out:
                out["results"] = [res] if server_id else []
            return out
        if isinstance(res, list):
            return {"ok": True, "results": res}
        return {"ok": True, "results": [], "raw": res}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "results": [], "error": str(exc)}


def _handle_mcp_toggle(body: dict[str, Any]) -> dict[str, Any]:
    data = body if isinstance(body, dict) else {}
    server_id = str(data.get("server_id") or "").strip()
    if not server_id:
        return {"ok": False, "error": "缺少必填参数 server_id"}
    enabled = bool(data.get("enabled", True))
    approve_manifest = bool(data.get("approve_manifest", False))
    bridge = _get_mcp_bridge_safe()
    if bridge is None:
        return {"ok": False, "degraded": True, "error": "MCP Bridge 模块尚未就绪"}
    try:
        res = bridge.toggle_server(server_id, enabled, approve_manifest=approve_manifest)
        if isinstance(res, dict):
            out = dict(res)
            out.setdefault("ok", True)
            return out
        return {"ok": True, "server_id": server_id, "enabled": enabled, "result": res}
    except TypeError:
        try:
            res = bridge.toggle_server(server_id, enabled)
            if isinstance(res, dict):
                out = dict(res)
                out.setdefault("ok", True)
                return out
            return {"ok": True, "server_id": server_id, "enabled": enabled, "result": res}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _handle_skills_catalog(skill_id: str = "") -> dict[str, Any]:
    integ = _load_integrations_flags()
    disabled_flag = _is_skills_disabled_by_flag(integ)
    try:
        from ..skills.loader import get_skill_catalog
        catalog = get_skill_catalog()
        raw_skills = catalog.list_skills() if hasattr(catalog, "list_skills") else []
        skills = []
        for item in raw_skills:
            if isinstance(item, dict):
                skills.append(item)
            elif hasattr(item, "to_dict"):
                skills.append(item.to_dict())
            elif hasattr(item, "model_dump"):
                skills.append(item.model_dump())
            else:
                skills.append({
                    "id": getattr(item, "id", getattr(item, "name", "")),
                    "name": getattr(item, "name", ""),
                    "version": getattr(item, "version", "1.0.0"),
                    "description": getattr(item, "description", ""),
                    "triggers": getattr(item, "triggers", []),
                    "applicable_sheets": getattr(item, "applicable_sheets", []),
                })
        out: dict[str, Any] = {"ok": True, "skills": skills, "count": len(skills)}
        if skill_id and hasattr(catalog, "load_skill_body"):
            try:
                detail = catalog.load_skill_body(skill_id)
                if hasattr(detail, "to_dict"):
                    out["detail"] = detail.to_dict()
                elif isinstance(detail, dict):
                    out["detail"] = detail
                else:
                    out["detail"] = {"id": skill_id, "body": str(detail or "")}
            except Exception as exc:  # noqa: BLE001
                out["detail_error"] = str(exc)
        if disabled_flag:
            out["disabled_by_flag"] = True
        return out
    except Exception:  # noqa: BLE001
        out = {
            "ok": True,
            "degraded": True,
            "skills": [],
            "count": 0,
            "message": "SKILL.md 加载器尚未就绪，已安全降级",
        }
        if disabled_flag:
            out["disabled_by_flag"] = True
        return out


def _handle_report_docx(job: Any, body: dict[str, Any]) -> dict[str, Any]:
    from ..tools.report_export import DEFAULT_AUDIT_DOCX_FILENAME, tizi_audit_docx_export

    data = body if isinstance(body, dict) else {}
    signoff_note = str(data.get("signoff_note") or "").strip()
    include_revisions = bool(data.get("include_revisions", True))
    filename = str(data.get("filename") or DEFAULT_AUDIT_DOCX_FILENAME).strip() or DEFAULT_AUDIT_DOCX_FILENAME
    metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else None
    out_dir = data.get("out_dir")

    res = tizi_audit_docx_export(
        job=job,
        signoff_note=signoff_note,
        include_revisions=include_revisions,
        filename=filename,
        metrics=metrics,
        out_dir=out_dir,
    )
    if not res.ok:
        return {"ok": False, "error": res.summary, "code": str(res.code.value)}
    out = dict(res.data or {})
    out["ok"] = True
    out["message"] = res.summary
    sid = _resolve_sid_body(data)
    if sid:
        out["sid"] = sid
    return out


def _handle_cad_detect_oda(body: dict[str, Any]) -> dict[str, Any]:
    integ = _load_integrations_flags()
    disabled_flag = _is_cad_oda_disabled_by_flag(integ)
    data = body if isinstance(body, dict) else {}
    custom_path = str(data.get("custom_path") or "").strip()
    guide_url = "https://www.opendesign.com/guestfiles/oda_file_converter"
    try:
        from ..extractors import cad_oda
        detector = getattr(cad_oda, "detect_local_oda_converter", None) or getattr(cad_oda, "detect_oda_converter", None)
        if callable(detector):
            res = detector(custom_path) if custom_path else detector()
            if isinstance(res, dict):
                out = dict(res)
                out.setdefault("ok", True)
                out.setdefault("guide_url", guide_url)
                if disabled_flag:
                    out["disabled_by_flag"] = True
                return out
    except Exception:  # noqa: BLE001
        pass
    out = {
        "ok": True,
        "available": False,
        "exe_path": "",
        "version": "",
        "guide_url": guide_url,
        "message": "本机未检测到 ODA File Converter，请自行从官网免费下载安装或将 DWG 另存为 DXF/PDF",
    }
    if disabled_flag:
        out["disabled_by_flag"] = True
    return out


def dispatch_harness_get(job: Any, route: str, query: dict[str, list[str]]) -> tuple[bool, dict[str, Any]]:
    q1 = lambda key, default="": (query.get(key) or [default])[0]
    sid = _resolve_sid_query(query)
    if route == "/api/tizi/review-queue":
        return True, job.get_review_queue()
    if route == "/api/tizi/checkpoints":
        limit = int(q1("limit", "20") or "20")
        return True, job.list_checkpoints(limit=limit)
    if route == "/api/tizi/tools":
        return True, {"ok": True, "tools": list_registered_tools()}
    if route == "/api/tizi/onboarding":
        return True, job.get_onboarding_state()
    if route == "/api/tizi/engines/status":
        res = _get_engines_status()
        if sid:
            res["sid"] = sid
        return True, res
    if route == "/api/tizi/mcp/servers":
        res = _handle_mcp_servers()
        if sid:
            res["sid"] = sid
        return True, res
    if route == "/api/tizi/skills/catalog":
        res = _handle_skills_catalog(skill_id=q1("skill_id", "").strip())
        if sid:
            res["sid"] = sid
        return True, res
    return False, {}


def dispatch_harness_post(job: Any, route: str, body: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    if route == "/api/tizi/onboarding/apply":
        return True, job.apply_onboarding(body if isinstance(body, dict) else {})
    if route == "/api/tizi/onboarding/template/delete":
        tpl_id = str((body or {}).get("template_id") or "").strip()
        return True, job.apply_onboarding({"delete_template_id": tpl_id})
    if route == "/api/tizi/harness/run":
        req_model = bool(body.get("require_model", True))
        if req_model and hasattr(job, "model_gateway") and callable(job.model_gateway):
            try:
                gw_check = job.model_gateway()
            except Exception:  # noqa: BLE001
                gw_check = None
            llm_mode = str(
                (getattr(gw_check, "llm_mode", "") if gw_check is not None else "")
                or os.environ.get("TIZI_LLM_MODE")
                or ""
            ).strip().lower()
            if (
                llm_mode != "deterministic_only"
                and gw_check is not None
                and not (gw_check.text_configured or gw_check.configured)
            ):
                return True, {
                    "ok": False,
                    "intent": "need_model",
                    "error": "尚未配置在线模型密钥，无法启动智能体提资（请先配置对话模型 API Key，或在 TIZI_LLM_MODE=deterministic_only 下运行）",
                    "message": "尚未在对话框中配置在线模型密钥，无法启动智能体提资。请先配置对话模型 API Key 并保存。",
                }
        res = job.run_harness_graph(
            max_revisits=int(body.get("max_revisits", 2)),
            max_vlm_crops=int(body.get("max_vlm_crops", 24)),
            max_vlm_schema_crops=int(body.get("max_vlm_schema_crops", 4)),
            hitl_required=bool(body.get("hitl_required", True)),
            async_run=not bool(body.get("sync", False)),
        )
        return True, res
    if route == "/api/tizi/resume":
        res = job.resume_hitl(
            decisions=body.get("decisions") or [],
            approve_export=bool(body.get("approve_export", False)),
            promote_memory=bool(body.get("promote_memory", False)),
            allow_draft_skip=bool(body.get("allow_draft_skip", False)),
            split_by_project=bool(body.get("split_by_project", True)),
            include_aux_sheets=bool(body.get("include_aux_sheets", True)),
            signoff_note=str(body.get("signoff_note") or "").strip(),
        )
        return True, res
    if route == "/api/tizi/meta":
        res = job.edit_meta(
            sheet=str(body.get("sheet") or "基本信息"),
            meta_key=str(body.get("meta_key") or ""),
            meta_value=body.get("meta_value") if "meta_value" in body else body.get("value"),
            action=str(body.get("action") or "edit"),
            project_id=body.get("project_id"),
            terrain_blocks=body.get("terrain_blocks") if isinstance(body.get("terrain_blocks"), dict) else None,
            sync_terrain_from_stringing=bool(body.get("sync_terrain_from_stringing", False)),
            terrain_type=body.get("terrain_type"),
            col_key=body.get("col_key") or body.get("column"),
        )
        return True, res
    if route == "/api/tizi/row":
        act = str(body.get("action") or "insert_row").strip().lower()
        if act in ("delete_row", "delete"):
            res = job.delete_row(
                sheet=str(body.get("sheet") or ""),
                row=int(body.get("row", -1)),
            )
        else:
            raw_row = body.get("row")
            init_out = {}
            if isinstance(raw_row, dict):
                init_out.update(raw_row)
            if isinstance(body.get("initial_out"), dict):
                init_out.update(body.get("initial_out"))
            after_row = body.get("after_row")
            if after_row is None and raw_row is not None and not isinstance(raw_row, dict):
                after_row = raw_row
            res = job.add_row(
                sheet=str(body.get("sheet") or ""),
                after_row=after_row,
                initial_out=init_out or None,
                mode=body.get("mode"),
                project_id=body.get("project_id"),
                slot_label=body.get("slot_label"),
            )
        return True, res
    if route == "/api/tizi/row/insert":
        raw_row = body.get("row")
        init_out = {}
        if isinstance(raw_row, dict):
            init_out.update(raw_row)
        if isinstance(body.get("initial_out"), dict):
            init_out.update(body.get("initial_out"))
        res = job.add_row(
            sheet=str(body.get("sheet") or ""),
            after_row=body.get("after_row"),
            initial_out=init_out or None,
            mode=body.get("mode"),
            project_id=body.get("project_id"),
            slot_label=body.get("slot_label"),
        )
        return True, res
    if route == "/api/tizi/row/delete":
        res = job.delete_row(
            sheet=str(body.get("sheet") or ""),
            row=int(body.get("row", -1)),
        )
        return True, res
    if route == "/api/tizi/crossing":
        c_data = body.get("data") if isinstance(body.get("data"), dict) else {
            k: v for k, v in (body or {}).items()
            if k not in ("row", "op", "action", "crossing_idx", "sheet")
        }
        res = job.manage_crossing(
            row=int(body.get("row", -1)),
            op=str(body.get("op") or body.get("action") or "").strip(),
            crossing_idx=body.get("crossing_idx"),
            data=c_data,
        )
        return True, res
    if route == "/api/tizi/replay":
        res = job.replay_checkpoint(str(body.get("checkpoint_id") or ""))
        return True, res
    if route == "/api/tizi/proposal/apply":
        res = job.apply_pending_proposal(
            proposal_id=str(body.get("proposal_id") or ""),
            item_ids=body.get("item_ids"),
            promote_rule=bool(body.get("promote_rule", False)),
        )
        return True, res
    if route == "/api/tizi/proposal/discard":
        res = job.discard_pending_proposal(proposal_id=str(body.get("proposal_id") or ""))
        return True, res
    if route == "/api/tizi/proposal/revert":
        res = job.revert_ai_batch(batch_id=str(body.get("batch_id") or ""))
        return True, res
    if route == "/api/tizi/foundation-lib/seed-models":
        res = job.seed_foundation_lib_models()
        return True, res
    if route == "/api/tizi/foundation-lib/parse-details":
        models = (body or {}).get("models")
        res = job.parse_foundation_lib_details(
            models=models if isinstance(models, list) else None,
            project_id=(body or {}).get("project_id"),
        )
        return True, res
    if route == "/api/tizi/survey/recalc-land":
        res = job.recalc_survey_land_area(
            project_id=(body or {}).get("project_id"),
        )
        return True, res
    if route == "/api/tizi/survey/sync-forest-v":
        res = job.sync_survey_forest_v(
            project_id=(body or {}).get("project_id"),
            overwrite=bool((body or {}).get("overwrite", False)),
        )
        return True, res
    if route == "/api/tizi/struct-material/apply-split":
        t_rows = (body or {}).get("template_rows")
        res = job.apply_unassigned_struct_split(
            template_rows=t_rows if isinstance(t_rows, list) else None,
        )
        return True, res
    if route == "/api/tizi/batch-paste":
        res = job.batch_paste(
            sheet=str(body.get("sheet") or ""),
            start_row=int(body.get("start_row", 0) or 0),
            start_col=str(body.get("start_col") or ""),
            matrix=body.get("matrix") if isinstance(body.get("matrix"), list) else [],
            project_id=body.get("project_id"),
            columns=body.get("columns") if isinstance(body.get("columns"), list) else None,
        )
        return True, res
    if route == "/api/tizi/batch-confirm-col":
        res = job.batch_confirm_column(
            sheet=str(body.get("sheet") or ""),
            column=str(body.get("column") or ""),
            project_id=body.get("project_id"),
        )
        return True, res
    if route == "/api/tizi/mcp/health":
        res = _handle_mcp_health(body if isinstance(body, dict) else {})
        sid = _resolve_sid_body(body)
        if sid:
            res["sid"] = sid
        return True, res
    if route == "/api/tizi/mcp/toggle":
        res = _handle_mcp_toggle(body if isinstance(body, dict) else {})
        sid = _resolve_sid_body(body)
        if sid:
            res["sid"] = sid
        return True, res
    if route == "/api/tizi/report/docx":
        return True, _handle_report_docx(job, body if isinstance(body, dict) else {})
    if route == "/api/tizi/cad/detect-oda":
        res = _handle_cad_detect_oda(body if isinstance(body, dict) else {})
        sid = _resolve_sid_body(body)
        if sid:
            res["sid"] = sid
        return True, res
    return False, {}
