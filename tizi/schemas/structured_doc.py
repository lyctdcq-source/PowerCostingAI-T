# -*- coding: utf-8 -*-
"""统一文档、版面与表格中间表示契约（Pydantic v2, extra='forbid'）。

统一 Tier 0 (CAD DXF/DWG)、Tier 1 (PyMuPDF/pdfplumber 矢量 PDF)、
Tier 2 (RapidONNX 离线主力栈)、Tier 3 (PP-StructureV3 可选侧车) 与
WinRT 降级兜底的结构化输出，直接支撑单元格级 bbox 高亮溯源与表头筛选。
"""
from __future__ import annotations

import html as _html
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EngineId = Literal[
    "cad_dxf",
    "cad_dwg_oda",
    "pdf_vector_grid",
    "pdf_plumber",
    "rapid_onnx",
    "rapid_onnx_wired",
    "rapid_onnx_slanet",
    "rapid_onnx_slaneXt",
    "pp_structure_v3",
    "paddleocr_vl_gguf",
    "winrt_ocr",
    "vlm_visual",
    "ocr_vlm_reconciled",
]

ConfidenceTier = Literal[
    "direct_extract",     # 直接确定性提取（矢量/DXF/高置信网格）
    "rule_derived",       # 预设规则推导/公式换算
    "ai_multi_step",      # 多步AI/VLM/交叉印证思考
    "fallback_unpreset",  # 非预设规则兜底/低置信待核
]

CarrierTier = Literal[
    "tier0_cad",
    "tier1_vector",
    "tier2_onnx",
    "tier3_sidecar",
    "fallback_winrt",
]

TableKind = Literal[
    "wired",
    "wireless",
    "dxf_grid",
    "acad_table",
    "vector_grid",
]


def _normalize_bbox4(v: Any) -> Optional[list[float]]:
    if v is None:
        return None
    if isinstance(v, (list, tuple)) and len(v) == 4:
        x0, y0, x1, y1 = (float(c) for c in v)
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]
    raise ValueError("bbox 必须为 4 个数值 [x0, y0, x1, y1]")


class StructuredTableCell(BaseModel):
    """单个结构化表格单元格契约（含合并跨度、表头路径、单位与 PDF 72pt 坐标）。"""

    model_config = ConfigDict(extra="forbid")

    row: int = Field(ge=0)
    col: int = Field(ge=0)
    rowspan: int = Field(default=1, ge=1)
    colspan: int = Field(default=1, ge=1)
    header_path: list[str] = Field(default_factory=list)
    unit: str = ""
    text: str = ""
    raw_text: str = ""
    bbox_pdf: Optional[list[float]] = None
    bbox_px: Optional[list[float]] = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    engine: EngineId = "pdf_vector_grid"
    stamp_cleaned: bool = False
    reconciled_with: Optional[str] = None

    @field_validator("bbox_pdf", "bbox_px", mode="before")
    @classmethod
    def _validate_bbox(cls, v: Any) -> Optional[list[float]]:
        return _normalize_bbox4(v)


