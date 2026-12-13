# -*- coding: utf-8 -*-
"""院标《输变电施工图提资编制说明与校验审计报告》Word 确定性渲染器（纯 python-docx MIT，零 LGPL 依赖）。

核心设计：
1. 100% 基于 python-docx (MIT) + lxml (BSD-3)，严禁引入 docxtpl (LGPL-2.1)；
2. 覆盖 6 大审计要素：
   ① 工程概况与输入资料/载体统计（含 CAD 源与 OCR 引擎分布）；
   ② 全 9 张提资表提取汇总与覆盖率/置信度统计；
   ③ CHK-01~17 跨表校验结果明细（含 PASS/WARN/BLOCK/INFO 底纹）；
   ④ 人工修订台账（修订前/后值、修订人/方式、修订原因与时间）；
   ⑤ 未确认/冲突（pending/ai_pending/conflict）项逐条复核清单；
   ⑥ 启用规则与 SKILL.md 版本快照；
3. Run 级合并安全替换 {{key}} 并保留中文字体（w:eastAsia），表格行 XML 深拷贝复刻母行样式；
4. 单次离线渲染耗时 < 1.0s。
"""
from __future__ import annotations

import copy
import datetime as _dt
import re
import time
from pathlib import Path
from typing import Any, Optional

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from pydantic import BaseModel, ConfigDict, Field

from .store import AUX_SHEETS, CORE_SHEETS, SHEET_ORDER, SHEET_SCHEMAS, cell_display_status

DEFAULT_AUDIT_TEMPLATE_PATH = (
    Path(__file__).resolve().parent / "defaults" / "templates" / "tizi_audit_report_template.docx"
)

_PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z0-9_]+)\}\}")

_STATUS_FILL_HEX = {
    "PASS": "E8F5E9",
    "WARN": "FFF8E1",
    "BLOCK": "FFEBEE",
    "INFO": "F1F5F9",
    "CONFLICT": "FFEBEE",
    "PENDING": "FFF8E1",
    "AI_PENDING": "EDE7F6",
}

_STATUS_CN = {
    "PASS": "通过",
    "WARN": "告警/偏差",
    "BLOCK": "阻断/缺漏",
    "INFO": "免提/无基准",
}

_ENGINE_LABELS = {
    "cad_dxf": "CAD 矢量直提 (DXF)",
    "cad_dwg_oda": "CAD 图纸 (DWG→DXF)",
    "pymupdf_vector": "PyMuPDF 矢量提取",
    "pdfplumber_vector": "pdfplumber 矢量表格",
    "rapid_onnx": "RapidONNX 离线识别",
    "pp_structure_v3": "PP-StructureV3 高精侧车",
    "winrt_ocr": "WinRT 离线兜底 OCR",
    "ocr_local": "本机离线 OCR",
    "ocr_vlm_reconciled": "OCR+VLM 双源交叉印证",
    "vlm_visual": "VLM 视觉精读",
    "llm_semantic": "LLM 语义理解",
    "rule_engine": "规则推导/查表",
    "manual": "人工修订/框选",
    "extract": "确定性直提",
}


class TiziAuditReportPayload(BaseModel):
    """Word 提资编制说明与校验审计报告结构化数据契约（extra='forbid'）。"""

    model_config = ConfigDict(extra="forbid")

    project_name: str = "输变电线路工程"
    voltage_level: str = ""
    design_stage: str = "施工图设计"
    audit_date: str = ""
    signoff_note: str = ""
    folder_name: str = ""
    input_sources: list[dict[str, Any]] = Field(default_factory=list)
    engine_coverage: list[dict[str, Any]] = Field(default_factory=list)
    sheet_summaries: list[dict[str, Any]] = Field(default_factory=list)
    chk_results: list[dict[str, Any]] = Field(default_factory=list)
    human_revisions: list[dict[str, Any]] = Field(default_factory=list)
    unconfirmed_items: list[dict[str, Any]] = Field(default_factory=list)
    rules_snapshot: dict[str, Any] = Field(default_factory=dict)
    skills_snapshot: list[dict[str, Any]] = Field(default_factory=list)
    overview_metrics: dict[str, Any] = Field(default_factory=dict)


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for existing in list(tc_pr.findall(qn("w:shd"))):
        tc_pr.remove(existing)
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{fill_hex}"/>')
    tc_pr.append(shd)


def _set_cell_margins(cell, *, top: int = 80, bottom: int = 80, left: int = 110, right: int = 110) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = tc_pr.find(qn("w:tcMar"))
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        el = tc_mar.find(qn(f"w:{side}"))
        if el is None:
            el = OxmlElement(f"w:{side}")
            tc_mar.append(el)
        el.set(qn("w:w"), str(val))
        el.set(qn("w:type"), "dxa")


def _set_table_borders(table, color: str = "CBD5E1", sz: str = "4") -> None:
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.find(qn("w:tblBorders"))
    if borders is not None:
        tbl_pr.remove(borders)
    borders_xml = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'  <w:left w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'  <w:bottom w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'  <w:right w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'  <w:insideH w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'  <w:insideV w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f"</w:tblBorders>"
    )
    tbl_pr.append(borders_xml)


def _set_run_font(
    run,
    *,
    east_asia: str = "宋体",
    ascii_font: str = "Calibri",
    size_pt: Optional[float] = None,
    bold: Optional[bool] = None,
    color_rgb: Optional[tuple[int, int, int]] = None,
) -> None:
    run.font.name = ascii_font
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:ascii"), ascii_font)
    r_fonts.set(qn("w:hAnsi"), ascii_font)
    r_fonts.set(qn("w:eastAsia"), east_asia)
    if size_pt is not None:
        run.font.size = Pt(size_pt)
    if bold is not None:
        run.bold = bold
    if color_rgb is not None:
        run.font.color.rgb = RGBColor(*color_rgb)


def _add_page_number_field(paragraph) -> None:
    run_pre = paragraph.add_run("第 ")
    _set_run_font(run_pre, east_asia="仿宋", size_pt=9, color_rgb=(100, 116, 139))
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    r_num = paragraph.add_run()
    _set_run_font(r_num, east_asia="仿宋", size_pt=9, color_rgb=(100, 116, 139))
    r_num._r.append(fld_begin)
    r_num._r.append(instr)
    r_num._r.append(fld_sep)
    r_num._r.append(fld_end)
    run_post = paragraph.add_run(" 页")
    _set_run_font(run_post, east_asia="仿宋", size_pt=9, color_rgb=(100, 116, 139))


