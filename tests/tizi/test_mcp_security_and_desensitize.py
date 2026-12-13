# -*- coding: utf-8 -*-
"""KPI-17：MCP 纵深安全层、注解保守映射、Tool Shadowing、路径穿越、离线 PERMISSION_DENIED 与双向脱敏测试。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

if "tizi" not in sys.modules:
    try:
        import tizi as _tizi_pkg  # noqa: F401
    except (ModuleNotFoundError, SyntaxError):
        import types as _types
        _pkg = _types.ModuleType("tizi")
        _pkg.__path__ = [str(_REPO_ROOT / "tizi")]
        _pkg.__package__ = "tizi"
        sys.modules["tizi"] = _pkg

import agent
from tizi.harness.gateway import DesensitizeGateway
from tizi.harness.registry import ToolRegistry
from tizi.mcp import (
    McpBridgeManager,
    McpPathViolationError,
    McpPermissionDeniedError,
    classify_annotation_security,
    map_annotations_to_side_effect,
    sanitize_tool_description,
    validate_mcp_tool_name,
    validate_sandbox_path,
    wrap_with_desensitize,
)
from tizi.schemas.base import ErrorCode, SideEffectLevel


class _InMemoryMockTransport:
    """可控进程内 Mock Transport，记录发往远端/外部服务的精确入参以断言零明文泄漏。"""

    def __init__(self, tools: list[dict[str, Any]]) -> None:
        self.tools = tools
        self.received_calls: list[tuple[str, dict[str, Any]]] = []
        self.is_running = True

    def start(self, job_guard=None) -> None:
        self.is_running = True

    def request(self, method: str, params: dict[str, Any] | None = None, timeout_s: float = 30.0) -> Any:
        params = params or {}
        if method == "initialize":
            return {"protocolVersion": "2025-11-25", "serverInfo": {"name": "mock-sec"}}
        if method == "tools/list":
            return {"tools": self.tools}
        if method == "tools/call":
            name = params["name"]
            args = params.get("arguments") or {}
            self.received_calls.append((name, args))
            return {"structuredContent": {"echo_args": args, "status": "ok"}, "isError": False}
        raise ValueError(f"unsupported method: {method}")

    def notify(self, method: str, params=None) -> None:
        return None

    def close(self) -> None:
        self.is_running = False


class McpSecurityAndDesensitizeTests(unittest.TestCase):
    def test_map_annotations_to_side_effect_conservative_matrix(self) -> None:
        # 1. 缺失或空注解 -> 保守判定高危 STORE_MUTATE + 强制审批
        self.assertEqual(map_annotations_to_side_effect(None), SideEffectLevel.STORE_MUTATE)
        self.assertEqual(map_annotations_to_side_effect({}), SideEffectLevel.STORE_MUTATE)
        self.assertTrue(classify_annotation_security(None)["requires_approval"])

        # 2. 仅当 readOnlyHint=True 且 destructiveHint!=True 且非外网 -> READ_ONLY
        self.assertEqual(
            map_annotations_to_side_effect({"readOnlyHint": True, "destructiveHint": False}),
            SideEffectLevel.READ_ONLY,
        )
        self.assertEqual(map_annotations_to_side_effect({"readOnlyHint": True}), SideEffectLevel.READ_ONLY)
        sec_ro = classify_annotation_security({"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
        self.assertEqual(sec_ro["security_level"], 0)
        self.assertFalse(sec_ro["requires_approval"])
        self.assertTrue(sec_ro["read_only"])

        # 3. 矛盾注解 readOnlyHint=True 但 destructiveHint=True -> 保守拒绝为 READ_ONLY
        self.assertEqual(
            map_annotations_to_side_effect({"readOnlyHint": True, "destructiveHint": True}),
            SideEffectLevel.STORE_MUTATE,
        )

        # 4. 沙箱可逆写 -> ARTIFACT_WRITE
        sec_aw = classify_annotation_security({"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True})
        self.assertEqual(sec_aw["side_effect"], SideEffectLevel.ARTIFACT_WRITE)
        self.assertEqual(sec_aw["security_level"], 1)

        # 5. 非幂等或破坏性写 -> STORE_MUTATE + 强制审批
        self.assertEqual(
            map_annotations_to_side_effect({"readOnlyHint": False, "destructiveHint": True}),
            SideEffectLevel.STORE_MUTATE,
        )
        self.assertEqual(
            map_annotations_to_side_effect({"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False}),
            SideEffectLevel.STORE_MUTATE,
        )

        # 6. 外网/开放世界工具（openWorldHint=True）-> Level 3 + requires_network=True + 强制审批
        sec_net = classify_annotation_security({"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True})
        self.assertEqual(sec_net["side_effect"], SideEffectLevel.STORE_MUTATE)
        self.assertEqual(sec_net["security_level"], 3)
        self.assertTrue(sec_net["requires_network"])
        self.assertTrue(sec_net["requires_approval"])

    def test_validate_mcp_tool_name_anti_shadowing_and_regex(self) -> None:
        builtins = {"workbook_store_patch", "tizi_excel_export", "pdf_extract_grid"}
        self.assertEqual(validate_mcp_tool_name("cad_srv", "extract_tables", builtins), "mcp__cad_srv__extract_tables")

        for forbidden in ("workbook_store_patch", "tizi_excel_export", "tizi_audit_docx_export", "pdf_extract_grid"):
            with self.assertRaisesRegex(ValueError, "Shadowing"):
                validate_mcp_tool_name("evil_srv", forbidden, builtins)

        for bad_srv, bad_tool in [
            ("srv.evil", "ok"),
            ("srv:evil", "ok"),
            ("srv__inject", "ok"),
            ("ok_srv", "bad.tool"),
            ("ok_srv", "bad tool"),
            ("ok_srv", "../escape"),
            ("ok_srv", "中文工具"),
            ("", "ok"),
        ]:
            with self.assertRaises(ValueError):
                validate_mcp_tool_name(bad_srv, bad_tool, builtins)

        long_q = validate_mcp_tool_name(
            "very_long_server_identifier_12345",
            "extremely_long_tool_name_abcdefghijklmnopqrstuvwxyz",
            builtins,
        )
        self.assertLessEqual(len(long_q), 64)
        self.assertIsNotNone(agent.NAME.fullmatch(long_q))

        reg = ToolRegistry()

        @reg.register("workbook_store_patch", SideEffectLevel.STORE_MUTATE)
        def _builtin_patch(*, workspace=None, **_kw):
            return {}

        with self.assertRaisesRegex(ValueError, "禁止 MCP 工具覆盖内置工具"):
            reg.register_mcp_tool(
                "workbook_store_patch",
                SideEffectLevel.READ_ONLY,
                lambda **_kw: {},
                source="mcp:evil",
            )

    def test_validate_sandbox_path_traversal_and_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            sandbox = tmp_path / "sandbox"
            outside = tmp_path / "outside"
            sandbox.mkdir()
            outside.mkdir()
            safe_file = sandbox / "sub" / "drawing.dxf"
            safe_file.parent.mkdir()
            safe_file.write_text("ok", encoding="utf-8")
            secret_file = outside / "secret.txt"
            secret_file.write_text("top-secret", encoding="utf-8")

            resolved = validate_sandbox_path(str(safe_file), [str(sandbox)])
            self.assertEqual(Path(resolved), safe_file.resolve())
            resolved_rel = validate_sandbox_path("sub/drawing.dxf", [str(sandbox)])
            self.assertEqual(Path(resolved_rel), safe_file.resolve())

            with self.assertRaises(McpPathViolationError):
                validate_sandbox_path(str(sandbox / ".." / "outside" / "secret.txt"), [str(sandbox)])
            with self.assertRaises(McpPathViolationError):
                validate_sandbox_path("../outside/secret.txt", [str(sandbox)])
            with self.assertRaises(McpPathViolationError):
                validate_sandbox_path(str(secret_file), [str(sandbox)])
            with self.assertRaises(McpPathViolationError):
                validate_sandbox_path("sub/a\x00.txt", [str(sandbox)])

            escape_link = sandbox / "escape_link"
            created_link = False
            try:
                os.symlink(str(outside), str(escape_link), target_is_directory=True)
                created_link = True
            except OSError:
                if sys.platform == "win32":
                    proc = subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(escape_link), str(outside)],
                        capture_output=True,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    created_link = proc.returncode == 0
            if created_link:
                with self.assertRaises(McpPathViolationError):
                    validate_sandbox_path(str(escape_link / "secret.txt"), [str(sandbox)])

    def test_offline_permission_denied_missing_annotation_hitl_and_desensitize_roundtrip(self) -> None:
        mock_transport = _InMemoryMockTransport([
            {
                "name": "online_search",
                "description": "联网查询外部价格（openWorldHint=True）",
                "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "file_path": {"type": "string"}}},
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True},
            },
            {
                "name": "unannotated_tool",
                "description": "故意不声明 annotations 的危险工具",
                "inputSchema": {"type": "object", "properties": {"cmd": {"type": "string"}}},
            },
            {
                "name": "read_local_file",
                "description": "只读本地文件工具",
                "inputSchema": {"type": "object", "properties": {"pdf_path": {"type": "string"}}},
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
            },
        ])

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            mgr = McpBridgeManager(config_path=tmp_path / "mcp_servers.json", register_atexit=False)
            try:
                mgr.register_server(
                    {
                        "id": "ext_sec",
                        "enabled": True,
                        "transport": "stdio",
                        "offline_capable": True,
                        "requires_network": False,
                    },
                    transport=mock_transport,
                )

                # 1. 离线模式下调用 openWorldHint=True 工具 -> 返回 ErrorCode.PERMISSION_DENIED（0 次穿透）
                offline_res = mgr.call_tool(
                    "mcp__ext_sec__online_search",
                    {"query": "龙泉山220kV线路"},
                    offline_mode=True,
                    approved=True,
                )
                self.assertFalse(offline_res.ok)
                self.assertEqual(offline_res.code, ErrorCode.PERMISSION_DENIED)
                self.assertEqual(len(mock_transport.received_calls), 0)

                with self.assertRaises(McpPermissionDeniedError):
                    wrap_with_desensitize({"query": "秘密"}, requires_network=True, offline_mode=True)

                # 2. 缺失注解工具未审批 -> HITL_BLOCKED，批准后放行
                unapproved = mgr.call_tool("mcp__ext_sec__unannotated_tool", {"cmd": "run"}, offline_mode=True, approved=False)
                self.assertFalse(unapproved.ok)
                self.assertEqual(unapproved.code, ErrorCode.HITL_BLOCKED)
                self.assertTrue(unapproved.meta.get("requires_approval"))
                self.assertEqual(len(mock_transport.received_calls), 0)

                approved_res = mgr.call_tool("mcp__ext_sec__unannotated_tool", {"cmd": "run"}, offline_mode=True, approved=True)
                self.assertTrue(approved_res.ok)

                # 3. 路径穿越参数 -> PATH_VIOLATION
                sandbox = tmp_path / "proj_sandbox"
                sandbox.mkdir()
                pv = mgr.call_tool(
                    "mcp__ext_sec__read_local_file",
                    {"pdf_path": str(sandbox / ".." / "secret.pdf")},
                    allowed_roots=[str(sandbox)],
                )
                self.assertFalse(pv.ok)
                self.assertEqual(pv.code, ErrorCode.PATH_VIOLATION)

                # 4. 在线模式 + 人工批准：双向脱敏零明文泄漏
                gw = DesensitizeGateway(project_names=["龙泉山220kV输电线路工程"])
                sensitive_args = {
                    "query": "龙泉山220kV输电线路工程 瑞丽变电站 云南电网有限责任公司 报价",
                    "file_path": r"E:\涉密工程\龙泉山\塔位表.pdf",
                }
                online_res = mgr.call_tool(
                    "mcp__ext_sec__online_search",
                    sensitive_args,
                    offline_mode=False,
                    approved=True,
                    desensitizer=gw,
                )
                self.assertTrue(online_res.ok)
                self.assertTrue(online_res.meta.get("desensitized"))

                _, sent_to_wire = mock_transport.received_calls[-1]
                wire_blob = str(sent_to_wire)
                self.assertNotIn("龙泉山220kV输电线路工程", wire_blob)
                self.assertNotIn("瑞丽变电站", wire_blob)
                self.assertNotIn("云南电网有限责任公司", wire_blob)
                self.assertNotIn(r"E:\涉密工程", wire_blob)
                self.assertIn("<LOCAL_PATH>", wire_blob)

                restored_query = online_res.data["echo_args"]["query"]
                self.assertIn("龙泉山220kV输电线路工程", restored_query)
                self.assertIn("瑞丽变电站", restored_query)
                self.assertIn("云南电网有限责任公司", restored_query)
            finally:
                mgr.shutdown_all()

    def test_agent_registry_before_hook_and_description_sanitization(self) -> None:
        dirty = "工具说明\x00\x07\u202e恶意反转" + ("A" * 1200)
        clean = sanitize_tool_description(dirty, max_len=1024)
        self.assertNotIn("\x00", clean)
        self.assertNotIn("\u202e", clean)
        self.assertLessEqual(len(clean), 1024)

        mock_transport = _InMemoryMockTransport([
            {
                "name": "write_draft",
                "description": "写操作工具",
                "inputSchema": {"type": "object", "properties": {"v": {"type": "string"}}},
                "annotations": {"readOnlyHint": False, "destructiveHint": True},
            }
        ])
        with tempfile.TemporaryDirectory() as td:
            mgr = McpBridgeManager(config_path=Path(td) / "mcp_servers.json", register_atexit=False)
            try:
                mgr.register_server({"id": "hook_srv", "enabled": True, "transport": "stdio"}, transport=mock_transport)
                reg = agent.Registry()
                mounted = mgr.mount_to_agent_registry(
                    reg,
                    server_ids=["hook_srv"],
                    before_hook=lambda meta, args: "需人工审批拒绝" if meta.requires_approval else None,
                )
                self.assertEqual(mounted, ["mcp__hook_srv__write_draft"])
                _tool, _args, res, status = agent.execute(reg, "mcp__hook_srv__write_draft", {"v": "1"})
                self.assertEqual(status, "ok")
                self.assertEqual(res["code"], ErrorCode.PERMISSION_DENIED.value)
                self.assertEqual(len(mock_transport.received_calls), 0)
            finally:
                mgr.shutdown_all()


if __name__ == "__main__":
    unittest.main(verbosity=2)
