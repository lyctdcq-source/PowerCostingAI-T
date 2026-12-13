# -*- coding: utf-8 -*-
"""《杆塔明细表》领域逻辑单测：塔型电压/回路解码、逐塔两步精准路由、按塔型条件默认值、分工程高强钢与在线监测。"""
from __future__ import annotations

import unittest

from tizi.extractors.materials import build_per_project_struct_bench
from tizi.extractors.tower_v2 import build_tower_sheet_v2, detect_tower_kind
from tizi.provenance import make_prov
from tizi.relation.tower_relations import (
    apply_electrical_tower_relation,
    apply_online_monitor_relation,
    apply_tower_high_strength_relation,
)
from tizi.segments import (
    LineSegmentRegistry,
    _infer_circuit_from_tower_type,
    _infer_kv_from_tower_type,
    extract_module_ice_map_from_text,
    extract_tower_module,
)
from tizi.store import ProjectTiziStore


def _make_four_project_basic_rows():
    """构造 4 单项工程（含多冰区 + 单双回混架）的《基本信息》测试数据。"""
    return [
        # proj_1: 220kV 单回，10/15/20mm 三冰区，回路代号 A
        {
            "row_id": "B1", "project_id": "proj_1", "sub_project_idx": 1, "circuit_codes": ["A"],
            "out": {
                "单项工程名称": "庄乔变～龙泉山变220kV线路",
                "电压等级": "220kV", "回路类型": "单回路",
                "线路段名称": "线路段1（220kV主干段）·10mm冰区", "冰区（mm）": 10, "线路亘长（km）": 20.0,
            },
        },
        {
            "row_id": "B2", "project_id": "proj_1", "sub_project_idx": 1, "circuit_codes": ["A"],
            "out": {
                "单项工程名称": "庄乔变～龙泉山变220kV线路",
                "电压等级": "220kV", "回路类型": "单回路",
                "线路段名称": "线路段1（220kV主干段）·15mm冰区", "冰区（mm）": 15, "线路亘长（km）": 18.0,
            },
        },
        {
            "row_id": "B3", "project_id": "proj_1", "sub_project_idx": 1, "circuit_codes": ["A"],
            "out": {
                "单项工程名称": "庄乔变～龙泉山变220kV线路",
                "电压等级": "220kV", "回路类型": "单回路",
                "线路段名称": "线路段1（220kV主干段）·20mm冰区", "冰区（mm）": 20, "线路亘长（km）": 11.2,
            },
        },
        # proj_2: 220kV 双回 π 接，10/15mm 两冰区，回路代号 B/C
        {
            "row_id": "B4", "project_id": "proj_2", "sub_project_idx": 2, "circuit_codes": ["B", "C"],
            "out": {
                "单项工程名称": "220kVπ接段线路",
                "电压等级": "220kV", "回路类型": "同时架设双回路",
                "线路段名称": "线路段2（220kV双回π接段）·10mm冰区", "冰区（mm）": 10, "线路亘长（km）": 10.0,
            },
        },
        {
            "row_id": "B5", "project_id": "proj_2", "sub_project_idx": 2, "circuit_codes": ["B", "C"],
            "out": {
                "单项工程名称": "220kVπ接段线路",
                "电压等级": "220kV", "回路类型": "同时架设双回路",
                "线路段名称": "线路段2（220kV双回π接段）·15mm冰区", "冰区（mm）": 15, "线路亘长（km）": 8.6,
            },
        },
        # proj_3: 110kV 红早线，单/双回混架子段，回路代号 E/F
        {
            "row_id": "B6", "project_id": "proj_3", "sub_project_idx": 3, "circuit_codes": ["E", "F"],
            "out": {
                "单项工程名称": "红早线110kV线路",
                "电压等级": "110kV", "回路类型": "同时架设双回路",
                "线路段名称": "线路段3（110kV红早线）·双回段", "冰区（mm）": 10, "线路亘长（km）": 3.5,
            },
        },
        {
            "row_id": "B7", "project_id": "proj_3", "sub_project_idx": 3, "circuit_codes": ["E", "F"],
            "out": {
                "单项工程名称": "红早线110kV线路",
                "电压等级": "110kV", "回路类型": "单回路",
                "线路段名称": "线路段3（110kV红早线）·单回段", "冰区（mm）": 10, "线路亘长（km）": 1.8,
            },
        },
        # proj_4: 110kV 单子段工程，回路代号 D
        {
            "row_id": "B8", "project_id": "proj_4", "sub_project_idx": 4, "circuit_codes": ["D"],
            "out": {
                "单项工程名称": "110kV双回改造线路",
                "电压等级": "110kV", "回路类型": "同时架设双回路",
                "线路段名称": "线路段4（110kV双回段）", "冰区（mm）": 10, "线路亘长（km）": 2.4,
            },
        },
    ]


