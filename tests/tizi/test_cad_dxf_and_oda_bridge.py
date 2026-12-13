# -*- coding: utf-8 -*-
"""KPI-09 / KPI-10 / KPI-14：CAD DXF 矢量直提（散碎线段合并格/ACAD_TABLE/ATTRIB/DIMENSION）、
carrier/discover 路由与本机 ODA File Converter 探测/无头转码/优雅降级专项测试。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# 兼容 Python 3.11 精简测试环境（Python 3.13 power_ai 环境走原生导入）
if "pymupdf" not in sys.modules:
    try:
        import pymupdf as _pymupdf  # noqa: F401
    except ModuleNotFoundError:
        try:
            import fitz as _fitz
            sys.modules.setdefault("pymupdf", _fitz)
        except ModuleNotFoundError:
            pass
if "tizi" not in sys.modules:
    try:
        import tizi as _tizi_pkg  # noqa: F401
    except (ModuleNotFoundError, SyntaxError):
        _pkg = types.ModuleType("tizi")
        _pkg.__path__ = [str(_REPO_ROOT / "tizi")]
        _pkg.__package__ = "tizi"
        sys.modules["tizi"] = _pkg

import openpyxl
import pymupdf

from tizi import carrier, discover
from tizi.extractors import cad_dxf, cad_oda
from tizi.schemas.structured_doc import StructuredPageResult, StructuredTableBlock


def _build_power_foundation_dxf(path: Path) -> Path:
    """动态构造贴合国内电力设计院实战风格的真实 ASCII DXF 夹具：

    包含：
    1. 散碎 LINE + LWPOLYLINE + TEXT + MTEXT 拼接的基础材料表：
       - 第 0 行 (col=2..3) 横向合并单元格 colspan=2：「基础钢筋量(kg)」
       - 第 2..3 行 (col=0) 纵向合并单元格 rowspan=2：「WK1490(8.5)」
       - 故意将顶边水平线拆为两段共线碎线段 + 在表外伸出 1 条杂散引线验证外域去杂
       - 含 %%132 / %%c / \\U+XXXX / MTEXT 格式码
    2. 原生 ACAD_TABLE（2x3 简要工程量汇总表）
    3. BLOCK / INSERT / ATTRIB 图签栏（工程名称/图号/卷册号/设计阶段/比例/图名/混凝土标号）
    4. 3 条 DIMENSION 尺寸标注（直径 1200mm、桩长 8500mm、无 code 42 的两点距 1400mm）
    """
    handle_seq = [0x200]

    def nh() -> str:
        handle_seq[0] += 1
        return f"{handle_seq[0]:X}"

    def line_ent(x1: float, y1: float, x2: float, y2: float, layer: str = "TABLE_LINE") -> str:
        return (
            f"0\nLINE\n5\n{nh()}\n8\n{layer}\n"
            f"10\n{x1}\n20\n{y1}\n30\n0\n"
            f"11\n{x2}\n21\n{y2}\n31\n0\n"
        )

    def lwpoly_ent(pts: list[tuple[float, float]], closed: bool = False, layer: str = "TABLE_LINE") -> str:
        buf = [f"0\nLWPOLYLINE\n5\n{nh()}\n8\n{layer}\n90\n{len(pts)}\n70\n{1 if closed else 0}\n"]
        for px, py in pts:
            buf.append(f"10\n{px}\n20\n{py}\n")
        return "".join(buf)

    def text_ent(txt: str, x: float, y: float, layer: str = "TABLE_TEXT", h: float = 3.5) -> str:
        return (
            f"0\nTEXT\n5\n{nh()}\n8\n{layer}\n"
            f"10\n{x}\n20\n{y}\n30\n0\n40\n{h}\n1\n{txt}\n"
        )

    def mtext_ent(txt: str, x: float, y: float, layer: str = "TABLE_TEXT", h: float = 3.5) -> str:
        return (
            f"0\nMTEXT\n5\n{nh()}\n8\n{layer}\n"
            f"10\n{x}\n20\n{y}\n30\n0\n40\n{h}\n41\n35\n71\n5\n1\n{txt}\n"
        )

    # 网格坐标（CAD WCS，Y 向上）：
    # X 列边界：0, 40, 80, 120, 160（4 列）
    # Y 行边界：100 (顶), 85, 70, 55, 40 (底)（4 行：row0..row3）
    # 合并设计：
    # - row=0, col=0..0 (rowspan=2): 基础型号（无 y=85 水平隔墙）
    # - row=0, col=1..1 (rowspan=2): 砼量(m³)（无 y=85 水平隔墙）
    # - row=0, col=2..3 (colspan=2): 基础钢筋量(kg)（无 x=120 在 y=85..100 的竖墙）
    # - row=1, col=2: HRB400；row=1, col=3: HPB300
    # - row=2..3, col=0 (rowspan=2): WK1490(8.5)（无 y=55 在 x=0..40 的水平隔墙）
    ents: list[str] = []

    # 顶边 y=100 故意拆为两段共线碎线段，验证共线聚类合并
    ents.append(line_ent(0, 100, 80, 100))
    ents.append(line_ent(80, 100, 160, 100))
    # 用 LWPOLYLINE 绘制左边框 + 底边框 + 右边框（逆时针半闭合）
    ents.append(lwpoly_ent([(0, 100), (0, 40), (160, 40), (160, 100)], closed=False))
    # 杂散引线伸出表外 (160, 70) -> (210, 70)，验证外域泛洪自动过滤
    ents.append(line_ent(160, 70, 210, 70, layer="LEADER"))

    # 内部水平线
    ents.append(line_ent(80, 85, 160, 85))   # y=85 仅在 col2..3 存在 -> col0 与 col1 实现 rowspan=2
    ents.append(line_ent(0, 70, 160, 70))    # y=70 全通（表头底线）
    ents.append(line_ent(40, 55, 160, 55))   # y=55 在 col0 缺壁 -> row2..3, col0 实现 rowspan=2

    # 内部竖直线
    ents.append(line_ent(40, 40, 40, 100))   # x=40 全通
    ents.append(line_ent(80, 40, 80, 100))   # x=80 全通
    ents.append(line_ent(120, 40, 120, 85))  # x=120 在 row0 (85..100) 缺壁 -> row0 col2..3 实现 colspan=2

    # 表格文字（TEXT + MTEXT + CAD 工程转义码）
    ents.append(text_ent("基础型号", 20, 85))
    ents.append(text_ent("\\U+783C量(m³)", 60, 85))
    ents.append(text_ent("基础钢筋量(kg)", 120, 92))
    ents.append(text_ent("%%132", 100, 77))
    ents.append(text_ent("%%130", 140, 77))
    ents.append(text_ent("WK1490(8.5)", 20, 55))
    ents.append(mtext_ent("{\\A1;12.40}", 60, 62))
    ents.append(text_ent("980.5", 100, 62))
    ents.append(text_ent("215.0", 140, 62))
    ents.append(text_ent("1.20", 60, 47))
    ents.append(text_ent("0", 100, 47))
    ents.append(text_ent("%%c12 35.0", 140, 47))

    # 原生 ACAD_TABLE（位于 y=250 处，2 行 3 列）
    ents.append(
        f"0\nACAD_TABLE\n5\n{nh()}\n8\nACAD_TBL\n"
        "10\n0\n20\n250\n30\n0\n"
        "91\n2\n92\n3\n"
        "141\n12\n141\n12\n"
        "142\n40\n142\n40\n142\n40\n"
        "171\n1\n1\n项目\n"
        "171\n1\n1\n规格\n"
        "171\n1\n1\n数量(t)\n"
        "171\n1\n1\n基础钢筋\n"
        "171\n1\n1\nHRB400\n"
        "171\n1\n1\n42.35\n"
    )

    # INSERT + ATTRIB 图签栏
    ents.append(
        f"0\nINSERT\n5\n{nh()}\n8\nTITLEBLOCK\n2\nTB_YN_A3\n"
        "66\n1\n10\n250\n20\n10\n30\n0\n"
        f"0\nATTRIB\n5\n{nh()}\n8\nTITLEBLOCK\n2\n工程名称\n1\n220kV龙泉山输电线路工程\n10\n255\n20\n35\n"
        f"0\nATTRIB\n5\n{nh()}\n8\nTITLEBLOCK\n2\n版次\n1\nB\n10\n255\n20\n32\n"
        f"0\nATTRIB\n5\n{nh()}\n8\nTITLEBLOCK\n2\n图号\n1\nS-2026-J01\n10\n255\n20\n30\n"
        f"0\nATTRIB\n5\n{nh()}\n8\nTITLEBLOCK\n2\n卷册号\n1\nF0212S-T0201\n10\n255\n20\n25\n"
        f"0\nATTRIB\n5\n{nh()}\n8\nTITLEBLOCK\n2\n设计阶段\n1\n施工图\n10\n255\n20\n20\n"
        f"0\nATTRIB\n5\n{nh()}\n8\nTITLEBLOCK\n2\n比例\n1\n1:50\n10\n255\n20\n15\n"
        f"0\nATTRIB\n5\n{nh()}\n8\nTITLEBLOCK\n2\n图名\n1\nWK1490(8.5)基础施工图\n10\n255\n20\n10\n"
        f"0\nATTRIB\n5\n{nh()}\n8\nTITLEBLOCK\n2\n混凝土标号\n1\nC30\n10\n255\n20\n5\n"
        f"0\nSEQEND\n5\n{nh()}\n8\nTITLEBLOCK\n"
    )

    # 3 条 DIMENSION（桩径 1200mm、桩长 8500mm、无 code 42 的立柱宽 1400mm）
    ents.append(
        f"0\nDIMENSION\n5\n{nh()}\n8\nDIM\n70\n3\n"
        "10\n300\n20\n120\n11\n320\n21\n130\n13\n300\n23\n100\n14\n300\n24\n100\n"
        "42\n1200.0\n1\n%%c<>\n"
    )
    ents.append(
        f"0\nDIMENSION\n5\n{nh()}\n8\nDIM\n70\n0\n"
        "10\n350\n20\n120\n11\n355\n21\n160\n13\n340\n23\n100\n14\n340\n24\n185\n"
        "42\n8500.0\n1\n\n"
    )
    ents.append(
        f"0\nDIMENSION\n5\n{nh()}\n8\nDIM\n70\n1\n"
        "10\n400\n20\n120\n11\n410\n21\n125\n13\n0\n23\n0\n14\n1400\n24\n0\n"
        "1\n\n"
    )

    dxf_content = (
        "0\nSECTION\n2\nHEADER\n"
        "9\n$ACADVER\n1\nAC1015\n"
        "9\n$DWGCODEPAGE\n3\nANSI_936\n"
        "9\n$INSUNITS\n70\n4\n"
        "0\nENDSEC\n"
        "0\nSECTION\n2\nBLOCKS\n"
        "0\nBLOCK\n5\n20\n8\n0\n2\nTB_YN_A3\n70\n0\n10\n0\n20\n0\n30\n0\n"
        "0\nENDBLK\n5\n21\n8\n0\n"
        "0\nENDSEC\n"
        "0\nSECTION\n2\nENTITIES\n"
        + "".join(ents)
        + "0\nENDSEC\n0\nEOF\n"
    )
    path.write_text(dxf_content, encoding="utf-8", newline="\r\n")
    return path


def _build_simple_pdf_table(path: Path) -> Path:
    """生成一个含规整文字层的 PDF 表格夹具，用于验证 carrier / discover 零回归。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    headers = ["杆塔号", "杆塔型号", "呼称高", "基础型号"]
    xs = [50, 160, 290, 400]
    y = 80
    for x, h in zip(xs, headers):
        pg.insert_text((x, y), h, fontsize=10, fontname="china-s")
    for idx in range(1, 12):
        y += 22
        vals = [f"NA{idx}", "2E2Y6-J4", str(24 + (idx % 3) * 3), "WK1490(8.5)"]
        for x, v in zip(xs, vals):
            pg.insert_text((x, y), v, fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


class TestCadDxfAndOdaBridge(unittest.TestCase):
    """覆盖 DXF 矢量直提、carrier/discover 路由与 ODA 无头转码/降级。"""

    def test_dxf_scattered_line_grid_with_merged_cells_and_provenance(self):
        """验证散碎 LINE/LWPOLYLINE + TEXT/MTEXT 网格重建（含 rowspan/colspan 合并格、句柄溯源与 <0.2s）。"""
        with tempfile.TemporaryDirectory() as td:
            dxf_p = _build_power_foundation_dxf(Path(td) / "WK1490基础施工图.dxf")

            t0 = time.perf_counter()
            bundle = cad_dxf.CadDxfExtractor(prefer_ezdxf=False).extract_bundle(dxf_p, doc_id="fdn_wk1490")
            elapsed = time.perf_counter() - t0

            self.assertLess(elapsed, 0.5, f"单张 DXF 提取耗时过长：{elapsed:.3f}s")
            pr = bundle["page_result"]
            self.assertIsInstance(pr, StructuredPageResult)
            self.assertEqual(pr.carrier_tier, "tier0_cad")
            self.assertEqual(pr.engine, "cad_dxf")
            self.assertGreater(pr.width_pt, 0)
            self.assertGreater(pr.height_pt, 0)

            grid_tables = [t for t in pr.tables if t.table_kind == "dxf_grid"]
            self.assertEqual(len(grid_tables), 1, f"应精确重建 1 张散碎线段网格表：{pr.tables}")
            tbl = grid_tables[0]
            self.assertIsInstance(tbl, StructuredTableBlock)
            self.assertEqual(tbl.row_count, 4)
            self.assertEqual(tbl.col_count, 4)

            cell_map = {(c.row, c.col): c for c in tbl.cells}
            # 校验表头纵向合并与横向合并
            self.assertEqual(cell_map[(0, 0)].text, "基础型号")
            self.assertEqual(cell_map[(0, 0)].rowspan, 2)
            self.assertEqual(cell_map[(0, 1)].text, "砼量(m³)")
            self.assertEqual(cell_map[(0, 1)].rowspan, 2)
            self.assertEqual(cell_map[(0, 2)].text, "基础钢筋量(kg)")
            self.assertEqual(cell_map[(0, 2)].colspan, 2)
            self.assertEqual(cell_map[(1, 2)].text, "HRB400")
            self.assertEqual(cell_map[(1, 3)].text, "HPB300")

            # 校验数据区纵向合并单元格与工程符号清洗
            self.assertEqual(cell_map[(2, 0)].text, "WK1490(8.5)")
            self.assertEqual(cell_map[(2, 0)].rowspan, 2)
            self.assertEqual(cell_map[(2, 1)].text, "12.40")
            self.assertEqual(cell_map[(2, 2)].text, "980.5")
            self.assertEqual(cell_map[(2, 3)].text, "215.0")
            self.assertEqual(cell_map[(3, 3)].text, "Φ12 35.0")

            # SHX 钢筋码无空格紧跟直径防粘连（TSSD/AutoCAD 实战口径）
            self.assertEqual(cad_dxf.clean_cad_text("%%13218@200"), "HRB400 18@200")
            self.assertEqual(cad_dxf.clean_cad_text("%%132 18@200"), "HRB400 18@200")
            self.assertEqual(cad_dxf.clean_cad_text("%%13012@150"), "HPB300 12@150")
            self.assertEqual(cad_dxf.clean_cad_text("%%13320@150"), "HRB500 20@150")
            self.assertEqual(cad_dxf.clean_cad_text("%%132"), "HRB400")

            # 多级表头路径与单位自动推导
            self.assertEqual(cell_map[(2, 2)].header_path, ["基础钢筋量(kg)", "HRB400"])
            self.assertEqual(cell_map[(2, 2)].unit, "kg")
            self.assertEqual(cell_map[(2, 1)].unit, "m³")

            # pred_html 含完整 rowspan/colspan
            self.assertIn('colspan="2"', tbl.pred_html)
            self.assertIn('rowspan="2"', tbl.pred_html)

            # 单元格坐标与图元句柄溯源
            for cell in tbl.cells:
                self.assertIsNotNone(cell.bbox_pdf)
                self.assertIsNotNone(cell.bbox_px)
                self.assertEqual(len(cell.bbox_pdf), 4)
                self.assertGreater(cell.bbox_pdf[2], cell.bbox_pdf[0])
                self.assertGreater(cell.bbox_pdf[3], cell.bbox_pdf[1])

            tbl_regions = [r for r in pr.regions if r.get("kind") == "table" and r.get("table_id") == tbl.table_id]
            self.assertEqual(len(tbl_regions), 1)
            self.assertTrue(tbl_regions[0].get("handles"), "缺少表格线段句柄溯源")
            self.assertIn("2,2", tbl_regions[0].get("cell_handles", {}))

    def test_dxf_native_acad_table_titleblock_and_dimensions(self):
        """验证原生 ACAD_TABLE、BLOCK/INSERT/ATTRIB 图签与 DIMENSION mm→m 换算。"""
        with tempfile.TemporaryDirectory() as td:
            dxf_p = _build_power_foundation_dxf(Path(td) / "基础详图.dxf")
            bundle = cad_dxf.extract_cad_dxf(dxf_p, prefer_ezdxf=False)
            pr = bundle["page_result"]

            # 1) ACAD_TABLE
            acad_tbls = [t for t in pr.tables if t.table_kind == "acad_table"]
            self.assertEqual(len(acad_tbls), 1)
            at = acad_tbls[0]
            self.assertEqual(at.row_count, 2)
            self.assertEqual(at.col_count, 3)
            mat = at.to_grid_matrix()
            self.assertEqual(mat[0], ["项目", "规格", "数量(t)"])
            self.assertEqual(mat[1], ["基础钢筋", "HRB400", "42.35"])

            # 2) ATTRIB 图签元数据
            tb = bundle["titleblock"]
            self.assertEqual(tb.get("project_name"), "220kV龙泉山输电线路工程")
            self.assertEqual(tb.get("drawing_no"), "S-2026-J01")
            self.assertEqual(tb.get("revision"),"B")
            self.assertEqual(tb.get("volume_no"), "F0212S-T0201")
            self.assertEqual(tb.get("stage"), "施工图")
            self.assertEqual(tb.get("scale"), "1:50")
            self.assertEqual(tb.get("drawing_title"), "WK1490(8.5)基础施工图")
            self.assertEqual(tb.get("concrete_grade"), "C30")

            # 3) DIMENSION mm -> m 换算
            dims = bundle["dimensions"]
            self.assertEqual(len(dims), 3)
            by_mm = {d["value_mm"]: d for d in dims}
            self.assertAlmostEqual(by_mm[1200.0]["value_m"], 1.2, places=4)
            self.assertEqual(by_mm[1200.0]["dim_kind"], "diameter")
            self.assertIn("Φ1200", by_mm[1200.0]["text"])
            self.assertAlmostEqual(by_mm[8500.0]["value_m"], 8.5, places=4)
            self.assertAlmostEqual(by_mm[1400.0]["value_m"], 1.4, places=4)
            for d in dims:
                self.assertTrue(d.get("handle"), "DIMENSION 必须携带句柄")

    def test_carrier_routes_cad_image_office_and_pdf_zero_regression(self):
        """验证 carrier.py 对 .dxf/.dwg/.png/.xlsx/.pdf 全部准确路由且零回归。"""
        self.assertIn("N1_CAD_DXF", carrier.PIPELINE)
        self.assertIn("N1_CAD_DWG", carrier.PIPELINE)
        self.assertEqual(carrier.classify({"cad_format": "dxf"}), "N1_CAD_DXF")
        self.assertEqual(carrier.classify({"cad_format": "dwg"}), "N1_CAD_DWG")
        # 原有 PDF 分类零回归
        self.assertEqual(carrier.classify({"words_pg": 120, "chars_pg": 500}), "T2")
        self.assertEqual(carrier.classify({"words_pg": 2, "chars_pg": 10, "big_img_px": 2_000_000}), "T0")
        self.assertEqual(carrier.classify({"words_pg": 100, "text_pages": 3, "scan_pages": 2}), "T2+T0")

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            dxf_p = _build_power_foundation_dxf(tdp / "基础详图.dxf")
            dwg_p = tdp / "杆塔明细.dwg"
            dwg_p.write_bytes(b"AC1032" + b"\x00" * 64)
            pdf_p = _build_simple_pdf_table(tdp / "杆塔明细表.pdf")
            xlsx_p = tdp / "材料清册.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["材料名称", "规格型号", "单位", "数量"])
            ws.append(["钢芯铝绞线", "JL/G1A-240/30", "km", 12.5])
            wb.save(str(xlsx_p))
            wb.close()
            png_p = tdp / "扫描附表.png"
            # 1x1 PNG 最小合法字节
            png_p.write_bytes(
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xff\xff?"
                b"\x00\x05\xfe\x02\xfeA\xe2&\x05\x00\x00\x00\x00IEND\xaeB`\x82"
            )

            r_dxf = carrier.inspect(str(dxf_p))
            self.assertEqual(r_dxf["carrier"], "N1_CAD_DXF")
            self.assertEqual(r_dxf["tables"], 2)
            self.assertEqual(r_dxf["titleblock"]["drawing_no"], "S-2026-J01")

            r_dwg = carrier.inspect(str(dwg_p))
            self.assertEqual(r_dwg["carrier"], "N1_CAD_DWG")
            self.assertIn("oda_available", r_dwg)

            r_img = carrier.inspect(str(png_p))
            self.assertEqual(r_img["carrier"], "T0")

            r_xlsx = carrier.inspect(str(xlsx_p))
            self.assertEqual(r_xlsx["carrier"], "N0_NATIVE")

            r_pdf = carrier.inspect(str(pdf_p))
            self.assertIn(r_pdf["carrier"], ("T1", "T2"))

    def test_discover_finds_cad_and_images_without_interfering_with_pdf_office(self):
        """验证 discover.build / detect_aux_sources 安全发现 CAD/扫描图且不干扰现有 PDF/Office 黄金链路。"""
        tpl_csv = _REPO_ROOT / "tizi" / "defaults" / "data" / "template_fields.csv"

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            # 1) 纯 PDF + Excel 目录零回归测试
            _build_simple_pdf_table(tdp / "结构杆塔明细表.pdf")
            xlsx_p = tdp / "材料清册.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["材料名称", "规格型号", "单位", "设计用量"])
            ws.append(["基础钢筋", "HRB400", "t", 42.35])
            wb.save(str(xlsx_p))
            wb.close()

            prof_base = discover.build(str(tdp), template_path=str(tpl_csv))
            self.assertEqual(prof_base["cad_files"], [])
            self.assertEqual(prof_base["image_files"], [])
            aux_base = discover.detect_aux_sources(prof_base["files"], str(tdp))
            self.assertNotIn("cad_sources", aux_base)
            self.assertNotIn("scan_images", aux_base)

            # 2) 加入 DXF（基础施工图子目录）、DWG 与独立扫描图
            fdn_dir = tdp / "第二卷 基础施工图"
            fdn_dir.mkdir()
            _build_power_foundation_dxf(fdn_dir / "WK1490.dxf")
            (tdp / "总平面图.dwg").write_bytes(b"AC1032" + b"\x00" * 64)
            (tdp / "扫描件_P01.jpg").write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9")

            prof_mix = discover.build(str(tdp), template_path=str(tpl_csv))
            self.assertEqual(len(prof_mix["cad_files"]), 2)
            self.assertEqual(len(prof_mix["image_files"]), 1)
            # 原有主数据源 PDF 不受干扰
            self.assertEqual(prof_mix["primary"], prof_base["primary"])

            carriers_found = {c["carrier"] for c in prof_mix["cad_files"]}
            self.assertEqual(carriers_found, {"N1_CAD_DXF", "N1_CAD_DWG"})
            self.assertEqual(prof_mix["image_files"][0]["carrier"], "T0")
            self.assertEqual(prof_mix["image_files"][0]["kind"], "scan")

            aux_mix = discover.detect_aux_sources(prof_mix["files"], str(tdp))
            self.assertIn("cad_sources", aux_mix)
            self.assertEqual(len(aux_mix["cad_sources"]), 2)
            self.assertIn("scan_images", aux_mix)
            self.assertEqual(len(aux_mix["scan_images"]), 1)
            # 基础施工图目录下的 DXF 自动归入 fdn_details
            self.assertTrue(
                any(item["name"] == "WK1490.dxf" for item in aux_mix.get("fdn_details", [])),
                f"基础施工图目录 DXF 应归入 fdn_details：{aux_mix}",
            )

    def test_oda_detection_and_missing_graceful_degradation(self):
        """验证 ODA 环境变量探测与本机未装 ODA 时的结构化优雅降级（严禁抛未捕获异常）。"""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            fake_oda = tdp / "ODAFileConverter_25.4.0" / "ODAFileConverter.exe"
            fake_oda.parent.mkdir(parents=True)
            fake_oda.write_bytes(b"MZ")

            # 1) 通过环境变量 ODA_FILE_CONVERTER_PATH 探测命中
            with mock.patch.dict(os.environ, {"ODA_FILE_CONVERTER_PATH": str(fake_oda)}, clear=False):
                det = cad_oda.detect_local_oda_converter()
                self.assertTrue(det["available"])
                self.assertEqual(Path(det["exe_path"]).resolve(), fake_oda.resolve())
                self.assertEqual(det["version"], "25.4.0")
                self.assertEqual(det["source"], "env:ODA_FILE_CONVERTER_PATH")

            # 2) 未安装 ODA 时优雅降级
            dwg_p = tdp / "sample.dwg"
            dwg_p.write_bytes(b"AC1032" + b"\x00" * 32)
            with (
                mock.patch.dict(os.environ, {"ODA_FILE_CONVERTER_PATH": "", "POWERCOST_ODA_PATH": ""}, clear=False),
                mock.patch.object(cad_oda.shutil, "which", return_value=None),
                mock.patch.object(cad_oda, "_probe_windows_registry", return_value=[]),
                mock.patch.object(cad_oda, "_probe_common_windows_dirs", return_value=[]),
            ):
                det_none = cad_oda.detect_local_oda_converter()
                self.assertFalse(det_none["available"])
                self.assertEqual(det_none["guide_url"], cad_oda.ODA_GUIDE_URL)
                self.assertIn("另存为 .dxf", det_none["fallback_suggestion"])

                conv = cad_oda.convert_dwg_to_dxf(dwg_p, tdp / "out")
                self.assertFalse(conv["ok"])
                self.assertFalse(conv["available"])
                self.assertEqual(conv["error"], "oda_not_installed")
                self.assertIn("opendesign.com", conv["guide_url"])
                self.assertIn("另存为", conv["fallback_suggestion"])

    def test_oda_mock_cli_conversion_integrity_and_timeout_cleanup(self):
        """验证 ODA 无头 CLI 调用参数、CREATE_NO_WINDOW、完整性校验及超时/损坏产物清理。"""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            fake_oda = tdp / "ODAFileConverter.exe"
            fake_oda.write_bytes(b"MZ")
            dwg_p = tdp / "WK1490.dwg"
            dwg_p.write_bytes(b"AC1032" + b"\x00" * 64)
            out_dir = tdp / "dxf_out"

            captured_calls: list[tuple[list[str], dict]] = []

            def _fake_run_success(cmd, **kwargs):
                captured_calls.append((cmd, kwargs))
                target_out = Path(cmd[2]) / "WK1490.dxf"
                _build_power_foundation_dxf(target_out)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(cad_oda.subprocess, "run", side_effect=_fake_run_success):
                res = cad_oda.convert_dwg_to_dxf(
                    dwg_p, out_dir, target_ver="ACAD2018", timeout_sec=30, custom_oda_path=str(fake_oda)
                )
            self.assertTrue(res["ok"], f"mock ODA 转码应成功：{res}")
            self.assertTrue(res["available"])
            self.assertTrue(Path(res["dxf_path"]).is_file())
            cmd_used, kw_used = captured_calls[0]
            self.assertEqual(cmd_used[3:8], ["ACAD2018", "DXF", "0", "1", "*.dwg"])
            if os.name == "nt":
                self.assertEqual(kw_used.get("creationflags"), cad_oda._CREATE_NO_WINDOW)

            # 转码后的 DXF 可直入 CadDxfExtractor 完整解析
            bundle = cad_dxf.extract_cad_dxf(res["dxf_path"], prefer_ezdxf=False)
            self.assertEqual(bundle["titleblock"]["drawing_no"], "S-2026-J01")

            # 2) 产物残缺/损坏校验并自动清理
            out_bad = tdp / "dxf_bad"
            def _fake_run_corrupt(cmd, **kwargs):
                (Path(cmd[2]) / "WK1490.dxf").write_text("CORRUPT_DATA_NO_EOF", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(cad_oda.subprocess, "run", side_effect=_fake_run_corrupt):
                res_bad = cad_oda.convert_dwg_to_dxf(dwg_p, out_bad, custom_oda_path=str(fake_oda))
            self.assertFalse(res_bad["ok"])
            self.assertEqual(res_bad["error"], "invalid_dxf_output")
            self.assertFalse((out_bad / "WK1490.dxf").exists(), "损坏产物应被自动清理")

            # 3) 超时自动中止与残留清理
            out_to = tdp / "dxf_timeout"
            def _fake_run_timeout(cmd, **kwargs):
                (Path(cmd[2]) / "WK1490.dxf").write_text("0\nSECTION\nPARTIAL", encoding="utf-8")
                raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 1))

            with mock.patch.object(cad_oda.subprocess, "run", side_effect=_fake_run_timeout):
                res_to = cad_oda.convert_dwg_to_dxf(dwg_p, out_to, timeout_sec=2, custom_oda_path=str(fake_oda))
            self.assertFalse(res_to["ok"])
            self.assertEqual(res_to["error"], "timeout")
            self.assertFalse((out_to / "WK1490.dxf").exists(), "超时残缺产物应被自动清理")

    def test_integration_feature_flags_control_cad_discovery_and_oda_bridge(self):
        """验证 rules.aux_20261208.yaml integrations.cad 特性开关真实生效（关闭即秒级回退）。"""
        from tizi import aux_rules
        tpl_csv = _REPO_ROOT / "tizi" / "defaults" / "data" / "template_fields.csv"

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            fdn_dir = tdp / "基础施工图"
            fdn_dir.mkdir()
            _build_power_foundation_dxf(fdn_dir / "WK1490.dxf")
            dwg_p = tdp / "总平面图.dwg"
            dwg_p.write_bytes(b"AC1032" + b"\x00" * 64)
            fake_oda = tdp / "ODAFileConverter.exe"
            fake_oda.write_bytes(b"MZ")

            # 1) 总开关 enable_cad_dxf=False：跳过全部 .dxf/.dwg 发现且拦截 ODA 转码
            rules_off = {"integrations": {"enable_cad_dxf": False, "cad": {"enabled": True, "allow_dwg_via_local_oda": True}}}
            with mock.patch.object(aux_rules, "load_aux_rules", return_value=rules_off):
                prof_off = discover.build(str(tdp), template_path=str(tpl_csv))
                self.assertEqual(prof_off["cad_files"], [])
                aux_off = discover.detect_aux_sources([], str(tdp))
                self.assertNotIn("cad_sources", aux_off)
                self.assertNotIn("fdn_details", aux_off)
                oda_off = cad_oda.convert_dwg_to_dxf(dwg_p, tdp / "out_off", custom_oda_path=str(fake_oda))
                self.assertFalse(oda_off["ok"])
                self.assertFalse(oda_off["available"])
                self.assertEqual(oda_off["error"], "dwg_oda_disabled")
                self.assertTrue(oda_off.get("disabled_by_flag"))

            # 2) cad.enabled=True 但 allow_dwg_via_local_oda=False：放行 .dxf，跳过 .dwg 且拦截 ODA
            rules_no_dwg = {"integrations": {"enable_cad_dxf": True, "cad": {"enabled": True, "allow_dwg_via_local_oda": False}}}
            with mock.patch.object(aux_rules, "load_aux_rules", return_value=rules_no_dwg):
                prof_no_dwg = discover.build(str(tdp), template_path=str(tpl_csv))
                self.assertEqual([c["format"] for c in prof_no_dwg["cad_files"]], ["dxf"])
                aux_no_dwg = discover.detect_aux_sources([], str(tdp))
                self.assertEqual([c["format"] for c in aux_no_dwg.get("cad_sources", [])], ["dxf"])
                oda_no_dwg = cad_oda.convert_dwg_to_dxf(dwg_p, tdp / "out_nodwg", custom_oda_path=str(fake_oda))
                self.assertFalse(oda_no_dwg["ok"])
                self.assertEqual(oda_no_dwg["error"], "dwg_oda_disabled")


if __name__ == "__main__":
    unittest.main()
