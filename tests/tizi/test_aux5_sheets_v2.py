# -*- coding: utf-8 -*-
"""5 张辅助提资表（串型汇总表 / 勘测信息一览表 / 结构设备材料表 / 电气设备材料表 / 光缆设备材料表）
1:1 院标母版 Schema、默认列常显、单工程稳定排序、全量 project_stats、增行/粘贴/批量签认与零盲克隆/#REF!清理导出单元测试。
"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

import openpyxl

from tizi.api.routes import dispatch_harness_post
from tizi.job import TiziJob
from tizi.provenance import make_prov
from tizi.store import SHEET_SCHEMAS, ProjectTiziStore
from tizi.template_writer import (
    DEFAULT_TEMPLATE_PATH,
    FORBIDDEN_PROTO_DEFAULT_COLS,
    export_single_workbook,
)


def _excel_resolved_cell(ws, r: int, c: int):
    v = ws.cell(r, c).value
    if v is not None:
        return v
    for m in ws.merged_cells.ranges:
        if m.min_row <= r <= m.max_row and m.min_col <= c <= m.max_col:
            return ws.cell(m.min_row, m.min_col).value
    return None


def _build_multi_project_aux5_job(tmp_dir: str) -> TiziJob:
    store = ProjectTiziStore()
    store.set_sheet("基本信息", [
        {
            "row_id": "B1",
            "project_id": "proj_1",
            "sub_project_idx": 1,
            "out": {
                "单项工程名称": "220kV庄龙主干线",
                "电压等级": "220kV",
                "设计阶段": "施工图预算",
                "线路段名称": "线路段1·10mm冰区",
                "回路类型": "单回路",
                "线路亘长（km）": 10.0,
            },
            "prov": {},
        },
        {
            "row_id": "B2",
            "project_id": "proj_1",
            "sub_project_idx": 1,
            "out": {
                "单项工程名称": "220kV庄龙主干线",
                "电压等级": "220kV",
                "设计阶段": "施工图预算",
                "线路段名称": "线路段1·15mm冰区",
                "回路类型": "单回路",
                "线路亘长（km）": 5.0,
            },
            "prov": {},
        },
        {
            "row_id": "B3",
            "project_id": "proj_2",
            "sub_project_idx": 2,
            "out": {
                "单项工程名称": "110kV红早π接线",
                "电压等级": "110kV",
                "设计阶段": "施工图预算",
                "线路段名称": "线路段2·双回段",
                "回路类型": "双回路",
                "线路亘长（km）": 4.2,
            },
            "prov": {},
        },
    ])

    store.set_sheet("杆塔明细表", [
        {
            "row_id": "T1",
            "out": {"线路段名称": "线路段1·10mm冰区", "杆塔号": "NA1", "杆塔型号": "2E1-Z1", "基数": 1, "杆塔类型": "角钢塔"},
            "prov": {"杆塔号": make_prov("extract", status="confirmed", machine_value="NA1")},
        },
        {
            "row_id": "T2",
            "out": {"线路段名称": "线路段1·15mm冰区", "杆塔号": "NA2", "杆塔型号": "2E1-J1", "基数": 1, "杆塔类型": "角钢塔"},
            "prov": {"杆塔号": make_prov("extract", status="confirmed", machine_value="NA2")},
        },
        {
            "row_id": "T3",
            "out": {"线路段名称": "线路段2·双回段", "杆塔号": "NE1", "杆塔型号": "1B2-GFJ", "基数": 1, "杆塔类型": "钢管杆"},
            "prov": {"杆塔号": make_prov("extract", status="confirmed", machine_value="NE1")},
        },
    ])

    # 故意打乱串型/勘测/电气/光缆行顺序（proj_2 在前、proj_1 在后），验证稳定排序对齐
    store.set_sheet("串型汇总表", [
        {
            "row_id": "STR_P2",
            "out": {
                "线路段名称": "线路段2·双回段",
                "导线悬垂串.型号": "X2",
                "导线悬垂串.类型": "I型双联串",
                "导线悬垂串.串数": 12,
                "导线耐张串.型号": "N2",
                "导线耐张串.数量(组)": 6,
                "导线跳线串.型号": "T2",
                "导线跳线串.类型": "I型单联串",
                "导线跳线串.串数": 4,
                "防振锤.型号": "FR-2",
                "防振锤.类型": "导线",
                "防振锤.数量（个）": 48,
            },
            "prov": {
                "导线悬垂串.串数": make_prov("extract", status="pending", machine_value=12),
            },
        },
        {
            "row_id": "STR_P1_A",
            "out": {
                "线路段名称": "线路段1·10mm冰区",
                "导线悬垂串.型号": "X1A",
                "导线悬垂串.类型": "I型单联串",
                "导线悬垂串.串数": 20,
                "导线耐张串.型号": "N1A",
                "导线耐张串.数量(组)": 10,
                "导线跳线串.型号": "T1A",
                "导线跳线串.类型": "I型单联串",
                "导线跳线串.串数": 8,
                "防振锤.型号": "FR-1",
                "防振锤.类型": "导线",
                "防振锤.数量（个）": 80,
                "导线耐张串.探伤型式": "每基双侧探伤",
            },
            "prov": {
                "导线悬垂串.串数": make_prov("extract", status="confirmed", machine_value=20),
                "导线耐张串.数量(组)": {**make_prov("extract", status="conflict", machine_value=10), "require_explicit_choice": True},
            },
        },
        {
            "row_id": "STR_P1_B",
            "out": {
                "线路段名称": "线路段1·15mm冰区",
                "导线悬垂串.型号": "X1B",
                "导线悬垂串.类型": "V型双联串",
                "导线悬垂串.串数": 15,
                "导线耐张串.型号": "N1B",
                "导线耐张串.数量(组)": 5,
                "导线跳线串.型号": "T1B",
                "导线跳线串.类型": "I型单联串",
                "导线跳线串.串数": 6,
                "防振锤.型号": "FR-1B",
                "防振锤.类型": "避雷线",
                "防振锤.数量（个）": 30,
            },
            "prov": {
                "导线悬垂串.串数": make_prov("extract", status="pending", machine_value=15),
            },
        },
    ])

    # 勘测信息一览表：含一塔两层土质（NA1 L1 / L2），且打乱塔序（NE1 -> NA2 -> NA1）
    store.set_sheet("勘测信息一览表", [
        {
            "row_id": "SV_NE1",
            "out": {"杆塔号": "NE1", "基础土质.土质类型": "普通土", "基础土质.比例（%）": 100, "塔基位土地性质": "园地"},
            "prov": {"基础土质.土质类型": make_prov("extract", status="pending", machine_value="普通土")},
        },
        {
            "row_id": "SV_NA2",
            "out": {"杆塔号": "NA2", "基础土质.土质类型": "松砂石", "基础土质.比例（%）": 100, "湿陷性黄土": "否"},
            "prov": {"基础土质.土质类型": make_prov("extract", status="confirmed", machine_value="松砂石")},
        },
        {
            "row_id": "SV_NA1_L1",
            "out": {"杆塔号": "NA1", "基础土质.土质类型": "坚土", "基础土质.比例（%）": 60, "塔基位土地性质": "林地"},
            "prov": {"基础土质.土质类型": make_prov("extract", status="confirmed", machine_value="坚土")},
        },
        {
            "row_id": "SV_NA1_L2",
            "out": {"杆塔号": "NA1", "基础土质.土质类型": "岩石(爆破)", "基础土质.比例（%）": 40},
            "prov": {"基础土质.土质类型": {**make_prov("extract", status="conflict", machine_value="岩石(爆破)"), "require_explicit_choice": True}},
        },
    ])

    store.set_sheet("结构设备材料表", [
        {
            "row_id": "ST_3",
            "template_row": 3,
            "out": {
                "材料名称": "杆塔",
                "规格": "角钢（含高强钢）",
                "单位": "t",
                "数量（不含损耗）": 120.5,
                "供货方": "甲供",
            },
            "prov": {
                "数量（不含损耗）": make_prov("extract", status="pending", machine_value=120.5),
            },
        },
        {
            "row_id": "ST_4",
            "template_row": 4,
            "out": {
                "材料名称": "杆塔",
                "规格": "角钢（不含高强钢）",
                "单位": "t",
                "数量（不含损耗）": 85.0,
                "供货方": "乙供",
            },
            "prov": {
                "数量（不含损耗）": {**make_prov("extract", status="conflict", machine_value=85.0), "require_explicit_choice": True},
            },
        },
    ])

    store.set_sheet("电气设备材料表", [
        {
            "row_id": "EL_P2",
            "out": {
                "线路段名称": "线路段2·双回段",
                "材料名称": "钢芯铝绞线",
                "规格型号": "JL/G1A-240/30",
                "单位": "km",
                "设计用量（不含损耗）": 12.6,
                "供货方": "甲供",
            },
            "prov": {
                "设计用量（不含损耗）": make_prov("extract", status="pending", machine_value=12.6),
            },
        },
        {
            "row_id": "EL_P1_1",
            "out": {
                "线路段名称": "线路段1·10mm冰区",
                "材料名称": "钢芯铝绞线",
                "规格型号": "JL/G1A-400/35",
                "单位": "km",
                "设计用量（不含损耗）": 30.0,
                "供货方": "甲供",
            },
            "prov": {
                "设计用量（不含损耗）": make_prov("extract", status="confirmed", machine_value=30.0),
            },
        },
        {
            "row_id": "EL_P1_2",
            "out": {
                "线路段名称": "线路段1·15mm冰区",
                "材料名称": "复合绝缘子",
                "规格型号": "FXBW4-220/160",
                "单位": "串",
                "设计用量（不含损耗）": 45.5,
                "供货方": "乙供",
            },
            "prov": {
                "设计用量（不含损耗）": {**make_prov("extract", status="conflict", machine_value=45.5), "require_explicit_choice": True},
            },
        },
    ])

    store.set_sheet("光缆设备材料表", [
        {
            "row_id": "OP_P2",
            "out": {
                "线路段名称": "线路段2·双回段",
                "材料名称": "24芯OPGW光缆",
                "规格型号": "OPGW-24B1-100",
                "单位": "km",
                "设计用量（不含损耗）": 4.5,
                "供货方": "甲供",
            },
            "prov": {
                "设计用量（不含损耗）": make_prov("extract", status="pending", machine_value=4.5),
            },
        },
        {
            "row_id": "OP_P1",
            "out": {
                "线路段名称": "线路段1·10mm冰区",
                "材料名称": "48芯OPGW光缆",
                "规格型号": "OPGW-48B1-120",
                "单位": "km",
                "设计用量（不含损耗）": 15.25,
                "供货方": "甲供",
            },
            "prov": {
                "设计用量（不含损耗）": make_prov("extract", status="confirmed", machine_value=15.25),
            },
        },
    ])

    store.sync_project_metadata_and_links()

    proj_dir = Path(tmp_dir) / "drawings"
    proj_dir.mkdir(exist_ok=True)
    job = TiziJob(Path(tmp_dir) / "job")
    job.open_folder(str(proj_dir))
    job.pipe.store = store
    job.pipe.workbook_checks = job.pipe.recompute_workbook_checks()
    return job


class TestAux5SheetsV2(unittest.TestCase):
    def test_all_5_aux_schemas_exact_1to1_match_template(self):
        expected_specs = [
            ("串型汇总表", 22, 3, 13, False, "单项工程名称"),
            ("勘测信息一览表", 33, 3, 22, False, "单项工程名称"),
            ("结构设备材料表", 7, 2, None, True, "所属单项工程"),
            ("电气设备材料表", 9, 2, None, False, "单项工程名称"),
            ("光缆设备材料表", 9, 2, None, False, "单项工程名称"),
        ]
        wb = openpyxl.load_workbook(DEFAULT_TEMPLATE_PATH, data_only=True)
        try:
            for sname, phys_cnt, hdr_rows, def_start, fixed_rows, virt_key in expected_specs:
                sc = SHEET_SCHEMAS[sname]
                self.assertEqual(sc["header_rows"], hdr_rows, f"{sname} header_rows mismatch")
                self.assertEqual(sc["default_col_start"], def_start, f"{sname} default_col_start mismatch")
                self.assertEqual(sc["fixed_rows"], fixed_rows, f"{sname} fixed_rows mismatch")

                cols = sc["columns"]
                self.assertEqual(len(cols), phys_cnt + 1, f"{sname} total col count mismatch")
                self.assertTrue(cols[0]["virtual"])
                self.assertIsNone(cols[0]["col_idx"])
                self.assertEqual(cols[0]["key"], virt_key)

                phys = [c for c in cols if not c.get("virtual")]
                self.assertEqual(len(phys), phys_cnt)
                self.assertEqual([c["col_idx"] for c in phys], list(range(1, phys_cnt + 1)))

                ws = wb[sname]
                for c in phys:
                    ci = c["col_idx"]
                    exp_r1 = str(_excel_resolved_cell(ws, 1, ci) or "").strip()
                    exp_r2 = str(_excel_resolved_cell(ws, 2, ci) or "").strip()
                    if hdr_rows == 3:
                        raw_r3 = ws.cell(3, ci).value
                        exp_r3 = str(raw_r3).strip() if raw_r3 is not None else ""
                    else:
                        exp_r3 = ""
                    self.assertEqual(c["header_r1"], exp_r1, f"{sname} Col {ci} header_r1 mismatch")
                    self.assertEqual(c["header_r2"], exp_r2, f"{sname} Col {ci} header_r2 mismatch")
                    self.assertEqual(c["header_r3"], exp_r3, f"{sname} Col {ci} header_r3 mismatch")
                    expected_def = bool(def_start is not None and ci >= def_start)
                    self.assertEqual(c["is_default"], expected_def, f"{sname} Col {ci} is_default mismatch")
        finally:
            wb.close()

        # 核对既有键 100% 向后兼容 + 关键下拉枚举 options 完整
        str_by_key = {c["key"]: c for c in SHEET_SCHEMAS["串型汇总表"]["columns"]}
        for legacy_k in ("线路段名称", "导线悬垂串.类型", "防振锤.类型", "悬垂线夹类型", "悬垂安装方式"):
            self.assertIn(legacy_k, str_by_key)
        self.assertEqual(len(str_by_key["导线悬垂串.类型"]["options"]), 11)
        self.assertEqual(len(str_by_key["导线跳线串.类型"]["options"]), 11)
        self.assertEqual(str_by_key["防振锤.类型"]["options"], ["导线", "避雷线", "光缆"])
        self.assertEqual(str_by_key["悬垂线夹类型"]["options"], ["预绞丝线夹", "非预绞丝线夹"])
        self.assertEqual(str_by_key["导线跳线串.线夹类型"]["options"], ["预绞丝线夹", "非预绞丝线夹"])
        self.assertEqual(str_by_key["悬垂安装方式"]["options"], ["预绞丝", "铝包带"])
        self.assertEqual(str_by_key["导线跳线串.线夹安装方式"]["options"], ["预绞丝", "铝包带"])
        self.assertEqual(str_by_key["防振锤.安装方式"]["options"], ["预绞丝", "铝包带"])
        self.assertEqual(str_by_key["导线耐张串.探伤型式"]["options"], ["每基单侧探伤", "每基双侧探伤"])

        sv_by_key = {c["key"]: c for c in SHEET_SCHEMAS["勘测信息一览表"]["columns"]}
        for legacy_k in (
            "杆塔号", "基础土质.土质类型", "基础土质.比例（%）", "基础土质.分层深(m)",
            "青苗.种类", "青苗.占地面积（亩）", "塔基位土地性质", "林地类型",
            "地点.州（市）", "地点.县（市、区）", "地点.镇（街道）", "地点.村（社区）",
            "挖土方式", "接地土质类型",
        ):
            self.assertIn(legacy_k, sv_by_key)
        self.assertEqual(len(sv_by_key["基础土质.土质类型"]["options"]), 10)
        self.assertEqual(len(sv_by_key["青苗.占地类型"]["options"]), 5)
        self.assertEqual(len(sv_by_key["挂果类林木.类型"]["options"]), 5)
        self.assertEqual(len(sv_by_key["非挂果类林木.类型"]["options"]), 5)
        self.assertEqual(len(sv_by_key["塔基位土地性质"]["options"]), 7)
        self.assertEqual(len(sv_by_key["林地类型"]["options"]), 8)
        self.assertEqual(len(sv_by_key["挖土方式"]["options"]), 3)
        self.assertEqual(len(sv_by_key["排水沟土质类型"]["options"]), 10)
        self.assertEqual(sv_by_key["湿陷性黄土"]["options"], ["是", "否"])

        for sname in ("结构设备材料表", "电气设备材料表", "光缆设备材料表"):
            by_key = {c["key"]: c for c in SHEET_SCHEMAS[sname]["columns"]}
            self.assertEqual(by_key["供货方"]["options"], ["甲供", "乙供"])
            if sname in ("电气设备材料表", "光缆设备材料表"):
                self.assertGreaterEqual(len(by_key["单位"]["options"]), 17)
                for req_u in ("千米", "吨", "串", "付", "套", "个", "片", "块", "m³", "km"):
                    self.assertIn(req_u, by_key["单位"]["options"])

    def test_project_ordered_sorting_and_survey_1to1_tower_alignment(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_multi_project_aux5_job(td)
            store = job.pipe.store

            # 勘测信息一览表与杆塔明细表严格按 (project_id, tower_order) 1:1 对齐，并保留同塔两层相对顺序
            sv_rows = store.get_sheet("勘测信息一览表")["rows"]
            self.assertEqual([r["row_id"] for r in sv_rows], ["SV_NA1_L1", "SV_NA1_L2", "SV_NA2", "SV_NE1"])
            self.assertEqual([r["project_id"] for r in sv_rows], ["proj_1", "proj_1", "proj_1", "proj_2"])

            # 串型/电气/光缆严格按基本信息单项工程顺序 (proj_1 -> proj_2) 稳定排序
            str_rows = store.get_sheet("串型汇总表")["rows"]
            self.assertEqual([r["row_id"] for r in str_rows], ["STR_P1_A", "STR_P1_B", "STR_P2"])
            self.assertEqual([r["project_id"] for r in str_rows], ["proj_1", "proj_1", "proj_2"])

            el_rows = store.get_sheet("电气设备材料表")["rows"]
            self.assertEqual([r["row_id"] for r in el_rows], ["EL_P1_1", "EL_P1_2", "EL_P2"])
            self.assertEqual([r["project_id"] for r in el_rows], ["proj_1", "proj_1", "proj_2"])

            op_rows = store.get_sheet("光缆设备材料表")["rows"]
            self.assertEqual([r["row_id"] for r in op_rows], ["OP_P1", "OP_P2"])
            self.assertEqual([r["project_id"] for r in op_rows], ["proj_1", "proj_2"])

    def test_table_page_always_shows_defaults_header_rows_and_untruncated_stats(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_multi_project_aux5_job(td)

            # 1) 串型汇总表：show_defaults=False + limit=1 仍返回全部 23 列、header_rows=3 与全量 project_stats
            p_str = job.table_page(sheet="串型汇总表", offset=0, limit=1, show_defaults=False)
            self.assertTrue(p_str["show_defaults"])
            self.assertEqual(p_str["header_rows"], 3)
            self.assertEqual(len(p_str["columns"]), 23)
            self.assertEqual(len(p_str["rows"]), 1)
            st_str = p_str["project_stats"]
            self.assertEqual(st_str["proj_1"]["row_count"], 2)
            self.assertEqual(st_str["proj_1"]["susp_cnt"], 35)
            self.assertEqual(st_str["proj_1"]["tens_cnt"], 15)
            self.assertEqual(st_str["proj_1"]["jump_cnt"], 14)
            self.assertEqual(st_str["proj_1"]["damper_cnt"], 110)
            self.assertEqual(st_str["proj_1"]["pending_count"], 1)
            self.assertEqual(st_str["proj_1"]["conflict_count"], 1)
            self.assertEqual(st_str["proj_2"]["row_count"], 1)
            self.assertEqual(st_str["proj_2"]["susp_cnt"], 12)

            # 2) 勘测信息一览表：show_defaults=False + limit=1 仍返回全部 34 列、header_rows=3 与全量 project_stats
            p_sv = job.table_page(sheet="勘测信息一览表", offset=0, limit=1, show_defaults=False)
            self.assertTrue(p_sv["show_defaults"])
            self.assertEqual(p_sv["header_rows"], 3)
            self.assertEqual(len(p_sv["columns"]), 34)
            st_sv = p_sv["project_stats"]
            self.assertEqual(st_sv["proj_1"]["row_count"], 3)
            self.assertEqual(st_sv["proj_1"]["tower_count"], 2)
            self.assertEqual(st_sv["proj_1"]["conflict_count"], 1)
            self.assertEqual(st_sv["proj_2"]["row_count"], 1)
            self.assertEqual(st_sv["proj_2"]["tower_count"], 1)
            self.assertEqual(st_sv["proj_2"]["pending_count"], 1)

            # 3) 结构/电气/光缆：header_rows=2，全量列与电气/光缆 project_stats
            p_st = job.table_page(sheet="结构设备材料表", show_defaults=False)
            self.assertTrue(p_st["show_defaults"])
            self.assertEqual(p_st["header_rows"], 2)
            self.assertEqual(len(p_st["columns"]), 8)

            p_el = job.table_page(sheet="电气设备材料表", offset=0, limit=1, show_defaults=False)
            self.assertTrue(p_el["show_defaults"])
            self.assertEqual(p_el["header_rows"], 2)
            self.assertEqual(len(p_el["columns"]), 10)
            st_el = p_el["project_stats"]
            self.assertEqual(st_el["proj_1"]["row_count"], 2)
            self.assertAlmostEqual(st_el["proj_1"]["design_qty_sum"], 75.5)
            self.assertEqual(st_el["proj_1"]["conflict_count"], 1)
            self.assertEqual(st_el["proj_2"]["row_count"], 1)
            self.assertAlmostEqual(st_el["proj_2"]["design_qty_sum"], 12.6)
            self.assertEqual(st_el["proj_2"]["pending_count"], 1)

            p_op = job.table_page(sheet="光缆设备材料表", offset=0, limit=1, show_defaults=False)
            self.assertTrue(p_op["show_defaults"])
            self.assertEqual(p_op["header_rows"], 2)
            self.assertEqual(len(p_op["columns"]), 10)
            st_op = p_op["project_stats"]
            self.assertEqual(st_op["proj_1"]["row_count"], 1)
            self.assertAlmostEqual(st_op["proj_1"]["design_qty_sum"], 15.25)
            self.assertEqual(st_op["proj_2"]["row_count"], 1)
            self.assertAlmostEqual(st_op["proj_2"]["design_qty_sum"], 4.5)

    def test_add_row_project_binding_batch_paste_and_batch_confirm_all_5_sheets(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_multi_project_aux5_job(td)

            # 1) POST /api/tizi/row 绑定 project_id（串型/勘测/电气/光缆）
            for sname, expect_seg in (
                ("串型汇总表", "线路段2·双回段"),
                ("勘测信息一览表", None),
                ("电气设备材料表", "线路段2·双回段"),
                ("光缆设备材料表", "线路段2·双回段"),
            ):
                handled, res = dispatch_harness_post(job, "/api/tizi/row", {
                    "sheet": sname,
                    "project_id": "proj_2",
                })
                self.assertTrue(handled)
                self.assertTrue(res["ok"])
                self.assertEqual(res["project_id"], "proj_2")
                self.assertIn("project_stats", res)
                new_r = job.pipe.store.get_sheet(sname)["rows"][res["row"]]
                self.assertEqual(new_r["project_id"], "proj_2")
                self.assertEqual(new_r["out"]["单项工程名称"], "110kV红早π接线")
                if expect_seg is not None:
                    self.assertEqual(new_r["out"]["线路段名称"], expect_seg)
                self.assertNotIn("基数", new_r["out"])

            # 结构设备材料表为固定行表，拒绝增行
            with self.assertRaises(Exception):
                job.add_row(sheet="结构设备材料表")

            # 2) batch-paste 覆盖全部 5 表（含冲突跳过与动态表自动补行）
            res_p_str = job.batch_paste(
                "串型汇总表", 0, "导线悬垂串.型号",
                [["X1A-NEW", "I型双联串"], ["X1B-NEW", "V型单联串"]],
            )
            self.assertTrue(res_p_str["ok"])
            self.assertEqual(res_p_str["updated"], 4)
            self.assertIn("project_stats", res_p_str)
            self.assertEqual(job.pipe.store.get_sheet("串型汇总表")["rows"][0]["out"]["导线悬垂串.型号"], "X1A-NEW")

            res_p_sv = job.batch_paste(
                "勘测信息一览表", 0, "基础土质.土质类型",
                [["普通土"], ["坚土"]],
            )
            self.assertTrue(res_p_sv["ok"])
            # 第 1 行 (SV_NA1_L2) 基础土质.土质类型 为 conflict，必须被跳过！
            self.assertEqual(res_p_sv["skipped"], 1)
            self.assertEqual(job.pipe.store.get_sheet("勘测信息一览表")["rows"][1]["out"]["基础土质.土质类型"], "岩石(爆破)")

            res_p_st = job.batch_paste(
                "结构设备材料表", 0, "合同单价含税（元）",
                [[8800, 7787.6, "甲供"], [8500, 7522.1, "乙供"]],
            )
            self.assertTrue(res_p_st["ok"])
            self.assertEqual(res_p_st["updated"], 6)
            self.assertEqual(job.pipe.store.get_sheet("结构设备材料表")["rows"][0]["out"]["合同单价含税（元）"], 8800)

            res_p_el = job.batch_paste(
                "电气设备材料表", 0, "合同单价含税（元）",
                [[12500, "甲供"]],
            )
            self.assertTrue(res_p_el["ok"])
            self.assertIn("project_stats", res_p_el)

            res_p_op = job.batch_paste(
                "光缆设备材料表", 0, "合同单价含税（元）",
                [[18900, "甲供"]],
            )
            self.assertTrue(res_p_op["ok"])
            self.assertIn("project_stats", res_p_op)

            # 3) batch-confirm-col 覆盖全部 5 表（签认 pending，严格跳过 conflict）
            c_str = job.batch_confirm_col("串型汇总表", "导线悬垂串.串数")
            self.assertEqual(c_str["confirmed"], 2)
            c_str_conf = job.batch_confirm_col("串型汇总表", "导线耐张串.数量(组)")
            self.assertEqual(c_str_conf["confirmed"], 0)
            self.assertEqual(c_str_conf["skipped_conflict"], 1)

            c_sv = job.batch_confirm_col("勘测信息一览表", "基础土质.土质类型")
            self.assertEqual(c_sv["confirmed"], 1)
            self.assertEqual(c_sv["skipped_conflict"], 1)

            c_st = job.batch_confirm_col("结构设备材料表", "数量（不含损耗）")
            self.assertEqual(c_st["confirmed"], 1)
            self.assertEqual(c_st["skipped_conflict"], 1)

            c_el = job.batch_confirm_col("电气设备材料表", "设计用量（不含损耗）")
            self.assertEqual(c_el["confirmed"], 1)
            self.assertEqual(c_el["skipped_conflict"], 1)

            c_op = job.batch_confirm_col("光缆设备材料表", "设计用量（不含损耗）")
            self.assertEqual(c_op["confirmed"], 1)

    def test_export_zero_blind_cloning_and_zero_ref_data_validations(self):
        self.assertEqual(FORBIDDEN_PROTO_DEFAULT_COLS["串型汇总表"], set(range(13, 23)))
        self.assertEqual(FORBIDDEN_PROTO_DEFAULT_COLS["勘测信息一览表"], set(range(22, 34)))

        with tempfile.TemporaryDirectory() as td:
            job = _build_multi_project_aux5_job(td)
            out_path = export_single_workbook(
                job.pipe.store,
                job.pipe.workbook_checks,
                td,
                audit_mode=False,
                include_aux_sheets=True,
            )
            wb = openpyxl.load_workbook(out_path, data_only=False)
            try:
                bad_rx = re.compile(r"(\[\d+\]|#REF!)")
                for sname in ("串型汇总表", "勘测信息一览表", "结构设备材料表", "电气设备材料表", "光缆设备材料表"):
                    ws = wb[sname]
                    for dv in ws.data_validations.dataValidation:
                        f1 = str(dv.formula1 or "")
                        f2 = str(dv.formula2 or "")
                        self.assertIsNone(bad_rx.search(f1), f"{sname} still has broken DV formula1: {f1}")
                        self.assertIsNone(bad_rx.search(f2), f"{sname} still has broken DV formula2: {f2}")

                # 1) 串型汇总表：绝不盲目克隆 R4 样例默认值（M..V）及残余草稿列（W..Y），且显式填写的 P4='每基双侧探伤' 精确写出
                ws_str = wb["串型汇总表"]
                self.assertEqual(ws_str["P4"].value, "每基双侧探伤")
                for c_idx in (13, 14, 15, 17, 18, 19, 20, 21, 22, 23, 24, 25):
                    self.assertIsNone(ws_str.cell(4, c_idx).value, f"串型汇总表 R4 Col {c_idx} should not blind-clone")
                for c_idx in range(13, 26):
                    self.assertIsNone(ws_str.cell(5, c_idx).value, f"串型汇总表 R5 Col {c_idx} should not blind-clone")

                str_dv_map = {str(dv.formula1 or ""): str(dv.sqref or "") for dv in ws_str.data_validations.dataValidation}
                self.assertIn("A4:A1048576", str_dv_map.get("基本信息!$D$4:$D$15", ""))
                self.assertIn("C4:C1048576", str_dv_map.get("'隐藏表（勿删）'!$G$113:$G$123", ""))
                self.assertIn("K4:K1048576", str_dv_map.get("'隐藏表（勿删）'!$A$13:$A$15", ""))

                # 2) 勘测信息一览表：V..AG 未填列全部留空，显式填报的 NA2 湿陷性黄土(AC8)='否' 正确写出
                ws_sv = wb["勘测信息一览表"]
                for c_idx in range(22, 34):
                    self.assertIsNone(ws_sv.cell(4, c_idx).value, f"勘测 R4 Col {c_idx} should not blind-clone")
                self.assertEqual(ws_sv["A8"].value, "NA2")
                self.assertEqual(ws_sv["AC8"].value, "否")

                # 3) 结构/电气/光缆修复后的有效 DV 完整存在
                ws_st = wb["结构设备材料表"]
                st_dvs = [str(dv.formula1 or "") for dv in ws_st.data_validations.dataValidation]
                self.assertTrue(any("甲供" in f and "乙供" in f for f in st_dvs))

                for m_name in ("电气设备材料表", "光缆设备材料表"):
                    ws_m = wb[m_name]
                    m_dv_map = {str(dv.formula1 or ""): str(dv.sqref or "") for dv in ws_m.data_validations.dataValidation}
                    self.assertEqual(m_dv_map.get("基本信息!$D$4:$D$15"), "A3:A1048576")
                    unit_formulas = [f for f, sq in m_dv_map.items() if sq == "D3:D1048576"]
                    self.assertEqual(len(unit_formulas), 1)
                    self.assertTrue(unit_formulas[0].startswith("Sheet1!$L$2:$L$"), unit_formulas[0])
                    self.assertEqual(m_dv_map.get('"甲供,乙供"'), "I3:I1048576")
                ws_s1 = wb["Sheet1"]
                s1_units = {str(ws_s1.cell(r, 12).value).strip() for r in range(2, 40) if ws_s1.cell(r, 12).value}
                for req_u in ("千米", "吨", "串", "付", "套", "个", "片", "块", "km", "kg", "t", "m", "组"):
                    self.assertIn(req_u, s1_units)
            finally:
                wb.close()


if __name__ == "__main__":
    unittest.main()