class TowerModelDecodingTests(unittest.TestCase):
    def test_csg_v3_and_standard_model_decoding(self):
        cases = [
            # (tower_type, expected_kv, expected_circuit, expected_module)
            ("V3-1B2Y7", "110kV", "双回路", "1B2Y7"),
            ("V3-1B2Y7-J1", "110kV", "双回路", "1B2Y7"),
            ("V3-1B1Y4", "110kV", "单回路", "1B1Y4"),
            ("V3-1B1Y4-Z2", "110kV", "单回路", "1B1Y4"),
            ("V3-2E1Y7", "220kV", "单回路", "2E1Y7"),
            ("2E1Y7-J2", "220kV", "单回路", "2E1Y7"),
            ("2E2Y1", "220kV", "双回路", "2E2Y1"),
            ("2E2Y1-GFJ1", "220kV", "双回路", "2E2Y1"),
            ("2E1Y5-Z1", "220kV", "单回路", "2E1Y5"),
            ("2E2Y6-J4", "220kV", "双回路", "2E2Y6"),
            ("2E1Y9-J1", "220kV", "单回路", "2E1Y9"),
            ("V3-2E4Y1-J1", "220kV", "四回路", "2E4Y1"),
            ("5A1Y2-ZM1", "500kV", "单回路", "5A1Y2"),
            # 国网传统编码保持兼容
            ("1E2-ZM1", "220kV", "单回路", "1E2"),
            ("2B2-SJ1", "110kV", "双回路", "2B2"),
            ("1B2-ZM1", "110kV", "单回路", "1B2"),
        ]
        for ttype, exp_kv, exp_circ, exp_mod in cases:
            with self.subTest(ttype=ttype):
                self.assertEqual(_infer_kv_from_tower_type(ttype), exp_kv)
                self.assertEqual(_infer_circuit_from_tower_type(ttype), exp_circ)
                self.assertEqual(extract_tower_module(ttype), exp_mod)

    def test_extract_module_ice_map_from_manual_text(self):
        manual_text = (
            "本工程杆塔规划：10mm冰区采用V3-2E1Y7、2E2Y1模块；"
            "15mm重冰区选用2E1Y5、V3-2E2Y6模块。\n"
            "V3-2E1Y9（20mm冰区）用于高海拔重覆冰段。\n"
            "自定义模块 2E1C8 对应覆冰 30mm。"
        )
        m = extract_module_ice_map_from_text(manual_text)
        self.assertEqual(m.get("2E1Y7"), 10.0)
        self.assertEqual(m.get("2E2Y1"), 10.0)
        self.assertEqual(m.get("2E1Y5"), 15.0)
        self.assertEqual(m.get("2E2Y6"), 15.0)
        self.assertEqual(m.get("2E1Y9"), 20.0)
        self.assertEqual(m.get("2E1C8"), 30.0)


