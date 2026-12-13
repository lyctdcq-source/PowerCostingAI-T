# -*- coding: utf-8 -*-
"""20261208 改造单元测试：《电气部分杆塔明细表》串型/防振锤/经过地名解析 + 《串型汇总表》双源融合（Section 5.4 #2）。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import openpyxl

from tizi.extractors.electrical_tower import (
    normalize_insulator_string_model,
    normalize_location_name,
    parse_page,
    parse_product_expr,
)
from tizi.extractors.strings import (
    _is_terminal_tower,
    build_strings_sheet,
    refresh_ground_wire_damper_targets,
)
from tizi.provenance import append_revision, make_evidence, make_prov
from tizi.store import ProjectTiziStore
from tizi.template_writer import export_single_workbook


def _ln(text: str, x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"text": text, "x0": x0, "y0": y0, "x1": x1, "y1": y1, "words": []}


class TestAux20261208ElectricalTowerExtensions(unittest.TestCase):
    def test_product_expr_and_model_normalizers(self):
        self.assertEqual(parse_product_expr("6×1"), (6, "6×1"))
        self.assertEqual(parse_product_expr("6×2"), (12, "6×2"))
        self.assertEqual(parse_product_expr("6×1+6×2"), (18, "6×1+6×2"))
        self.assertEqual(parse_product_expr("2*4"), (8, "2×4"))
        self.assertIsNone(parse_product_expr("ABC"))

        self.assertEqual(normalize_insulator_string_model("2X-1E1-07P(H)P"), ("2X-1E1-07P(H)P", "susp"))
        self.assertEqual(normalize_insulator_string_model("2N-1U2-07P(H)P50"), ("2N-1U2-07P(H)P50", "tens"))
        self.assertEqual(normalize_insulator_string_model("2GST-07P(H)2"), ("2GST-07P(H)2", "jump"))
        # 排除地线串与接地型号
        self.assertIsNone(normalize_insulator_string_model("BN-07P"))
        self.assertIsNone(normalize_insulator_string_model("2D-N36-X4A"))

        self.assertEqual(normalize_location_name("晋城街道"), "晋城街道")
        self.assertEqual(normalize_location_name("昆明市晋宁区晋城街道大哨村"), "昆明市晋宁区晋城街道大哨村")
        self.assertIsNone(normalize_location_name("跨10kV电力线1次"))

    def test_parse_page_extracts_strings_jumpers_dampers_and_locations(self):
        lines = [
            _ln("220kV庄龙线电气部分杆塔明细表", 100, 10, 350, 26),
            # 表头行
            _ln("杆塔号", 20, 40, 60, 55),
            _ln("杆塔型号及呼称高", 70, 40, 170, 55),
            _ln("导线绝缘串", 220, 40, 340, 55),
            _ln("导线跳线串", 360, 40, 460, 55),
            _ln("防振锤个数", 480, 40, 580, 55),
            _ln("导线", 485, 60, 520, 72),
            _ln("地线", 535, 60, 570, 72),
            _ln("经过地名", 600, 40, 680, 55),
            # 塔 1（直线塔 NA1）
            _ln("NA1", 25, 100, 55, 114),
            _ln("V3-2E1Y7-Z1-30", 75, 100, 175, 114),
            _ln("2X-1E1-07P(H)P", 225, 100, 315, 114),
            _ln("6", 325, 100, 340, 114),
            _ln("6×2", 490, 100, 520, 114),
            _ln("2×1", 540, 100, 570, 114),
            _ln("晋城街道", 605, 100, 665, 114),
            # 塔 2（耐张塔 NA2）
            _ln("NA2", 25, 140, 55, 154),
            _ln("V3-2E1Y5-J4-27", 75, 140, 175, 154),
            _ln("2N-1U2-07P(H)P50", 225, 140, 320, 154),
            _ln("12", 328, 140, 345, 154),
            _ln("2GST-07P(H)2", 365, 140, 440, 154),
            _ln("6", 448, 140, 462, 154),
            _ln("6×1+6×2", 485, 140, 528, 154),
            _ln("2×2", 540, 140, 570, 154),
            _ln("昆明市晋宁区晋城街道大哨村", 602, 140, 730, 154),
        ]
        parsed = parse_page(lines, page_no=3)
        by_no = {t["tower_no"]: t for t in parsed["towers"]}

        na1 = by_no["NA1"]
        self.assertEqual(na1["insulator_strings"][0]["model"], "2X-1E1-07P(H)P")
        self.assertEqual(na1["insulator_strings"][0]["kind"], "susp")
        self.assertEqual(na1["insulator_strings"][0]["qty"], 6)
        self.assertEqual(na1["dampers"]["conductor"], 12)
        self.assertEqual(na1["dampers"]["ground"], 2)
        self.assertEqual(na1["location_name"], "晋城街道")
        self.assertEqual(len(na1["location_bbox"]), 4)

        na2 = by_no["NA2"]
        self.assertEqual(na2["insulator_strings"][0]["model"], "2N-1U2-07P(H)P50")
        self.assertEqual(na2["insulator_strings"][0]["kind"], "tens")
        self.assertEqual(na2["insulator_strings"][0]["qty"], 12)
        self.assertEqual(na2["jumper_strings"][0]["model"], "2GST-07P(H)2")
        self.assertEqual(na2["jumper_strings"][0]["qty"], 6)
        self.assertEqual(na2["dampers"]["conductor"], 18)
        self.assertEqual(na2["dampers"]["ground"], 4)
        self.assertEqual(na2["location_name"], "昆明市晋宁区晋城街道大哨村")


class TestAux20261208StringsSheet(unittest.TestCase):
    def _basic_opgw(self):
        return [
            {
                "row_id": "B1",
                "project_id": "proj_1",
                "out": {
                    "单项工程名称": "220kV庄龙主干线",
                    "电压等级": "220kV",
                    "线路段名称": "220kV主干段",
                    "回路类型": "双回路",
                    "地线1型号": "OPGW-24B1-100",
                    "地线2型号": "OPGW-24B1-100",
                },
            },
            {
                "row_id": "B2",
                "project_id": "proj_2",
                "out": {
                    "单项工程名称": "35kV支线",
                    "电压等级": "35kV",
                    "线路段名称": "35kV支线段",
                    "回路类型": "单回路",
                    "地线1型号": "JLB40-100",
                    "地线2型号": "",
                },
            },
        ]

    def _tower_rows(self):
        return [
            {"row_id": "T1", "project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "杆塔号": "NA1", "杆塔型号": "V3-2E1Y7-Z1", "杆塔分类": "直线塔"}},
            {"row_id": "T2", "project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "杆塔号": "NA2", "杆塔型号": "V3-2E1Y5-J4", "杆塔分类": "耐张塔"}},
        ]

    def test_elec_tower_primary_reconcile_matched_and_conditional_defaults(self):
        elec_tower_data = {
            "towers": {
                "NA1": {
                    "tower_no": "NA1", "page": 1, "rel": "elec_tower.pdf",
                    "insulator_strings": [{"model": "2X-1E1-07P(H)P", "kind": "susp", "qty": 6, "raw": "2X-1E1-07P(H)P 6", "bbox": [1, 2, 3, 4]}],
                    "dampers": {"conductor": 12, "ground": 2, "conductor_expr": "6×2", "ground_expr": "2×1", "bbox": [5, 6, 7, 8]},
                },
                "NA2": {
                    "tower_no": "NA2", "page": 1, "rel": "elec_tower.pdf",
                    "insulator_strings": [{"model": "2N-1U2-07P(H)P50", "kind": "tens", "qty": 12, "raw": "2N-1U2-07P(H)P50 12", "bbox": [1, 2, 3, 4]}],
                    "jumper_strings": [{"model": "2GST-07P(H)2", "qty": 6, "raw": "2GST-07P(H)2 6", "bbox": [1, 2, 3, 4]}],
                    "dampers": {"conductor": 18, "ground": 4, "conductor_expr": "6×1+6×2", "ground_expr": "2×2", "bbox": [5, 6, 7, 8]},
                },
            }
        }
        ev = [make_evidence("材料清册", "materials.pdf", 2)]
        elec_rows = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线悬垂绝缘子串", "规格型号": "2X-1E1-07P(H)P", "单位": "串", "设计用量（不含损耗）": 6}, "prov": {"材料名称": {"evidences": ev}}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线耐张绝缘子串", "规格型号": "2N-1U2-07P(H)P50", "单位": "组", "设计用量（不含损耗）": 12}, "prov": {"材料名称": {"evidences": ev}}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线跳线串", "规格型号": "2GST-07P(H)2", "单位": "串", "设计用量（不含损耗）": 6}, "prov": {"材料名称": {"evidences": ev}}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线防振锤", "规格型号": "FRY-4/6", "单位": "个", "设计用量（不含损耗）": 30, "试验或备用量": 2}, "prov": {"材料名称": {"evidences": ev}}},
        ]
        opt_rows = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "光缆防振锤", "规格型号": "FRY-2", "单位": "个", "设计用量（不含损耗）": 6, "试验或备用量": 1}, "prov": {"材料名称": {"evidences": ev}}},
        ]

        res = build_strings_sheet(
            elec_rows, opt_rows,
            elec_tower_data=elec_tower_data,
            tower_rows=self._tower_rows(),
            basic_rows=self._basic_opgw(),
        )
        self.assertEqual(res["meta"]["primary_source"], "elec_tower")
        self.assertEqual(res["meta"]["elec_tower_coverage"], 1.0)
        self.assertEqual(res["meta"]["reconcile_summary"]["conflicts"], 0)
        self.assertEqual(res["meta"]["reconcile_summary"]["matched"], 5)

        rows = res["rows"]
        self.assertEqual(len(rows), 5)
        for r in rows:
            self.assertEqual(r["project_id"], "proj_1")

        # 悬垂串行条件默认 M/N，O..S 留空
        r_susp = next(r for r in rows if r["string_role"] == "susp")
        self.assertEqual(r_susp["out"]["导线悬垂串.串数"], 6)
        self.assertEqual(r_susp["prov"]["导线悬垂串.串数"]["status"], "confirmed")
        self.assertTrue(r_susp["prov"]["导线悬垂串.串数"]["dual_source"]["matched"])
        self.assertEqual(r_susp["out"]["悬垂线夹类型"], "非预绞丝线夹")
        self.assertEqual(r_susp["out"]["悬垂安装方式"], "预绞丝")
        self.assertIsNone(r_susp["out"]["导线耐张串.X射线探伤（基）"])
        self.assertEqual(r_susp["out"]["重锤.相数"], 0)

        # 耐张串行条件默认 O=0 + 220kV 探伤提醒、P=每基单侧探伤
        r_tens = next(r for r in rows if r["string_role"] == "tens")
        self.assertEqual(r_tens["out"]["导线耐张串.数量(组)"], 12)
        self.assertEqual(r_tens["out"]["导线耐张串.X射线探伤（基）"], 0)
        self.assertEqual(r_tens["out"]["导线耐张串.探伤型式"], "每基单侧探伤")
        self.assertIn("X射线探伤", r_tens["prov"]["导线耐张串.X射线探伤（基）"]["note"])
        self.assertIsNone(r_tens["out"]["悬垂线夹类型"])

        # 跳线串行条件默认 Q/R
        r_jump = next(r for r in rows if r["string_role"] == "jump")
        self.assertEqual(r_jump["out"]["导线跳线串.线夹类型"], "非预绞丝线夹")
        self.assertEqual(r_jump["out"]["导线跳线串.线夹安装方式"], "铝包带")

        # 防振锤：导线 → 导线 (30 个，不含备用量 2)，地线（OPGW段）→ 光缆 (6 个)
        damps = {r["out"]["防振锤.类型"]: r for r in rows if r["string_role"] == "damp"}
        self.assertEqual(damps["导线"]["out"]["防振锤.型号"], "FRY-4/6")
        self.assertEqual(damps["导线"]["out"]["防振锤.数量（个）"], 30)
        self.assertEqual(damps["导线"]["out"]["防振锤.安装方式"], "预绞丝")
        self.assertEqual(damps["光缆"]["out"]["防振锤.型号"], "FRY-2")
        self.assertEqual(damps["光缆"]["out"]["防振锤.数量（个）"], 6)

        # 验证标准导出保留 M~V 行角色条件默认值且无母版第 4 行脏样例泄漏
        store = ProjectTiziStore()
        store.set_sheet("基本信息", self._basic_opgw()[:1])
        store.set_sheet("串型汇总表", rows, meta=res["meta"])
        store.sync_project_metadata_and_links()
        with tempfile.TemporaryDirectory() as td:
            export_single_workbook(store, [], td, audit_mode=False)
            out_xlsx = Path(td) / "tizi_standard.xlsx"
            wb = openpyxl.load_workbook(out_xlsx, data_only=False)
            try:
                ws = wb["串型汇总表"]
                # Row 4 = susp row: M4/N4 filled, O4/P4 empty
                self.assertEqual(ws.cell(4, 13).value, "非预绞丝线夹")
                self.assertEqual(ws.cell(4, 14).value, "预绞丝")
                self.assertIsNone(ws.cell(4, 15).value)
                # Row 5 = tens row: M5 empty, O5=0, P5=每基单侧探伤
                self.assertIsNone(ws.cell(5, 13).value)
                self.assertEqual(ws.cell(5, 15).value, 0)
                self.assertEqual(ws.cell(5, 16).value, "每基单侧探伤")
            finally:
                wb.close()

    def test_doubling_risk_conflicts_and_ground_wire_damper_mapping(self):
        # 2x doubling risk on double-string tension (24 vs 12) + damper pair unit (36 个 vs 18 付)
        elec_tower_data = {
            "towers": {
                "NA1": {
                    "tower_no": "NA1", "page": 1, "rel": "e.pdf",
                    "dampers": {"conductor": 18, "ground": 4, "conductor_expr": "6×3", "ground_expr": "2×2"},
                },
                "NA2": {
                    "tower_no": "NA2", "page": 1, "rel": "e.pdf",
                    "insulator_strings": [{"model": "2N-1U2-07P(H)P50", "kind": "tens", "qty": 24, "raw": "2N-1U2-07P(H)P50 24"}],
                    "dampers": {"conductor": 18, "ground": 2, "conductor_expr": "6×3", "ground_expr": "2×1"},
                },
            }
        }
        elec_rows = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线耐张串", "规格型号": "2N-1U2-07P(H)P50", "单位": "组", "设计用量（不含损耗）": 12}, "prov": {}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线防振锤", "规格型号": "FRY-4/6", "单位": "付", "设计用量（不含损耗）": 18}, "prov": {}},
        ]
        res = build_strings_sheet(
            elec_rows, [],
            elec_tower_data=elec_tower_data,
            tower_rows=self._tower_rows(),
            basic_rows=self._basic_opgw(),
        )
        r_tens = next(r for r in res["rows"] if r["string_role"] == "tens")
        self.assertEqual(r_tens["prov"]["导线耐张串.数量(组)"]["status"], "conflict")
        self.assertEqual(r_tens["prov"]["导线耐张串.数量(组)"]["dual_source"]["doubling_risk"], "tension_double_string_group")

        r_damp = next(r for r in res["rows"] if r["string_role"] == "damp" and r["out"]["防振锤.类型"] == "导线")
        self.assertEqual(r_damp["prov"]["防振锤.数量（个）"]["status"], "conflict")
        self.assertEqual(r_damp["prov"]["防振锤.数量（个）"]["dual_source"]["doubling_risk"], "damper_pair_unit")
        self.assertEqual(res["meta"]["reconcile_summary"]["doubling_risks"], 2)

        # 普通避雷线段（无 OPGW）→ 地线防振锤映射为 避雷线
        res_plain = build_strings_sheet(
            [{"project_id": "proj_2", "out": {"线路段名称": "35kV支线段", "材料名称": "地线防振锤", "规格型号": "FRY-1", "单位": "个", "设计用量（不含损耗）": 20}, "prov": {}}],
            [],
            basic_rows=self._basic_opgw(),
        )
        self.assertEqual(res_plain["meta"]["primary_source"], "materials")
        self.assertEqual(res_plain["rows"][0]["out"]["防振锤.类型"], "避雷线")
        self.assertEqual(res_plain["rows"][0]["prov"]["防振锤.类型"]["status"], "confirmed")

        # OCR 覆盖率不足（1/2 = 50% < 95%）→ 自动回退材料清册且标 pending（禁标 confirmed）
        res_low_cov = build_strings_sheet(
            [{"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线悬垂串", "规格型号": "2X-07P", "单位": "串", "设计用量（不含损耗）": 12}, "prov": {}}],
            [],
            elec_tower_data={"towers": {"NA1": {"tower_no": "NA1", "insulator_strings": [{"model": "2X-07P", "kind": "susp", "qty": 6}]}}},
            tower_rows=self._tower_rows(),
            basic_rows=self._basic_opgw(),
        )
        self.assertEqual(res_low_cov["meta"]["primary_source"], "materials")
        self.assertIn("覆盖率", res_low_cov["meta"]["fallback_reason"])
        self.assertEqual(res_low_cov["rows"][0]["prov"]["导线悬垂串.串数"]["status"], "pending")

    def test_terminal_tower_single_side_adjustment_improves_short_line_doubling_detection(self):
        # 识别各类终端塔标识：ZD、-DJ、杆塔分类=终端塔、备注含终端；普通耐张塔 J4 与直线塔 Z1 不误判
        self.assertTrue(_is_terminal_tower({"out": {"杆塔型号": "2E1-ZD1", "杆塔分类": "耐张塔"}}))
        self.assertTrue(_is_terminal_tower({"out": {"杆塔型号": "1B2-DJ1", "杆塔分类": "耐张塔"}}))
        self.assertTrue(_is_terminal_tower({"out": {"杆塔型号": "V3-2E1Y5-J4", "杆塔分类": "终端塔"}}))
        self.assertTrue(_is_terminal_tower({"out": {"杆塔型号": "V3-2E1Y5-J2", "备注": "变电站进站终端塔"}}))
        self.assertFalse(_is_terminal_tower({"out": {"杆塔型号": "V3-2E1Y5-J4", "杆塔分类": "耐张塔"}}))
        self.assertFalse(_is_terminal_tower({"out": {"杆塔型号": "V3-2E1Y7-Z1", "杆塔分类": "直线塔"}}))

        # 短线路：双回路，3 基耐张塔（其中 2 基终端塔 ZD1/DJ1 + 1 基普通耐张塔 J4）
        # 原公式误算 3×6×2 = 36 组（2倍为 72，漏报 48）；修正终端塔单侧挂线后 = 3×6×2 - 2×3×2 = 24 组，提取 48 精准触发 2倍差告警！
        short_towers = [
            {"row_id": "T1", "project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "杆塔号": "NA1", "杆塔型号": "2E1-ZD1", "杆塔分类": "终端塔"}},
            {"row_id": "T2", "project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "杆塔号": "NA2", "杆塔型号": "V3-2E1Y5-J4", "杆塔分类": "耐张塔"}},
            {"row_id": "T3", "project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "杆塔号": "NA3", "杆塔型号": "2E1-DJ1", "杆塔分类": "耐张塔"}},
        ]
        elec_rows_doubled = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "双联耐张绝缘子串", "规格型号": "2N-1U2-07P(H)P50", "单位": "组", "设计用量（不含损耗）": 48}, "prov": {}},
        ]
        res = build_strings_sheet(
            elec_rows_doubled, [],
            tower_rows=short_towers,
            basic_rows=self._basic_opgw(),
        )
        self.assertEqual(res["meta"]["terminal_towers_by_segment"].get("220kV主干段"), 2)
        r_tens = next(r for r in res["rows"] if r["string_role"] == "tens")
        q_prov = r_tens["prov"]["导线耐张串.数量(组)"]
        self.assertEqual(q_prov["status"], "conflict")
        self.assertEqual(q_prov["dual_source"]["doubling_risk"], "tension_double_string_group")
        self.assertEqual(q_prov["dual_source"]["terminal_towers"], 2)
        self.assertEqual(q_prov["dual_source"]["expected_tension_groups"], 24)
        self.assertIn("终端塔修正 2 基", q_prov["note"])
        self.assertIn("终端塔单侧挂线修正 2 基", q_prov["formula_trace"])

        # 正常 24 组不误报冲突，但仍在 formula_trace/note 记录终端塔修正基数
        elec_rows_ok = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "双联耐张绝缘子串", "规格型号": "2N-1U2-07P(H)P50", "单位": "组", "设计用量（不含损耗）": 24}, "prov": {}},
        ]
        res_ok = build_strings_sheet(
            elec_rows_ok, [],
            tower_rows=short_towers,
            basic_rows=self._basic_opgw(),
        )
        r_ok = res_ok["rows"][0]
        self.assertEqual(r_ok["prov"]["导线耐张串.数量(组)"]["status"], "confirmed")
        self.assertIn("终端塔", r_ok["prov"]["导线耐张串.数量(组)"]["formula_trace"])
        self.assertIn("终端塔", r_ok["prov"]["导线耐张串.数量(组)"]["note"])

    def test_refresh_ground_wire_damper_targets_and_human_protection(self):
        basic_rows = self._basic_opgw()
        elec_rows = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线防振锤", "规格型号": "FRY-4/6", "单位": "个", "设计用量（不含损耗）": 30}, "prov": {}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "地线防振锤", "规格型号": "FRY-2", "单位": "个", "设计用量（不含损耗）": 12}, "prov": {}},
            {"project_id": "proj_2", "out": {"线路段名称": "35kV支线段", "材料名称": "地线防振锤", "规格型号": "FRY-1", "单位": "个", "设计用量（不含损耗）": 10}, "prov": {}},
        ]
        res = build_strings_sheet(elec_rows, [], basic_rows=basic_rows)
        rows = res["rows"]

        r_cond = next(r for r in rows if r["out"]["线路段名称"] == "220kV主干段" and r["out"]["防振锤.类型"] == "导线")
        r_gw1 = next(r for r in rows if r["out"]["线路段名称"] == "220kV主干段" and r["out"]["防振锤.型号"] == "FRY-2")
        r_gw2 = next(r for r in rows if r["out"]["线路段名称"] == "35kV支线段" and r["out"]["防振锤.型号"] == "FRY-1")
        self.assertEqual(r_gw1["out"]["防振锤.类型"], "光缆")
        self.assertEqual(r_gw2["out"]["防振锤.类型"], "避雷线")

        # 1) 无变化时幂等返回 0
        self.assertEqual(refresh_ground_wire_damper_targets(rows, basic_rows), 0)

        # 2) 将 220kV主干段 改为混配（OPGW + JLB40）→ 标 pending；将 35kV支线段 改为 OPGW → 更新为 光缆(confirmed)
        basic_rows[0]["out"]["地线2型号"] = "JLB40-100"
        basic_rows[1]["out"]["地线1型号"] = "OPGW-24B1-100"
        cnt = refresh_ground_wire_damper_targets(rows, basic_rows)
        self.assertEqual(cnt, 2)
        self.assertEqual(r_cond["out"]["防振锤.类型"], "导线")  # 导线防振锤绝不被误改
        self.assertEqual(r_gw1["out"]["防振锤.类型"], "光缆")
        self.assertEqual(r_gw1["prov"]["防振锤.类型"]["status"], "pending")
        self.assertIn("混配", r_gw1["prov"]["防振锤.类型"]["note"])
        self.assertEqual(r_gw2["out"]["防振锤.类型"], "光缆")
        self.assertEqual(r_gw2["prov"]["防振锤.类型"]["status"], "confirmed")

        # 3) 人工写保护（manual 或 confirm revision）严禁被刷新覆盖
        r_gw2["prov"]["防振锤.类型"] = append_revision(
            r_gw2["prov"]["防振锤.类型"],
            action="confirm", old_val="光缆", new_val="光缆", note="人工签认",
        )
        basic_rows[0]["out"]["地线1型号"] = "JLB40-100"  # 220kV主干段 变为纯普通避雷线
        basic_rows[1]["out"]["地线1型号"] = "JLB20A-80"  # 35kV支线段 变为纯普通避雷线，但 r_gw2 受人工保护
        cnt2 = refresh_ground_wire_damper_targets(rows, basic_rows)
        self.assertEqual(cnt2, 1)
        self.assertEqual(r_gw1["out"]["防振锤.类型"], "避雷线")
        self.assertEqual(r_gw1["prov"]["防振锤.类型"]["status"], "confirmed")
        self.assertEqual(r_gw2["out"]["防振锤.类型"], "光缆")  # 保持人工签认值不被覆盖

    def test_p0_structured_conflict_candidates_clamp_blacklist_and_ocr_under_guard(self):
        # 1) P0-7：线夹/夹具/抱箍/引流板（不含「串」）硬禁进入 jump，即便 LLM 误标 jump 也被拦截
        elec_rows = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线跳线串", "规格型号": "2GST-07P(H)2", "单位": "串", "设计用量（不含损耗）": 20}, "prov": {}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "抱箍式跳线线夹", "规格型号": "TZ2-3/250", "单位": "套", "设计用量（不含损耗）": 300}, "prov": {}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "引流线夹", "规格型号": "SY-1", "单位": "套", "设计用量（不含损耗）": 200}, "prov": {}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "引流夹具", "规格型号": "JGY-2", "单位": "套", "设计用量（不含损耗）": 100}, "prov": {}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "跳线引流板", "规格型号": "YLB-1", "单位": "个", "设计用量（不含损耗）": 57}, "prov": {}},
        ]
        bad_llm_cls = {
            "electrical|抱箍式跳线线夹|TZ2-3/250": {"string_role": "jump", "string_type": "I型单联串"},
            "electrical|引流线夹|SY-1": {"string_role": "jump", "string_type": "I型单联串"},
            "electrical|引流夹具|JGY-2": {"string_role": "jump", "string_type": "I型单联串"},
            "electrical|跳线引流板|YLB-1": {"string_role": "jump", "string_type": "I型单联串"},
        }
        res_bl = build_strings_sheet(elec_rows, [], llm_classifications=bad_llm_cls, basic_rows=self._basic_opgw())
        jump_models = [r["out"]["导线跳线串.型号"] for r in res_bl["rows"] if r["string_role"] == "jump"]
        self.assertEqual(jump_models, ["2GST-07P(H)2"])

        # 2) P0-1a：所有冲突格的 conflict_candidates 均为结构化 {"label", "value"} 对象列表（零裸标量）
        elec_tower_conflict = {
            "towers": {
                "NA1": {
                    "tower_no": "NA1", "page": 1, "rel": "e.pdf",
                    "insulator_strings": [{"model": "2X-1E1-07P(H)P", "kind": "susp", "qty": 10, "raw": "2X 10"}],
                    "dampers": {"conductor": 24, "ground": 4},
                },
                "NA2": {
                    "tower_no": "NA2", "page": 1, "rel": "e.pdf",
                    "insulator_strings": [{"model": "2N-1U2-07P(H)P50", "kind": "tens", "qty": 24, "raw": "2N 24"}],
                    "dampers": {"conductor": 12, "ground": 2},
                },
            }
        }
        elec_rows_cmp = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线悬垂串", "规格型号": "2X-1E1-07P(H)P", "单位": "串", "设计用量（不含损耗）": 12}, "prov": {}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线耐张串", "规格型号": "2N-1U2-07P(H)P50", "单位": "组", "设计用量（不含损耗）": 12}, "prov": {}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线防振锤", "规格型号": "FRY-4/6", "单位": "个", "设计用量（不含损耗）": 18}, "prov": {}},
        ]
        res_cf = build_strings_sheet(
            elec_rows_cmp, [], elec_tower_data=elec_tower_conflict,
            tower_rows=self._tower_rows(), basic_rows=self._basic_opgw(),
        )
        found_cands = 0
        for r in res_cf["rows"]:
            for pv in (r.get("prov") or {}).values():
                cc = (pv or {}).get("conflict_candidates")
                if cc:
                    found_cands += 1
                    self.assertIsInstance(cc, list)
                    for item in cc:
                        self.assertIsInstance(item, dict)
                        self.assertIn("label", item)
                        self.assertIn("value", item)
        self.assertGreaterEqual(found_cands, 2)

        # 3) P0-7：扫描 OCR 严重漏识（塔位表聚合总量较清册偏低 >20%）自动降级以材料清册为主源、标 pending 并保留双源对比
        elec_tower_ocr_miss = {
            "towers": {
                "NA1": {
                    "tower_no": "NA1", "page": 1, "rel": "e.pdf",
                    "insulator_strings": [{"model": "2X-1E1-07P(H)P", "kind": "susp", "qty": 30, "raw": "2X 30"}],
                },
                "NA2": {
                    "tower_no": "NA2", "page": 1, "rel": "e.pdf",
                    "insulator_strings": [{"model": "2N-1U2-07P(H)P50", "kind": "tens", "qty": 20, "raw": "2N 20"}],
                },
            }
        }
        elec_rows_full = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线悬垂串", "规格型号": "2X-1E1-07P(H)P", "单位": "串", "设计用量（不含损耗）": 60}, "prov": {}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "材料名称": "导线耐张串", "规格型号": "2N-1U2-07P(H)P50", "单位": "组", "设计用量（不含损耗）": 40}, "prov": {}},
        ]
        res_down = build_strings_sheet(
            elec_rows_full, [], elec_tower_data=elec_tower_ocr_miss,
            tower_rows=self._tower_rows(), basic_rows=self._basic_opgw(),
        )
        self.assertEqual(res_down["meta"]["primary_source"], "materials")
        self.assertTrue(res_down["meta"]["ocr_under_guard_triggered"])
        self.assertGreater(res_down["meta"]["elec_vs_mat_under_ratio"], 0.20)
        r_susp_d = next(r for r in res_down["rows"] if r["string_role"] == "susp")
        self.assertEqual(r_susp_d["out"]["导线悬垂串.串数"], 60)
        self.assertEqual(r_susp_d["prov"]["导线悬垂串.串数"]["status"], "pending")
        self.assertEqual(r_susp_d["prov"]["导线悬垂串.串数"]["dual_source"]["elec_tower_qty"], 30)
        self.assertEqual(r_susp_d["prov"]["导线悬垂串.串数"]["dual_source"]["material_qty"], 60)


if __name__ == "__main__":
    unittest.main()