class StructuredTableBlock(BaseModel):
    """单个结构化表格块契约（支持合并单元格矩阵还原与 Markdown/HTML 互转）。"""

    model_config = ConfigDict(extra="forbid")

    table_id: str
    page_index: int = Field(default=0, ge=0)
    bbox_pdf: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    rows: int = Field(default=0, ge=0)
    cols: int = Field(default=0, ge=0)
    cells: list[StructuredTableCell] = Field(default_factory=list)
    html: str = ""
    markdown: str = ""
    engine: EngineId = "pdf_vector_grid"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    table_kind: TableKind = "wired"
    headers: list[list[str]] = Field(default_factory=list)
    elapsed_ms: int = Field(default=0, ge=0)

    @model_validator(mode="before")
    @classmethod
    def _accept_spec_aliases(cls, data: Any) -> Any:
        """兼容设计文档 §3.4 字段别名（page/row_count/col_count/pred_html），仍严守 extra='forbid'。"""
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "page" in out and "page_index" not in out:
            p = int(out.pop("page"))
            if p < 1:
                raise ValueError("page 必须 >= 1")
            out["page_index"] = p - 1
        elif "page" in out:
            out.pop("page")
        if "row_count" in out and "rows" not in out:
            out["rows"] = out.pop("row_count")
        elif "row_count" in out:
            out.pop("row_count")
        if "col_count" in out and "cols" not in out:
            out["cols"] = out.pop("col_count")
        elif "col_count" in out:
            out.pop("col_count")
        if "pred_html" in out and "html" not in out:
            out["html"] = out.pop("pred_html")
        elif "pred_html" in out:
            out.pop("pred_html")
        return out

    @field_validator("bbox_pdf", mode="before")
    @classmethod
    def _validate_bbox_pdf(cls, v: Any) -> list[float]:
        norm = _normalize_bbox4(v)
        return norm if norm is not None else [0.0, 0.0, 0.0, 0.0]

    @model_validator(mode="after")
    def _infer_dimensions(self) -> "StructuredTableBlock":
        if self.cells:
            max_r = max(c.row + c.rowspan for c in self.cells)
            max_c = max(c.col + c.colspan for c in self.cells)
            if self.rows < max_r:
                self.rows = max_r
            if self.cols < max_c:
                self.cols = max_c
        return self

    @property
    def page(self) -> int:
        """1-based 页码，对齐 tizi/provenance.py。"""
        return self.page_index + 1

    @property
    def row_count(self) -> int:
        return self.rows

    @property
    def col_count(self) -> int:
        return self.cols

    @property
    def pred_html(self) -> str:
        return self.html

    def to_grid_matrix(self, *, fill_merged: bool = False) -> list[list[str]]:
        """将单元格列表还原为 rows × cols 二维字符串矩阵。"""
        n_rows = self.rows
        n_cols = self.cols
        if self.cells:
            n_rows = max(n_rows, max(c.row + c.rowspan for c in self.cells))
            n_cols = max(n_cols, max(c.col + c.colspan for c in self.cells))
        if n_rows <= 0 or n_cols <= 0:
            return []
        matrix: list[list[str]] = [["" for _ in range(n_cols)] for _ in range(n_rows)]
        for c in self.cells:
            txt = c.text or ""
            for dr in range(c.rowspan):
                for dc in range(c.colspan):
                    rr = c.row + dr
                    cc = c.col + dc
                    if 0 <= rr < n_rows and 0 <= cc < n_cols:
                        if dr == 0 and dc == 0:
                            matrix[rr][cc] = txt
                        elif fill_merged and not matrix[rr][cc]:
                            matrix[rr][cc] = txt
        return matrix

    def to_markdown(self, *, rebuild: bool = False, fill_merged: bool = False) -> str:
        """生成标准 GFM Markdown 表格字符串。"""
        if self.markdown and not rebuild:
            return self.markdown
        matrix = self.to_grid_matrix(fill_merged=fill_merged)
        if not matrix:
            return ""

        def _esc(val: str) -> str:
            return str(val or "").replace("\r\n", " ").replace("\n", " ").replace("|", "\\|").strip()

        header = [_esc(v) for v in matrix[0]]
        lines = [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join(["---"] * len(header)) + " |",
        ]
        for row in matrix[1:]:
            lines.append("| " + " | ".join(_esc(v) for v in row) + " |")
        return "\n".join(lines)

    def to_html(self, *, rebuild: bool = False) -> str:
        """生成含完整 rowspan/colspan 的 HTML 表格结构（供 TEDS-Struct 评测与下游消费）。"""
        if self.html and not rebuild:
            return self.html
        if not self.cells:
            return "<table></table>"
        n_rows = max(self.rows, max(c.row + c.rowspan for c in self.cells))
        n_cols = max(self.cols, max(c.col + c.colspan for c in self.cells))
        by_pos: dict[tuple[int, int], StructuredTableCell] = {}
        occupied: set[tuple[int, int]] = set()
        for c in sorted(self.cells, key=lambda x: (x.row, x.col)):
            by_pos[(c.row, c.col)] = c
            for dr in range(c.rowspan):
                for dc in range(c.colspan):
                    if dr != 0 or dc != 0:
                        occupied.add((c.row + dr, c.col + dc))
        tr_parts = []
        for r in range(n_rows):
            td_parts = []
            for c_idx in range(n_cols):
                if (r, c_idx) in occupied:
                    continue
                cell = by_pos.get((r, c_idx))
                if cell is None:
                    td_parts.append("<td></td>")
                    continue
                attrs = []
                if cell.rowspan > 1:
                    attrs.append(f'rowspan="{cell.rowspan}"')
                if cell.colspan > 1:
                    attrs.append(f'colspan="{cell.colspan}"')
                attr_s = (" " + " ".join(attrs)) if attrs else ""
                td_parts.append(f"<td{attr_s}>{_html.escape(cell.text or '')}</td>")
            tr_parts.append("<tr>" + "".join(td_parts) + "</tr>")
        return "<table><tbody>" + "".join(tr_parts) + "</tbody></table>"