class PerTowerTwoStepRoutingTests(unittest.TestCase):
    def setUp(self):
        self.basic_rows = _make_four_project_basic_rows()
        self.raw_towers = [
            {"out": {"杆塔号": "NA1", "杆塔型号": "V3-2E1Y7-Z1"}},
            {"out": {"杆塔号": "NA50", "杆塔型号": "V3-2E1Y5-J2"}},
            {"out": {"杆塔号": "NA110", "杆塔型号": "V3-2E1Y9-J1"}},
            {"out": {"杆塔号": "NB1", "杆塔型号": "2E2Y1-J1"}},
            {"out": {"杆塔号": "NC12", "杆塔型号": "2E2Y6-Z2"}},
            {"out": {"杆塔号": "NE1", "杆塔型号": "V3-1B2Y7-J1"}},
            {"out": {"杆塔号": "NE5", "杆塔型号": "V3-1B1Y4-Z1"}},
            {"out": {"杆塔号": "ND1", "杆塔型号": "V3-1B2Y7-GFJ1"}},
        ]
        self.reg = LineSegmentRegistry.from_basic_and_towers(self.basic_rows, self.raw_towers)

    def test_multi_ice_zone_routing_on_proj1_and_proj2(self):
        r10 = self.reg.resolve_tower_segment("A", tower_type="V3-2E1Y7-Z1", tower_id="NA1")
        self.assertEqual(r10["project_id"], "proj_1")
        self.assertEqual(r10["segment_name"], "线路段1（220kV主干段）·10mm冰区")
        self.assertFalse(r10["ambiguous"])
        self.assertEqual(r10["matched_by"], "ice_zone")

        r15 = self.reg.resolve_tower_segment("A", tower_type="V3-2E1Y5-J2", tower_id="NA50")
        self.assertEqual(r15["project_id"], "proj_1")
        self.assertEqual(r15["segment_name"], "线路段1（220kV主干段）·15mm冰区")
        self.assertFalse(r15["ambiguous"])

        r20 = self.reg.resolve_tower_segment("A", tower_type="2E1Y9-J1", tower_id="NA110")
        self.assertEqual(r20["project_id"], "proj_1")
        self.assertEqual(r20["segment_name"], "线路段1（220kV主干段）·20mm冰区")
        self.assertFalse(r20["ambiguous"])

        rb10 = self.reg.resolve_tower_segment("B", tower_type="2E2Y1-J1", tower_id="NB1")
        self.assertEqual(rb10["project_id"], "proj_2")
        self.assertEqual(rb10["segment_name"], "线路段2（220kV双回π接段）·10mm冰区")
        self.assertFalse(rb10["ambiguous"])

        rc15 = self.reg.resolve_tower_segment("C", tower_type="2E2Y6-Z2", tower_id="NC12")
        self.assertEqual(rc15["project_id"], "proj_2")
        self.assertEqual(rc15["segment_name"], "线路段2（220kV双回π接段）·15mm冰区")
        self.assertFalse(rc15["ambiguous"])

    def test_mixed_circuit_routing_on_proj3_and_single_segment_proj4(self):
        # 红早线 proj_3 同一前缀 E 下，双回塔 V3-1B2Y7 落双回段，单回塔 V3-1B1Y4 落单回段
        r_dbl = self.reg.resolve_tower_segment("E", tower_type="V3-1B2Y7-J1", tower_id="NE1")
        self.assertEqual(r_dbl["project_id"], "proj_3")
        self.assertEqual(r_dbl["segment_name"], "线路段3（110kV红早线）·双回段")
        self.assertFalse(r_dbl["ambiguous"])
        self.assertEqual(r_dbl["matched_by"], "circuit")

        r_sgl = self.reg.resolve_tower_segment("E", tower_type="V3-1B1Y4-Z1", tower_id="NE5")
        self.assertEqual(r_sgl["project_id"], "proj_3")
        self.assertEqual(r_sgl["segment_name"], "线路段3（110kV红早线）·单回段")
        self.assertFalse(r_sgl["ambiguous"])
        self.assertEqual(r_sgl["matched_by"], "circuit")

        # 单子段工程 proj_4 直接归属
        r_d = self.reg.resolve_tower_segment("D", tower_type="V3-1B2Y7-GFJ1", tower_id="ND1")
        self.assertEqual(r_d["project_id"], "proj_4")
        self.assertEqual(r_d["segment_name"], "线路段4（110kV双回段）")
        self.assertFalse(r_d["ambiguous"])
        self.assertEqual(r_d["matched_by"], "single_segment")

    def test_ambiguous_multi_segment_marks_pending(self):
        # 非标塔型未声明冰区，无法在 proj_1 三冰区中唯一匹配 → 落首段并标 ambiguous=True
        r_amb = self.reg.resolve_tower_segment("A", tower_type="CUSTOM-Z99", tower_id="NA99")
        self.assertEqual(r_amb["project_id"], "proj_1")
        self.assertEqual(r_amb["segment_name"], "线路段1（220kV主干段）·10mm冰区")
        self.assertTrue(r_amb["ambiguous"])
        self.assertEqual(r_amb["matched_by"], "ambiguous_first")

        # 确认 tower_v2.py 把 ambiguous=True 转为 线路段名称 status="pending"
        tv2 = build_tower_sheet_v2(
            rows=[
                {"page": 1, "out": {"杆塔号": "NA1", "杆塔型号": "V3-2E1Y5-Z1", "呼称高": 30}, "cells": {}},
                {"page": 1, "out": {"杆塔号": "NA99", "杆塔型号": "CUSTOM-Z99", "呼称高": 30}, "cells": {}},
            ],
            layout={"columns": []},
            struct_rel="struct.pdf",
            aux_sources={},
            project_root="",
            segment_registry=self.reg,
        )
        rows = tv2["rows"]
        self.assertEqual(rows[0]["project_id"], "proj_1")
        self.assertEqual(rows[0]["out"]["线路段名称"], "线路段1（220kV主干段）·15mm冰区")
        self.assertEqual(rows[0]["prov"]["线路段名称"]["status"], "confirmed")

        self.assertEqual(rows[1]["project_id"], "proj_1")
        self.assertEqual(rows[1]["out"]["线路段名称"], "线路段1（220kV主干段）·10mm冰区")
        self.assertEqual(rows[1]["prov"]["线路段名称"]["status"], "pending")


