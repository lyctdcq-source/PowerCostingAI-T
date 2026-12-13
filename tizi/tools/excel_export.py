# -*- coding: utf-8 -*-
"""Tool: tizi_excel_export — 院标 13-Sheet 双轨及单项工程分卷导出工具（强制执行 P0/P1 导出门禁）。"""
from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any, Optional

from .. import template_writer
from ..harness.registry import register_tool
from ..harness.store import ProjectTiziStore, evaluate_export_gate
from ..harness.workspace import TiziWorkspace
from ..schemas.base import ErrorCode, SideEffectLevel, ToolResult


FORMAL_FILES = ("tizi_standard.xlsx", "tizi_audit.xlsx")
DRAFT_FILE = "tizi_draft.xlsx"


def is_workspace_export_name(filename: str) -> bool:
    """判断文件名是否属于由 11_exports 清单管理的受控工作簿（含正式双轨、草稿及单项工程/电压分卷）。"""
    if not filename or not isinstance(filename, str):
        return False
    return (
        filename == DRAFT_FILE
        or filename in FORMAL_FILES
        or (filename.startswith("tizi_standard_") and filename.endswith(".xlsx"))
    )


def workbook_revision(store, checks):
    snapshot = {"workbook": store.to_dict(), "checks": checks}
    data = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def published_path(workspace, store, checks, filename):
    """Resolve a published artifact (including per-project split workbooks) from the current workbook revision."""
    if not is_workspace_export_name(filename):
        return None
    mode = "draft" if filename == DRAFT_FILE else "formal"
    record = workspace.read_json(f"11_exports/{mode}.json", default={}) or {}
    if filename not in (record.get("names") or []) or record.get("revision") != workbook_revision(store, checks):
        return None
    target = workspace.resolve_safe(f"{record['directory']}/{filename}")
    return target if target.is_file() else None


@register_tool(
    "tizi_excel_export",
    SideEffectLevel.EXPORT,
    artifact_subdir="11_exports",
    description="校验人工审核导出门禁后生成正式提资 Excel（标准导入版 + 复核溯源版 + 单项工程分卷）",
)
def tizi_excel_export(
    *,
    workspace: Optional[TiziWorkspace] = None,
    store: ProjectTiziStore,
    checks: list[dict[str, Any]],
    out_dir: Optional[str | Path] = None,
    human_decisions: Optional[list[dict[str, Any]]] = None,
    approved: bool = False,
    draft: bool = False,
    allow_draft_skip_unconfirmed: bool = False,
    split_by_project: bool = True,
    include_aux_sheets: bool = True,
    signoff_note: str = "",
) -> ToolResult[dict[str, Any]]:
    draft = draft or allow_draft_skip_unconfirmed
    clean_note = str(signoff_note or getattr(store, "signoff_note", "") or "").strip()
    gate = evaluate_export_gate(
        store,
        human_decisions=human_decisions,
        checks=checks,
        include_aux_sheets=include_aux_sheets,
        signoff_note=clean_note,
    )
    if not draft and (not approved or not gate.allowed):
        return ToolResult(
            ok=False,
            code=ErrorCode.HITL_BLOCKED,
            data=gate.model_dump(),
            summary=gate.message if not gate.allowed else "请先在人工审核卡片确认当前工作簿",
            recoverable=True,
        )

    mode = "draft" if draft else "formal"
    revision = workbook_revision(store, checks)
    target_dir = Path(out_dir) if out_dir else (workspace.resolve_safe("11_exports") if workspace else Path("."))
    target_dir.mkdir(parents=True, exist_ok=True)
    # Publish the manifest only after every member of the package has been saved.
    package = Path(tempfile.mkdtemp(prefix=f"{mode}-{revision[:12]}-", dir=target_dir))
    if draft:
        template_writer.export_single_workbook(
            store, checks, package, audit_mode=True, draft=True,
            include_aux_sheets=include_aux_sheets, signoff_note=clean_note,
        )
        names = [DRAFT_FILE]
    else:
        pair_res = template_writer.export_workbook_pair(
            store,
            checks,
            package,
            split_by_project=split_by_project,
            include_aux_sheets=include_aux_sheets,
            signoff_note=clean_note,
        )
        names = list(pair_res.get("names") or FORMAL_FILES)
    if workspace is not None:
        workspace.write_json(f"11_exports/{mode}.json", {
            "revision": revision,
            "directory": workspace.to_uri(package),
            "names": names,
            "include_aux_sheets": include_aux_sheets,
            "split_by_project": split_by_project,
            "signoff_note": clean_note,
            "review": gate.model_dump(),
        })
    label = "工作草稿" if draft else "正式提资单"
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data={"names": names, "revision": revision, "signoff_note": clean_note},
        summary=f"{label}导出成功：{', '.join(names)}",
    )
