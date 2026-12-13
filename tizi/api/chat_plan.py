"""提资对话的本机命令和在线模型计划。模型动作由调用方按白名单执行。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable

_PATH = re.compile(r"""[“"']((?:[A-Za-z]:[\\/]|/)[^“”"'\r\n]+)[”"']|((?:[A-Za-z]:[\\/]|(?<![A-Za-z0-9:/])/(?!/))[^\r\n"'“”，。；;]+)""")
_APPROVE = re.compile(r"(?:请)?(?:确认(?:全部P1并)?审批放行|审批放行(?:并导出(?:正式版)?)?|确认(?:审核)?并(?:继续提资输出|导出(?:正式版)?))[。！!]?",
                      re.IGNORECASE)
_NEGATION = re.compile(r"不要|先别|暂不|不(?:用|必|想|需要|执行|放行)|别(?:选|切|做|提|导|撤|改)|取消|停止")
_INQUIRY = re.compile(r"^(?:请问|请说明|请解释|怎么|如何|怎样|为什么|何时|是否)|(?:是什么意思|怎么用|可以做什么|有哪些操作)[？?。]?$")
_SCOPED_EDIT = re.compile(r"^@|(?:把|将|给).{0,35}(?:当前格|当前列|这一格|这一列|整列)|(?:改为|改成|设为|填为)")
_EXTRACT_WORD = re.compile(r"提资|提取|识别|解析")

_EXACT = {
    "选择工作空间": "choose_folder", "选择图纸目录": "choose_folder", "选择目录": "choose_folder",
    "选择文件夹": "choose_folder", "换个目录": "choose_folder", "打开目录": "choose_folder",
    "开始提资": "start", "开始图纸提资": "start", "开始智能体提资": "start", "启动提资": "start",
    "重新提资": "start", "重新解析": "start", "开始解析": "start", "智能体提资": "start",
    "查看待复核": "status", "有哪些待复核": "status", "提资进度": "status", "查看校验结果": "status",
    "导出": "export_draft", "导出草稿": "export_draft", "导出提资单": "export_draft",
    "跳过p1导出草稿": "export_draft", "导出正式版": "export_formal", "下载正式版": "export_formal",
    "撤销刚才的修改": "revert", "撤销AI修改": "revert", "回滚刚才": "revert", "撤销上批": "revert",
    "确认全部P1": "status", "确认P1": "status",
    "查看提资关系": "relations", "打开提资关系": "relations",
}
_MODEL_INTENTS = {"choose_folder", "bind_folder", "start", "status", "export_draft", "export_formal",
                  "edit", "revert", "relations", "reply"}
_MUTATIONS = {"choose_folder", "bind_folder", "start", "export_draft", "export_formal", "edit", "revert"}

_SYSTEM = """
你负责理解图纸提资工作台的用户意图。只返回 JSON 对象，字段为 action、answer，可附 start_after_folder。
允许动作：
choose_folder 打开目录选择器；bind_folder 绑定用户本轮明确提供的本地目录；
start 按当前工作空间开始或重跑图纸提资；status 查看进度、校验、待复核；
export_draft 导出工作草稿；export_formal 请求已有审核授权的正式提资单；
relations 打开提资关系；edit 按用户要求生成指定字段的修改预览；revert 撤销最近一批 AI 修改；
reply 只回答问题、澄清需求或提示目前阶段可执行的下一步。
只有用户要求执行才返回操作。询问怎么做、转述、否定、讨论计划时用 reply 或 status。
用户只说“继续”时根据阶段和对话上下文判断；审批等待阶段需要提示明确审批，不能代替用户放行。
用户明确要求选目录后立即提资时，可在 choose_folder 或 bind_folder 返回 start_after_folder: true。
导出未指定版本时用 export_draft。若同时要求提资和导出，先返回 start，由用户在结果就绪后发出导出指令。
不输出路径、文件、网址或其他执行参数。回答只依据给出的状态，不声称动作已执行或编造提资数据。
""".strip()


@dataclass(frozen=True)
class ChatPlan:
    action: str
    source: str = "local"
    answer: str = ""
    folder: str = ""
    start_after_folder: bool = False


def user_folder(text):
    match = _PATH.search(text)
    if not match:
        return ""
    if match.group(1):
        return match.group(1).strip()
    return re.split(r"\s+(?:并|然后|之后)(?=.{0,10}(?:提资|识别|提取|解析))",
                    match.group(2).strip(), maxsplit=1)[0].strip()


def _redact(text):
    return _PATH.sub("[本地目录]", str(text or ""))[:1500]


def _local_plan(text, context):
    command = text.strip().strip("。！!？?")
    intent_text = _redact(command)
    if _APPROVE.fullmatch(text):
        return ChatPlan("approve")
    if _NEGATION.search(intent_text):
        return ChatPlan("reply", answer="已收到。当前操作保持原状态。")
    if _INQUIRY.search(intent_text):
        return ChatPlan("reply")
    if _SCOPED_EDIT.search(command):
        return ChatPlan("edit")
    if command in _EXACT:
        return ChatPlan(_EXACT[command])
    if _PATH.fullmatch(command):
        return ChatPlan("bind_folder", folder=user_folder(command))

    after_folder = bool(re.search(r"(?:并|然后|选好(?:后)?|选完(?:后)?|选择后|绑定后|之后).{0,10}(?:提资|识别|提取|解析)", command))
    if re.match(r"^(?:请|帮我|麻烦)?\s*(?:打开|读取|绑定|切换到?|选择|选一下|选个|选取|换个?|添加)", command):
        folder = user_folder(text)
        if folder:
            return ChatPlan("bind_folder", folder=folder, start_after_folder=after_folder)
        if re.search(r"(?:图纸|施工图|提资)?(?:目录|文件夹|工作空间)", command):
            return ChatPlan("choose_folder", start_after_folder=after_folder)
    if command in ("继续", "下一步"):
        if context["running"]:
            return ChatPlan("status")
        if context["status"] == "paused_hitl":
            return ChatPlan("status")
        if not context["has_folder"]:
            return ChatPlan("choose_folder")
        if not context["has_results"]:
            return ChatPlan("start")
        return ChatPlan("reply", answer="提资结果已就绪，可以查看待复核项，或发送「导出草稿」。")
    if re.match(r"^(?:(?:请|帮我|麻烦)\s*)?(?:开始|启动|重跑|重新)", command) and _EXTRACT_WORD.search(command):
        return ChatPlan("start")
    if re.match(r"^(?:(?:请|帮我|麻烦|把|将)\s*)?(?:导出|下载|生成)", command):
        return ChatPlan("export_formal" if "正式" in command else "export_draft")
    if re.search(r"待复核|进度|校验结果|校验偏差|提资状态|冲突情况", command):
        return ChatPlan("status")
    if re.search(r"补齐|补全|重提|重新提取|换算|替换|批量确认", command):
        if not re.search(r"(?:含税|除税|不含税).*?\d|(?:算单重|查单重|线密度|理论重量)|\bCHK[-_ ]?\d{1,2}\b", command, re.IGNORECASE):
            return ChatPlan("edit")
    return ChatPlan("reply")


def plan_chat(text, context, recent=(), model: Callable | None = None):
    local = _local_plan(text, context)
    exact = text.strip().strip("。！!？?") in _EXACT
    if not model or exact or local.action in {"approve", "bind_folder"}:
        return local
    prompt = f"{_SYSTEM}\n对话上下文和用户输入\n" + json.dumps({
        "context": context,
        "recent": [{"role": item.get("role"), "text": _redact(item.get("text"))}
                   for item in list(recent)[-6:] if isinstance(item, dict)],
        "user": _redact(text),
    }, ensure_ascii=False)
    try:
        result = model(prompt)
    except (RuntimeError, OSError, ValueError):
        return local
    if not isinstance(result, dict) or not isinstance(result.get("action"), str):
        return local
    action = result["action"]
    if action not in _MODEL_INTENTS:
        return local
    if action in _MUTATIONS and (_NEGATION.search(_redact(text)) or _INQUIRY.search(_redact(text))):
        return local
    folder = user_folder(text) if action == "bind_folder" else ""
    if action == "bind_folder" and not folder:
        action = "choose_folder"
    answer = result.get("answer")
    return ChatPlan(
        action, "model", answer[:1500].strip() if action == "reply" and isinstance(answer, str) else "", folder,
        action in ("bind_folder", "choose_folder") and result.get("start_after_folder") is True
        and local.start_after_folder,
    )