class ConditionalDefaultsAndRelationsTests(unittest.TestCase):
    def test_detect_all_four_tower_kinds(self):
        self.assertEqual(detect_tower_kind("V3-2E1Y7-J2"), "角钢塔")
        self.assertEqual(detect_tower_kind("2E2Y1-GFJ1"), "钢管杆")
        self.assertEqual(detect_tower_kind("2E2-SGT1"), "钢管塔")
        self.assertEqual(detect_tower_kind("1B1-HNT18"), "混凝土杆")
        self.assertEqual(detect_tower_kind("Φ300混凝土杆"), "混凝土杆")

    def test_conditional_defaults_by_tower_type(self):
        reg = LineSegmentRegistry.from_basic_and_towers(_make_four_project_basic_rows(), [])
        raw_rows = [
            {"page": 1, "out": {"杆塔号": "NA1", "杆塔型号": "V3-2E1Y7-J2", "呼称高": 30}, "cells": {}},
            {"page": 1, "out": {"杆塔号": "ND1", "杆塔型号": "V3-1B2Y7-GFJ1", "呼称高": 21}, "cells": {}},
            {"page": 1, "out": {"杆塔号": "NA2", "杆塔型号": "2E1Y7-SGT1", "呼称高": 33}, "cells": {}},
            {"page": 1, "out": {"杆塔号": "NE2", "杆塔型号": "1B1Y4-HNT15", "呼称高": 15}, "cells": {}},
            {"page": 1, "out": {"杆塔号": "NA3", "杆塔型号": "2E1Y7-LX1", "呼称高": 27}, "cells": {}},
        ]
        tv2 = build_tower_sheet_v2(
            rows=raw_rows,
            layout={"columns": []},
            struct_rel="struct.pdf",
            aux_sources={},
            project_root="",
            segment_registry=reg,
        )
        by_id = {r["out"]["杆塔号"]: r for r in tv2["rows"]}

        # 1) 角钢塔：AC:AP 必须全部留空（严禁盲填钢管杆/钢管塔/混凝土杆/拉线默认），通用默认与常规接地正常填充
        ang = by_id["NA1"]["out"]
        self.assertEqual(ang["杆塔类型"], "角钢塔")
        for col in (
            "特殊跨越.跨越架横担上部高度(m)", "特殊跨越.跨越架跨度(m)",
            "钢管杆.分段数", "钢管杆.杆数", "钢管杆.杆结构型式",
            "钢管塔.灌注砼量(㎡)", "钢管塔.灌注高度（m）",
            "混凝土杆.分段数", "混凝土杆.杆数", "混凝土杆.杆结构型式", "混凝土杆.是否套筒", "混凝土杆.高空引下线根数",
            "拉线.连接方式", "拉线.横截面积（mm2）", "拉线.数量", "拉线.高度（m）",
        ):
            self.assertIsNone(ang[col], msg=f"角钢塔不应填充 {col}")
        self.assertEqual(ang["是否刷漆"], "否")
        self.assertEqual(ang["紧凑型塔"], "否")
        self.assertEqual(ang["拉线塔"], "否")
        self.assertEqual(ang["水平接地体.类型"], "一般接地体")
        self.assertEqual(ang["水平接地体.是否使用降阻剂"], "否")
        self.assertEqual(ang["垂直接地体.类型"], "土")
        self.assertEqual(ang["垂直接地体.根数"], 0)
        self.assertEqual(ang["槽宽（m）"], 0.4)
        self.assertEqual(ang["接地模块土方开挖量（m³）"], 0)

        # 2) 钢管杆：仅填 AC:AE，AF:AP 留空
        pole = by_id["ND1"]["out"]
        self.assertEqual(pole["杆塔类型"], "钢管杆")
        self.assertEqual(pole["钢管杆.分段数"], 3)
        self.assertEqual(pole["钢管杆.杆数"], "单杆")
        self.assertEqual(pole["钢管杆.杆结构型式"], "分段式")
        self.assertIsNone(pole["钢管塔.灌注砼量(㎡)"])
        self.assertIsNone(pole["混凝土杆.分段数"])
        self.assertIsNone(pole["拉线.连接方式"])

        # 3) 钢管塔：仅填 AF:AG，AC:AE & AH:AL 留空
        tub = by_id["NA2"]["out"]
        self.assertEqual(tub["杆塔类型"], "钢管塔")
        self.assertEqual(tub["钢管塔.灌注砼量(㎡)"], 0)
        self.assertEqual(tub["钢管塔.灌注高度（m）"], 0)
        self.assertIsNone(tub["钢管杆.分段数"])
        self.assertIsNone(tub["混凝土杆.分段数"])

        # 4) 混凝土杆：仅填 AH:AL，且不含高强钢
        conc = by_id["NE2"]["out"]
        self.assertEqual(conc["杆塔类型"], "混凝土杆")
        self.assertEqual(conc["混凝土杆.分段数"], 3)
        self.assertEqual(conc["混凝土杆.杆数"], "单杆")
        self.assertEqual(conc["混凝土杆.杆结构型式"], "分段式")
        self.assertEqual(conc["混凝土杆.是否套筒"], "否")
        self.assertEqual(conc["混凝土杆.高空引下线根数"], 0)
        self.assertEqual(conc["是否含高强钢"], "否")
        self.assertIsNone(conc["钢管杆.分段数"])
        self.assertIsNone(conc["钢管塔.灌注砼量(㎡)"])

        # 5) 拉线塔：AV=是 且填 AM:AP
        guyed = by_id["NA3"]["out"]
        self.assertEqual(guyed["拉线塔"], "是")
        self.assertEqual(guyed["拉线.连接方式"], "楔形")
        self.assertEqual(guyed["拉线.横截面积（mm2）"], 0)
        self.assertEqual(guyed["拉线.数量"], 0)
        self.assertEqual(guyed["拉线.高度（m）"], 0)

    def test_per_project_struct_bench_and_high_strength_steel(self):
        basic_rows = _make_four_project_basic_rows()
        reg = LineSegmentRegistry.from_basic_and_towers(basic_rows, [])

        struct_raw_items = [
            # proj_1 (A回): 角钢塔含 Q420B，地脚螺栓 12.5 t
            {
                "segment": "线路段1（220kV主干段）·10mm冰区",
                "section_title": "庄乔变～龙泉山变220kV线路工程（A回）结构材料表",
                "sub_part": "铁塔部分", "name": "角钢塔", "spec": "Q235B/Q355B/Q420B",
                "unit": "t", "qty": 850.5, "remark": "",
            },
            {
                "segment": "线路段1（220kV主干段）·10mm冰区",
                "section_title": "庄乔变～龙泉山变220kV线路工程（A回）结构材料表",
                "sub_part": "基础本体", "name": "地脚螺栓", "spec": "Q355B",
                "unit": "t", "qty": 12.5, "remark": "",
            },
            # proj_4 (D回): 钢管杆仅为 Q235B/Q355B（不含高强钢！），地脚螺栓 3500 kg (=3.5t)
            {
                "segment": "线路段4（110kV双回段）",
                "section_title": "110kV双回改造线路（D回）结构材料表",
                "sub_part": "铁塔部分", "name": "钢管杆", "spec": "Q235B/Q355B",
                "unit": "t", "qty": 68.4, "remark": "",
            },
            {
                "segment": "线路段4（110kV双回段）",
                "section_title": "110kV双回改造线路（D回）结构材料表",
                "sub_part": "基础本体", "name": "地脚螺栓", "spec": "Q355B",
                "unit": "kg", "qty": 3500, "remark": "",
            },
            # proj_3 (E/F回): 角钢塔仅 Q235B/Q355B（不含高强钢）
            {
                "segment": "线路段3（110kV红早线）·双回段",
                "section_title": "红早线110kV线路（E、F回）结构材料表",
                "sub_part": "铁塔部分", "name": "角钢塔", "spec": "Q235B/Q355B",
                "unit": "t", "qty": 120.0, "remark": "",
            },
        ]
        bench = build_per_project_struct_bench(struct_raw_items, segment_registry=reg)
        self.assertIn("proj_1", bench)
        self.assertIn("proj_3", bench)
        self.assertIn("proj_4", bench)

        self.assertEqual(bench["proj_1"]["angle_tower_t"], 850.5)
        self.assertEqual(bench["proj_1"]["anchor_bolt_t"], 12.5)
        self.assertTrue(bench["proj_1"]["angle_has_high_strength"])
        self.assertEqual(bench["proj_1"]["angle_high_strength_grade"], "Q420")

        self.assertEqual(bench["proj_4"]["steel_pole_t"], 68.4)
        self.assertEqual(bench["proj_4"]["anchor_bolt_t"], 3.5)
        self.assertFalse(bench["proj_4"]["pole_has_high_strength"])
        self.assertIsNone(bench["proj_4"]["pole_high_strength_grade"])

        self.assertFalse(bench["proj_3"]["angle_has_high_strength"])
        self.assertIsNone(bench["proj_3"]["angle_high_strength_grade"])

        # 应用至 ProjectTiziStore 验证 AQ/AR 精准填报
        store = ProjectTiziStore()
        store.set_sheet("基本信息", basic_rows)
        store.set_sheet("结构设备材料表", [], meta={"per_project_struct_bench": bench})
        store.set_sheet("杆塔明细表", [
            {
                "row_id": "NA1", "project_id": "proj_1",
                "out": {"线路段名称": "线路段1（220kV主干段）·10mm冰区", "杆塔号": "NA1", "杆塔型号": "V3-2E1Y7-J2", "杆塔类型": "角钢塔"},
                "prov": {},
            },
            {
                "row_id": "ND1", "project_id": "proj_4",
                "out": {"线路段名称": "线路段4（110kV双回段）", "杆塔号": "ND1", "杆塔型号": "V3-1B2Y7-GFJ1", "杆塔类型": "钢管杆"},
                "prov": {},
            },
            {
                "row_id": "NE1", "project_id": "proj_3",
                "out": {"线路段名称": "线路段3（110kV红早线）·双回段", "杆塔号": "NE1", "杆塔型号": "V3-1B2Y7-Z1", "杆塔类型": "角钢塔"},
                "prov": {},
            },
        ])
        rep = apply_tower_high_strength_relation(store, segment_registry=reg)
        self.assertEqual(rep["high_strength_yes"], 1)
        self.assertEqual(rep["high_strength_no"], 2)

        t_rows = store.get_sheet("杆塔明细表")["rows"]
        # Q420B 角钢塔 -> AQ=是, AR=Q420
        self.assertEqual(t_rows[0]["out"]["是否含高强钢"], "是")
        self.assertEqual(t_rows[0]["out"]["高强钢型号"], "Q420")
        self.assertEqual(t_rows[0]["prov"]["是否含高强钢"]["status"], "confirmed")
        self.assertEqual(t_rows[0]["prov"]["高强钢型号"]["status"], "confirmed")

        # Q235B/Q355B 钢管杆 -> AQ=否, AR=None（绝不盲标高强钢！）
        self.assertEqual(t_rows[1]["out"]["是否含高强钢"], "否")
        self.assertIsNone(t_rows[1]["out"]["高强钢型号"])
        self.assertEqual(t_rows[1]["prov"]["是否含高强钢"]["status"], "confirmed")

        # Q235B/Q355B 角钢塔 (proj_3) -> AQ=否, AR=None
        self.assertEqual(t_rows[2]["out"]["是否含高强钢"], "否")
        self.assertIsNone(t_rows[2]["out"]["高强钢型号"])

    def test_special_grounding_leaves_aw_pending_while_normal_sets_defaults(self):
        store = ProjectTiziStore()
        store.set_sheet("杆塔明细表", [
            {
                "row_id": "NA1",
                "out": {
                    "杆塔号": "NA1", "杆塔型号": "V3-2E1Y7-Z1",
                    "水平接地体.类型": "一般接地体",
                },
                "prov": {},
            },
            {
                "row_id": "NA105",
                "out": {
                    "杆塔号": "NA105", "杆塔型号": "V3-2E1Y9-J1",
                    "水平接地体.类型": "一般接地体",
                },
                "prov": {},
            },
        ])
        ground_lib = {
            "2D-Z36": {
                "module": "2D-Z36", "models": ["2D-Z36-X2"],
                "len": [100, 140], "wt_kg": [120, 168], "wt_kg_a": [135, 185],
                "page": 1, "bbox": [0, 0, 100, 100],
            },
        }
        elec = {
            "towers": {
                "NA1": {
                    "ground_model": "2D-Z36-X2", "ground_raw": "2D-Z36-X2",
                    "ground_depth": 0.8, "rel": "elec.pdf", "page": 2, "from_ocr": False,
                },
                "NA105": {
                    "ground_unrecognized": "ECH2-ST", "ground_depth": 0.8,
                    "rel": "elec.pdf", "page": 5, "from_ocr": False,
                },
            }
        }
        apply_electrical_tower_relation(store, elec, ground_lib=ground_lib, ground_rel="ground.pdf")
        rows = store.get_sheet("杆塔明细表")["rows"]

        # NA1 常规接地命中图册 → AW:BB 标准默认
        self.assertEqual(rows[0]["out"]["水平接地体.类型"], "一般接地体")
        self.assertEqual(rows[0]["out"]["水平接地体.是否使用降阻剂"], "否")
        self.assertEqual(rows[0]["out"]["垂直接地体.类型"], "土")
        self.assertEqual(rows[0]["out"]["垂直接地体.根数"], 0)
        self.assertEqual(rows[0]["out"]["槽宽（m）"], 0.4)
        self.assertEqual(rows[0]["out"]["接地模块土方开挖量（m³）"], 0)

        # NA105 特殊接地 (ECH2-ST) → AW 撤回为 None + status="pending"
        self.assertEqual(rows[1]["out"]["接地装置.型号"], "ECH2-ST")
        self.assertIsNone(rows[1]["out"]["水平接地体.类型"])
        self.assertEqual(rows[1]["prov"]["水平接地体.类型"]["status"], "pending")

    def test_online_monitors_by_project_isolation_and_top_level_compat(self):
        basic_rows = _make_four_project_basic_rows()
        reg = LineSegmentRegistry.from_basic_and_towers(basic_rows, [])
        store = ProjectTiziStore()
        store.set_sheet("基本信息", basic_rows)
        store.set_sheet("杆塔明细表", [])

        electrical_rows = [
            {
                "row_id": "E1", "project_id": "proj_1",
                "out": {
                    "线路段名称": "线路段1（220kV主干段）·10mm冰区",
                    "材料名称": "架空输电线路图像监测装置",
                    "设计用量（不含损耗）": 4,
                },
                "prov": {"设计用量（不含损耗）": make_prov("extract", status="confirmed", machine_value=4)},
            },
            {
                "row_id": "E2", "project_id": "proj_1",
                "out": {
                    "线路段名称": "线路段1（220kV主干段）·20mm冰区",
                    "材料名称": "架空输电线路覆冰监测装置",
                    "设计用量（不含损耗）": 2,
                },
                "prov": {"设计用量（不含损耗）": make_prov("extract", status="confirmed", machine_value=2)},
            },
            {
                "row_id": "E3",
                "out": {
                    "线路段名称": "线路段2（220kV双回π接段）·15mm冰区",
                    "材料名称": "山火测装置",
                    "设计用量（不含损耗）": 3,
                },
                "prov": {"设计用量（不含损耗）": make_prov("extract", status="confirmed", machine_value=3)},
            },
            # 避雷器必须被排除
            {
                "row_id": "E4", "project_id": "proj_3",
                "out": {
                    "线路段名称": "线路段3（110kV红早线）·双回段",
                    "材料名称": "线路避雷器监测装置",
                    "设计用量（不含损耗）": 5,
                },
                "prov": {},
            },
        ]
        rep = apply_online_monitor_relation(store, electrical_rows, segment_registry=reg)
        self.assertEqual(rep["device_types"], 3)
        self.assertEqual(rep["total_qty"], 9)
        self.assertEqual(rep["projects_with_monitors"], 2)

        meta = store.get_sheet("杆塔明细表")["meta"]
        # 顶层聚合保持向后兼容
        top = meta["online_monitors"]
        self.assertEqual(top["total_device_qty"], 9)
        self.assertEqual(len(top["devices"]), 3)
        self.assertEqual(len(top["components"]), 7)
        self.assertTrue(all(c["qty"] is None for c in top["components"]))

        # 按单项工程精确隔离
        by_proj = meta["online_monitors_by_project"]
        self.assertEqual(by_proj["proj_1"]["total_device_qty"], 6)
        self.assertEqual(len(by_proj["proj_1"]["devices"]), 2)
        self.assertEqual(len(by_proj["proj_1"]["components"]), 7)

        self.assertEqual(by_proj["proj_2"]["total_device_qty"], 3)
        self.assertEqual(by_proj["proj_2"]["devices"][0]["device_type"], "架空输电线路山火监测装置")
        self.assertEqual(by_proj["proj_2"]["devices"][0]["qty"], 3)

        self.assertEqual(by_proj["proj_3"]["total_device_qty"], 0)
        self.assertEqual(by_proj["proj_3"]["devices"], [])
        self.assertEqual(by_proj["proj_4"]["total_device_qty"], 0)


if __name__ == "__main__":
    unittest.main()
