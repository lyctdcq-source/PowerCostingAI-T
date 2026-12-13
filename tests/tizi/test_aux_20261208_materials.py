# -*- coding: utf-8 -*-
"""20261208 改造单元测试：规则配置 + 《结构/电气/光缆设备材料表》（Section 5.4 #1）。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from tizi.extractors import materials as mat_ext
from tizi.extractors.materials import (
    ACCEPTED_MAT_UNITS,
    _classify_struct_row,
    _detect_header_section,
    _map_header_cols,
    build_detail_material_row,
    build_structural_rows_from_items,
    check_material_unit_weight,
    derive_struct_untaxed_price,
    extract_opgw_core_count,
    get_item_category_label,
    is_lead_in_optical_item,
    load_aux_20261208_rules,
    parse_materials_pdf,
)
from tizi.provenance import make_evidence


class _DummySegmentRegistry:
    def __init__(self):
        self.segments = [
            {
                "name": "220kV主干段",
                "project_id": "proj_1",
                "project_name": "220kV庄龙主干线",
                "prefixes": ["A", "B", "C"],
                "declared_codes": ["A", "B", "C"],
            },
            {
                "name": "110kV双回段",
                "project_id": "proj_2",
                "project_name": "110kV红早π接线",
                "prefixes": ["D"],
                "declared_codes": ["D"],
            },
        ]

    def for_subproject_index(self, idx_1based: int, hint_text: str = "") -> str:
        ht = str(hint_text or "")
        if "110kV" in ht or "D回" in ht or "红早" in ht:
            return "110kV双回段"
        if "220kV" in ht or "B、C" in ht or "庄龙" in ht:
            return "220kV主干段"
        if 1 <= idx_1based <= len(self.segments):
            return self.segments[idx_1based - 1]["name"]
        return self.segments[-1]["name"]

    def project_for_segment(self, seg_name: str):
        for s in self.segments:
            if s["name"] == seg_name:
                return s["project_id"], s["project_name"]
        return "", ""


class TestAux20261208RulesConfig(unittest.TestCase):
    def test_rules_yaml_loads_all_switches_and_yunnan_2021_tables(self):
        cfg = load_aux_20261208_rules()
        # 全部 9 项可配置开关
        self.assertIs(cfg["strings"]["elec_tower_primary"], True)
        self.assertEqual(cfg["survey"]["gravity_pillar_width_col"], "重力式.立柱宽(m)")
        self.assertEqual(cfg["foundation"]["other_steel_merge_target"], "HPB300")
        self.assertEqual(cfg["survey"]["default_fruit_stage"], "盛挂果")
        self.assertEqual(cfg["survey"]["default_nonfruit_dbh"], "中胸径")
        self.assertIs(cfg["materials"]["leave_unit_price_blank"], True)
        self.assertIsNone(cfg["survey"]["dryland_mapping"])
        self.assertIs(cfg["survey"]["fill_default_cols_explicitly"], False)

        # 云南 2021 表1.1 / 表2.1 / 表2.2 / 道路宽
        yn = cfg["yunnan_2021"]
        self.assertAlmostEqual(yn["sq_m_per_mu"], 666.67, places=2)
        self.assertEqual(yn["table_2_1_temp_mu"]["35kV"], 0.92)
        self.assertEqual(yn["table_2_1_temp_mu"]["110kV"], 1.40)
        self.assertEqual(yn["table_2_1_temp_mu"]["220kV"], 2.56)
        self.assertEqual(yn["table_2_1_temp_mu"]["500kV"], 3.13)
        self.assertEqual(yn["table_1_1_permanent_ref_mu"]["220kV"]["双回路耐张"], 0.34)
        self.assertEqual(yn["table_2_2_pulling_field_mu"]["conductor_mu_per_site"]["220kV"], 2.83)
        self.assertEqual(yn["table_2_2_pulling_field_mu"]["optical_mu_per_site"], 0.96)
        self.assertEqual(yn["new_car_road_width_m"], 3.5)

        # 10 类定额土质（含水坑）
        soils = cfg["soil_10_class_dict"]["options"]
        self.assertEqual(len(soils), 10)
        self.assertIn("水坑", soils)

        # 造价软件认可单位集保留 千米/吨/串/付/套/个/片/块
        for u in ("千米", "吨", "串", "付", "套", "个", "片", "块"):
            self.assertIn(u, ACCEPTED_MAT_UNITS)
            self.assertIn(u, cfg["materials"]["accepted_units"])


class TestAux20261208MaterialsStructural(unittest.TestCase):
    def test_gap_mat_s01_kg_to_t_and_km_to_m_conversion(self):
        reg = _DummySegmentRegistry()
        raw_items = [
            {"segment": "220kV主干段", "name": "基础护板", "spec": "Q235B", "unit": "kg", "qty": 3250, "supplier": "甲供", "sub_part": "基础本体", "remark": "", "ev": make_evidence("清册", "m.pdf", 1)},
            {"segment": "220kV主干段", "name": "基础钢筋", "spec": "HRB400", "unit": "kg", "qty": 42350, "supplier": "甲供", "sub_part": "基础本体", "remark": "", "ev": make_evidence("清册", "m.pdf", 1)},
            {"segment": "220kV主干段", "name": "护壁钢筋", "spec": "HPB300", "unit": "千克", "qty": 1800, "supplier": "乙供", "sub_part": "基础护壁", "remark": "护壁", "ev": make_evidence("清册", "m.pdf", 1)},
            {"segment": "220kV主干段", "name": "地脚螺栓", "spec": "M36", "unit": "公斤", "qty": 6500, "supplier": "甲供", "sub_part": "基础本体", "remark": "", "ev": make_evidence("清册", "m.pdf", 1)},
            {"segment": "220kV主干段", "name": "防坠落不锈钢钢绞线", "spec": "φ8", "unit": "km", "qty": 1.25, "supplier": "乙供", "sub_part": "铁塔部分", "remark": "", "ev": make_evidence("清册", "m.pdf", 1)},
            {"segment": "220kV主干段", "name": "排水沟", "spec": "浆砌石", "unit": "m", "qty": 85.0, "supplier": "乙供", "sub_part": "基础本体", "remark": "", "ev": make_evidence("清册", "m.pdf", 1)},
        ]
        srows, _, _, conv_cnt = build_structural_rows_from_items(raw_items, segment_registry=reg)
        by_tr = {r["template_row"]: r for r in srows}

        self.assertEqual(by_tr[7]["out"]["数量（不含损耗）"], 3.25)
        self.assertEqual(by_tr[8]["out"]["数量（不含损耗）"], 42.35)
        self.assertEqual(by_tr[9]["out"]["数量（不含损耗）"], 1.8)
        self.assertEqual(by_tr[10]["out"]["数量（不含损耗）"], 6.5)
        self.assertEqual(by_tr[19]["out"]["数量（不含损耗）"], 1250.0)
        self.assertEqual(conv_cnt, 5)
        self.assertIn("÷ 1000", by_tr[8]["prov"]["数量（不含损耗）"]["formula_trace"])
        self.assertIn("× 1000", by_tr[19]["prov"]["数量（不含损耗）"]["formula_trace"])

        # P1-7：R15 排水沟遇 m 单位不静默丢弃，保留原值标 pending 并提示断面换算
        self.assertEqual(by_tr[15]["out"]["数量（不含损耗）"], 85.0)
        self.assertEqual(by_tr[15]["prov"]["数量（不含损耗）"]["status"], "pending")
        self.assertIn("换算", by_tr[15]["prov"]["数量（不含损耗）"]["note"])

        # 合同单价默认留空
        self.assertIsNone(by_tr[8]["out"]["合同单价含税（元）"])
        self.assertEqual(by_tr[8]["prov"]["合同单价含税（元）"]["status"], "empty")

    def test_gap_mat_s04_fall_arrest_series1_vs_series2_and_mixed_supply_conflict(self):
        # Series 1 (钢绞线式 R19~R22)
        self.assertEqual(_classify_struct_row("防坠落不锈钢钢绞线", "φ8", "m", "铁塔"), 19)
        self.assertEqual(_classify_struct_row("防坠器", "钢绞线式", "个", "铁塔"), 20)
        self.assertEqual(_classify_struct_row("连接器", "防坠落", "个", "铁塔"), 21)
        self.assertEqual(_classify_struct_row("张紧装置", "防坠落", "套", "铁塔"), 22)

        # Series 2 (导轨式 R23~R28)
        self.assertEqual(_classify_struct_row("铝合金导轨", "导轨式防坠落", "m", "铁塔"), 23)
        self.assertEqual(_classify_struct_row("导轨防坠器", "导轨式", "个", "铁塔"), 24)
        self.assertEqual(_classify_struct_row("防坠器", "型号A", "个", "铁塔", context="导轨式防坠落"), 24)
        self.assertEqual(_classify_struct_row("转向器", "导轨式防坠落", "个", "铁塔"), 25)
        self.assertEqual(_classify_struct_row("截止器", "导轨式防坠落", "个", "铁塔"), 26)
        self.assertEqual(_classify_struct_row("导轨连接器", "导轨式", "个", "铁塔"), 27)
        self.assertEqual(_classify_struct_row("连接器", "型号B", "个", "铁塔", context="导轨式防坠落"), 27)
        self.assertEqual(_classify_struct_row("防坠落其他部件", "导轨式支架", "个", "铁塔"), 28)
        self.assertEqual(_classify_struct_row("防坠落装置", "其他部件2", "个", "铁塔"), 28)

        # 混供（甲供 + 乙供）→ 禁拼 "甲供/乙供"，取主重量供货方 + status="conflict" + candidates
        reg = _DummySegmentRegistry()
        raw_items = [
            {"segment": "220kV主干段", "name": "角钢塔", "spec": "Q420", "unit": "t", "qty": 120.0, "supplier": "甲供", "sub_part": "铁塔部分", "remark": ""},
            {"segment": "110kV双回段", "name": "角钢塔", "spec": "Q420", "unit": "t", "qty": 30.0, "supplier": "乙供", "sub_part": "铁塔部分", "remark": ""},
        ]
        srows, _, _, _ = build_structural_rows_from_items(raw_items, segment_registry=reg)
        r03 = next(r for r in srows if r["template_row"] == 3)
        self.assertEqual(r03["out"]["供货方"], "甲供")
        self.assertNotIn("/", r03["out"]["供货方"])
        self.assertEqual(r03["prov"]["供货方"]["status"], "conflict")
        self.assertTrue(r03["prov"]["供货方"].get("require_explicit_choice"))
        cands = r03["prov"]["供货方"]["conflict_candidates"]
        self.assertTrue(all(isinstance(c, dict) and "label" in c and "value" in c for c in cands))
        self.assertEqual(sorted(c["value"] for c in cands), ["乙供", "甲供"])

    def test_struct_by_project_and_unassigned_qty_conservation(self):
        reg = _DummySegmentRegistry()
        raw_items = [
            {"segment": "220kV主干段", "name": "基础钢筋", "spec": "HRB400", "unit": "kg", "qty": 25000, "supplier": "甲供", "sub_part": "基础本体", "remark": ""},
            {"segment": "110kV双回段", "name": "基础钢筋", "spec": "HRB400", "unit": "kg", "qty": 15000, "supplier": "甲供", "sub_part": "基础本体", "remark": ""},
            {"segment": "全工程汇总", "section_title": "全工程结构材料汇总表", "name": "基础钢筋", "spec": "HRB400", "unit": "t", "qty": 10.5, "supplier": "甲供", "sub_part": "基础本体", "remark": ""},
        ]
        srows, _, _, _ = build_structural_rows_from_items(raw_items, segment_registry=reg)
        r08 = next(r for r in srows if r["template_row"] == 8)
        self.assertEqual(r08["by_project"]["proj_1"]["qty"], 25.0)
        self.assertEqual(r08["by_project"]["proj_2"]["qty"], 15.0)
        self.assertEqual(r08["unassigned_qty"], 10.5)
        self.assertAlmostEqual(
            sum(v["qty"] for v in r08["by_project"].values()) + r08["unassigned_qty"],
            r08["out"]["数量（不含损耗）"],
            places=3,
        )

    def test_no_grade_tower_steel_reverse_lookup_from_tower_aq_column(self):
        reg = _DummySegmentRegistry()
        raw_items = [
            # 无牌号角钢塔（proj_1）+ 无牌号钢管杆（proj_2）
            {"segment": "220kV主干段", "name": "角钢塔", "spec": "热镀锌", "unit": "t", "qty": 180.5, "supplier": "甲供", "sub_part": "铁塔部分", "remark": ""},
            {"segment": "110kV双回段", "name": "钢管杆", "spec": "综合", "unit": "t", "qty": 65.2, "supplier": "甲供", "sub_part": "铁塔部分", "remark": ""},
        ]
        # 1) 不传 tower_rows 保持向后兼容：暂归 R03 / R05 且标 pending
        srows_no_tw, _, _, _ = build_structural_rows_from_items(raw_items, segment_registry=reg)
        by_no_tw = {r["template_row"]: r for r in srows_no_tw}
        self.assertEqual(by_no_tw[3]["out"]["数量（不含损耗）"], 180.5)
        self.assertEqual(by_no_tw[3]["prov"]["数量（不含损耗）"]["status"], "pending")
        self.assertIsNone(by_no_tw[4]["out"]["数量（不含损耗）"])
        self.assertEqual(by_no_tw[5]["out"]["数量（不含损耗）"], 65.2)
        self.assertIsNone(by_no_tw[6]["out"]["数量（不含损耗）"])

        # 2) 传入 tower_rows：proj_1 角钢塔 AQ="否" → 精准归入 R04；proj_2 钢管杆 AQ="否" → 精准归入 R06
        tower_rows_no_hs = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "杆塔类型": "角钢塔", "杆塔型号": "2E1-Z1", "是否含高强钢": "否"}},
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "杆塔类型": "角钢塔", "杆塔型号": "2E1-J1", "是否含高强钢": "否"}},
            {"project_id": "proj_2", "out": {"线路段名称": "110kV双回段", "杆塔类型": "钢管杆", "杆塔型号": "1B2-GFJ1", "是否含高强钢": "否"}},
        ]
        srows_aq_no, _, _, _ = build_structural_rows_from_items(
            raw_items, segment_registry=reg, tower_rows=tower_rows_no_hs,
        )
        by_aq_no = {r["template_row"]: r for r in srows_aq_no}
        self.assertIsNone(by_aq_no[3]["out"]["数量（不含损耗）"])
        self.assertEqual(by_aq_no[4]["out"]["数量（不含损耗）"], 180.5)
        self.assertEqual(by_aq_no[4]["prov"]["数量（不含损耗）"]["status"], "confirmed")
        self.assertIn("AQ列", by_aq_no[4]["prov"]["数量（不含损耗）"]["note"])
        self.assertIn("AQ列", by_aq_no[4]["prov"]["数量（不含损耗）"]["formula_trace"])
        self.assertTrue(by_aq_no[4]["prov"]["数量（不含损耗）"].get("tower_aq_basis"))

        self.assertIsNone(by_aq_no[5]["out"]["数量（不含损耗）"])
        self.assertEqual(by_aq_no[6]["out"]["数量（不含损耗）"], 65.2)
        self.assertEqual(by_aq_no[6]["prov"]["数量（不含损耗）"]["status"], "confirmed")
        self.assertIn("AQ列", by_aq_no[6]["prov"]["数量（不含损耗）"]["note"])

        # 3) 分工程分塔型隔离：proj_1 角钢塔 AQ="是"(Q420) → R03，proj_2 钢管杆 AQ="否" → R06
        tower_rows_split = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "杆塔类型": "角钢塔", "杆塔型号": "2E1-Z1", "是否含高强钢": "是", "高强钢型号": "Q420"}},
            {"project_id": "proj_2", "out": {"线路段名称": "110kV双回段", "杆塔类型": "钢管杆", "杆塔型号": "1B2-GFJ1", "是否含高强钢": "否"}},
        ]
        srows_split, _, _, _ = build_structural_rows_from_items(
            raw_items, segment_registry=reg, tower_rows=tower_rows_split,
        )
        by_split = {r["template_row"]: r for r in srows_split}
        self.assertEqual(by_split[3]["out"]["数量（不含损耗）"], 180.5)
        self.assertEqual(by_split[3]["prov"]["数量（不含损耗）"]["status"], "confirmed")
        self.assertIn("Q420", by_split[3]["prov"]["数量（不含损耗）"]["note"])
        self.assertIsNone(by_split[4]["out"]["数量（不含损耗）"])
        self.assertEqual(by_split[6]["out"]["数量（不含损耗）"], 65.2)
        self.assertIsNone(by_split[5]["out"]["数量（不含损耗）"])

    def test_derive_struct_untaxed_price_by_material_tax_rates(self):
        # 钢材/塔材/钢筋/地脚螺栓/防坠落 R03..R10, R19..R28 默认 13%
        for tr, price, expected in (
            (3, 11300.0, 10000.0),
            (4, 9040.0, 8000.0),
            (8, 5650.0, 5000.0),
            (10, 6780.0, 6000.0),
            (19, 113.0, 100.0),
            (28, 226.0, 200.0),
        ):
            untaxed, rate, trace = derive_struct_untaxed_price(tr, price)
            self.assertEqual(untaxed, expected)
            self.assertEqual(rate, 0.13)
            self.assertIn("13%", trace)

        # 商品砼/护坡/挡土墙/防撞墙 R11..R18 默认 3%
        for tr, price, expected in (
            (11, 515.0, 500.0),
            ("R12", 412.0, 400.0),
            (16, 309.0, 300.0),
            (18, 618.0, 600.0),
        ):
            untaxed, rate, trace = derive_struct_untaxed_price(tr, price)
            self.assertEqual(untaxed, expected)
            self.assertEqual(rate, 0.03)
            self.assertIn("3%", trace)

        # 自定义配置优先
        custom_cfg = {"materials": {"tax_rates": {"concrete": 0.09, "steel_tower": 0.11}}}
        u_c, r_c, tr_c = derive_struct_untaxed_price(11, 545.0, rules_cfg=custom_cfg)
        self.assertEqual(u_c, 500.0)
        self.assertEqual(r_c, 0.09)
        self.assertIn("9%", tr_c)
        u_s, r_s, _ = derive_struct_untaxed_price(3, 11100.0, rules_cfg=custom_cfg)
        self.assertEqual(u_s, 10000.0)
        self.assertEqual(r_s, 0.11)

        # 非法输入返回 (None, None, "")
        self.assertEqual(derive_struct_untaxed_price(3, None), (None, None, ""))
        self.assertEqual(derive_struct_untaxed_price(3, -100), (None, None, ""))
        self.assertEqual(derive_struct_untaxed_price("BAD", 100), (None, None, ""))


class TestAux20261208MaterialsElectricalAndOptical(unittest.TestCase):
    def test_header_routing_does_not_misroute_optical_with_unit_weight(self):
        # 含「单重/单位重」列的光缆表头必须保持 optical
        self.assertEqual(
            _detect_header_section(["序号", "设备名称", "规格型号", "单位", "设计用量", "单重(kg/km)", "总重(t)"], ""),
            "optical",
        )
        self.assertEqual(
            _detect_header_section(["序号", "材料名称", "规格型号", "单位", "设计用量", "单位重", "总重"], "optical"),
            "optical",
        )
        # 备品/备品备件、施工损耗/整盘裕度、单重(t) 表头识别
        cells = [
            {"text": "序号", "x0": 0, "x1": 20},
            {"text": "材料名称", "x0": 20, "x1": 100},
            {"text": "规格型号", "x0": 100, "x1": 180},
            {"text": "单位", "x0": 180, "x1": 210},
            {"text": "设计数量", "x0": 210, "x1": 260},
            {"text": "整盘裕度", "x0": 260, "x1": 310},
            {"text": "备品备件", "x0": 310, "x1": 360},
            {"text": "单重(kg/km)", "x0": 360, "x1": 420},
            {"text": "总重(t)", "x0": 420, "x1": 470},
        ]
        cdefs = _map_header_cols(cells)
        roles = [c["role"] for c in cdefs]
        self.assertIn("qty_design", roles)
        self.assertIn("qty_loss", roles)
        self.assertIn("qty_spare", roles)
        self.assertTrue(cdefs[7]["unit_wt_per_km"])
        self.assertIs(cdefs[8]["total_wt_in_tonnes"], True)

    def test_dimensional_unit_weight_self_check_and_detail_row_rules(self):
        # 1) 线材量纲自校通过：10 km × 1349 kg/km ÷ 1000 = 13.49 t vs 13.5 t (0.07%)
        chk_ok = check_material_unit_weight("钢芯铝绞线", "JL/G1A-400/35", 10.0, "千米", 1349.0, 13.5)
        self.assertTrue(chk_ok["checked"])
        self.assertTrue(chk_ok["ok"])
        self.assertEqual(chk_ok["mode"], "wire_km_t")

        # 2) 线材量纲自校失败 → 设计用量和单重均降级 pending
        row_bad = build_detail_material_row(
            section="electrical", row_seq=1, segment="220kV主干段",
            name="钢芯铝绞线", spec="JL/G1A-400/35", unit_raw="千米",
            qty_design=10.0, qty_loss=0.15, qty_spare=None,
            unit_wt=1349.0, total_wt=20.0, supplier="甲供",
            total_wt_in_tonnes=True,
        )
        self.assertEqual(row_bad["out"]["单位"], "千米")
        self.assertEqual(row_bad["prov"]["单位"]["status"], "confirmed")
        self.assertEqual(row_bad["prov"]["设计用量（不含损耗）"]["status"], "pending")
        self.assertEqual(row_bad["prov"]["单重（kg）"]["status"], "pending")
        self.assertIsNone(row_bad["out"]["试验或备用量"])  # 施工损耗严禁写入试验/备用量

        # 3) 计件类自校通过：100 串 × 25.5 kg = 2550 kg
        chk_p = check_material_unit_weight("悬垂绝缘子串", "2X-07P", 100, "串", 25.5, 2550)
        self.assertTrue(chk_p["checked"] and chk_p["ok"])

        # 4) ADSS / 导引光缆 m → km 换算 + 备品保留 + 整盘裕度剥离
        row_adss = build_detail_material_row(
            section="optical", row_seq=1, segment="220kV主干段",
            name="ADSS光缆", spec="ADSS-24B1", unit_raw="米",
            qty_design=3500, qty_loss=180, qty_spare=200,
            unit_wt=220, total_wt=0.77, supplier="甲供",
            unit_wt_per_km=True, total_wt_in_tonnes=True,
        )
        self.assertEqual(row_adss["out"]["单位"], "km")
        self.assertEqual(row_adss["out"]["设计用量（不含损耗）"], 3.5)
        self.assertEqual(row_adss["out"]["试验或备用量"], 0.2)
        self.assertEqual(row_adss["prov"]["设计用量（不含损耗）"]["status"], "confirmed")
        self.assertEqual(row_adss["item_category"], "adss")

        row_lead = build_detail_material_row(
            section="optical", row_seq=2, segment="220kV主干段",
            name="导引光缆", spec="GYTA53-24B1", unit_raw="m",
            qty_design=1200, supplier="甲供",
        )
        self.assertEqual(row_lead["out"]["单位"], "km")
        self.assertEqual(row_lead["out"]["设计用量（不含损耗）"], 1.2)
        self.assertEqual(row_lead["item_category"], "lead_in")

        # 5) qty_final 兜底必须标 pending；合法单位「付」保持 confirmed，异形单位「箱」标 pending
        row_fb = build_detail_material_row(
            section="electrical", row_seq=2, segment="220kV主干段",
            name="防振锤", spec="FRY-4/6", unit_raw="付",
            qty_design=None, qty_final=180, supplier="甲供",
        )
        self.assertEqual(row_fb["out"]["单位"], "付")
        self.assertEqual(row_fb["prov"]["单位"]["status"], "confirmed")
        self.assertEqual(row_fb["prov"]["设计用量（不含损耗）"]["status"], "pending")

        row_weird_u = build_detail_material_row(
            section="electrical", row_seq=3, segment="220kV主干段",
            name="附件包", spec="X-1", unit_raw="箱",
            qty_design=5, supplier="乙供",
        )
        self.assertEqual(row_weird_u["prov"]["单位"]["status"], "pending")

    def test_fsm_pagination_continuation_and_independent_opt_sub_idx(self):
        """验证：电气续表不递增段号、先全电气后全光缆时独立 opt_sub_idx 精准绑定第 1 段、带单重列光缆表不误分电气。"""
        reg = _DummySegmentRegistry()

        def _row_cells(vals):
            xs = [0, 30, 120, 210, 250, 310, 370, 430, 490, 550]
            cells = []
            for i, v in enumerate(vals):
                cells.append({"text": str(v), "x0": xs[i], "x1": xs[i + 1], "bbox": [xs[i], 100, xs[i + 1], 115]})
            return {"kind": "row", "texts": [str(v) for v in vals], "cells": cells, "bbox": [0, 100, 550, 115]}

        fake_doc = {
            "pages": [
                {"text": "220kV庄龙主干线 电气材料表", "words": []},
                {"text": "电气材料表（续）", "words": []},
                {"text": "110kV红早π接线 电气材料表", "words": []},
                {"text": "光缆材料表", "words": []},
            ],
        }
        hdr = _row_cells(["序号", "材料名称", "规格型号", "单位", "设计数量", "施工损耗", "备品备件", "单重", "总重"])
        grids = [
            {
                "pre_lines": ["工程名：220kV庄龙主干线 电气材料表"],
                "rows": [
                    hdr,
                    _row_cells(["1", "钢芯铝绞线", "JL/G1A-400/35", "千米", "30", "0.45", "", "1349", "40.47"]),
                    _row_cells(["2", "光缆接头盒", "JTH-24", "套", "4", "", "1", "8", "32"]),
                ],
                "post_lines": [],
            },
            {
                "pre_lines": ["电气材料表（续）"],
                "rows": [
                    hdr,
                    _row_cells(["3", "防振锤", "FRY-4/6", "套", "100", "", "4", "4.5", "450"]),
                ],
                "post_lines": [],
            },
            {
                "pre_lines": ["工程名：110kV红早π接线 电气材料表"],
                "rows": [
                    hdr,
                    _row_cells(["1", "钢芯铝绞线", "JL/G1A-240/30", "千米", "12", "0.2", "", "922", "11.06"]),
                ],
                "post_lines": [],
            },
            {
                "pre_lines": ["光缆材料表"],
                "rows": [
                    hdr,
                    _row_cells(["1", "24芯OPGW光缆", "OPGW-24B1-100", "千米", "10.5", "0.2", "0.5", "480", "5.04"]),
                ],
                "post_lines": [],
            },
        ]

        with patch.object(mat_ext.cache, "get_doc_features", return_value=fake_doc), \
             patch.object(mat_ext.GridCellExtractor, "extract_page", side_effect=lambda _p, pi, cache_dir=None: grids[pi]):
            res = parse_materials_pdf("dummy.pdf", rel_path="materials.pdf", segment_registry=reg)

        # 电气表：P1 导线 + P2 续表防振锤均在 220kV主干段；P3 导线在 110kV双回段
        elec_segs = [(r["out"]["材料名称"], r["out"]["线路段名称"], r["out"]["试验或备用量"]) for r in res["electrical_rows"]]
        self.assertEqual(
            elec_segs,
            [
                ("钢芯铝绞线", "220kV主干段", None),
                ("防振锤", "220kV主干段", 4),
                ("钢芯铝绞线", "110kV双回段", None),
            ],
        )
        # 光缆表：含从 P1 二次分流的光缆接头盒 + P4 带单重列的 OPGW（按独立 opt_sub_idx=1 绑定 220kV主干段！）
        opt_info = [(r["out"]["材料名称"], r["out"]["线路段名称"], r["out"]["试验或备用量"]) for r in res["optical_rows"]]
        self.assertIn(("光缆接头盒", "220kV主干段", 1), opt_info)
        self.assertIn(("24芯OPGW光缆", "220kV主干段", 0.5), opt_info)
        self.assertEqual(res["optical_meta"]["opgw_km_by_project"]["proj_1"], 10.5)

        # 确认每行均产出 item_category / item_category_label / unit_wt_check
        for r in res["electrical_rows"] + res["optical_rows"]:
            self.assertIn("item_category", r)
            self.assertIn("item_category_label", r)
            self.assertIn(r["item_category_label"], ("导地线", "绝缘子", "金具", "防振锤", "接地", "光缆", "其他"))
            self.assertIsInstance(r.get("unit_wt_check"), dict)
            self.assertIn("checked", r["unit_wt_check"])
            self.assertIn("ok", r["unit_wt_check"])

    def test_opgw_core_count_lead_in_optical_and_item_category_labels(self):
        # 1) OPGW 芯数精准提取（规避截面积 100/120 与电压 220kV 干扰）
        self.assertEqual(extract_opgw_core_count("OPGW-24B1-100"), 24)
        self.assertEqual(extract_opgw_core_count("OPGW-48B1"), 48)
        self.assertEqual(extract_opgw_core_count("OPGW-24B1.3-120"), 24)
        self.assertEqual(extract_opgw_core_count("OPGW-36B1+12B4-120"), 48)
        self.assertEqual(extract_opgw_core_count("24芯OPGW光缆"), 24)
        self.assertEqual(extract_opgw_core_count("OPGW-2S1/24B1-100"), 24)
        self.assertEqual(extract_opgw_core_count("OPGW-24-100"), 24)
        self.assertIsNone(extract_opgw_core_count("220kV OPGW-100"))
        self.assertIsNone(extract_opgw_core_count("OPGW-120"))
        self.assertIsNone(extract_opgw_core_count("110kV线路 JLB40-100"))
        self.assertIsNone(extract_opgw_core_count(""))

        # 2) 导引光缆/进站光缆/普通非金属光缆识别（排除附件及 OPGW/ADSS 主缆）
        self.assertTrue(is_lead_in_optical_item("导引光缆", "GYFTY-24B1"))
        self.assertTrue(is_lead_in_optical_item("进站光缆", "GYTA53-24B1"))
        self.assertTrue(is_lead_in_optical_item("普通非金属光缆", "24芯"))
        self.assertTrue(is_lead_in_optical_item("非金属阻燃光缆", "GYFTZY-48B1"))
        self.assertFalse(is_lead_in_optical_item("OPGW光缆", "OPGW-24B1-100"))
        self.assertFalse(is_lead_in_optical_item("ADSS光缆", "ADSS-24B1-100"))
        self.assertFalse(is_lead_in_optical_item("导引光缆接头盒", "JTH-24"))
        self.assertFalse(is_lead_in_optical_item("光缆防振锤", "FRY-2"))
        self.assertFalse(is_lead_in_optical_item("光缆引下线夹", "YX-1"))
        self.assertFalse(is_lead_in_optical_item("进站光缆余缆架", "YLJ-1"))
        self.assertFalse(is_lead_in_optical_item("光缆耐张金具", "OPGW-N"))

        # 3) item_category 与 item_category_label 规范输出
        self.assertEqual(get_item_category_label("wire"), "导地线")
        self.assertEqual(get_item_category_label("insulator"), "绝缘子")
        self.assertEqual(get_item_category_label("fitting"), "金具")
        self.assertEqual(get_item_category_label("damper"), "防振锤")
        self.assertEqual(get_item_category_label("grounding"), "接地")
        self.assertEqual(get_item_category_label("opgw"), "光缆")
        self.assertEqual(get_item_category_label("lead_in"), "光缆")
        self.assertEqual(get_item_category_label("other"), "其他")

        row_nonmetal = build_detail_material_row(
            section="optical", row_seq=10, segment="220kV主干段",
            name="非金属阻燃光缆", spec="GYFTZY-24B1", unit_raw="m",
            qty_design=800, supplier="甲供",
        )
        self.assertEqual(row_nonmetal["item_category"], "lead_in")
        self.assertEqual(row_nonmetal["item_category_label"], "光缆")
        self.assertEqual(row_nonmetal["out"]["单位"], "km")
        self.assertEqual(row_nonmetal["out"]["设计用量（不含损耗）"], 0.8)

    def test_parse_materials_pdf_passes_tower_rows_for_aq_reverse_lookup(self):
        reg = _DummySegmentRegistry()

        def _row_cells(vals):
            xs = [0, 30, 120, 210, 250, 310, 370]
            cells = [
                {"text": str(v), "x0": xs[i], "x1": xs[i + 1], "bbox": [xs[i], 100, xs[i + 1], 115]}
                for i, v in enumerate(vals)
            ]
            return {"kind": "row", "texts": [str(v) for v in vals], "cells": cells, "bbox": [0, 100, 370, 115]}

        fake_doc = {"pages": [{"text": "220kV庄龙主干线 结构材料表", "words": []}]}
        hdr = _row_cells(["序号", "材料名称", "材料规格或型号", "单位", "数量", "物资类别"])
        grids = [{
            "pre_lines": ["工程名：220kV庄龙主干线 结构材料表", "（一）铁塔部分"],
            "rows": [
                hdr,
                _row_cells(["1", "角钢塔", "热镀锌", "t", "95.5", "甲供"]),
            ],
            "post_lines": [],
        }]
        tower_rows = [
            {"project_id": "proj_1", "out": {"线路段名称": "220kV主干段", "杆塔类型": "角钢塔", "杆塔型号": "2E1-Z1", "是否含高强钢": "否"}},
        ]
        with patch.object(mat_ext.cache, "get_doc_features", return_value=fake_doc), \
             patch.object(mat_ext.GridCellExtractor, "extract_page", side_effect=lambda _p, pi, cache_dir=None: grids[pi]):
            res = parse_materials_pdf("dummy.pdf", rel_path="m.pdf", segment_registry=reg, tower_rows=tower_rows)

        by_tr = {r["template_row"]: r for r in res["structural_rows"]}
        self.assertIsNone(by_tr[3]["out"]["数量（不含损耗）"])
        self.assertEqual(by_tr[4]["out"]["数量（不含损耗）"], 95.5)
        self.assertEqual(by_tr[4]["prov"]["数量（不含损耗）"]["status"], "confirmed")
        self.assertIn("AQ列", by_tr[4]["prov"]["数量（不含损耗）"]["note"])

    def test_p0_wrapped_numbers_wire_unit_wt_scale_dismantle_fsm_and_sawtooth_high_value(self):
        # P0-6：窄列纯数字折行防截断
        self.assertEqual(mat_ext._to_num("48.50 9"), 48.509)
        self.assertEqual(mat_ext._to_num("20.39\n5"), 20.395)
        # 整数多段（数量 + 损耗/裕度）严禁合并，保持取首段
        self.assertEqual(mat_ext._to_num("336 5"), 336)
        self.assertEqual(mat_ext._to_num("74 1"), 74)
        self.assertEqual(mat_ext._to_num("703\n714"), 703)
        self.assertEqual(mat_ext._to_num("144 145"), 144)

        # P2-3：保留「基」单位不再强转「个」且在认可单位集内
        self.assertEqual(mat_ext._std_unit("基"), "基")
        self.assertIn("基", ACCEPTED_MAT_UNITS)
        row_ji = build_detail_material_row(
            section="electrical", row_seq=1, segment="220kV主干段",
            name="航空障碍灯", spec="H-1", unit_raw="基",
            qty_design=4, supplier="甲供",
        )
        self.assertEqual(row_ji["out"]["单位"], "基")
        self.assertEqual(row_ji["prov"]["单位"]["status"], "confirmed")

        # P0-4：导地线 m→km 同步单重 ×1000，且单重自校优先使用含损耗 qty_final
        row_wire = build_detail_material_row(
            section="electrical", row_seq=2, segment="220kV主干段",
            name="铝包钢芯铝绞线", spec="JL/LB20A-500/45", unit_raw="米",
            qty_design=310073, qty_loss=3101, qty_final=313174,
            unit_wt=1.6355, total_wt=512196.0, supplier="甲供",
            unit_wt_per_km=False, total_wt_in_tonnes=False,
        )
        self.assertEqual(row_wire["out"]["单位"], "km")
        self.assertEqual(row_wire["out"]["设计用量（不含损耗）"], 310.073)
        self.assertAlmostEqual(row_wire["out"]["单重（kg）"], 1635.5, places=2)
        self.assertTrue(row_wire["unit_wt_check"]["checked"])
        self.assertTrue(row_wire["unit_wt_check"]["ok"])
        self.assertEqual(row_wire["prov"]["单重（kg）"]["status"], "confirmed")

        # P0-4：计件含损耗 qty_final 自校不误报
        chk_piece = check_material_unit_weight(
            "镀锌扁钢", "-40×4", 100, "米", 1.25, 131.25,
            qty_final=105, total_wt_in_tonnes=False,
        )
        self.assertTrue(chk_piece["checked"] and chk_piece["ok"])

        # P0-5 + P1-7：拆除明细拦截隔离 + 锯齿砼分账 + 高价值未映射项收集
        reg = _DummySegmentRegistry()

        def _row_cells(vals):
            xs = [0, 30, 120, 210, 250, 310, 370, 430, 490, 550]
            cells = [
                {"text": str(v), "x0": xs[i], "x1": xs[i + 1], "bbox": [xs[i], 100, xs[i + 1], 115]}
                for i, v in enumerate(vals)
            ]
            return {"kind": "row", "texts": [str(v) for v in vals], "cells": cells, "bbox": [0, 100, 550, 115]}

        fake_doc = {
            "pages": [
                {"text": "220kV庄龙主干线 结构材料表", "words": []},
                {"text": "续表：拆除明细 工程名:110kV红早线", "words": []},
            ],
        }
        grids = [
            {
                "pre_lines": ["工程名：220kV庄龙主干线 结构材料表", "（二）基础部分"],
                "rows": [
                    _row_cells(["序号", "材料名称", "材料规格或型号", "单位", "数量", "物资类别", "备注"]),
                    _row_cells(["1", "混凝土", "C25", "立方米", "1000.0", "乙供", "基础本体"]),
                    _row_cells(["2", "混凝土", "C25", "立方米", "260.223", "乙供", "锯齿部分"]),
                    _row_cells(["3", "排水沟", "M10", "米", "60.0", "乙供", ""]),
                    _row_cells(["4", "钢护筒", "Q355-12", "吨", "69.061", "乙供", ""]),
                    _row_cells(["5", "桩身完整性检测", "低应变法", "根", "460", "乙供", ""]),
                    _row_cells(["6", "永久拉线", "GJ-120", "根", "10", "乙供", ""]),
                ],
                "post_lines": [],
            },
            {
                "pre_lines": [],
                "rows": [
                    _row_cells(["续表：拆除明细", "工程名:110kV红早线"]),
                    _row_cells(["序号", "材料名称", "规格或图号", "单位", "拆除数量", "拆除重量（kg）", "损耗（kg）", "最终回收量(kg)", "备注"]),
                    _row_cells(["1", "导线", "LGJ-240/30", "km", "7.32", "6749", "674.9", "6074.1", "拆除"]),
                    {"kind": "banner", "text": "续表：拆除明细工程名:110kV雄大线", "bbox": [0, 200, 550, 215]},
                    _row_cells(["1", "光缆", "OPGW-24B1-80", "km", "0.231", "95", "9.5", "85.9", "拆除"]),
                ],
                "post_lines": [],
            },
        ]
        with patch.object(mat_ext.cache, "get_doc_features", return_value=fake_doc), \
             patch.object(mat_ext.GridCellExtractor, "extract_page", side_effect=lambda _p, pi, cache_dir=None: grids[pi]):
            res = parse_materials_pdf("dummy.pdf", rel_path="m.pdf", segment_registry=reg)

        # 拆除项完全不污染新建电气/光缆表，按 工程名 准确隔离
        self.assertEqual(len(res["electrical_rows"]), 0)
        self.assertEqual(len(res["optical_rows"]), 0)
        self.assertEqual(len(res["dismantled_items"]), 2)
        self.assertEqual(
            [(d["project_name"], d["name"]) for d in res["dismantled_items"]],
            [("110kV红早线", "导线"), ("110kV雄大线", "光缆")],
        )

        # 锯齿砼独立记录，不混入 R11
        by_tr2 = {r["template_row"]: r for r in res["structural_rows"]}
        self.assertEqual(by_tr2[11]["out"]["数量（不含损耗）"], 1000.0)
        self.assertEqual(res["benchmarks"]["sawtooth_m3"], 260.223)
        self.assertTrue(res["benchmarks"]["sawtooth_excluded_from_r11"])
        self.assertEqual(res["per_project_struct_bench"]["proj_1"]["sawtooth_m3"], 260.223)
        self.assertEqual(by_tr2[15]["out"]["数量（不含损耗）"], 60.0)
        self.assertEqual(by_tr2[15]["prov"]["数量（不含损耗）"]["status"], "pending")
        hv_cats = {x["category"] for x in res["benchmarks"]["unmapped_high_value"]}
        self.assertEqual(hv_cats, {"steel_casing", "pile_testing", "permanent_guy"})


if __name__ == "__main__":
    unittest.main()