class StructuredPageResult(BaseModel):
    """单页多引擎统一结构化解析结果契约。"""

    model_config = ConfigDict(extra="forbid")

    source_file: str = ""
    page_index: int = Field(default=0, ge=0)
    width_pt: float = Field(default=842.0, gt=0)
    height_pt: float = Field(default=595.0, gt=0)
    engine: EngineId = "pdf_vector_grid"
    confidence_tier: ConfidenceTier = "direct_extract"
    tables: list[StructuredTableBlock] = Field(default_factory=list)
    text_blocks: list[dict[str, Any]] = Field(default_factory=list)
    markdown: str = ""
    stamp_cleaned: bool = False
    elapsed_ms: int = Field(default=0, ge=0)
    warnings: list[str] = Field(default_factory=list)
    doc_id: str = ""
    dpi: int = Field(default=72, ge=72)
    carrier_tier: CarrierTier = "tier1_vector"
    regions: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _accept_spec_aliases(cls, data: Any) -> Any:
        """兼容设计文档 §3.4 字段别名（file_path/page），仍严守 extra='forbid'。"""
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "file_path" in out and "source_file" not in out:
            out["source_file"] = out.pop("file_path")
        elif "file_path" in out:
            out.pop("file_path")
        if "page" in out and "page_index" not in out:
            p = int(out.pop("page"))
            if p < 1:
                raise ValueError("page 必须 >= 1")
            out["page_index"] = p - 1
        elif "page" in out:
            out.pop("page")
        return out

    @property
    def file_path(self) -> str:
        return self.source_file

    @property
    def page(self) -> int:
        return self.page_index + 1

    def to_markdown(self, *, rebuild: bool = False) -> str:
        """汇总本页正文块与所有表格为可读 Markdown。"""
        if self.markdown and not rebuild:
            return self.markdown
        parts: list[str] = []
        for tb in self.text_blocks:
            txt = str(tb.get("text") or "").strip()
            if txt:
                parts.append(txt)
        for tbl in self.tables:
            md = tbl.to_markdown(rebuild=rebuild)
            if md:
                parts.append(md)
        return "\n\n".join(parts)

    def to_grid_matrix(self, table_index: int = 0, *, fill_merged: bool = False) -> list[list[str]]:
        """返回指定索引表格的二维字符串矩阵（无表格时返回空列表）。"""
        if not self.tables or not (0 <= table_index < len(self.tables)):
            return []
        return self.tables[table_index].to_grid_matrix(fill_merged=fill_merged)


__all__ = [
    "EngineId",
    "ConfidenceTier",
    "CarrierTier",
    "TableKind",
    "StructuredTableCell",
    "StructuredTableBlock",
    "StructuredPageResult",
]
