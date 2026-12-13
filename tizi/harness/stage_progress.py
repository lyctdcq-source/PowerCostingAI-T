"""提资过程的可回放业务快照。事件环只负责实时传输，摘要独立于 job.json。"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

# 节点和阶段保留各自事件序号；UI 在同一阶段上合并，避免 N3 总结覆盖具体表的总结。
STAGES = {
    "n1_ingest": "discover", "n2_route_schema": "carrier",
    "n3_extract_det": "parse", "n3v_extract_vis": "visual",
    "n4_validate": "validate", "n5_plan_revisit": "revisit",
    "n6_visual_revisit": "revisit", "n7_hitl_gate": "hitl_gate",
    "n8_post_hitl": "recompute", "n9_export": "export",
}
ORDER = ("discover", "carrier", "parse", "workbook_basic", "workbook_tower_mat",
         "workbook_str_fdn", "visual", "validate", "revisit", "hitl_gate", "recompute", "export")
ACTIVE = "10_traces/active_progress.json"
SAFE_ARGS = {"sheet", "page", "pages", "rows", "count", "unit", "engine", "limit", "code", "round"}


def _safe_text(value):
    text = re.sub(r"(?i)\bsk-[a-z0-9_-]{12,}", "[已隐藏]", str(value))
    text = re.sub(r"(?i)(?:[a-z]:[\\/]|\\\\|(?<![\w.])/(?!/))[^\s，；。]+", "[路径]", text)
    text = re.sub(r"(?i)(?:bearer|api[_-]?key|token|password|secret|prompt)\s*[:= ]\s*.*", "[已隐藏]", text)
    return text[:600]


def clean_activity(ev):
    """不能把工具原始入参、完整提示词或调用凭据传给浏览器。"""
    safe = {}
    for key in ("kind", "run_id", "seq", "ts", "elapsed_ms", "category", "title", "stage", "target",
                "server", "status", "duration_ms", "summary", "source", "result", "version",
                "skill_version", "adopted", "actual_engine", "fallback_engine", "configured_engine",
                "scope", "outcome", "tool", "round", "phase", "destination"):
        value = ev.get(key)
        if isinstance(value, (str, float, int)):
            safe[key] = _safe_text(value) if isinstance(value, str) else value
    if isinstance(ev.get("args"), dict):
        safe["args"] = {k: _safe_text(v) for k, v in ev["args"].items()
                        if k in SAFE_ARGS and isinstance(v, (str, float, int))}
    return safe


def _scope(job):
    return hashlib.sha256(str(job.folder).encode()).hexdigest()


def _uri(run_id):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
        raise ValueError("无效的任务编号")
    return f"10_traces/{run_id}/stage_progress.json"


def _new(job, ev):
    previous = getattr(job, "_stage_progress", {}) or {}
    history = {}
    if ev.get("is_full") is False and previous.get("scope") == _scope(job):
        planned = {p["id"] for p in ev.get("steps_plan", [])}
        first = min((ORDER.index(s) for s in planned if s in ORDER), default=len(ORDER))
        history.update(previous.get("history", {}))
        for item in previous["index"].values():
            if item["kind"] in ("stage_done", "node_done"):
                stage = item["stage"]
                history[stage] = {"summary": item.get("summary", ""), "run_id": previous["run_id"]}
        for stage in list(history):
            if stage in planned:
                history.pop(stage)
            elif stage in ORDER and ORDER.index(stage) > first:
                history[stage]["stale"] = True
    return {"run_id": job._run_id, "scope": _scope(job), "index": {}, "covered_seq": 0,
            "history": history, "rounds": {}, "data_version": "", "saved_at": ""}


def observe(job, ev):
    kind = ev["kind"]
    if not job._run_id:
        return
    state = getattr(job, "_stage_progress", {}) or {}
    if state.get("run_id") != job._run_id or kind == "run_start":
        state = job._stage_progress = _new(job, ev)
    stage = ev.get("stage") or STAGES.get(ev.get("node"), "")
    if kind == "vlm_patch_applied":
        stage = "revisit"
    if stage:
        ev["stage"] = stage
        rounds = state["rounds"]
        if kind == "node_start" and stage in ("validate", "revisit", "hitl_gate", "recompute", "export"):
            rounds[stage] = rounds.get(stage, 0) + 1
        ev.setdefault("round", rounds.get(stage, 1))
    # 重复上报的进度、逐表状态、同轮检查和同一问题按业务键取最新值。
    key = [stage, ev.get("round", 1), kind]
    if kind == "sheet_ready":
        key = [kind, ev.get("sheet")]
    elif kind == "ticker":
        key.append(ev.get("file", ""))
    elif kind == "check_result":
        key.append(ev.get("code"))
    elif kind in ("finding", "vlm_patch_applied"):
        key.extend([ev.get("sheet"), ev.get("entity_id", ev.get("row", ev.get("row_idx"))),
                    ev.get("col", ev.get("col_key", "")), ev.get("text", "")])
    elif kind == "activity":
        key.append(ev["seq"])
    state["index"]["|".join(map(str, key))] = dict(ev)
    state["covered_seq"] = ev["seq"]
    if kind in ("run_start", "node_done", "stage_done", "hitl_interrupt", "run_done", "run_error") or (
        kind != "ticker" and ev["seq"] % 64 == 0
    ):
        persist(job)
        if kind == "run_start":
            job.workspace.write_json(ACTIVE, {"scope": state["scope"], "run_id": job._run_id})


def persist(job, *, revision=False):
    state = getattr(job, "_stage_progress", {}) or {}
    if not job._run_id:
        job.workspace.write_json(ACTIVE, {})
        return ""
    if state.get("run_id") != job._run_id:
        return ""
    if revision and job.pipe and not (job._running and job.status == "running"):
        from ..tools.excel_export import workbook_revision
        state["data_version"] = workbook_revision(job.pipe.store, job.pipe.workbook_checks or [])
    state["saved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return job.workspace.write_json(_uri(job._run_id), state)


def payload(job):
    state = getattr(job, "_stage_progress", {}) or {}
    if not job._run_id or state.get("run_id") != job._run_id:
        return {}
    return {**{k: state[k] for k in ("run_id", "covered_seq", "data_version", "saved_at", "history")},
            "events": sorted(state["index"].values(), key=lambda e: e["seq"])}


def restore(job, trace):
    active = job.workspace.read_json(ACTIVE, {}) or {}
    run_id = active.get("run_id") if active.get("scope") == _scope(job) else trace.get("run_id")
    if not run_id:
        return trace
    state = job.workspace.read_json(_uri(run_id), {}) or {}
    if state.get("scope") != _scope(job) or state.get("run_id") != run_id or not state.get("index"):
        return trace
    events = sorted(state["index"].values(), key=lambda e: e["seq"])
    job._stage_progress = state
    if run_id == trace.get("run_id") and state["covered_seq"] <= trace.get("last_seq", 0):
        return trace
    # 崩溃时 job.json 可能仍指向上轮；仅恢复本目录的最后检查点，不伪造完成或继续执行。
    last = events[-1]
    job.status = ("paused_hitl" if last["kind"] == "hitl_interrupt" or last.get("harness_status") == "paused_hitl"
                  else "ready" if last["kind"] == "run_done" else "error")
    if job.status == "error":
        job.error = last.get("error") or "上次提资中断，已恢复最后保存的阶段结果，请核对后重跑。"
    return {"run_id": run_id, "last_seq": state["covered_seq"], "steps_plan": events[0].get("steps_plan", []),
            "elapsed_ms": last.get("elapsed_ms", 0), "events": [e for e in events if e["kind"] != "ticker"][-180:]}
