# -*- coding: utf-8 -*-
"""Tool: tizi_audit_docx_export — 离线生成《输变电施工图提资编制说明与校验审计报告.docx》强契约导出工具。"""
from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any, Optional

from ..harness.registry import register_tool
from ..harness.workspace import TiziWorkspace
from ..report_docx import (
    TiziAuditDocxRenderer,
    build_audit_report_payload,
)
from ..schemas.base import ErrorCode, SideEffectLevel, ToolResult

DEFAULT_AUDIT_DOCX_FILENAME = "tizi_audit_report.docx"


@register_tool(
    "tizi_audit_docx_export",
    SideEffectLevel.EXPORT,
    artifact_subdir="11_exports",
    description="基于当前 ProjectTiziStore 与 CHK-01~17 校验结果离线生成院标《输变电施工图提资编制说明与校验审计报告.docx》（纯 python-docx MIT）",
)
def tizi_audit_docx_export(
    *,
    workspace: Optional[TiziWorkspace] = None,
    store: Any = None,
    checks: Optional[list[dict[str, Any]]] = None,
    job: Any = None,
    out_dir: Optional[str | Path] = None,
    filename: str = DEFAULT_AUDIT_DOCX_FILENAME,
    signoff_note: str = "",
    include_revisions: bool = True,
    metrics: Optional[dict[str, Any]] = None,
    template_path: Optional[str | Path] = None,
    rules_config: Optional[dict[str, Any]] = None,
    skills_catalog: Optional[list[dict[str, Any]]] = None,
) -> ToolResult[dict[str, Any]]:
    """渲染并输出 Word 审计报告至 11_exports/（若绑定 TiziJob 则同步副本至 job.out_dir 供 /api/tizi/download 下载）。"""
    t0 = time.perf_counter()
    safe_name = Path(str(filename or DEFAULT_AUDIT_DOCX_FILENAME)).name
    if not safe_name.lower().endswith(".docx"):
        safe_name += ".docx"
    if any(ch in safe_name for ch in ("/", "\\", "..")):
        return ToolResult(
            ok=False,
            code=ErrorCode.PATH_VIOLATION,
            summary="非法导出文件名",
            recoverable=True,
        )

    if workspace is None and job is not None:
        workspace = getattr(job, "workspace", None)

    try:
        payload = build_audit_report_payload(
            store,
            checks,
            job=job,
            metrics=metrics,
            signoff_note=signoff_note,
            include_revisions=include_revisions,
            rules_config=rules_config,
            skills_catalog=skills_catalog,
        )
        if out_dir is not None:
            target_dir = Path(out_dir)
            target_dir.mkdir(parents=True, exist_ok=True)
            out_path = target_dir / safe_name
        elif workspace is not None:
            out_path = workspace.resolve_safe(f"11_exports/{safe_name}")
            out_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            out_path = Path(safe_name).resolve()

        renderer = TiziAuditDocxRenderer(template_path=template_path)
        rendered_path = Path(renderer.render(payload, out_path))

        # 若存在 job.out_dir 且不同于目标路径，同步一份便于 /api/tizi/download?file=... 直接下载
        job_out_dir = getattr(job, "out_dir", None) if job is not None else None
        if job_out_dir is not None:
            try:
                dst_dir = Path(job_out_dir)
                dst_dir.mkdir(parents=True, exist_ok=True)
                dst_file = dst_dir / safe_name
                if dst_file.resolve() != rendered_path.resolve():
                    shutil.copy2(rendered_path, dst_file)
            except OSError:
                pass

        elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
        m = payload.overview_metrics or {}
        summary = {
            "chk_pass": int(m.get("chk_pass", 0)),
            "chk_warn": int(m.get("chk_warn", 0)),
            "chk_block": int(m.get("chk_block", 0)),
            "chk_info": int(m.get("chk_info", 0)),
            "chk_total": int(m.get("chk_total", 0)),
            "unconfirmed_count": int(m.get("unconfirmed_count", 0)),
            "conflict_count": int(m.get("conflict_count", 0)),
            "revisions_count": int(m.get("revisions_count", 0)),
            "sheets_count": int(m.get("total_sheets", len(payload.sheet_summaries))),
            "non_empty_sheets": int(m.get("non_empty_sheets", 0)),
        }

        artifact_uri = workspace.to_uri(rendered_path) if workspace is not None else None
        if workspace is not None:
            try:
                workspace.write_json(
                    "11_exports/audit_report.json",
                    {
                        "file_name": safe_name,
                        "artifact_uri": artifact_uri,
                        "project_name": payload.project_name,
                        "audit_date": payload.audit_date,
                        "elapsed_ms": elapsed_ms,
                        "summary": summary,
                    },
                )
            except Exception:  # noqa: BLE001
                pass

        return ToolResult(
            ok=True,
            code=ErrorCode.OK,
            data={
                "file_name": safe_name,
                "file_path": str(rendered_path),
                "artifact_uri": artifact_uri,
                "download_url": f"/api/tizi/download?file={safe_name}",
                "project_name": payload.project_name,
                "audit_date": payload.audit_date,
                "elapsed_ms": elapsed_ms,
                "summary": summary,
            },
            artifact_uri=artifact_uri,
            elapsed_ms=elapsed_ms,
            summary=f"Word 审计报告生成成功：{safe_name}（耗时 {elapsed_ms}ms，校验通过 {summary['chk_pass']}/{summary['chk_total']}，待核 {summary['unconfirmed_count']} 格）",
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            ok=False,
            code=ErrorCode.INTERNAL_ERROR,
            summary=f"Word 审计报告生成失败：{exc}",
            recoverable=True,
        )
