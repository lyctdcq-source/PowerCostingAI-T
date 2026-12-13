# -*- coding: utf-8 -*-
"""L2 标准化原子工具包：导入即向默认 ToolRegistry 注册全部核心工具（含 LLM 语义理解与 VLM 视觉工具）。"""
from . import (  # noqa: F401
    chat_table_edit,
    cv_layout,
    excel_export,
    fs_io,
    llm_semantic,
    ocr_region,
    pdf_catalog,
    pdf_grid,
    pdf_render,
    price_match,
    report_export,
    store_patch,
    validator,
    vlm_reader,
    vlm_schema,
)
from ..harness.registry import get_default_registry


def ensure_domain_mcp_mounted(registry=None) -> list[str]:
    """幂等挂载已启用的只读/受控 MCP 工具（含 powercosting-domain-mcp 11 工具）至提资 ToolRegistry。"""
    reg = registry or get_default_registry()
    try:
        from ..mcp import get_mcp_bridge
        bridge = get_mcp_bridge()
        return bridge.mount_to_tizi_registry(reg)
    except Exception:  # noqa: BLE001
        return []


# 模块加载时静默完成默认只读领域 MCP 挂载（若开关关闭或异常则自动跳过，零影响内置 23 工具）
ensure_domain_mcp_mounted()


def list_registered_tools():
    ensure_domain_mcp_mounted()
    return get_default_registry().list_tools()
