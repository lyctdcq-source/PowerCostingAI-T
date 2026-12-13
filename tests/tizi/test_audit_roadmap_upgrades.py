# -*- coding: utf-8 -*-
"""针对核查报告诊断项（ISS-01 ~ ISS-20）的全链路回归与真实施工图闭环验收测试。"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import openpyxl
import pymupdf
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "vendor") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "vendor"))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.run_golden_eval import row_primary_key
from tizi.extractors import crossing as crossing_ext
from tizi.harness.gateway import DesensitizeGateway
from tizi.harness.grounding import verify_quote_in_text
from tizi.harness.memory import EnterpriseMemory
from tizi.harness.store import ProjectTiziStore, evaluate_export_gate
from tizi.harness.workspace import TiziWorkspace
from tizi.nodes.n2_route_schema import find_first_table_page
from tizi.pipeline import Pipeline
from tizi.provenance import make_prov
from tizi.template_writer import export_single_workbook, export_workbook_pair, split_store_by_voltage
from tizi.tools.chat_table_edit import _apply_transform_value
from tizi.tools.cv_layout import segment_page_regions
from tizi.tools.pdf_render import pdf_crop_render

FULL_TEST_DIR = REPO_ROOT.parent / "线路部分-测试资料"


class AuditRoadmapUnitTests(unittest.TestCase):
    def test_iss01_export_gate_blocks_tentative_pending_values(self):
        """ISS-01：确定性存疑非空值（status='pending'，如参考单价或缺塔头高暂代值）必须被导出门禁拦截为 P1。"""
        store = ProjectTiziStore()
        store.set_sheet("电气设备材料表", [{
            "out": {"线路段名称": "段1", "材料名称": "绝缘子", "单位": "片", "设计用量（不含损耗）": 100, "合同单价含税（元）": 128.5},
            "prov": {"合同单价含税（元）": make_prov("price_ref", conf=0.8, status="pending", machine_value=128.5)},
        }])
        gate = evaluate_export_gate(store)
        self.assertFalse(gate.allowed)
        self.assertEqual(len(gate.p1_unconfirmed), 1)
        self.assertEqual(gate.p1_unconfirmed[0].col_key, "合同单价含税（元）")

        # 草稿模式允许显式跳过，人工确认后正式放行
        self.assertTrue(evaluate_export_gate(store, allow_draft_skip_unconfirmed=True).allowed)
        store.edit_cell("电气设备材料表", 0, "合同单价含税（元）", action="confirm")
        self.assertTrue(evaluate_export_gate(store).allowed)

    def test_iss02_crossing_no_circuit_guess_and_continuation_rows_export(self):
        """ISS-02：未注明回路数的电力线跨越绝不硬猜单/双回，且同塔多跨越导出标准续行不重计塔重。"""
        obs, kv, circ, _ = crossing_ext._classify_obstacle("10.1 跨越500kV电力线", "NA10-NA11跨越500kV南山线")
        self.assertEqual(obs, "高压电力线")
        self.assertEqual(kv, "500kV")
        self.assertEqual(circ, "")

        store = ProjectTiziStore()
        store.set_sheet("基本信息", [{
            "out": {"单项工程名称": "测试工程", "电压等级": "220kV", "线路段名称": "段1", "线路亘长（km）": 10.0},
            "prov": {},
        }], meta={
            "terrain_blocks": {
                "架线地形": {"丘陵（%）": 30.0, "一般山地（%）": 70.0},
                "运输地形": {"丘陵（%）": 25.0, "一般山地（%）": 75.0},
                "杆塔地形": {"丘陵（%）": 20.0, "一般山地（%）": 80.0},
            }
        })
        store.set_sheet("杆塔明细表", [{
            "row_id": "NA10",
            "crossing_items": [
                {"obstacle": "高速公路(双向4车道以内)", "voltage": None, "circuit": None, "method": "无跨越架索道封网式跨越", "count": 1},
                {"obstacle": "高压电力线", "voltage": "110kV", "circuit": "双回路", "method": "无跨越架索道封网式跨越", "count": 1},
                {"obstacle": "一般公路(双向4车道以内)", "voltage": None, "circuit": None, "method": "脚手架普通跨越", "count": 2},
            ],
            "out": {
                "线路段名称": "段1", "杆塔号": "NA10", "杆塔型号": "V3-2E1Y5-J2", "基数": 1,
                "杆塔.全高（m）": 45.5, "杆塔.全重(t)": 19.8,
                "交叉跨越.障碍物种类": "高速公路(双向4车道以内)", "交叉跨越.跨越方式": "无跨越架索道封网式跨越", "交叉跨越.跨越数量": 4,
            },
            "prov": {},
        }])
        store.set_sheet("勘测信息一览表", [{
            "out": {"杆塔号": "NA10", "基础土质.土质类型": "未知非法土质词"},
            "prov": {},
        }])

        with tempfile.TemporaryDirectory() as td:
            std = export_single_workbook(store, [], td, audit_mode=False)
            wb = openpyxl.load_workbook(std, data_only=False)
            ws_t = wb["杆塔明细表"]
            # 主行 + 2 条跨越续行 = 第 4、5、6 行
            self.assertEqual(ws_t.cell(4, 2).value, "NA10")
            self.assertEqual(ws_t.cell(4, 7).value, 19.8)
            self.assertEqual(ws_t.cell(4, 15).value, "高速公路(双向4车道以内)")
            self.assertEqual(ws_t.cell(4, 19).value, 1)

            self.assertEqual(ws_t.cell(5, 2).value, "NA10")
            self.assertIsNone(ws_t.cell(5, 4).value)   # 续行基数留空防重计
            self.assertIsNone(ws_t.cell(5, 7).value)   # 续行全重留空防重计
            self.assertIsNone(ws_t.cell(5, 20).value)  # 续行不复制默认值列
            self.assertEqual(ws_t.cell(5, 15).value, "高压电力线")
            self.assertEqual(ws_t.cell(5, 16).value, "110kV")
            self.assertEqual(ws_t.cell(6, 15).value, "一般公路(双向4车道以内)")
            self.assertEqual(ws_t.cell(6, 19).value, 2)

            # ISS-04：验证基本信息三块纵向地形合并结构
            ws_b = wb["基本信息"]
            self.assertEqual(ws_b["L4"].value, "架线地形")
            self.assertEqual(ws_b["L8"].value, "运输地形")
            self.assertEqual(ws_b["L12"].value, "杆塔地形")
            self.assertEqual(ws_b["M4"].value, 30.0)
            self.assertEqual(ws_b["M8"].value, 25.0)
            self.assertEqual(ws_b["M12"].value, 20.0)
            merged_strs = {str(m) for m in ws_b.merged_cells.ranges}
            self.assertIn("L4:L7", merged_strs)
            self.assertIn("L8:L11", merged_strs)
            self.assertIn("L12:L15", merged_strs)

            # ISS-09：非法外键枚举不得写入标准导入版
            ws_s = wb["勘测信息一览表"]
            self.assertIsNone(ws_s.cell(4, 2).value)
            wb.close()

    def test_iss07_iss08_iss10_iss11_guards_and_multi_voltage_split(self):
        """验证同行空间引文锚定、变电站/图签脱敏、左置矢量表框定、首表页探测、多列公式与分电压分卷。"""
        # 1) ISS-07 同行空间引文锚定拦截跨行拼凑
        page_text = "线路段A 新建亘长 49.237km\n中间无关段落..." + ("填充文字" * 40) + "\n线路段B 新建亘长 4.19km"
        self.assertFalse(verify_quote_in_text("线路段A 新建亘长 4.19km", page_text))
        words = [
            (40, 100, 90, 112, "线路段A"), (120, 100, 180, 112, "49.237km"),
            (40, 260, 90, 272, "线路段B"), (120, 260, 180, 272, "4.19km"),
        ]
        self.assertTrue(verify_quote_in_text("49.237km", page_text, anchor_keyword="线路段A", page_words=words))
        self.assertFalse(verify_quote_in_text("4.19km", page_text, anchor_keyword="线路段A", page_words=words))

        # 2) ISS-08 变电站与设计院双向脱敏 + 图签像素遮罩
        gw = DesensitizeGateway(project_names=["220kV龙泉山输变电工程"])
        raw_s = "本工程由云南银塔送变电设计有限公司设计，自庄乔变电站接入龙泉山变电站。"
        masked = gw.mask_text(raw_s)
        self.assertNotIn("云南银塔送变电设计有限公司", masked)
        self.assertNotIn("庄乔变电站", masked)
        self.assertEqual(gw.unmask_text(masked), raw_s)

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ws = TiziWorkspace(tdp / "ws", session_id="s-mask")
            # 构造含左置矢量表、封面页与右下角黑色图签的测试 PDF
            pdf_p = tdp / "test_draw.pdf"
            doc = pymupdf.open()
            pg_cov = doc.new_page(width=800, height=600)
            pg_cov.insert_text((300, 260), "施工图 图纸目录", fontsize=14, fontname="china-s")
            pg_tbl = doc.new_page(width=800, height=600)
            # 在左半幅 (x=40..280) 绘制矢量表格，右下角 (x=600..790, y=500..590) 绘制纯黑图签块
            for y in (60, 90, 120, 150, 180):
                pg_tbl.draw_line((40, y), (280, y))
            for x in (40, 120, 200, 280):
                pg_tbl.draw_line((x, 60), (x, 180))
            pg_tbl.draw_rect(pymupdf.Rect(600, 500, 790, 590), color=(0, 0, 0), fill=(0, 0, 0))
            doc.save(str(pdf_p))
            doc.close()

            # ISS-10：左半幅矢量表不再被 0.45*w 截断
            seg = segment_page_regions(str(pdf_p), 1)
            pt = next(r for r in seg["regions"] if r["kind"] == "param_table")
            self.assertLessEqual(pt["bbox"][0], 50.0)
            self.assertGreaterEqual(pt["bbox"][2], 275.0)

            # ISS-08：裁切包含右下角图签的大区域时，右下角黑块被遮罩为白色 (255, 255, 255)
            cr = pdf_crop_render(workspace=ws, pdf_path=str(pdf_p), page=1, bbox=[200, 200, 795, 595], dpi=144)
            self.assertTrue(cr.ok)
            with Image.open(cr.data["abs_path"]) as im:
                px = im.getpixel((im.width - 15, im.height - 15))
                self.assertEqual(px, (255, 255, 255))

            # ISS-11：首表格页探测自动跳过封面页定位第 2 页
            doc2 = pymupdf.open()
            p0 = doc2.new_page()
            p0.insert_text((100, 100), "卷册目录 编制说明", fontsize=12, fontname="china-s")
            p1 = doc2.new_page()
            p1.insert_text((50, 80), "序号 杆塔号 呼称高 材料名称 数量 " + " ".join(f"N{i}" for i in range(30)), fontsize=10, fontname="china-s")
            p2_path = tdp / "multi_pg.pdf"
            doc2.save(str(p2_path))
            doc2.close()
            self.assertEqual(find_first_table_page(str(p2_path)), 1)

            # ISS-19：EnterpriseMemory 复合命名空间隔离防跨院同名基础覆盖
            mem = EnterpriseMemory(tdp / "mem")
            mem.promote_foundation("WZ1050", {"concrete_m3": 3.93}, human_confirmed=True, institute_hint="云南院", concrete_grade="C25")
            mem.promote_foundation("WZ1050", {"concrete_m3": 4.65}, human_confirmed=True, institute_hint="广东院", concrete_grade="C30")
            self.assertEqual(mem.load_foundation_lib(institute_hint="云南院", concrete_grade="C25")["WZ1050"]["concrete_m3"], 3.93)
            self.assertEqual(mem.load_foundation_lib(institute_hint="广东院", concrete_grade="C30")["WZ1050"]["concrete_m3"], 4.65)

        # 3) ISS-16：AI 抽屉多列安全公式算子
        ok_f, val_f, _ = _apply_transform_value(
            None,
            {"基础钢筋量（kg）.HRB400": 832.2, "基础钢筋量（kg）.HPB300": 229.21},
            "基础库",
            {"kind": "formula_expr", "template": "round(({HRB400(kg)} + {HPB300(kg)}) / 1000, 3)", "decimals": 3},
        )
        self.assertTrue(ok_f)
        self.assertAlmostEqual(val_f, 1.061, places=3)

        # 4) ISS-18 & ISS-20：按电压等级“一线一表”分卷与主键对齐键生成
        st_multi = ProjectTiziStore()
        st_multi.set_sheet("基本信息", [
            {"out": {"线路段名称": "220段", "电压等级": "220kV"}},
            {"out": {"线路段名称": "110段", "电压等级": "110kV"}},
        ])
        st_multi.set_sheet("杆塔明细表", [
            {"out": {"线路段名称": "220段", "杆塔号": "NA1"}},
            {"out": {"线路段名称": "110段", "杆塔号": "ND1"}},
        ])
        splits = split_store_by_voltage(st_multi)
        self.assertEqual(set(splits.keys()), {"220kV", "110kV"})
        self.assertEqual(len(splits["220kV"].get_sheet("杆塔明细表")["rows"]), 1)
        self.assertEqual(row_primary_key("基础库", {"基础型号": "wk1490"}), "WK1490")


@unittest.skipUnless(FULL_TEST_DIR.is_dir(), "需要完整真实施工图目录 线路部分-测试资料")
class FullEngineeringDatasetClosureTests(unittest.TestCase):
    def test_117_pdfs_foundation_root_retaining_wall_and_conservation_closure(self):
        """在 117 份真实施工图上验证：65 型基础库 100% 闭环、214 基根开 100% 填充、CHK-08/10/11 全部通过。"""
        with tempfile.TemporaryDirectory(prefix="tizi_real117_") as td:
            tdp = Path(td)
            shutil.copytree(REPO_ROOT / "tizi" / "defaults" / "config", tdp / "config")
            shutil.copytree(REPO_ROOT / "tizi" / "defaults" / "data", tdp / "data")
            pipe = Pipeline(
                config_dir=str(tdp / "config"),
                data_root=str(FULL_TEST_DIR),
                out_dir=str(tdp / "out"),
                project_root=str(tdp),
            )
            pipe.step0_discover()
            pipe.step1_carrier()
            pipe.step2_parse()
            pipe.step3_mapping()
            pipe.step4_rules()
            pipe.step5_validate()

            chks = {c["code"]: c for c in pipe.workbook_checks}
            for must_ok in ("CHK-01", "CHK-02", "CHK-03", "CHK-04", "CHK-06", "CHK-07", "CHK-08", "CHK-09", "CHK-10", "CHK-11", "CHK-12"):
                self.assertIn(must_ok, chks, f"缺少校验项 {must_ok}")
                self.assertTrue(chks[must_ok]["ok"], f"{must_ok} 未通过：{chks[must_ok]}")

            # 214 基正面根开 100% 填充（含原缺失的 V3-2E1Y7-Z1 与 V3-1B1Y4-J4）
            t_rows = pipe.store.get_sheet("杆塔明细表")["rows"]
            self.assertEqual(len(t_rows), 214)
            roots_filled = sum(1 for r in t_rows if r["out"].get("基础正面根开（m）") not in (None, ""))
            self.assertEqual(roots_filled, 214)
            weights_filled = sum(1 for r in t_rows if r["out"].get("杆塔.全重(t)") not in (None, ""))
            # 209 基常规区间塔 + 钢管杆 100% 填重；5 基超高塔严格遵守不外推原则留空标 pending
            self.assertEqual(weights_filled, 209)
            over_height = [r for r in t_rows if r["out"].get("杆塔.全重(t)") is None]
            self.assertEqual(len(over_height), 5)
            self.assertTrue(all((r["prov"].get("杆塔.全重(t)") or {}).get("status") == "pending" for r in over_height))

            # 65 个基础型号 100% 填满砼量与钢筋，护壁砼 2649.434 m³ 零误差闭环
            lib_rows = pipe.store.get_sheet("基础库")["rows"]
            self.assertEqual(len(lib_rows), 65)
            self.assertTrue(all(r["out"].get("基础.砼量(m³)") is not None for r in lib_rows))
            self.assertAlmostEqual(chks["CHK-11"]["actual"], 2649.434, places=2)

            # 双轨 + 按电压分卷导出验证
            pair = export_workbook_pair(pipe.store, pipe.workbook_checks, tdp / "out", include_voltage_splits=True)
            self.assertIn("tizi_standard_220kV.xlsx", pair["names"])
            self.assertIn("tizi_standard_110kV.xlsx", pair["names"])


if __name__ == "__main__":
    unittest.main()
