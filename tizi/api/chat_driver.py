# -*- coding: utf-8 -*-
"""图纸识别与提资对话驱动中枢（中间栏选择工作空间 + 对话指令驱动 + 过程实况反馈）。"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from ..harness.store import save_store_to_workspace
from ..relation.merge import merge_haul_into_store, reconcile_towers
from ..relation.workflow import active_scope, start_j4
from ..template_writer import _infer_project_group_key
from ..tools.excel_export import DRAFT_FILE, FORMAL_FILES, is_workspace_export_name
from .chat_plan import plan_chat
from .routes import list_registered_tools


def _count_project_segments(summary: dict[str, Any] | None, job: Any = None) -> int:
    wb = (summary or {}).get("workbook_summary") or {}
    if wb.get("segments") is not None:
        return max(0, int(wb.get("segments") or 0))
    pipe = getattr(job, "pipe", None) if job is not None else None
    store = getattr(pipe, "store", None) if pipe is not None else None
    if store is None:
        return 0
    basic_rows = (store.get_sheet("基本信息") or {}).get("rows") or []
    if not basic_rows:
        return 0
    proj_names = {
        str(r.get("sub_project") or (r.get("out") or {}).get("单项工程名称") or "").strip()
        for r in basic_rows
        if str(r.get("sub_project") or (r.get("out") or {}).get("单项工程名称") or "").strip()
    }
    uniform_proj = len(proj_names) <= 1
    return len({_infer_project_group_key(r, i, uniform_proj) for i, r in enumerate(basic_rows)})


def format_start_milestone(model_hint: str) -> str:
    hint = " ".join(str(model_hint or "本地规则引擎").split())
    return f"已启动施工图提资分析（{hint}）。"


def format_done_milestone(summary: dict[str, Any] | None, job: Any = None) -> str:
    wb = (summary or {}).get("workbook_summary") or {}
    towers = int(wb.get("towers") or 0)
    sheets_ready = int(wb.get("sheets_ready") or 0)
    sheets_total = int(wb.get("sheets_total") or 9)
    core_ready = (
        int(wb.get("core_sheets_ready"))
        if wb.get("core_sheets_ready") is not None
        else min(sheets_ready, 4)
    )
    segs = _count_project_segments(summary, job=job)
    parts: list[str] = []
    if segs > 0:
        parts.append(f"{segs} 个单项工程")
    parts.append(f"{towers} 基杆塔")
    parts.append(f"{core_ready} 张核心交付表就绪（共解析 {sheets_ready}/{sheets_total} 表）")
    return f"施工图提取完成：{' · '.join(parts)}，请在下方交付卡查看对账与签发。"


def format_proposal_apply_milestone(
    applied: int,
    rule_summary: str = "",
    chk_delta: list[dict[str, Any]] | None = None,
    promoted: bool = False,
) -> str:
    n = int(applied or 0)
    delta_parts: list[str] = []
    for d in (chk_delta or [])[:3]:
        if not isinstance(d, dict):
            continue
        code = str(d.get("code") or d.get("name") or "").strip()
        before = str(d.get("before") or "").strip()
        after = str(d.get("after") or "").strip()
        if code and (before or after):
            delta_parts.append(f"{code}: {before} → {after}")
    promo = "，已记住规则" if promoted else ""
    if delta_parts:
        return f"AI 已按规则写入 {n} 个单元格（{'；'.join(delta_parts)}）{promo}。"
    clean_rule = " ".join(str(rule_summary or "").split())[:80]
    if clean_rule:
        return f"AI 已按规则写入 {n} 个单元格（{clean_rule}）{promo}。"
    return f"AI 已按规则写入 {n} 个单元格{promo}。"


def format_signoff_milestone(
    exports: list[dict[str, Any]] | None = None,
    signoff_note: str = "",
    draft: bool = False,
    promote_memory: bool = False,
) -> str:
    if draft:
        return "已生成工作草稿，当前复核进度已保留，请在下方交付卡下载。"
    clean_note = " ".join(str(signoff_note or "").split())[:120]
    details: list[str] = []
    if clean_note:
        details.append(f"附说明：{clean_note}")
    if promote_memory:
        details.append("已记住核对规则")
    suffix = f"（{'；'.join(details)}）" if details else ""
    return f"已签发正式提资单{suffix}，请在下方交付卡下载标准版与复核版。"


def _downloads(result, draft=False):
    if draft:
        return [{"kind": "download", "file": item["name"], "label": item.get("display_name") or item["name"]}
                for item in (result.get("exports") or []) if item.get("name") == DRAFT_FILE]
    return [
        {"kind": "download", "file": item["name"], "label": item.get("display_name") or item["name"]}
        for item in (result.get("exports") or [])
        if item.get("name") and item.get("name") != DRAFT_FILE and is_workspace_export_name(item["name"])
    ]


def _j4_download(result):
    return [{"kind": "relation_download", "run_id": result["run_id"], "label": "下载人力运距提资草稿"}]


_OUTCOME = {"filled": "已填入待核", "agree": "与原抽取一致", "conflict": "与原抽取冲突，待裁决",
            "no_basic_rows": "《基本信息》无线路段行，未写入"}
_FIELD_LABEL = {"basic.human_haul_km": "人力运距", "basic.vehicle_haul_km": "汽车运距"}


def _relation_merge_message(result, report, towers=None):
    parts = []
    for attribute, label in _FIELD_LABEL.items():
        item = report.get(attribute)
        if item is None:
            continue
        if item["status"] in _OUTCOME:
            parts.append(f"{label} {item['value']:g} km（{item['role']}，{_OUTCOME[item['status']]}）")
        else:
            parts.append(f"{label}未取得经核验的证据（{item['status']}），保留原抽取结果")
    text = f"已按发布关系第 {result['relation_revision']} 版复核《基本信息》运距：" + "；".join(parts) + "。"
    if towers:
        text += (f"\n杆塔号与型号对账：一致 {towers['matched']} 基，型号冲突 {towers['model_conflict_count']} 基，"
                 f"仅电气塔位表有 {towers['only_relation_count']} 基，仅主流程有 {towers['only_main_count']} 基，"
                 f"塔号重复无法对应 {towers['ambiguous_count']} 基，关系侧待核 {towers['unresolved']} 基。")
        if towers["model_conflict"]:
            text += "型号冲突塔号：" + "、".join(towers["model_conflict"]) + "，请在审核中裁决。"
    return text


def _try_answer_with_domain_mcp_and_skills(raw: str, ui_context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """提资对话框内离线/在线直连只读 powercosting-domain-mcp（13 工具）与 12 套 SKILL.md 领域技能包。"""
    text = str(raw or "").strip()
    if not text:
        return None
    low = text.lower()
    active_sheet = str((ui_context or {}).get("active_sheet") or "")

    try:
        from ..mcp import get_mcp_bridge
        bridge = get_mcp_bridge()
    except Exception:  # noqa: BLE001
        bridge = None

    try:
        from ..skills.loader import build_skill_context_for_prompt, get_skill_catalog
        catalog = get_skill_catalog()
    except Exception:  # noqa: BLE001
        catalog = None
        build_skill_context_for_prompt = None

    # 1) 查询已挂载的领域技能包 / MCP 工具列表
    if any(k in low for k in ("领域技能", "skill.md", "mcp工具", "mcp 工具", "mcp服务", "mcp 服务", "有哪些技能", "可用技能")):
        t_q = time.perf_counter()
        lines: list[str] = []
        trace: list[dict[str, Any]] = []
        if bridge is not None:
            srvs = bridge.list_servers()
            mcp_tools = bridge.list_tools()
            lines.append(f"当前已挂载 MCP 服务 {len(srvs)} 个 · 可用只读工具 {len(mcp_tools)} 个：")
            for s in srvs:
                lines.append(f"• {s.get('display_name') or s.get('id')}（{'已启用' if s.get('enabled') else '已停用'} · 熔断 {s.get('circuit_state', 'CLOSED')} · {s.get('tool_count', 0)} 工具）")
            trace.append({
                "category": "mcp",
                "title": "巡检已挂载 MCP 服务与工具目录",
                "target": "list_servers / list_tools",
                "server": "McpBridgeManager",
                "status": "done",
                "duration_ms": max(1, int((time.perf_counter() - t_q) * 1000)),
                "summary": f"已发现 {len(srvs)} 个服务 · {len(mcp_tools)} 个只读工具",
                "source": "tizi/mcp/bridge.py",
            })
        if catalog is not None:
            sks = catalog.list_skills()
            lines.append(f"\n电力造价领域技能包（SKILL.md，共 {len(sks)} 套，按需渐进式加载）：")
            for sk in sks:
                lines.append(f"• {sk.name}（`{sk.id}` · Stage 1 估计 {sk.summary_tokens} Tokens）：{sk.description}")
            trace.append({
                "category": "skill",
                "title": "扫描领域技能目录（Stage 1）",
                "target": f"{len(sks)} 套 SKILL.md",
                "server": "agentskills.io 加载器",
                "status": "done",
                "duration_ms": max(1, int((time.perf_counter() - t_q) * 1000)),
                "summary": "、".join(sk.name for sk in sks),
                "source": "tizi/defaults/skills/",
            })
        if lines:
            return {"intent": "domain_mcp_catalog", "answer": "\n".join(lines), "used_mcp": ["list_servers"], "used_skills": [], "trace": trace}

    scope = ui_context or {}
    region = str(scope.get("region") or scope.get("province") or "")
    stage = str(scope.get("design_stage") or "")
    trace = []
    called, selected = [], []

    def answer(intent, message):
        return {"intent": "domain_mcp_" + intent, "answer": message,
                "used_mcp": called, "used_skills": selected, "trace": trace}

    def lookup(name, args):
        start = time.perf_counter()
        payload = {}
        if bridge is not None:
            called.append(name)
            try:
                res = bridge.call_tool("mcp__powercosting_domain__" + name, args, offline_mode=True)
                if res.ok and isinstance(res.data, dict):
                    payload = res.data
            except Exception:
                pass
        prov = payload.get("provenance") or {}
        trace.append({
            "category": "mcp", "title": ("调用 MCP · " if bridge else "未调用 · ") + name,
            "server": "powercosting-domain-mcp", "target": name,
            "duration_ms": round((time.perf_counter() - start) * 1000, 2),
            "status": "done" if payload.get("found") else "blocked",
            "summary": payload.get("reason") or ("仅供参考" if payload.get("found") else "未命中" if payload else "依据未取得"),
            "source": prov.get("source") or prov.get("file") or prov.get("library"),
            "version": prov.get("version"), "args": args, "destination": "reference_only",
            "result": payload.get("steps") or payload.get("matched") or payload.get("found"),
        })
        return payload

    def select_skill(code=""):
        if not build_skill_context_for_prompt:
            return
        start = time.perf_counter()
        ctx = build_skill_context_for_prompt(text, sheet_name=active_sheet, chk_codes=[code] if code else [],
                                             region=region, design_stage=stage, max_active_skills=1)
        for item in ctx["matched_skills"]:
            selected.append(item["id"])
            trace.append({"category": "skill", "phase": "selected", "target": item["id"], "status": "done",
                          "title": "读取复核规程 · " + item["name"], "version": item["version"],
                          "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                          "summary": "已读取技能，仅作复核参考", "body_sha256": item["body_sha256"]})

    unavailable = "依据未取得，请检查领域工具是否启用。"
    m_chk = re.search(r"(?<![a-z0-9])CHK[-_ ]?(\d{1,2})(?!\d)", text, re.I)
    if m_chk:
        code = f"CHK-{int(m_chk[1]):02d}"
        data = lookup("aux_rules_get", {"chk_code": code})
        rule = data.get("rules") or {}
        lines = [f"【{code} · {rule.get('name', '校验说明')}】",
                 f"规则说明：{rule.get('rule') or unavailable}", f"出处：{rule.get('source') or '未取得'}"]
        records = [c for c in scope.get("workbook_checks") or [] if c.get("code") == code]
        if not records:
            lines.append("本项目尚无该项运行记录，仅提供规则说明。")
        for check in records:
            lines.append(_check_summary(check))
        select_skill(code)
        if selected:
            lines.append(f"复核规程：{selected[0]}")
        return answer("chk", "\n".join(lines))

    tax = r"不含税|除税|未税|含税"
    direction = re.split(r"(?:换算为?|转换为?|转为?|算成?|→|->)", text, maxsplit=1)
    if len(direction) == 2 and re.search(tax, text) and re.search(r"\d", text):
        source, target = direction
        src = re.search(tax, source)
        dst = re.search(tax, target)
        rate = re.search(r"(\d+(?:\.\d+)?)\s*[%％]|税率\s*[:：为]?\s*(\d+(?:\.\d+)?)", text)
        clean = source.replace(rate[0], "") if rate else source
        value = re.search(r"(?:不含税|除税|未税|含税)(?:单价|价)?\s*[为:：]?\s*(\d+(?:\.\d+)?)", clean)
        value = value or re.search(r"(\d+(?:\.\d+)?)\s*元", clean)
        if not (src and dst and value):
            return answer("tax", "请提供原单价、源税口径和目标税口径。")
        unit_re = r"元\s*[/／]\s*([a-zA-Z0-9³²]+|千克|公斤|千米|立方米|平方米|吨|米|件|套|个|项)"
        unit = re.search(unit_re, source)
        to_unit = re.search(unit_re, target)
        if to_unit and not unit:
            return answer("tax", "缺少原单价单位，不能换算。")
        entry = {"tax": src[0], "price": float(value[1]), "unit": unit[1] if unit else "原单位"}
        if rate:
            entry["tax_rate"] = rate[1] + "%" if rate[1] else rate[2]
        data = lookup("price_calc_comparable", {"entry": entry, "cost_unit": to_unit[1] if to_unit else entry["unit"],
                                                 "cost_tax": dst[0]})
        if not data.get("ok"):
            return answer("tax", "【税口径防混算拦截】" + (data.get("reason") or unavailable))
        return answer("tax", f"换算结果：{data['comparable_price']} 元/{data['cost_unit']}（{data['cost_tax']}）\n{data['steps']}")

    query = re.search(r"查?定额基价|查定额|定额单价|典型材料价格|施工损耗率?|损耗率", text)
    if query:
        loss = "损耗" in query[0]
        kw = (text[:query.start()] + " " + text[query.end():]).strip(" ：:，,？?")
        edition = re.search(r"(20\d{2})\s*年?版?", kw)
        args = {k: scope[k] for k in ("edition", "library_id", "region") if scope.get(k)}
        if edition:
            args["edition"] = edition[1]
            kw = kw.replace(edition[0], "")
        if loss:
            book = re.search("架空线路|电缆线路|电气", kw)
            if book:
                args["book"] = book[0]
                kw = kw.replace(book[0], "")
        kw = re.sub(r"^(请问|查询|请查|查一下|查)|(?:的\s*)?(?:是多少|为多少|多少)$|的$", "", kw.strip()).strip(" ：:，,？?")
        if not kw or "混合" in args.values():
            return answer("loss" if loss else "quota", "请明确单项工程、定额版本及材料名称或规格。")
        args["material_type" if loss else "keyword"] = kw
        data = lookup("quota_lookup_loss_rate" if loss else "quota_lookup_base_price", args)
        lines = [f"【{'定额施工损耗率' if loss else '定额基价查询'}】「{kw}」"]
        for row in (data.get("items") or [])[:5]:
            value = f"{row['book']} {row['category']} {row['range_pct']}%" if loss else (
                f"{row['code']} {row['name']} {row['price']} 元/{row['unit']}")
            lines.append(f"• {row['edition']} 版 · 库 {row['library_id']} · {value}（{row['source']}）")
        if len(lines) == 1:
            lines.append("无匹配记录，未取得依据。" if data else unavailable)
        elif data.get("requires_confirmation"):
            lines.append(f"共 {data['matched']} 条候选，请核对版次和适用范围，未写入表格。")
        return answer("loss" if loss else "quota", "\n".join(lines))

    if any(k in text for k in ("征地清理费", "云南2021", "云南 2021", "永久占地", "临时占地", "10类土质", "十类土质")):
        if region and region not in ("云南省", "云南"):
            return answer("yn2021", "当前项目地区不适用或不唯一，未套用云南规定。")
        if not region and "云南" not in text:
            return answer("yn2021", "请明确项目地区和设计阶段。")
        data = lookup("aux_rules_get", {"section": "yunnan_2021"})
        if not data.get("rules"):
            return answer("yn2021", unavailable)
        select_skill()
        msg = f"云南 2021 征地清理费规则（{data['provenance']['file']}，版本 {data['version']}），仅供参考。"
        if selected and selected[0] == "yunnan-land-acquisition-2021":
            msg += "施工图预算按表 7.1 逐基计算永久占地，缺根开或基础主柱宽度应留空待核，多类附着物分摊面积，不得重复计亩。"
        return answer("yn2021", msg)

    query = re.search(r"算单重|查单重|线密度|理论重量|单重", text)
    if query:
        kw = (text[:query.start()] + " " + text[query.end():]).strip(" ：:，,？?")
        amount = re.search(r"(?<![\d./-])(\d+(?:\.\d+)?)\s*(km|kg|m|t|千米|米|吨|千克|件|套|个)(?![a-zA-Z])", kw, re.I)
        args = {}
        if amount:
            args.update(qty=float(amount[1]), unit=amount[2])
            kw = kw.replace(amount[0], "").strip()
        if not kw:
            return answer("weight", "请补充材料名称和规格。")
        parts = kw.split(maxsplit=1)
        args.update(name=parts[0], spec=parts[-1])
        data = lookup("kg_calc_unit_weight", args)
        if not data:
            return answer("weight", unavailable)
        lines = list(data.get("steps") or [])
        if data.get("reason"):
            lines.append(data["reason"])
        return answer("weight", "\n".join(lines) or "单重依据未取得。")
    return None


def _check_summary(check):
    kind = check.get("kind")
    if kind in ("incomplete", "missing_baseline", "skipped_manual_lib") or "ok" not in check:
        status = "未完整核验"
    elif check["ok"]:
        status = "通过"
    elif check.get("required_for_export"):
        status = "阻断导出（适用导出范围内）"
    else:
        status = "告警提示"
    parts = [f"本次校验：{status}"]
    for key, label in (("actual", "观测值"), ("expect", "基准"), ("diff", "差异"), ("tolerance", "阈值"),
                       ("rule_version", "规则版本"), ("thresholds", "分项阈值"), ("affected_rows", "受影响行"), ("note", "说明")):
        if check.get(key) is not None:
            parts.append(f"{label} {check[key]}")
    return " · ".join(parts)


def _context(job, ui_context):
    pipe = getattr(job, "pipe", None)
    store = getattr(pipe, "store", None)
    summaries = store.sheet_summaries() if store else []
    scope = active_scope(job)
    return {
        "has_folder": bool(job.folder), "running": bool(getattr(job, "running", False)),
        "status": getattr(job, "status", "idle"),
        "has_results": any(item.get("rows", 0) for item in summaries),
        "sheets": [{"sheet": item.get("name"), "rows": item.get("rows", 0)} for item in summaries],
        "active_sheet": str((ui_context or {}).get("active_sheet") or "")[:60],
        "j4_mode": bool(scope),
    }


def handle_tizi_chat(
    job: Any,
    text: str,
    *,
    message_cb: Callable[..., None],
    persist_cb: Callable[[], None],
    sync_state_cb: Callable[[Any], None],
    ui_context: dict[str, Any] | None = None,
    model: Callable | None = None,
    recent=(),
    folder_job_cb: Callable[[str], Any] | None = None,
    require_model: bool = False,
) -> dict[str, Any]:
    """解析用户在中间栏发送的自然语言提资指令并驱动 TiziJob / LangGraph Harness 执行。"""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("请输入指令或问题")

    context = _context(job, ui_context)
    plan = plan_chat(raw, context, recent, model)
    action = plan.action
    if action == "bind_folder" and folder_job_cb and os.path.isdir(plan.folder) and not context["running"]:
        job = folder_job_cb(plan.folder)
    message_cb(raw, "user")

    if action in {"choose_folder", "bind_folder", "start", "edit", "revert", "approve", "export_formal",
                  "export_draft"} and context["running"]:
        msg = "图纸提资仍在执行，当前可以查看进度。任务完成后可从对话继续操作。"
        message_cb(msg)
        persist_cb()
        return {"ok": False, "intent": "busy", "message": msg}

    if action == "choose_folder" or (action == "start" and not os.path.isdir(job.folder or "")):
        auto_start = action == "start" or plan.start_after_folder
        msg = "请在工作空间选择器中选定施工图目录，也可以在对话中发送「打开图纸目录」及完整路径。"
        message_cb(msg, tizi_actions=[{"kind": "choose_folder", "start_after_folder": auto_start}])
        persist_cb()
        return {"ok": True, "intent": "choose_folder", "start_after_folder": auto_start, "planned_by": plan.source}

    if action == "bind_folder":
        if not os.path.isdir(plan.folder):
            msg = "找不到这个施工图目录，请检查路径或使用工作空间选择器。"
            message_cb(msg, tizi_actions=[{"kind": "choose_folder", "start_after_folder": plan.start_after_folder}])
            persist_cb()
            return {"ok": False, "intent": "need_folder", "message": msg}
        summary = job.open_folder(plan.folder)
        sync_state_cb(summary)
        pdf_cnt = sum(1 for _ in Path(plan.folder).rglob("*.pdf"))
        message_cb(
            f"已绑定施工图工作空间「{Path(plan.folder).name}」，发现 {pdf_cnt} 份 PDF。"
            + ("正在按你的指令启动提资。" if plan.start_after_folder else "可以继续发送「开始提资」。")
        )
        if not plan.start_after_folder:
            persist_cb()
            return {"ok": True, "intent": "bind_folder", "tizi": summary, "planned_by": plan.source}
        action = "start"

    if action == "relations":
        message_cb("已打开提资关系面板。", tizi_actions=[{"kind": "relations"}])
        persist_cb()
        return {"ok": True, "intent": "relations", "planned_by": plan.source}

    if action == "start":
        gw_check = None
        if hasattr(job, "model_gateway") and callable(job.model_gateway):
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
            require_model
            and llm_mode != "deterministic_only"
            and gw_check is not None
            and not (gw_check.text_configured or gw_check.configured)
        ):
            msg = "尚未在对话框中配置在线模型密钥，无法启动智能体提资。请点击下方「配置对话模型」（或输入框右下角模型菜单中的「⋯」）填写 API Key 并保存，完成后再次发送「开始提资」。"
            message_cb(msg, tizi_actions=[{"kind": "open_model_settings"}])
            persist_cb()
            return {"ok": False, "intent": "need_model", "message": msg, "planned_by": plan.source}

        # 关系取数与全工作簿提资并行：关系结果并入主流程的《基本信息》，不再替代九表提资。
        scope = active_scope(job)
        relation_result = None
        if scope:
            try:
                relation_result = start_j4(job, scope)
            except (OSError, ValueError) as exc:
                message_cb(f"按关系取运距未执行：{exc}。继续执行常规提资。")

        def _on_done(summary, err_msg):
            if relation_result is not None and not err_msg:
                try:
                    report = merge_haul_into_store(job.pipe.store, relation_result)
                    towers = reconcile_towers(job.pipe.store, relation_result)
                    job.pipe.recompute_workbook_checks()
                    if getattr(job, "workspace", None) is not None and hasattr(job.pipe.store, "to_dict"):
                        save_store_to_workspace(job.pipe.store, job.workspace)
                    if hasattr(job, "_save") and callable(job._save):
                        job._save()
                    summary = job.summary_state()
                    message_cb(_relation_merge_message(relation_result, report, towers),
                               tizi_actions=_j4_download(relation_result))
                except Exception as exc:  # noqa: BLE001 关系并入失败不得影响常规提资结果
                    message_cb(f"关系取数结果未能并入基本信息：{exc}")
            sync_state_cb(summary)
            if err_msg:
                message_cb(f"提资任务执行异常：{err_msg}")
                persist_cb()
                return
            done_trace: list[dict[str, Any]] = []
            try:
                for ev in (getattr(job, "stream_events", None) or []):
                    if isinstance(ev, dict) and ev.get("kind") == "activity":
                        done_trace.append({
                            "category": ev.get("category") or "engine",
                            "title": ev.get("title") or "",
                            "target": ev.get("target") or "",
                            "server": ev.get("server") or "",
                            "status": ev.get("status") or "done",
                            "duration_ms": int(ev.get("duration_ms") or 0),
                            "summary": ev.get("summary") or "",
                            "result": ev.get("result") or "",
                            "source": ev.get("source") or "",
                        })
            except Exception:  # noqa: BLE001
                done_trace = []
            if done_trace:
                message_cb(format_done_milestone(summary, job=job), tizi_trace=done_trace[-16:])
            else:
                message_cb(format_done_milestone(summary, job=job))
            persist_cb()

        res = job.run_harness_graph(hitl_required=True, async_run=True, on_complete=_on_done)
        sync_state_cb(job.summary_state())
        model_hint = "本地规则引擎"
        if hasattr(job, "model_gateway") and callable(job.model_gateway):
            try:
                gw = job.model_gateway()
                if gw.text_configured:
                    lbl = getattr(gw, "llm_label", "") or gw.llm_model
                    model_hint = f"当前对话模型：{lbl}" + (f" · 视觉模型：{gw.model}" if gw.configured else "")
                elif gw.configured:
                    model_hint = f"视觉模型：{gw.model}"
                else:
                    model_hint = "本地确定性 + 离线 OCR"
            except Exception:  # noqa: BLE001
                pass
        start_trace: list[dict[str, Any]] = []
        try:
            from ..ocr_structured import get_ocr_engines_status
            eng_st = get_ocr_engines_status()
            active_eng = str(eng_st.get("active_engine") or "pdf_vector_grid")
            start_trace.append({
                "category": "engine",
                "title": "四层文档与图纸解析引擎就绪",
                "target": active_eng,
                "server": "StructuredOcrRouter",
                "status": "done",
                    "summary": f"主引擎 {active_eng} · 扫描/转曲页自动分级路由",
                "source": "tizi/ocr_structured.py",
            })
        except Exception:  # noqa: BLE001
            pass
        try:
            from ..mcp import get_mcp_bridge
            bridge = get_mcp_bridge()
            srvs = [s for s in bridge.list_servers() if s.get("enabled")]
            t_cnt = len(bridge.list_tools())
            if srvs:
                start_trace.append({
                    "category": "mcp",
                    "title": "已挂载电力造价只读 MCP 服务",
                    "target": "powercosting-domain-mcp",
                    "server": "McpBridgeManager",
                    "status": "done",
                    "version": sm.get("version"),
                    "summary": f"{len(srvs)} 个服务 · {t_cnt} 个只读工具就绪（离线安全）",
                    "source": "tizi/mcp/bridge.py",
                })
        except Exception:  # noqa: BLE001
            pass
        try:
            from ..skills.loader import get_skill_catalog
            sks = get_skill_catalog().list_skills()
            if sks:
                start_trace.append({
                    "category": "skill",
                    "title": "已加载电力造价领域技能包（Stage 1）",
                    "target": f"{len(sks)} 套 SKILL.md",
                    "server": "agentskills.io 加载器",
                    "status": "done",
                    "version": sm.get("version"),
                    "summary": "、".join(s.name for s in sks),
                    "source": "tizi/defaults/skills/",
                })
        except Exception:  # noqa: BLE001
            pass
        if start_trace:
            message_cb(format_start_milestone(model_hint), tizi_trace=start_trace)
        else:
            message_cb(format_start_milestone(model_hint))
        persist_cb()
        return {"ok": True, "intent": "start_harness", "stream": True, "planned_by": plan.source, **res}

    if action in {"export_draft", "export_formal", "approve"}:
        if not job.pipe or not (job.pipe.store.get_sheet("杆塔明细表") or {}).get("rows"):
            msg = "当前还没有可导出的解析结果，请先发送「开始提资」。"
            message_cb(msg)
            persist_cb()
            return {"ok": False, "intent": "no_data", "message": msg}

        if action == "export_draft":
            result = job.export_files(mode="draft")
            sync_state_cb(job.summary_state())
            message_cb(format_signoff_milestone(draft=True), tizi_actions=_downloads(result, draft=True))
            persist_cb()
            return {"intent": "export_draft", "planned_by": plan.source, **result}

        approval = action == "approve"
        if job.status == "paused_hitl":
            if not approval:
                msg = "请在审核卡片确认，或发送「审批放行」明确批准当前工作簿。"
                message_cb(msg)
                persist_cb()
                return {"ok": False, "intent": "need_approval", "message": msg}
            decisions = []
            if "全部p1" in raw.lower():
                queue = job.get_review_queue().get("review_queue") or {}
                for it in queue.get("items") or []:
                    if it.get("priority") == "P1":
                        decisions.append({"sheet": it["sheet"], "row_idx": it.get("row_idx"),
                                          "col_key": it["col_key"], "action": "confirm"})
            r = job.resume_hitl(
                decisions=decisions,
                approve_export=True,
                promote_memory=False,
                allow_draft_skip=False,
                split_by_project=True,
                include_aux_sheets=True,
            )
            sync_state_cb(r.get("state"))
            g_st = (r.get("graph") or {}).get("status")
            if g_st == "paused_hitl":
                gate = (job.get_review_queue().get("export_gate") or {})
                msg = f"暂未签发：{gate.get('message') or '仍存在未处理项'}，请先在下方交付卡或右表核对处理。"
            else:
                msg = format_signoff_milestone(
                    exports=r.get("exports"),
                    signoff_note=r.get("signoff_note") or "",
                    draft=bool(r.get("draft")),
                )
            message_cb(msg, tizi_actions=_downloads(r) if g_st != "paused_hitl" else [])
            persist_cb()
            return {"ok": True, "intent": "resume_hitl", "planned_by": plan.source, **r}

        res_exp = job.export_files(
            mode="formal",
            approve=approval,
            split_by_project=True,
            include_aux_sheets=True,
        )
        sync_state_cb(job.summary_state())
        message_cb(
            format_signoff_milestone(
                exports=res_exp.get("exports"),
                signoff_note=res_exp.get("signoff_note") or "",
            ),
            tizi_actions=_downloads(res_exp),
        )
        persist_cb()
        return {"ok": True, "intent": "export", "planned_by": plan.source, **res_exp}

    # 4) 撤销最近一批 AI 对话修改
    if action == "revert":
        try:
            rv = job.revert_ai_batch()
            sync_state_cb(rv.get("state"))
            message_cb(f"已整批回滚 {rv.get('reverted', 0)} 个单元格（原规则：{rv.get('rule_summary') or 'AI修改'}），并已同步重算交叉校验。")
            persist_cb()
            return {"ok": True, "intent": "revert_ai_batch", **rv}
        except Exception as exc:  # noqa: BLE001
            message_cb(f"无法撤销：{exc}")
            persist_cb()
            return {"ok": False, "intent": "revert_ai_batch", "message": str(exc)}

    # 5) AI 对话驱动按规则修改 / 定向重提取单元格、行、列（仅生成预览提案，需人工确认后落表）
    if action == "edit":
        if not context["has_results"]:
            message_cb("请先运行提资，生成工作簿结果后再按字段调整。")
            persist_cb()
            return {"ok": False, "intent": "no_data"}
        try:
            plan_out = job.plan_chat_table_edit(raw, ui_context=ui_context)
        except Exception as exc:  # noqa: BLE001
            message_cb(f"生成修改/提取提案失败：{exc}")
            persist_cb()
            return {"ok": False, "intent": "table_edit_error", "message": str(exc)}

        if not plan_out.get("ok"):
            msg = f"未能生成提案：{plan_out.get('error') or '请换一种表述再试'}"
            message_cb(msg)
            persist_cb()
            return {"ok": False, "intent": "table_edit_error", "message": msg}

        if plan_out.get("need_clarify"):
            q = plan_out.get("clarify_question") or "请指明需要修改或提取的工作表、列名及具体规则。"
            message_cb(q)
            persist_cb()
            return {"ok": True, "intent": "table_edit_clarify", "clarify_question": q}

        prop = plan_out.get("proposal") or {}
        st = prop.get("stats") or {}
        n_chg = int(st.get("proposed_changes") or 0)
        n_sel = int(st.get("selected_count") or 0)
        n_skip = int(st.get("skipped_manual") or 0)
        n_rej = int(st.get("rejected_guardrail") or 0)
        lines = [f"已按规则生成修改预览（尚未写库）：{prop.get('rule_summary') or ''}"]
        if n_chg == 0:
            extra = f"（{prop['extra_note']}）" if prop.get("extra_note") else ""
            skip_tip = f"，另有 {n_skip} 格因人工已修订而跳过" if n_skip else ""
            lines.append(f"本次试算未产生需要变更的单元格{skip_tip}{extra}。")
            job.discard_pending_proposal(proposal_id=prop.get("proposal_id") or "")
        else:
            meta_parts = [f"预计变更 {n_chg} 格（默认勾选 {n_sel} 格）"]
            if n_skip:
                meta_parts.append(f"跳过人工保护 {n_skip} 格")
            if n_rej:
                meta_parts.append(f"护栏拦截 {n_rej} 格")
            lines.append(" · ".join(meta_parts) + "。请在下方「AI 修改/提取确认卡」中核对 Diff 并点击确认写入。")
            for d in (prop.get("chk_delta") or [])[:3]:
                lines.append(f"• 校验预演：{d.get('code')} {d.get('name')}：{d.get('before')} → {d.get('after')}")
        edit_trace: list[dict[str, Any]] = []
        for review in prop.get("weight_reviews") or []:
            reason = review.get("reason")
            summary = reason or f"设计用量复算参考 {review.get('reference_total_kg')} kg，仅供复核"
            edit_trace.append({"category": "mcp", "title": "单重复核", "target": "kg_calc_unit_weight",
                               "phase": "called" if review.get("called") else "skipped",
                               "status": "blocked" if reason else "done", "summary": summary,
                               "result": review})
        for sm in (prop.get("used_skills") or []):
            if isinstance(sm, dict):
                edit_trace.append({
                    "category": "skill",
                    "title": f"注入领域技能 SOP · {sm.get('name') or sm.get('id')}",
                    "target": str(sm.get("id") or ""),
                    "server": "SKILL.md (Stage 2)",
                    "status": "done",
                    "version": sm.get("version"),
                    "summary": f"已按目标表《{prop.get('sheet') or ''}》自动注入行业核改口径",
                    "source": f"tizi/defaults/skills/{sm.get('id')}/SKILL.md",
                })
        edit_trace.append({
            "category": "guardrail",
            "title": "院标母版公式与 195 禁区列安全校验",
            "target": "check_chat_edit_column_guard",
            "server": "tizi/tools/chat_table_edit.py",
            "status": "blocked" if n_rej else "done",
            "summary": (
                f"试算变更 {n_chg} 格 · 人工保护跳过 {n_skip} 格 · 护栏拦截 {n_rej} 格（等待人工确认）"
            ),
            "source": "tizi/template_writer.py",
        })
        message_cb("\n".join(lines), tizi_trace=edit_trace)
        persist_cb()
        return {"ok": True, "intent": "table_edit_proposal", "proposal": prop, "tizi_trace": edit_trace}

    # 6) 查询待复核 / 校验 / 缺口 / 检查点 / 工具清单
    if action == "status":
        st = job.status_payload()
        chks = st.get("workbook_checks") or []
        rev = job.get_review_queue()
        rq = rev.get("review_queue") or {}
        lines = [
            f"工作空间：{Path(job.folder).name if job.folder else '未绑定'} · 状态：{job.status} · 已注册工具 {len(list_registered_tools())} 个",
            f"待审队列：P0 阻断 {rq.get('p0_count', 0)} 项 / P1 视觉补全 {rq.get('p1_count', 0)} 项 / P2 缺源提示 {rq.get('p2_count', 0)} 项",
        ]
        if chks:
            lines.append("\n全工程交叉校验明细：")
            for c in chks:
                lines.append(f"• {c.get('code')} {c.get('name')} {_check_summary(c)}")
        diag = st.get("diagnosis") or {}
        if diag.get("overall_summary"):
            lines.append(f"\n大模型专家归因诊断：{diag['overall_summary']}")
            for d in (diag.get("diagnoses") or [])[:4]:
                lines.append(f"• [{d.get('chk_code') or 'CHK'} · {d.get('category') or ''}] {d.get('root_cause') or ''} → 建议：{d.get('suggested_action') or ''}")
        p0_p1 = [it for it in (rq.get("items") or []) if it.get("priority") in ("P0", "P1")][:6]
        if p0_p1:
            lines.append("\n重点待裁决条目（Top 6）：")
            for it in p0_p1:
                lines.append(f"• [{it['priority']}] 《{it['sheet']}》{it['entity_id']} · {it['col_key']} = {it.get('current_value')}（{it.get('reason', '')[:60]}）")
        message_cb("\n".join(lines))
        persist_cb()
        return {"ok": True, "intent": "query_status", "planned_by": plan.source}

    # 5) 领域 MCP 与 SKILL.md 智能问答（离线可用：CHK 释义、税口径防混算、定额/损耗、云南2021征地、单重、技能清单）
    from ..skills.loader import project_scope
    pipe = getattr(job, "pipe", None)
    domain_scope = {**(ui_context or {}), **project_scope(getattr(pipe, "store", None)),
                    "workbook_checks": getattr(pipe, "workbook_checks", [])}
    domain_hit = _try_answer_with_domain_mcp_and_skills(raw, ui_context=domain_scope)
    if domain_hit is not None:
        trace_list = list(domain_hit.get("trace") or [])
        if trace_list:
            message_cb(domain_hit["answer"], tizi_trace=trace_list)
        else:
            message_cb(domain_hit["answer"])
        persist_cb()
        return {
            "ok": True,
            "intent": domain_hit["intent"],
            "answer": domain_hit["answer"],
            "used_mcp": domain_hit.get("used_mcp") or [],
            "used_skills": domain_hit.get("used_skills") or [],
            "tizi_trace": trace_list,
            "planned_by": "domain_mcp_skills",
        }

    # 6) 通用引导回复
    if plan.answer:
        message_cb(plan.answer)
        persist_cb()
        return {"ok": True, "intent": "reply", "planned_by": plan.source}
    message_cb(
        "我是图纸识别与提资智能体，你可以直接用对话驱动全流程：\n"
        "• 选择下方「选择工作空间」后发送「开始提资」：自动运行四层解析路由（DXF/DWG 矢量直提 + PDF 坐标流 + 离线 OCR/红章去章 + <18px 双源互证）\n"
        "• 直接提问造价与校验规则：如「解释 CHK-12」「含税 5650 按 13% 算除税价」「查定额基价 工字钢」「查询可用技能与 MCP 工具」（自动调用 13 个只读领域 MCP 与 12 套 SKILL.md，离线可用）\n"
        "• 发送「把杆塔明细表缺全重的行按同塔型补齐」：AI 按领域 SOP 生成预览 Diff 卡（受母版公式禁区保护），确认后原子落表并支持整批撤销\n"
        "• 发送「有哪些待复核」/「确认全部P1并审批放行」：查看 CHK-01~17 校验并导出正式 Excel（标准版 + 复核版）及院标 Word 审计报告"
    )
    persist_cb()
    return {"ok": True, "intent": "help"}