def _add_styled_template_table(
    doc: Document,
    headers: list[str],
    sample_placeholders: list[str],
    col_widths_cm: list[float],
) -> None:
    table = doc.add_table(rows=2, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_table_borders(table, color="CBD5E1", sz="4")

    # 锁定表头跨页重复
    tr_pr = table.rows[0]._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))

    for idx, text in enumerate(headers):
        cell = table.rows[0].cells[idx]
        cell.width = Cm(col_widths_cm[idx])
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_shading(cell, "1F4E79")
        _set_cell_margins(cell, top=90, bottom=90, left=100, right=100)
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(1)
        p.paragraph_format.space_after = Pt(1)
        r = p.add_run(text)
        _set_run_font(r, east_asia="黑体", ascii_font="Calibri", size_pt=9.5, bold=True, color_rgb=(255, 255, 255))

    for idx, ph in enumerate(sample_placeholders):
        cell = table.rows[1].cells[idx]
        cell.width = Cm(col_widths_cm[idx])
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_before = Pt(1)
        p.paragraph_format.space_after = Pt(1)
        r = p.add_run(ph)
        _set_run_font(r, east_asia="宋体", ascii_font="Calibri", size_pt=9.0, color_rgb=(30, 41, 59))


def create_default_audit_template(output_path: str | Path = DEFAULT_AUDIT_TEMPLATE_PATH) -> Path:
    """用纯 python-docx (MIT) 生成院标《输变电施工图提资编制说明与校验审计报告》Word 母版。"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    doc = Document()
    for section in doc.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(2.2)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(1.8)
        section.right_margin = Cm(1.8)
        section.different_first_page_header_footer = False

        # 页眉
        hdr_p = section.header.paragraphs[0]
        hdr_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        r_hdr = hdr_p.add_run("输变电施工图提资编制说明与校验审计报告  |  {{project_name}}")
        _set_run_font(r_hdr, east_asia="仿宋", ascii_font="Calibri", size_pt=8.5, color_rgb=(100, 116, 139))

        # 页脚
        ftr_p = section.footer.paragraphs[0]
        ftr_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_ftr = ftr_p.add_run("PowerCostingAI 离线审计归档  ·  编制日期：{{audit_date}}  ·  ")
        _set_run_font(r_ftr, east_asia="仿宋", ascii_font="Calibri", size_pt=8.5, color_rgb=(100, 116, 139))
        _add_page_number_field(ftr_p)

    # 基础样式配置
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    n_rpr = normal.element.get_or_add_rPr()
    n_rfonts = n_rpr.find(qn("w:rFonts"))
    if n_rfonts is None:
        n_rfonts = OxmlElement("w:rFonts")
        n_rpr.insert(0, n_rfonts)
    n_rfonts.set(qn("w:eastAsia"), "宋体")

    for lvl, sz in ((1, 14), (2, 12)):
        st = doc.styles[f"Heading {lvl}"]
        st.font.name = "Calibri"
        st.font.size = Pt(sz)
        st.font.bold = True
        st.font.color.rgb = RGBColor(31, 78, 121)
        h_rpr = st.element.get_or_add_rPr()
        h_rfonts = h_rpr.find(qn("w:rFonts"))
        if h_rfonts is None:
            h_rfonts = OxmlElement("w:rFonts")
            h_rpr.insert(0, h_rfonts)
        h_rfonts.set(qn("w:eastAsia"), "黑体")

    # 封面区块
    p_org = doc.add_paragraph()
    p_org.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_org.paragraph_format.space_before = Pt(18)
    p_org.paragraph_format.space_after = Pt(6)
    r_org = p_org.add_run("输变电工程造价数字化提资归档件")
    _set_run_font(r_org, east_asia="仿宋", size_pt=11, color_rgb=(71, 85, 105))

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_before = Pt(4)
    p_title.paragraph_format.space_after = Pt(8)
    r_title = p_title.add_run("输变电施工图提资编制说明与校验审计报告")
    _set_run_font(r_title, east_asia="黑体", size_pt=18, bold=True, color_rgb=(31, 78, 121))

    p_sub = doc.add_paragraph()
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sub.paragraph_format.space_after = Pt(14)
    r_sub = p_sub.add_run("工程名称：{{project_name}}")
    _set_run_font(r_sub, east_asia="黑体", size_pt=12.5, bold=True, color_rgb=(15, 23, 42))

    # 表 0：封面/工程概况元信息表
    meta_tbl = doc.add_table(rows=4, cols=4)
    meta_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(meta_tbl, color="94A3B8", sz="4")
    meta_rows = [
        ("工程名称", "{{project_name}}", "电压等级", "{{voltage_level}}"),
        ("设计阶段", "{{design_stage}}", "编制/审计日期", "{{audit_date}}"),
        ("输入资料目录", "{{folder_name}}", "核心指标摘要", "{{headline_metrics}}"),
        ("签批/复核说明", "{{signoff_note}}", "规则配置版本", "{{rules_version}}"),
    ]
    meta_widths = [3.2, 5.5, 3.2, 5.5]
    for r_idx, row_vals in enumerate(meta_rows):
        for c_idx, txt in enumerate(row_vals):
            cell = meta_tbl.rows[r_idx].cells[c_idx]
            cell.width = Cm(meta_widths[c_idx])
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _set_cell_margins(cell, top=80, bottom=80, left=100, right=100)
            is_lbl = c_idx in (0, 2)
            if is_lbl:
                _set_cell_shading(cell, "EFF6FF")
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(1)
            run = p.add_run(txt)
            _set_run_font(
                run,
                east_asia="黑体" if is_lbl else "宋体",
                size_pt=9.5,
                bold=is_lbl,
                color_rgb=(31, 78, 121) if is_lbl else (15, 23, 42),
            )

    # 一、工程概况与输入资料及载体统计
    h1 = doc.add_heading("一、工程概况与输入资料及载体统计", level=1)
    h1.paragraph_format.space_before = Pt(14)
    p1 = doc.add_paragraph("{{overview_narrative}}")
    p1.paragraph_format.space_after = Pt(6)

    doc.add_heading("1.1 输入资料载体分布（含 PDF / Office / 扫描图 / CAD 源）", level=2)
    # 表 1：输入资料载体统计表
    _add_styled_template_table(
        doc,
        headers=["载体类别", "文件格式", "文件数量", "占比/说明"],
        sample_placeholders=["{{src_carrier}}", "{{src_ext}}", "{{src_count}}", "{{src_note}}"],
        col_widths_cm=[4.2, 3.2, 2.5, 7.5],
    )

    doc.add_heading("1.2 解析与 OCR 引擎分布统计", level=2)
    # 表 2：解析引擎分布表
    _add_styled_template_table(
        doc,
        headers=["解析引擎", "层级/角色", "命中格数", "占比", "说明"],
        sample_placeholders=["{{eng_name}}", "{{eng_tier}}", "{{eng_count}}", "{{eng_ratio}}", "{{eng_note}}"],
        col_widths_cm=[4.2, 2.8, 2.2, 2.2, 6.0],
    )

    # 二、全 9 张提资表提取汇总与覆盖率/置信度统计
    h2 = doc.add_heading("二、全 9 张提资表提取汇总与覆盖率/置信度统计", level=1)
    h2.paragraph_format.space_before = Pt(14)
    p2 = doc.add_paragraph("{{sheets_narrative}}")
    p2.paragraph_format.space_after = Pt(6)
    # 表 3：9 表汇总表
    _add_styled_template_table(
        doc,
        headers=["序号", "提资表名称", "分类", "行数", "填充覆盖率", "已确认率", "待核数", "冲突数", "人工修订", "平均置信度"],
        sample_placeholders=[
            "{{sh_idx}}", "{{sh_name}}", "{{sh_tier}}", "{{sh_rows}}", "{{sh_cov}}",
            "{{sh_conf_rate}}", "{{sh_pending}}", "{{sh_conflict}}", "{{sh_rev}}", "{{sh_avg_conf}}",
        ],
        col_widths_cm=[1.0, 3.1, 1.5, 1.3, 1.9, 1.8, 1.5, 1.5, 1.7, 2.1],
    )

    # 三、跨表交叉校验（CHK-01~17）结果明细
    h3 = doc.add_heading("三、跨表交叉校验（CHK-01~17）结果明细", level=1)
    h3.paragraph_format.space_before = Pt(14)
    p3 = doc.add_paragraph("{{checks_narrative}}")
    p3.paragraph_format.space_after = Pt(6)
    # 表 4：CHK 校验明细表
    _add_styled_template_table(
        doc,
        headers=["编号", "校验项目", "提取实得", "独立基准", "偏差/覆盖", "结论", "归因与核查说明"],
        sample_placeholders=[
            "{{chk_code}}", "{{chk_name}}", "{{chk_actual}}", "{{chk_expect}}",
            "{{chk_delta}}", "{{chk_status}}", "{{chk_note}}",
        ],
        col_widths_cm=[1.7, 3.2, 2.0, 2.0, 2.0, 1.9, 4.6],
    )

    # 四、人工修订台账
    h4 = doc.add_heading("四、人工修订台账", level=1)
    h4.paragraph_format.space_before = Pt(14)
    p4 = doc.add_paragraph("{{revisions_narrative}}")
    p4.paragraph_format.space_after = Pt(6)
    # 表 5：人工修订台账表
    _add_styled_template_table(
        doc,
        headers=["序号", "提资表", "行/锚点", "字段名", "修订前(机器原值)", "修订后值", "修订人/方式", "原因与时间"],
        sample_placeholders=[
            "{{rev_idx}}", "{{rev_sheet}}", "{{rev_anchor}}", "{{rev_col}}",
            "{{rev_old}}", "{{rev_new}}", "{{rev_actor}}", "{{rev_reason}}",
        ],
        col_widths_cm=[1.0, 2.4, 2.0, 2.4, 2.2, 2.2, 2.0, 3.2],
    )

    # 五、未确认与冲突项逐条复核清单
    h5 = doc.add_heading("五、未确认与冲突项逐条复核清单", level=1)
    h5.paragraph_format.space_before = Pt(14)
    p5 = doc.add_paragraph("{{unconfirmed_narrative}}")
    p5.paragraph_format.space_after = Pt(6)
    # 表 6：未确认/冲突清单表
    _add_styled_template_table(
        doc,
        headers=["序号", "状态", "提资表", "行/锚点", "字段名", "当前值", "复核提示/冲突候选", "原件出处"],
        sample_placeholders=[
            "{{unc_idx}}", "{{unc_status}}", "{{unc_sheet}}", "{{unc_anchor}}",
            "{{unc_col}}", "{{unc_val}}", "{{unc_reason}}", "{{unc_source}}",
        ],
        col_widths_cm=[1.0, 1.7, 2.4, 2.0, 2.3, 1.8, 3.6, 2.6],
    )

    # 六、启用规则与领域技能（SKILL.md）版本快照
    h6 = doc.add_heading("六、启用规则与领域技能（SKILL.md）版本快照", level=1)
    h6.paragraph_format.space_before = Pt(14)
    p6 = doc.add_paragraph("{{rules_narrative}}")
    p6.paragraph_format.space_after = Pt(6)
    # 表 7：技能与规则快照表
    _add_styled_template_table(
        doc,
        headers=["类别", "标识/ID", "名称", "版本", "状态/适用范围"],
        sample_placeholders=["{{sk_kind}}", "{{sk_id}}", "{{sk_name}}", "{{sk_ver}}", "{{sk_scope}}"],
        col_widths_cm=[2.4, 3.6, 4.0, 2.0, 5.4],
    )

    doc.save(str(out))
    return out


def _safe_str(val: Any, default: str = "—") -> str:
    if val is None or val == "":
        return default
    return str(val)


def _fmt_num(val: Any) -> str:
    if val is None or val == "":
        return "—"
    if isinstance(val, bool):
        return "是" if val else "否"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if abs(val - round(val)) < 1e-6:
            return str(int(round(val)))
        return f"{val:.3f}".rstrip("0").rstrip(".")
    return str(val)


def _row_anchor(row_obj: dict[str, Any], row_idx: int) -> str:
    out = row_obj.get("out") or {}
    for key in ("杆塔号", "基础型号", "线路段名称", "材料名称", "名称及规格", "单项工程名称", "导线悬垂串.型号"):
        v = out.get(key)
        if v not in (None, ""):
            return str(v)[:32]
    rid = row_obj.get("row_id")
    return str(rid) if rid else f"第{row_idx + 1}行"


def _classify_chk_status(chk: dict[str, Any]) -> str:
    kind = str(chk.get("kind") or "normal").strip().lower()
    if kind in ("skipped_manual_lib", "acknowledged_incomplete", "missing_baseline"):
        return "INFO"
    if chk.get("ok") is True:
        return "PASS"
    code = str(chk.get("code") or "").upper()
    sev = str(chk.get("severity") or "").lower()
    if (
        kind in ("incomplete", "blocking", "block")
        or chk.get("required_for_export") is True
        or code == "CHK-07"
        or sev in ("error", "block", "blocking")
    ):
        return "BLOCK"
    if chk.get("expect") is None and chk.get("ok") is None:
        return "INFO"
    return "WARN"


def _extract_engine_key(prov: dict[str, Any]) -> str:
    if not isinstance(prov, dict):
        return "extract"
    eng = str(prov.get("engine") or "").strip()
    if eng:
        return eng
    method = str(prov.get("method") or "extract").strip()
    if method in ("manual", "drawing_select"):
        return "manual"
    if method in ("derive", "lookup", "interval", "constant", "rollup", "std_lib_lookup", "multi_join_lookup"):
        return "rule_engine"
    if method in ("vlm_visual_read", "vlm_learned"):
        return "vlm_visual"
    if method in ("llm_semantic", "llm_classify", "llm_page_extract"):
        return "llm_semantic"
    if method in ("ocr_local", "ocr_extract"):
        return "ocr_local"
    return "extract"


def _collect_input_sources(job: Any, metrics: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """收集输入资料与载体分布（兼容 CAD DXF/DWG、PDF、Office 与独立扫描图）。"""
    if isinstance(metrics, dict) and isinstance(metrics.get("input_sources"), list):
        return [dict(x) for x in metrics["input_sources"] if isinstance(x, dict)]

    buckets: dict[str, dict[str, Any]] = {}
    ext_to_carrier = {
        ".pdf": ("工程图纸/清册 PDF", "PDF"),
        ".dxf": ("CAD 原生矢量图 (N1_CAD_DXF)", "DXF"),
        ".dwg": ("CAD 二进制图纸 (N1_CAD_DWG)", "DWG"),
        ".xlsx": ("电子表格 Excel", "XLSX"),
        ".xlsm": ("电子表格 Excel(含宏)", "XLSM"),
        ".xls": ("电子表格 Excel(旧版)", "XLS"),
        ".docx": ("Word 设计说明书/文档", "DOCX"),
        ".png": ("独立扫描图", "PNG"),
        ".jpg": ("独立扫描图", "JPG"),
        ".jpeg": ("独立扫描图", "JPEG"),
        ".tif": ("独立扫描图", "TIF"),
        ".tiff": ("独立扫描图", "TIFF"),
    }

    files_list: list[str] = []
    if job is not None:
        pipe = getattr(job, "pipe", None)
        disc = getattr(pipe, "discovered", None) if pipe is not None else None
        if isinstance(disc, list):
            for item in disc:
                if isinstance(item, dict):
                    p = item.get("rel") or item.get("path") or item.get("name") or ""
                    if p:
                        files_list.append(str(p))
                elif isinstance(item, str):
                    files_list.append(item)
        if not files_list:
            folder = getattr(job, "folder", "")
            if folder and Path(folder).is_dir():
                for fp in Path(folder).rglob("*"):
                    if fp.is_file() and fp.suffix.lower() in ext_to_carrier:
                        files_list.append(fp.name)

    if isinstance(metrics, dict) and isinstance(metrics.get("files"), list):
        files_list.extend(str(x) for x in metrics["files"] if x)

    for fp in files_list:
        ext = Path(fp).suffix.lower()
        carrier, label = ext_to_carrier.get(ext, ("其他资料", ext.lstrip(".").upper() or "OTHER"))
        b = buckets.setdefault(ext or "other", {"carrier": carrier, "ext": label, "count": 0, "note": ""})
        b["count"] += 1

    total = sum(b["count"] for b in buckets.values())
    out = []
    for b in sorted(buckets.values(), key=lambda x: (-x["count"], x["ext"])):
        pct = f"{b['count'] / total * 100:.1f}%" if total else "0.0%"
        cad_hint = "（矢量直提/ODA转码通道）" if b["ext"] in ("DXF", "DWG") else ""
        out.append({
            "carrier": b["carrier"],
            "ext": b["ext"],
            "count": b["count"],
            "note": f"占输入资料 {pct}{cad_hint}",
        })
    if not out:
        out.append({
            "carrier": "未绑定目录或内存中构造工作簿",
            "ext": "—",
            "count": 0,
            "note": "仅基于当前内存 ProjectTiziStore 生成审计报告",
        })
    return out


def _collect_rules_snapshot(rules_config: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    cfg = rules_config
    if cfg is None:
        try:
            from .aux_rules import load_aux_rules
            cfg = load_aux_rules()
        except Exception:  # noqa: BLE001
            cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    integrations = cfg.get("integrations") if isinstance(cfg.get("integrations"), dict) else {}
    return {
        "version": str(cfg.get("version") or "20261208.2"),
        "effective_date": str(cfg.get("effective_date") or "2026-12-08"),
        "reference_standard": str(cfg.get("reference_standard") or "输变电施工图提资院标规程"),
        "integrations": dict(integrations),
    }


def _collect_skills_snapshot(skills_catalog: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    if isinstance(skills_catalog, list):
        return [dict(x) for x in skills_catalog if isinstance(x, dict)]
    try:
        from .skills.loader import get_skill_catalog
        cat = get_skill_catalog()
        raw = cat.list_skills() if hasattr(cat, "list_skills") else []
        out = []
        for sk in raw:
            if isinstance(sk, dict):
                out.append(sk)
            elif hasattr(sk, "to_dict"):
                out.append(sk.to_dict())
            elif hasattr(sk, "model_dump"):
                out.append(sk.model_dump())
            else:
                out.append({
                    "id": getattr(sk, "id", getattr(sk, "name", "")),
                    "name": getattr(sk, "name", ""),
                    "version": getattr(sk, "version", "1.0.0"),
                    "description": getattr(sk, "description", ""),
                    "applicable_sheets": getattr(sk, "applicable_sheets", []),
                })
        return out
    except Exception:  # noqa: BLE001
        return []


def build_audit_report_payload(
    store: Any,
    checks: Optional[list[dict[str, Any]]] = None,
    *,
    job: Any = None,
    metrics: Optional[dict[str, Any]] = None,
    signoff_note: str = "",
    include_revisions: bool = True,
    rules_config: Optional[dict[str, Any]] = None,
    skills_catalog: Optional[list[dict[str, Any]]] = None,
) -> TiziAuditReportPayload:
    """从 ProjectTiziStore / TiziJob / checks 聚合生成 6 大要素完整报告负载。"""
    if store is None and job is not None:
        pipe = getattr(job, "pipe", None)
        store = getattr(pipe, "store", None) if pipe is not None else None
    if checks is None and job is not None:
        pipe = getattr(job, "pipe", None)
        if pipe is not None:
            checks = list(getattr(pipe, "workbook_checks", None) or getattr(pipe, "checks", None) or [])
    checks_list = list(checks or [])

    if isinstance(store, dict):
        sheets_map = store.get("sheets") or {}
        store_signoff = str(store.get("signoff_note") or "")
    elif store is not None:
        sheets_map = getattr(store, "sheets", None) or {}
        store_signoff = str(getattr(store, "signoff_note", "") or "")
    else:
        sheets_map = {}
        store_signoff = ""

    # 1. 工程概况元数据
    basic_rows = (sheets_map.get("基本信息") or {}).get("rows") or []
    basic_first = (basic_rows[0].get("out") or {}) if basic_rows else {}
    proj_name = (
        str(basic_first.get("单项工程名称") or "").strip()
        or str(getattr(job, "project_name", "") or "").strip()
        or str((metrics or {}).get("project_name") or "").strip()
        or "输变电线路工程"
    )
    voltage = (
        str(basic_first.get("电压等级") or "").strip()
        or str((metrics or {}).get("voltage_level") or "").strip()
        or "—"
    )
    design_stage = str(basic_first.get("设计阶段") or "").strip() or "施工图设计"
    folder_name = ""
    if job is not None and getattr(job, "folder", ""):
        folder_name = Path(str(job.folder)).name
    elif isinstance(metrics, dict) and metrics.get("folder_name"):
        folder_name = str(metrics["folder_name"])
    else:
        folder_name = "当前提资工作簿"

    eff_signoff = (
        str(signoff_note or "").strip()
        or str(getattr(job, "signoff_note", "") or "").strip()
        or store_signoff
        or "待造价工程师最终复核签认"
    )
    audit_date = str((metrics or {}).get("audit_date") or _dt.datetime.now().strftime("%Y-%m-%d %H:%M"))

    # 2. 全 9 张表提取汇总 + 引擎分布 + 人工修订 + 未确认/冲突清单
    sheet_summaries: list[dict[str, Any]] = []
    engine_counts: dict[str, int] = {}
    human_revisions: list[dict[str, Any]] = []
    unconfirmed_items: list[dict[str, Any]] = []

    total_cells_all = 0
    total_filled_all = 0
    total_confirmed_all = 0

    for idx, sname in enumerate(SHEET_ORDER, 1):
        sh = sheets_map.get(sname) or {}
        rows = sh.get("rows") or []
        schema_cols = (SHEET_SCHEMAS.get(sname) or {}).get("columns") or []
        core_col_keys = [c["key"] for c in schema_cols if not c.get("virtual")]
        if not core_col_keys and rows:
            core_col_keys = list((rows[0].get("out") or {}).keys())

        row_cnt = len(rows)
        filled = 0
        confirmed = 0
        pending_cnt = 0
        conflict_cnt = 0
        rev_cnt = 0
        confs: list[float] = []

        for r_idx, row_obj in enumerate(rows):
            r_out = row_obj.get("out") or {}
            r_prov = row_obj.get("prov") or {}
            anchor = _row_anchor(row_obj, r_idx)
            col_iter = core_col_keys if core_col_keys else list(r_out.keys())
            for col in col_iter:
                val = r_out.get(col)
                pv = r_prov.get(col) if isinstance(r_prov.get(col), dict) else {}
                disp = cell_display_status(val, pv)

                if val not in (None, ""):
                    filled += 1
                    eng_k = _extract_engine_key(pv)
                    engine_counts[eng_k] = engine_counts.get(eng_k, 0) + 1
                    c_val = pv.get("conf")
                    if isinstance(c_val, (int, float)):
                        confs.append(float(c_val))

                if disp in ("extract", "rule", "manual", "drawing"):
                    if val not in (None, ""):
                        confirmed += 1
                elif disp == "conflict":
                    conflict_cnt += 1
                    evs = pv.get("evidences") or []
                    ev0 = evs[0] if evs and isinstance(evs[0], dict) else {}
                    src_f = ev0.get("file") or pv.get("source") or ""
                    src_p = ev0.get("page") if ev0.get("page") is not None else pv.get("page")
                    src_str = f"{Path(str(src_f)).name} P{src_p}" if src_f and src_p else (Path(str(src_f)).name if src_f else "—")
                    cands = pv.get("conflict_candidates") or []
                    cand_txt = f"候选: {', '.join(str(x) for x in cands[:4])}" if cands else ""
                    note_txt = str(pv.get("note") or "").strip()
                    reason = "；".join(p for p in (cand_txt, note_txt) if p) or "多源数值冲突待人工裁决"
                    unconfirmed_items.append({
                        "status": "conflict",
                        "status_label": "冲突(P0)",
                        "sheet": sname,
                        "row_idx": r_idx,
                        "anchor": anchor,
                        "column": col,
                        "value": val,
                        "reason": reason,
                        "source": src_str,
                    })
                elif disp in ("pending", "ai_pending"):
                    pending_cnt += 1
                    evs = pv.get("evidences") or []
                    ev0 = evs[0] if evs and isinstance(evs[0], dict) else {}
                    src_f = ev0.get("file") or pv.get("source") or ""
                    src_p = ev0.get("page") if ev0.get("page") is not None else pv.get("page")
                    src_str = f"{Path(str(src_f)).name} P{src_p}" if src_f and src_p else (Path(str(src_f)).name if src_f else "—")
                    reason = str(pv.get("note") or pv.get("formula_trace") or "").strip() or (
                        "AI/OCR 提取结果待人工确认" if disp == "ai_pending" else "存疑或规则缺省项待核实"
                    )
                    unconfirmed_items.append({
                        "status": disp,
                        "status_label": "AI待核(P1)" if disp == "ai_pending" else "待复核(P1)",
                        "sheet": sname,
                        "row_idx": r_idx,
                        "anchor": anchor,
                        "column": col,
                        "value": val,
                        "reason": reason,
                        "source": src_str,
                    })

                revs = pv.get("revisions") or []
                if revs:
                    rev_cnt += len(revs)
                    if include_revisions:
                        for rv in revs:
                            if not isinstance(rv, dict):
                                continue
                            human_revisions.append({
                                "sheet": sname,
                                "row_idx": r_idx,
                                "anchor": anchor,
                                "column": col,
                                "old_value": rv.get("old", pv.get("machine_value")),
                                "new_value": rv.get("new", val),
                                "actor": str(rv.get("actor") or rv.get("user") or rv.get("action") or "manual"),
                                "reason": str(rv.get("note") or rv.get("reason") or "人工修订").strip(),
                                "time": str(rv.get("time") or ""),
                            })

        total_cells = row_cnt * max(1, len(core_col_keys)) if row_cnt else 0
        cov_pct = round(filled / total_cells * 100.0, 1) if total_cells else 0.0
        conf_rate = round(confirmed / filled * 100.0, 1) if filled else 0.0
        avg_conf = round(sum(confs) / len(confs) * 100.0, 1) if confs else 0.0
        total_cells_all += total_cells
        total_filled_all += filled
        total_confirmed_all += confirmed

        sheet_summaries.append({
            "index": idx,
            "sheet": sname,
            "tier": "核心表" if sname in CORE_SHEETS else ("辅助表" if sname in AUX_SHEETS else "扩展表"),
            "rows": row_cnt,
            "filled": filled,
            "total_cells": total_cells,
            "coverage_pct": cov_pct,
            "confirmed_rate_pct": conf_rate,
            "pending_count": pending_cnt,
            "conflict_count": conflict_cnt,
            "revision_count": rev_cnt,
            "avg_confidence_pct": avg_conf,
        })

    # 3. 引擎分布统计
    if isinstance(metrics, dict) and isinstance(metrics.get("engine_coverage"), list):
        engine_coverage = [dict(x) for x in metrics["engine_coverage"] if isinstance(x, dict)]
    else:
        total_eng = sum(engine_counts.values())
        engine_coverage = []
        for ek, cnt in sorted(engine_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            ratio = round(cnt / total_eng * 100.0, 1) if total_eng else 0.0
            tier = (
                "Tier 0" if ek.startswith("cad_")
                else "Tier 1" if ek in ("pymupdf_vector", "pdfplumber_vector", "extract")
                else "Tier 2" if ek in ("rapid_onnx", "ocr_local")
                else "Tier 3" if ek in ("pp_structure_v3", "ocr_vlm_reconciled", "vlm_visual")
                else "兜底" if ek == "winrt_ocr"
                else "规则/人工"
            )
            engine_coverage.append({
                "engine": ek,
                "label": _ENGINE_LABELS.get(ek, ek),
                "tier": tier,
                "count": cnt,
                "ratio_pct": ratio,
                "note": "离线确定性/受控来源" if ek not in ("vlm_visual", "llm_semantic") else "AI 辅助提取（受人工复核门禁保护）",
            })
        if not engine_coverage:
            engine_coverage.append({
                "engine": "none",
                "label": "暂无提取格统计",
                "tier": "—",
                "count": 0,
                "ratio_pct": 0.0,
                "note": "工作簿尚未填入数据",
            })

    # 4. CHK-01~17 校验明细
    chk_results: list[dict[str, Any]] = []
    chk_pass = chk_warn = chk_block = chk_info = 0
    for c in checks_list:
        if not isinstance(c, dict):
            continue
        st = _classify_chk_status(c)
        if st == "PASS":
            chk_pass += 1
        elif st == "WARN":
            chk_warn += 1
        elif st == "BLOCK":
            chk_block += 1
        else:
            chk_info += 1
        unit = str(c.get("unit") or "").strip()
        u_sfx = f" {unit}" if unit else ""
        actual_txt = f"{_fmt_num(c.get('actual'))}{u_sfx}" if c.get("actual") is not None else "—"
        expect_txt = f"{_fmt_num(c.get('expect'))}{u_sfx}" if c.get("expect") is not None else "无独立基准"
        if c.get("kind") == "incomplete" and c.get("coverage") is not None:
            delta_txt = f"覆盖 {round(float(c['coverage']) * 100)}%"
        elif c.get("rate") is not None and c.get("expect") is not None:
            rate_pct = float(c["rate"]) * 100.0
            raw_diff = c.get("diff")
            if raw_diff is not None:
                try:
                    f_diff = float(raw_diff)
                    if f_diff < 0 and rate_pct > 0:
                        rate_pct = -rate_pct
                    elif f_diff > 0 and rate_pct < 0:
                        rate_pct = abs(rate_pct)
                except (TypeError, ValueError):
                    pass
            delta_txt = f"{rate_pct:+.1f}%"
        elif c.get("diff") is not None and c.get("expect") is not None:
            delta_txt = f"{_fmt_num(c.get('diff'))}{u_sfx}"
        else:
            delta_txt = "—"
        chk_results.append({
            "code": str(c.get("code") or "CHK"),
            "name": str(c.get("name") or c.get("title") or "跨表校验项"),
            "actual": actual_txt,
            "expect": expect_txt,
            "delta": delta_txt,
            "status": st,
            "status_label": _STATUS_CN.get(st, st),
            "note": str(c.get("root_cause") or c.get("note") or c.get("message") or ("校验通过" if st == "PASS" else "")),
        })

    # 5. 输入资料、规则与技能快照
    input_sources = _collect_input_sources(job, metrics)
    rules_snapshot = _collect_rules_snapshot(rules_config)
    skills_snapshot = _collect_skills_snapshot(skills_catalog)

    overview_metrics = {
        "total_sheets": len(sheet_summaries),
        "non_empty_sheets": sum(1 for s in sheet_summaries if s["rows"] > 0),
        "total_rows": sum(s["rows"] for s in sheet_summaries),
        "total_filled": total_filled_all,
        "overall_coverage_pct": round(total_filled_all / total_cells_all * 100.0, 1) if total_cells_all else 0.0,
        "overall_confirmed_pct": round(total_confirmed_all / total_filled_all * 100.0, 1) if total_filled_all else 0.0,
        "chk_total": len(chk_results),
        "chk_pass": chk_pass,
        "chk_warn": chk_warn,
        "chk_block": chk_block,
        "chk_info": chk_info,
        "revisions_count": len(human_revisions),
        "unconfirmed_count": len(unconfirmed_items),
        "conflict_count": sum(1 for u in unconfirmed_items if u["status"] == "conflict"),
        "pending_count": sum(1 for u in unconfirmed_items if u["status"] != "conflict"),
    }

    return TiziAuditReportPayload(
        project_name=proj_name,
        voltage_level=voltage,
        design_stage=design_stage,
        audit_date=audit_date,
        signoff_note=eff_signoff,
        folder_name=folder_name,
        input_sources=input_sources,
        engine_coverage=engine_coverage,
        sheet_summaries=sheet_summaries,
        chk_results=chk_results,
        human_revisions=human_revisions,
        unconfirmed_items=unconfirmed_items,
        rules_snapshot=rules_snapshot,
        skills_snapshot=skills_snapshot,
        overview_metrics=overview_metrics,
    )


class TiziAuditDocxRenderer:
    """预置院标模板确定性 Word 渲染器（纯 python-docx MIT，离线渲染 < 1.0s）。"""

    def __init__(self, template_path: Optional[str | Path] = None) -> None:
        self.template_path = Path(template_path) if template_path else DEFAULT_AUDIT_TEMPLATE_PATH

    @staticmethod
    def _replace_paragraph_placeholders(paragraph, mapping: dict[str, str]) -> None:
        full_text = paragraph.text
        if "{{" not in full_text:
            return

        def _sub(match):
            key = match.group(1)
            return mapping.get(key, "")

        new_text = _PLACEHOLDER_RE.sub(_sub, full_text)
        if new_text == full_text:
            return

        runs = paragraph.runs
        if not runs:
            r = paragraph.add_run(new_text)
            _set_run_font(r, east_asia="宋体", size_pt=10.5)
            return
        # Run 级合并：保留首 Run 字体/颜色/字号及 w:eastAsia 属性，清空其余 Run
        runs[0].text = new_text
        for extra in runs[1:]:
            extra.text = ""

    @staticmethod
    def _set_cell_text_preserve_style(cell, text: str, *, fill_hex: Optional[str] = None) -> None:
        p = cell.paragraphs[0]
        if p.runs:
            p.runs[0].text = text
            for extra in p.runs[1:]:
                extra.text = ""
        else:
            r = p.add_run(text)
            _set_run_font(r, east_asia="宋体", size_pt=9.0)
        if fill_hex:
            _set_cell_shading(cell, fill_hex)

    @classmethod
    def _fill_dynamic_table(
        cls,
        table,
        rows_data: list[list[str]],
        *,
        empty_message: str,
        row_fills: Optional[list[Optional[str]]] = None,
        status_col_idx: Optional[int] = None,
        status_fills: Optional[list[Optional[str]]] = None,
    ) -> None:
        if len(table.rows) < 2:
            return
        proto_tr = copy.deepcopy(table.rows[1]._tr)
        # 移除模板母行，按真实数据批量克隆追加
        table._tbl.remove(table.rows[1]._tr)

        if not rows_data:
            new_tr = copy.deepcopy(proto_tr)
            table._tbl.append(new_tr)
            new_row = table.rows[-1]
            col_cnt = len(new_row.cells)
            cls._set_cell_text_preserve_style(new_row.cells[0], empty_message, fill_hex="F8FAFC")
            for ci in range(1, col_cnt):
                cls._set_cell_text_preserve_style(new_row.cells[ci], "", fill_hex="F8FAFC")
            if col_cnt > 1:
                new_row.cells[0].merge(new_row.cells[col_cnt - 1])
            return

        for r_idx, row_vals in enumerate(rows_data):
            new_tr = copy.deepcopy(proto_tr)
            table._tbl.append(new_tr)
            new_row = table.rows[-1]
            r_fill = row_fills[r_idx] if row_fills and r_idx < len(row_fills) else None
            s_fill = status_fills[r_idx] if status_fills and r_idx < len(status_fills) else None
            for ci, cell in enumerate(new_row.cells):
                txt = row_vals[ci] if ci < len(row_vals) else ""
                c_fill = s_fill if (status_col_idx is not None and ci == status_col_idx and s_fill) else r_fill
                cls._set_cell_text_preserve_style(cell, txt, fill_hex=c_fill)

    def render(self, payload: TiziAuditReportPayload, output_path: str | Path) -> str:
        t0 = time.perf_counter()
        tpl = self.template_path
        if not tpl.is_file():
            create_default_audit_template(tpl)

        doc = Document(str(tpl))
        m = payload.overview_metrics or {}
        rules = payload.rules_snapshot or {}
        chk_pass = int(m.get("chk_pass", 0))
        chk_warn = int(m.get("chk_warn", 0))
        chk_block = int(m.get("chk_block", 0))
        chk_info = int(m.get("chk_info", 0))
        chk_total = int(m.get("chk_total", len(payload.chk_results)))
        unc_cnt = int(m.get("unconfirmed_count", len(payload.unconfirmed_items)))
        conf_cnt = int(m.get("conflict_count", 0))
        rev_cnt = int(m.get("revisions_count", len(payload.human_revisions)))

        cad_cnt = sum(int(x.get("count", 0)) for x in payload.input_sources if str(x.get("ext", "")).upper() in ("DXF", "DWG"))
        total_files = sum(int(x.get("count", 0)) for x in payload.input_sources)

        placeholders = {
            "project_name": _safe_str(payload.project_name, "输变电线路工程"),
            "voltage_level": _safe_str(payload.voltage_level, "—"),
            "design_stage": _safe_str(payload.design_stage, "施工图设计"),
            "audit_date": _safe_str(payload.audit_date, _dt.datetime.now().strftime("%Y-%m-%d %H:%M")),
            "folder_name": _safe_str(payload.folder_name, "—"),
            "signoff_note": _safe_str(payload.signoff_note, "无附加签发说明"),
            "rules_version": _safe_str(rules.get("version"), "20261208.2"),
            "headline_metrics": (
                f"9表就绪 {m.get('non_empty_sheets', 0)}/9 · 校验通过 {chk_pass}/{chk_total} · "
                f"待核 {unc_cnt} 格 · 人工修订 {rev_cnt} 条"
            ),
            "overview_narrative": (
                f"本报告针对《{payload.project_name}》（电压等级：{payload.voltage_level or '—'}，"
                f"阶段：{payload.design_stage or '施工图设计'}）的施工图提资成果进行自动化离线审计。"
                f"本次共识别输入资料 {total_files} 份（其中原生 CAD 图纸 {cad_cnt} 份），"
                f"有效提取单元格 {m.get('total_filled', 0)} 格，整体已确认率 {m.get('overall_confirmed_pct', 0.0):.1f}%。"
            ),
            "sheets_narrative": (
                f"共纳入院标 9 张提资核心业务表，合计数据行 {m.get('total_rows', 0)} 行，"
                f"总体单元格填充覆盖率 {m.get('overall_coverage_pct', 0.0):.1f}%，已确认率 {m.get('overall_confirmed_pct', 0.0):.1f}%。"
            ),
            "checks_narrative": (
                f"共执行跨表双源校验 {chk_total} 项（CHK-01~17 体系）："
                f"通过 {chk_pass} 项、告警/偏差 {chk_warn} 项、阻断/缺漏 {chk_block} 项、免提/无基准 {chk_info} 项。"
            ),
            "revisions_narrative": (
                f"共记录人工修订台账 {rev_cnt} 条（保留机器原值与操作留痕，支持逐格回退与全链路溯源）。"
            ),
            "unconfirmed_narrative": (
                f"当前待人工复核及多源冲突单元格合计 {unc_cnt} 格（其中 P0 冲突 {conf_cnt} 格、"
                f"P1 待复核/AI待核 {max(0, unc_cnt - conf_cnt)} 格）。"
            ),
            "rules_narrative": (
                f"当前启用规则版本 {rules.get('version', '20261208.2')}（生效日期 {rules.get('effective_date', '2026-12-08')}），"
                f"依据规范：{rules.get('reference_standard', '输变电施工图提资院标规程')}；"
                f"共加载声明式电力造价技能包（SKILL.md）{len(payload.skills_snapshot)} 套。"
            ),
        }

        # 1. 替换页眉、页脚、正文段落与封面信息表中的占位符
        for section in doc.sections:
            for p in section.header.paragraphs:
                self._replace_paragraph_placeholders(p, placeholders)
            for p in section.footer.paragraphs:
                self._replace_paragraph_placeholders(p, placeholders)
        for p in doc.paragraphs:
            self._replace_paragraph_placeholders(p, placeholders)
        if doc.tables:
            for row in doc.tables[0].rows:
                for cell in row.cells:
                    for p in cell.paragraphs:
                        self._replace_paragraph_placeholders(p, placeholders)

        # 2. 表 1：输入资料载体统计
        if len(doc.tables) > 1:
            src_rows = [
                [
                    _safe_str(s.get("carrier")),
                    _safe_str(s.get("ext")),
                    str(s.get("count", 0)),
                    _safe_str(s.get("note")),
                ]
                for s in payload.input_sources
            ]
            self._fill_dynamic_table(doc.tables[1], src_rows, empty_message="未检测到输入资料载体记录")

        # 3. 表 2：解析与 OCR 引擎分布
        if len(doc.tables) > 2:
            eng_rows = [
                [
                    _safe_str(e.get("label") or e.get("engine")),
                    _safe_str(e.get("tier")),
                    str(e.get("count", 0)),
                    f"{float(e.get('ratio_pct', 0.0)):.1f}%",
                    _safe_str(e.get("note")),
                ]
                for e in payload.engine_coverage
            ]
            self._fill_dynamic_table(doc.tables[2], eng_rows, empty_message="暂无引擎提取分布统计")

        # 4. 表 3：全 9 张提资表提取汇总
        if len(doc.tables) > 3:
            sh_rows = [
                [
                    str(s.get("index", i + 1)),
                    _safe_str(s.get("sheet")),
                    _safe_str(s.get("tier")),
                    str(s.get("rows", 0)),
                    f"{float(s.get('coverage_pct', 0.0)):.1f}%",
                    f"{float(s.get('confirmed_rate_pct', 0.0)):.1f}%",
                    str(s.get("pending_count", 0)),
                    str(s.get("conflict_count", 0)),
                    str(s.get("revision_count", 0)),
                    f"{float(s.get('avg_confidence_pct', 0.0)):.1f}%",
                ]
                for i, s in enumerate(payload.sheet_summaries)
            ]
            self._fill_dynamic_table(doc.tables[3], sh_rows, empty_message="暂无提资表统计数据")

        # 5. 表 4：CHK-01~17 校验明细（按 PASS/WARN/BLOCK/INFO 填充底纹）
        if len(doc.tables) > 4:
            chk_rows = []
            chk_fills = []
            for c in payload.chk_results:
                st = str(c.get("status") or "INFO").upper()
                chk_rows.append([
                    _safe_str(c.get("code")),
                    _safe_str(c.get("name")),
                    _safe_str(c.get("actual")),
                    _safe_str(c.get("expect")),
                    _safe_str(c.get("delta")),
                    _safe_str(c.get("status_label") or _STATUS_CN.get(st, st)),
                    _safe_str(c.get("note")),
                ])
                chk_fills.append(_STATUS_FILL_HEX.get(st, "F8FAFC"))
            self._fill_dynamic_table(
                doc.tables[4],
                chk_rows,
                empty_message="当前未生成跨表校验结果（CHK-01~17）",
                row_fills=chk_fills,
                status_col_idx=5,
                status_fills=chk_fills,
            )

        # 6. 表 5：人工修订台账
        if len(doc.tables) > 5:
            rev_rows = [
                [
                    str(i + 1),
                    _safe_str(r.get("sheet")),
                    _safe_str(r.get("anchor")),
                    _safe_str(r.get("column")),
                    _safe_str(r.get("old_value"), "空"),
                    _safe_str(r.get("new_value"), "空"),
                    _safe_str(r.get("actor"), "manual"),
                    " · ".join(p for p in (_safe_str(r.get("reason"), ""), _safe_str(r.get("time"), "")) if p) or "—",
                ]
                for i, r in enumerate(payload.human_revisions[:200])
            ]
            if len(payload.human_revisions) > 200:
                omitted_rev = len(payload.human_revisions) - 200
                rev_rows.append([
                    "…",
                    "截断提示",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    f"其余 {omitted_rev} 条已省略，完整明细请见 tizi_audit.xlsx",
                ])
            self._fill_dynamic_table(doc.tables[5], rev_rows, empty_message="尚无人工修订记录")

        # 7. 表 6：未确认与冲突项逐条复核清单
        if len(doc.tables) > 6:
            unc_rows = []
            unc_status_fills = []
            for i, u in enumerate(payload.unconfirmed_items[:200]):
                st_u = str(u.get("status") or "pending").upper()
                unc_rows.append([
                    str(i + 1),
                    _safe_str(u.get("status_label") or st_u),
                    _safe_str(u.get("sheet")),
                    _safe_str(u.get("anchor")),
                    _safe_str(u.get("column")),
                    _safe_str(u.get("value"), "空"),
                    _safe_str(u.get("reason")),
                    _safe_str(u.get("source")),
                ])
                unc_status_fills.append(_STATUS_FILL_HEX.get(st_u, "FFF8E1"))
            if len(payload.unconfirmed_items) > 200:
                omitted_unc = len(payload.unconfirmed_items) - 200
                unc_rows.append([
                    "…",
                    "截断提示",
                    "—",
                    "—",
                    "—",
                    "—",
                    f"其余 {omitted_unc} 条已省略，完整明细请见 tizi_audit.xlsx",
                    "tizi_audit.xlsx",
                ])
                unc_status_fills.append(_STATUS_FILL_HEX["INFO"])
            self._fill_dynamic_table(
                doc.tables[6],
                unc_rows,
                empty_message="全部单元格均已核清，无待复核或冲突项",
                status_col_idx=1,
                status_fills=unc_status_fills,
            )

        # 8. 表 7：启用规则与 SKILL.md 版本快照
        if len(doc.tables) > 7:
            snap_rows: list[list[str]] = [
                [
                    "业务规则基线",
                    "rules.aux_20261208.yaml",
                    _safe_str(rules.get("reference_standard"), "电力线路提资规则"),
                    _safe_str(rules.get("version"), "20261208.2"),
                    f"生效日期：{_safe_str(rules.get('effective_date'), '2026-12-08')}",
                ]
            ]
            integrations = rules.get("integrations") if isinstance(rules.get("integrations"), dict) else {}
            if integrations:
                flags_brief = ", ".join(
                    f"{k}={v}" for k, v in integrations.items() if isinstance(v, (bool, str, int, float))
                )
                if flags_brief:
                    snap_rows.append([
                        "集成特性开关",
                        "integrations",
                        "开源引擎 / MCP / CAD / Skill 开关快照",
                        _safe_str(rules.get("version"), "20261208.2"),
                        flags_brief[:160],
                    ])
            for sk in payload.skills_snapshot:
                sheets_app = sk.get("applicable_sheets") or []
                scope_txt = "、".join(str(x) for x in sheets_app[:5]) if isinstance(sheets_app, list) and sheets_app else _safe_str(sk.get("description"), "通用提资技能")[:80]
                snap_rows.append([
                    "SKILL.md 技能包",
                    _safe_str(sk.get("id") or sk.get("name")),
                    _safe_str(sk.get("name") or sk.get("id")),
                    _safe_str(sk.get("version"), "1.0.0"),
                    scope_txt,
                ])
            self._fill_dynamic_table(doc.tables[7], snap_rows, empty_message="使用默认内置规则快照")

        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out_p))
        _ = int((time.perf_counter() - t0) * 1000)
        return str(out_p)
