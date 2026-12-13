# -*- coding: utf-8 -*-
"""MCP 纵深安全层：注解到副作用保守映射、强命名空间防 Tool Shadowing、路径沙箱与脱敏守卫。"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from ..harness.gateway import DesensitizeGateway
from ..schemas.base import ErrorCode, SideEffectLevel, ToolResult

# 严格对齐 agent.py NAME 正则：^[A-Za-z0-9_-]{1,64}$
AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

# 禁止任何外部/内部 MCP 工具以任何方式同名覆盖的核心内置工具
CORE_PROTECTED_BUILTIN_TOOLS: frozenset[str] = frozenset({
    "workbook_store_patch",
    "tizi_excel_export",
    "tizi_audit_docx_export",
})

# 控制字符与双向文本/零宽伪装字符（防 Tool Poisoning / Prompt Injection）
_CONTROL_AND_BIDI_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)

_PATH_KEY_EXACT: frozenset[str] = frozenset({
    "path",
    "file",
    "filepath",
    "filename",
    "dir",
    "directory",
    "folder",
    "input",
    "output",
})

_PATH_KEY_SUFFIXES: tuple[str, ...] = (
    "_path",
    "_file",
    "_dir",
    "_folder",
    "_paths",
    "_files",
    "_dirs",
)


class McpPermissionDeniedError(PermissionError):
    """离线拒止或越权调用外网/受限 MCP 工具时抛出。"""

    code: ErrorCode = ErrorCode.PERMISSION_DENIED


class McpPathViolationError(PermissionError):
    """MCP 参数路径穿越或逃逸沙箱根目录时抛出。"""

    code: ErrorCode = ErrorCode.PATH_VIOLATION


def sanitize_tool_description(description: str, max_len: int = 1024) -> str:
    """清洗控制字符与隐藏双向字符并截断长度，防范 Tool Poisoning。"""
    cleaned = _CONTROL_AND_BIDI_RE.sub("", str(description or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max(0, max_len - 1)] + "…"
    return cleaned


def classify_annotation_security(annotations: Optional[dict[str, Any]]) -> dict[str, Any]:
    """将 MCP ToolAnnotations 保守映射至 4 级安全分级与 SideEffectLevel。

    安全分级（遵循设计方案 §3.3 保守原则：缺失注解按高危写风险处理）：
    - Level 0 (READ_ONLY)：readOnlyHint is True 且 destructiveHint is not True 且 openWorldHint is not True
    - Level 1 (ARTIFACT_WRITE)：readOnlyHint is False 且 destructiveHint is False 且 idempotentHint is True 且 openWorldHint is not True
    - Level 2 (STORE_MUTATE)：缺失注解、destructiveHint is True 或非幂等写操作（强制审批）
    - Level 3 (STORE_MUTATE + requires_network)：openWorldHint is True 或 requiresNetwork is True（离线硬拒，在线需脱敏+审批）
    """
    if not isinstance(annotations, dict) or not annotations:
        return {
            "side_effect": SideEffectLevel.STORE_MUTATE,
            "security_level": 2,
            "read_only": False,
            "requires_approval": True,
            "requires_network": False,
            "read_only_hint": False,
            "destructive_hint": True,
            "idempotent_hint": False,
            "open_world_hint": False,
        }

    read_only_hint = annotations.get("readOnlyHint") is True
    # 保守默认：未显式声明 destructiveHint=False 且非 readOnly 时视为具破坏性
    if "destructiveHint" in annotations:
        destructive_hint = annotations.get("destructiveHint") is not False
    else:
        destructive_hint = not read_only_hint
    idempotent_hint = annotations.get("idempotentHint") is True
    open_world_hint = (annotations.get("openWorldHint") is True) or (annotations.get("requiresNetwork") is True)

    if open_world_hint:
        return {
            "side_effect": SideEffectLevel.STORE_MUTATE,
            "security_level": 3,
            "read_only": False,
            "requires_approval": True,
            "requires_network": True,
            "read_only_hint": read_only_hint,
            "destructive_hint": destructive_hint,
            "idempotent_hint": idempotent_hint,
            "open_world_hint": True,
        }

    if read_only_hint and not destructive_hint:
        return {
            "side_effect": SideEffectLevel.READ_ONLY,
            "security_level": 0,
            "read_only": True,
            "requires_approval": False,
            "requires_network": False,
            "read_only_hint": True,
            "destructive_hint": False,
            "idempotent_hint": idempotent_hint,
            "open_world_hint": False,
        }

    if (annotations.get("readOnlyHint") is False) and (annotations.get("destructiveHint") is False) and idempotent_hint:
        return {
            "side_effect": SideEffectLevel.ARTIFACT_WRITE,
            "security_level": 1,
            "read_only": False,
            "requires_approval": False,
            "requires_network": False,
            "read_only_hint": False,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        }

    return {
        "side_effect": SideEffectLevel.STORE_MUTATE,
        "security_level": 2,
        "read_only": False,
        "requires_approval": True,
        "requires_network": False,
        "read_only_hint": read_only_hint,
        "destructive_hint": destructive_hint,
        "idempotent_hint": idempotent_hint,
        "open_world_hint": False,
    }


def map_annotations_to_side_effect(annotations: Optional[dict[str, Any]]) -> SideEffectLevel:
    """保守映射 MCP ToolAnnotations 至提资工具 SideEffectLevel。

    仅当 `readOnlyHint is True` 且 `destructiveHint is not True` 且非外网工具时返回 `READ_ONLY`；
    缺失注解或高危/外网工具一律映射为 `STORE_MUTATE` 并触发审批拦截。
    """
    return classify_annotation_security(annotations)["side_effect"]


def validate_mcp_tool_name(
    server_id: str,
    tool_name: str,
    existing_builtin_names: Optional[Iterable[str]] = None,
) -> str:
    """生成并校验强命名空间 `mcp__{server_id}__{tool_name}`，严防 Tool Shadowing 与非法字符。"""
    sid = str(server_id or "")
    tname = str(tool_name or "")
    if not sid or not SEGMENT_RE.fullmatch(sid) or "__" in sid:
        raise ValueError(f"非法 MCP server_id：'{sid}'（仅允许字母/数字/单下划线/连字符且不得含 '__'）")
    if not tname or not SEGMENT_RE.fullmatch(tname) or "__" in tname:
        raise ValueError(f"非法 MCP tool_name：'{tname}'（仅允许字母/数字/单下划线/连字符且不得含 '__'）")

    protected = set(CORE_PROTECTED_BUILTIN_TOOLS)
    if existing_builtin_names:
        protected.update(str(n) for n in existing_builtin_names if n)

    if tname in protected:
        raise ValueError(f"Tool Shadowing 拦截：外部/MCP 工具名 '{tname}' 禁止与内置核心工具同名")

    qualified = f"mcp__{sid}__{tname}"
    if len(qualified) > 64:
        digest = hashlib.sha256(qualified.encode("utf-8")).hexdigest()[:6]
        qualified = f"{qualified[:57]}_{digest}"

    if qualified in protected:
        raise ValueError(f"Tool Shadowing 拦截：命名空间工具名 '{qualified}' 与内置工具冲突")
    if not AGENT_NAME_RE.fullmatch(qualified):
        raise ValueError(f"生成的 MCP 工具名不符合安全正则：{qualified}")
    return qualified


def validate_sandbox_path(path: str, allowed_roots: list[str]) -> str:
    """严格校验文件路径位于 allowed_roots 沙箱内，阻断 `..` 路径穿越与符号链接逃逸。"""
    if not isinstance(path, str) or not path.strip():
        raise McpPathViolationError("越权路径被拒绝：路径为空")
    raw = path.strip()
    if "\x00" in raw:
        raise McpPathViolationError(f"越权路径被拒绝（含非法空字节）：{raw!r}")
    if not allowed_roots:
        raise McpPathViolationError("越权路径被拒绝：未配置允许的沙箱根目录")

    resolved_roots: list[Path] = []
    for root in allowed_roots:
        if not root or not str(root).strip():
            continue
        resolved_roots.append(Path(os.path.realpath(str(root))).resolve(strict=False))
    if not resolved_roots:
        raise McpPathViolationError("越权路径被拒绝：允许的沙箱根目录无效")

    p_raw = Path(raw)
    if p_raw.is_absolute():
        candidate = Path(os.path.realpath(str(p_raw))).resolve(strict=False)
    else:
        # 相对路径按首个允许根目录解析，随后严格校验是否发生 .. 逃逸
        candidate = Path(os.path.realpath(str(resolved_roots[0] / p_raw))).resolve(strict=False)

    for root_path in resolved_roots:
        try:
            candidate.relative_to(root_path)
            return str(candidate)
        except ValueError:
            continue

    raise McpPathViolationError(f"越权路径被拒绝（路径穿越或符号链接逃逸）：{raw}")


def _is_path_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    return low in _PATH_KEY_EXACT or any(low.endswith(suf) for suf in _PATH_KEY_SUFFIXES)


def _looks_like_filesystem_path(val: str) -> bool:
    s = val.strip()
    if not s:
        return False
    if ".." in Path(s).parts or "\\" in s or "/" in s:
        return True
    if len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        return True
    return False


def validate_arguments_paths(arguments: Any, allowed_roots: Optional[list[str]]) -> None:
    """递归检查工具参数中全部路径字段，确保均落于 allowed_roots 沙箱内。"""
    if not allowed_roots or not isinstance(arguments, dict):
        return

    def _walk(obj: Any, parent_is_path: bool = False) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                is_p = _is_path_key(str(k))
                if is_p:
                    if isinstance(v, str) and v.strip():
                        # 对泛化键名如 input，仅当其看起来像路径或显式为 *_path 时校验；
                        # 对明确路径键（path/file/dir/*_path/*_file/*_dir）一律强校验
                        if str(k).lower() != "input" or _looks_like_filesystem_path(v):
                            validate_sandbox_path(v, allowed_roots)
                    elif isinstance(v, list):
                        for item in v:
                            if isinstance(item, str) and item.strip():
                                validate_sandbox_path(item, allowed_roots)
                            else:
                                _walk(item, True)
                    else:
                        _walk(v, True)
                else:
                    _walk(v, False)
        elif isinstance(obj, list):
            for item in obj:
                if parent_is_path and isinstance(item, str) and item.strip():
                    validate_sandbox_path(item, allowed_roots)
                else:
                    _walk(item, parent_is_path)

    _walk(arguments)


def check_offline_network_policy(
    *,
    requires_network: bool,
    offline_mode: bool,
    server_id: str = "",
    tool_name: str = "",
) -> Optional[ToolResult[Any]]:
    """离线模式下对 requires_network=True 的工具直接返回 ErrorCode.PERMISSION_DENIED。"""
    if requires_network and offline_mode:
        target = f"{server_id}/{tool_name}" if server_id else tool_name or "unknown"
        return ToolResult(
            ok=False,
            code=ErrorCode.PERMISSION_DENIED,
            summary=f"离线模式禁止调用需联网/外网的 MCP 工具：{target}",
            recoverable=False,
            meta={"requires_network": True, "offline_mode": True, "server_id": server_id, "tool": tool_name},
        )
    return None


def wrap_with_desensitize(
    payload: Any,
    gateway: Optional[DesensitizeGateway] = None,
    *,
    requires_network: bool = False,
    offline_mode: bool = False,
    unmask: bool = False,
) -> Any:
    """复用 tizi/harness/gateway.py DesensitizeGateway 执行双向脱敏。

    - 若 `requires_network=True` 且 `offline_mode=True`，直接抛出 `McpPermissionDeniedError`（对应 `ErrorCode.PERMISSION_DENIED`）。
    - 默认对 payload 执行 `gateway.mask_obj(payload)`；当 `unmask=True` 时执行 `gateway.unmask_obj(payload)`。
    """
    if requires_network and offline_mode:
        raise McpPermissionDeniedError("离线模式下禁止向外网 MCP 工具发送数据（PERMISSION_DENIED）")
    gw = gateway if gateway is not None else DesensitizeGateway()
    if unmask:
        return gw.unmask_obj(payload)
    return gw.mask_obj(payload)


def call_with_desensitize(
    payload: Any,
    call_fn: Callable[[Any], Any],
    gateway: Optional[DesensitizeGateway] = None,
    *,
    requires_network: bool = True,
    offline_mode: bool = False,
) -> Any:
    """发送前脱敏 -> 执行调用 -> 返回后自动还原的完整闭环包装器。"""
    gw = gateway if gateway is not None else DesensitizeGateway()
    masked_in = wrap_with_desensitize(
        payload,
        gw,
        requires_network=requires_network,
        offline_mode=offline_mode,
        unmask=False,
    )
    raw_out = call_fn(masked_in)
    return wrap_with_desensitize(
        raw_out,
        gw,
        requires_network=False,
        offline_mode=False,
        unmask=True,
    )
