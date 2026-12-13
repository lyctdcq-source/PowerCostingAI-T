# -*- coding: utf-8 -*-
"""全套属性关系升级单元测试（覆盖沟通记录 20261203 第 3~6 章及 27 张截图口径）。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import openpyxl

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from tizi.extractors.electrical_tower import (
    main_crossing,
    normalize_ground_model,
    normalize_model,
    normalize_tower_no,
    parse_angle,
    parse_crossing_text,
)
from tizi.extractors.foundation import _clean_fdn_code, build_foundation_sheets, recalc_foundation_links
from tizi.extractors.grounding import lookup_ground_spec
from tizi.extractors.tower_overview import normalize_base_model
from tizi.provenance import make_evidence, make_prov
from tizi.relation.basic_relations import apply_basic_relations, parse_conductor_and_bundle
from tizi.relation.tower_relations import (
    ONLINE_MONITOR_COMPONENTS,
    apply_electrical_tower_relation,
    apply_online_monitor_relation,
    apply_tower_overview_relation,
    models_agree,
)
from tizi.store import ProjectTiziStore
from tizi.template_writer import export_workbook_pair


class FullRelationsUpgradeTests(unittest.TestCase):
    def test_electrical_ocr_normalizers_and_crossing_enums(self):
        self.assertEqual(normalize_tower_no("NAlO5"), "NA105")
        self.assertEqual(normalize_model("V3一2EIY7一ZL一36"), ("V3-2E1Y7-Z1", 36.0))
        self.assertEqual(normalize_model("‘V3—2E1Y5—JL—30”"), ("V3-2E1Y5-J1", 30.0))
        self.assertEqual(normalize_ground_model("2D一N36一X4A"), "2D-N36-X4A")
        self.assertEqual(normalize_ground_model("2S-N36-X3"), "2S-N36-X3")

        ang = parse_angle("左 26°39′02″")
        self.assertIsNotNone(ang)
        self.assertAlmostEqual(ang[0], 26.6506, places=4)

        items = parse_crossing_text("跨10kV电力线1次(带电)，跨220kV雄槐线1次(封网)，500kV宝庄线(钻2次)，跨乡村公路1次")
        by_obs = {(it["obstacle"], it["voltage"]): it for it in items}
        self.assertEqual(by_obs[("高压电力线", "10kV")]["method"], "脚手架带电跨越")
        self.assertEqual(by_obs[("高压电力线", "220kV")]["method"], "无跨越架索道封网式跨越")
        self.assertEqual(by_obs[("高压电力线", "500kV")]["method"], "穿越电力线")
        self.assertEqual(by_obs[("高压电力线", "500kV")]["count"], 2)
        top = main_crossing(items)
        self.assertEqual(top["voltage"], "500kV")

    def test_grounding_a_suffix_dual_downlead_lookup(self):
        ground_lib = {
            "2D-N36": {
                "module": "2D-N36",
                "page": 8,
                "bbox": [100, 120, 420, 260],
                "len": [80.0, 120.0, 180.0, 272.0],
                "wt_kg": [60.0, 90.0, 150.0, 256.6],
                "wt_kg_a": [72.1, 102.1, 162.1, 268.7],
            }
        }
        s_plain = lookup_ground_spec(ground_lib, "2D-N36-X4")
        self.assertIsNotNone(s_plain)
        self.assertFalse(s_plain["with_a"])
        self.assertAlmostEqual(s_plain["weight_kg"], 256.6)

        s_dual = lookup_ground_spec(ground_lib, "2D-N36-X4A")
        self.assertIsNotNone(s_dual)
        self.assertTrue(s_dual["with_a"])
        self.assertAlmostEqual(s_dual["length_m"], 272.0)
        self.assertAlmostEqual(s_dual["weight_kg"], 268.7)
        self.assertIsNone(lookup_ground_spec(ground_lib, "ECH2-ST"))

    def test_electrical_and_overview_relations_merge_and_manual_protection(self):
        self.assertTrue(models_agree("2E1Y7-GFJ2", "GFJ2"))
        self.assertEqual(normalize_base_model("V3一1日2Y7一Z4"), "V3-1B2Y7-Z4")
        self.assertEqual(normalize_base_model("V3—2E1Y7—CFJ1"), "V3-2E1Y7-GFJ1")
        self.assertEqual(normalize_base_model("V3—2E1Y7—JC"), "V3-2E1Y7-JG")

        store = ProjectTiziStore()
        store.set_sheet("杆塔明细表", [
            {
                "row_id": "NA1",
                "out": {
                    "线路段名称": "线路段1", "杆塔号": "NA1", "杆塔型号": "V3-2E1Y5-J1", "基数": 1,
                    "线路转角度数（耐张），直线塔不填": 12.5, "杆塔.全高（m）": 45.5, "杆塔.全重(t)": None,
                    "基础正面根开（m）": None, "杆塔类型": "角钢塔",
                    "接地装置.型号": "2D-N36-X2", "接地装置.长度（m）": 160.0,
                    "接地装置.埋深（m）": 0.8, "接地装置.常规接地镀锌接地材料重量（t）": 0.15,
                },
                "prov": {
                    "杆塔型号": make_prov("extract", machine_value="V3-2E1Y5-J1"),
                    "线路转角度数（耐张），直线塔不填": make_prov("derive", machine_value=12.5),
                    "接地装置.型号": make_prov("multi_join_lookup", machine_value="2D-N36-X2"),
                },
            },
            {
                "row_id": "NA2",
                "out": {
                    "线路段名称": "线路段1", "杆塔号": "NA2", "杆塔型号": "2E1Y7-GFJ3", "基数": 1,
                    "线路转角度数（耐张），直线塔不填": 45.0, "杆塔.全高（m）": 41.5, "杆塔.全重(t)": None,
                    "基础正面根开（m）": 9.99, "杆塔类型": "钢管杆",
                    "接地装置.型号": "MANUAL-KEEP",
                },
                "prov": {
                    "基础正面根开（m）": make_prov("manual", machine_value=9.99),
                    "接地装置.型号": make_prov("manual", machine_value="MANUAL-KEEP"),
                },
            },
        ])
        ground_lib = {
            "2D-N36": {
                "module": "2D-N36", "page": 5, "bbox": [10, 10, 50, 50],
                "len": [80.0, 120.0, 180.0, 272.0],
                "wt_kg": [60.0, 90.0, 150.0, 256.6],
                "wt_kg_a": [72.1, 102.1, 162.1, 268.7],
            }
        }
        elec = {
            "towers": {
                "NA1": {
                    "model": "V3-2E1Y5-J1", "nominal_height": 30.0, "model_raw": "V3-2E1Y5-J1-30",
                    "ground_model": "2D-N36-X4A", "ground_depth": 0.6,
                    "angle": 12.5, "angle_text": "左12°30′00″",
                    "crossings": [{"span": "NA0-NA1", "page": 15, "bbox": [1, 2, 3, 4], "rel": "elec.pdf",
                                   "text": "跨10kV带电1次", "items": parse_crossing_text("跨10kV带电1次")}],
                    "page": 15, "rel": "elec.pdf",
                },
                "NA2": {
                    "model": "GFJ3", "nominal_height": 27.0, "ground_model": "2S-N36-X3A", "ground_depth": 0.8,
                    "page": 15, "rel": "elec.pdf",
                },
            }
        }
        rep_e = apply_electrical_tower_relation(store, elec, ground_lib, "ground.pdf")
        self.assertEqual(rep_e["matched"], 2)
        self.assertEqual(rep_e["model_agree"], 2)
        self.assertEqual(rep_e["manual_kept"], 1)

        r1, r2 = store.get_sheet("杆塔明细表")["rows"]
        self.assertEqual(r1["out"]["接地装置.型号"], "2D-N36-X4A")
        self.assertEqual(r1["out"]["接地装置.长度（m）"], 272.0)
        self.assertEqual(r1["out"]["接地装置.埋深（m）"], 0.6)
        self.assertAlmostEqual(r1["out"]["接地装置.常规接地镀锌接地材料重量（t）"], 0.2687, places=4)
        self.assertEqual(r1["out"]["交叉跨越.跨越方式"], "脚手架带电跨越")
        self.assertEqual(r2["out"]["接地装置.型号"], "MANUAL-KEEP")

        overview = {
            "models": {
                "V3-2E1Y5-J1": {
                    "model": "V3-2E1Y5-J1", "page": 1, "rel": "ov.pdf",
                    "root_open_mm": 10500, "root_bbox": [10, 20, 30, 40], "model_bbox": [10, 50, 30, 60],
                    "height_range_m": (15.0, 42.0), "weight_range_t": (11.5, 21.5),
                }
            }
        }
        poles = {
            "2E1Y7-GFJ3": {
                "model": "2E1Y7-GFJ3", "page": 2, "rel": "gfj3.pdf",
                "bolt_bbox": [1, 1, 10, 10], "wt_bbox": [2, 2, 20, 20],
                "by_height": {27.0: {"root_open_mm": 2000.0, "weight_t": 42.895}},
                "default_root_mm": 2000.0, "default_weight_t": 42.895,
            }
        }
        rep_o = apply_tower_overview_relation(store, overview, poles, {"NA1": 30.0, "NA2": 27.0})
        self.assertEqual(rep_o["root_filled"], 1)  # NA2 为 manual=9.99 不被覆盖
        self.assertEqual(r1["out"]["基础正面根开（m）"], 10.5)
        self.assertEqual(r2["out"]["基础正面根开（m）"], 9.99)
        self.assertAlmostEqual(r2["out"]["杆塔.全重(t)"], 42.895, places=3)
        self.assertIsNotNone(r1["out"]["杆塔.全重(t)"])
        self.assertEqual(r1["prov"]["杆塔.全重(t)"]["status"], "pending")

    def test_basic_fallback_foundation_strip_and_excel_blocks(self):
        self.assertEqual(parse_conductor_and_bundle("2×JL/LB20A-500/45", "220kV"), ("JL/LB20A-500/45", "二分裂"))
        self.assertEqual(parse_conductor_and_bundle("JL/LB20A-240/30", "110kV"), ("JL/LB20A-240/30", None))
        self.assertEqual(_clean_fdn_code("WK1490(8.5)"), ("WK1490", "WK1490(8.5)"))

        store = ProjectTiziStore()
        ev = make_evidence("清册", "mat.pdf", page=3)
        mat_intro = {
            "rel": "mat.pdf",
            "project_name": "220kV龙泉山输变电工程线路部分",
            "total_length": {"value": 67.832, "source": "mat.pdf P3", "page": 3},
            "haul_human_km": None,
            "haul_car_km": None,
            "circuit_rows": [
                {"code": "A", "line_name": "庄乔变～龙泉山变220kV线路", "kv": "220kV", "circuit": "单回路",
                 "length_km": 49.237, "conductor": "JL/LB20A-500/45", "bundle": "二分裂",
                 "gw1": "OPGW-48B1-120", "gw2": "JLB20A-120", "ice_mm": 10.0, "ev": ev},
                {"code": "B", "line_name": "宁雄π接龙泉山变220kV线路雄关变侧", "kv": "220kV", "circuit": "单回路",
                 "length_km": 9.311, "conductor": "JL/LB20A-500/45", "bundle": "二分裂",
                 "gw1": "OPGW-48B1-120", "gw2": "JLB20A-120", "ice_mm": 10.0, "ev": ev},
                {"code": "C", "line_name": "宁雄π接龙泉山变220kV线路宁州变侧", "kv": "220kV", "circuit": "单回路",
                 "length_km": 9.284, "conductor": "JL/LB20A-500/45", "bundle": "二分裂",
                 "gw1": "OPGW-48B1-120", "gw2": "JLB20A-120", "ice_mm": 10.0, "ev": ev},
            ],
        }
        outage = {
            "available": True,
            "rel": "outage.pdf",
            "vehicle_items": [
                {"line": "A回", "qty": 12, "price_wan": None},
                {"line": "B、C回", "qty": 4, "price_wan": None},
            ],
            "diesel_items": [],
            "vehicle_total_qty": 16,
            "prov": {"vehicle_qty": make_prov("rollup", machine_value=16), "vehicle_price": make_prov("extract", status="pending", machine_value=0)},
        }
        rep_b = apply_basic_relations(store, mat_intro=mat_intro, outage_info=outage)
        self.assertEqual(rep_b["fallback_built"], 2)  # B+C 合并为同一 π 接单项工程
        b_rows = store.get_sheet("基本信息")["rows"]
        self.assertAlmostEqual(b_rows[1]["out"]["线路亘长（km）"], 18.595, places=3)
        self.assertEqual(b_rows[0]["out"]["导线分裂数"], "二分裂")
        b_rows[0]["out"]["设计风速≥30m/s"] = 27

        # 基础去括号联动验证
        t_rows = [{
            "page": 1, "bbox": [0, 0, 10, 10],
            "cells": {"fdn_a": "WK1490(8.5)", "fdn_b": "WK1490(8.5)", "fdn_c": "WK1490(8.5)", "fdn_d": "WK1490(8.5)"},
            "out": {"线路段名称": "线路段1", "杆塔号": "NA1", "杆塔型号": "V3-2E1Y5-J1", "基数": 1, "杆塔类型": "角钢塔"},
            "prov": {},
        }]
        store.set_sheet("杆塔明细表", t_rows)
        fres = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout={"columns": [{"key": f"fdn_{x}"} for x in "abcd"]},
            struct_rel="struct.pdf",
            project_root=str(_REPO),
        )
        store.set_sheet("基础明细表", fres["detail_rows"])
        store.set_sheet("基础库", fres["lib_rows"])
        recalc_foundation_links(store)
        self.assertEqual(fres["detail_rows"][0]["out"]["基础型号.A腿"], "WK1490")
        # Q07 下线 std_foundation_lib.csv 静态回退：无本工程详图时 std_lib_hits=0，留空标 pending
        self.assertEqual(fres["meta"]["std_lib_hits"], 0)
        self.assertEqual(fres["lib_rows"], [])  # 缺少详图时保持手工模板空库
        auto = build_foundation_sheets(
            tower_v2_rows=t_rows, layout={"columns": [{"key": f"fdn_{x}"} for x in "abcd"]},
            struct_rel="tower.pdf", project_root=str(_REPO), skip_foundation_library=False,
        )
        self.assertEqual(auto["detail_rows"][0]["out"]["基础型号.A腿"], "WK1490(8.5)")
        self.assertIsNone(auto["lib_rows"][0]["out"]["基础.砼量(m³)"])
        self.assertEqual(auto["lib_rows"][0]["prov"]["基础.砼量(m³)"]["status"], "pending")
        self.assertIsNone(fres["detail_rows"][0]["out"]["基础总砼量(参考m³)"])

        # 在线监测独立块 + 导出 Excel 核验
        elec_rows = [
            {"out": {"线路段名称": "A回", "材料名称": "架空输电线路山火测装置", "设计用量（不含损耗）": 6}, "prov": {}},
            {"out": {"线路段名称": "B回", "材料名称": "架空输电线路山火监测装置", "设计用量（不含损耗）": 2}, "prov": {}},
            {"out": {"线路段名称": "A回", "材料名称": "架空输电线路覆冰监测装置", "设计用量（不含损耗）": 4}, "prov": {}},
            {"out": {"线路段名称": "A回", "材料名称": "线路避雷器", "设计用量（不含损耗）": 60}, "prov": {}},
            {"out": {"线路段名称": "A回", "材料名称": "生态成套接地装置", "设计用量（不含损耗）": 110}, "prov": {}},
        ]
        mon_rep = apply_online_monitor_relation(store, elec_rows)
        self.assertEqual(mon_rep["device_types"], 2)
        self.assertEqual(mon_rep["total_qty"], 12)

        with tempfile.TemporaryDirectory() as td:
            paths = export_workbook_pair(store, [], td)
            wb = openpyxl.load_workbook(paths["standard"], data_only=False)
            ws_b = wb["基本信息"]
            self.assertEqual(ws_b["X4"].value, "二分裂")
            self.assertEqual(ws_b["AA4"].value, 27)
            self.assertEqual(ws_b["CS4"].value, "发电车（台班）")
            self.assertEqual(ws_b["CS10"].value, "柴油发电机")
            self.assertEqual(ws_b["CT4"].value, 12)
            self.assertEqual(ws_b["CT5"].value, 4)
            self.assertIn("CS4:CS9", [str(m) for m in ws_b.merged_cells.ranges])

            ws_t = wb["杆塔明细表"]
            self.assertEqual(ws_t["BC4"].value, "架空输电线路山火监测装置")
            self.assertEqual(ws_t["BD4"].value, 8)
            self.assertEqual(ws_t["BC5"].value, "架空输电线路覆冰监测装置")
            self.assertEqual(ws_t["BD5"].value, 4)
            # Q12：清册未单列 7 类安装组件明细时 BE:BF 均保持留空 None（严禁每行填 =SUM(BD) 翻倍）
            self.assertIsNone(ws_t["BE4"].value)
            self.assertIsNone(ws_t["BE10"].value)
            self.assertIsNone(ws_t["BF4"].value)
            wb.close()


if __name__ == "__main__":
    unittest.main()
