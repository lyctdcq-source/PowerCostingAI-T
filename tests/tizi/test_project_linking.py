# -*- coding: utf-8 -*-
"""全表单项工程主外键贯通、每工程地形编辑、增工程/增线路类型、冲突安全护栏与虚拟列安全导出单测。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import openpyxl

from tizi.api.routes import dispatch_harness_post
from tizi.job import TiziError, TiziJob
from tizi.provenance import make_prov
from tizi.segments import LineSegmentRegistry
from tizi.store import (
    BASIC_PROJECT_COLS,
    PROJECT_LEVEL_COLS,
    PROJECT_LINKED_SHEETS,
    PROJECT_OWNERSHIP_SHEETS,
    SHEET_SCHEMAS,
    TERRAIN_COLS,
    ProjectTiziStore,
)
from tizi.template_writer import DEFAULT_TEMPLATE_PATH, export_single_workbook


def _build_multi_project_store() -> ProjectTiziStore:
    store = ProjectTiziStore()
    store.set_sheet("基本信息", [
        {
            "row_id": "B1",
            "project_id": "proj_1",
            "sub_project_idx": 1,
            "out": {
                "单项工程名称": "庄乔变～龙泉山变220kV线路",
                "电压等级": "220kV",
                "设计阶段": "施工图预算",
                "线路段名称": "线路段1（220kV主干段）·10mm冰区",
                "回路类型": "单回路",
                "导线型号": "2×JL/G1A-400/35",
                "线路亘长（km）": 12.5,
                "人力运距（km）": 0.4,
                "汽车运距（km）": 15.0,
                "丘陵（%）": 20.0,
                "一般山地（%）": 50.0,
                "高山大岭（%）": 10.0,
            },
            "prov": {
                "单项工程名称": make_prov("extract", status="confirmed", machine_value="庄乔变～龙泉山变220kV线路"),
                "线路段名称": make_prov("extract", status="confirmed", machine_value="线路段1（220kV主干段）·10mm冰区"),
            },
        },
        {
            "row_id": "B2",
            "project_id": "proj_1",
            "sub_project_idx": 1,
            "out": {
                "单项工程名称": "庄乔变～龙泉山变220kV线路",
                "电压等级": "220kV",
                "设计阶段": "施工图预算",
                "线路段名称": "线路段1（220kV主干段）·15mm冰区",
                "回路类型": "单回路",
                "导线型号": "2×JL/G1A-400/35",
                "线路亘长（km）": 7.5,
                "人力运距（km）": 0.4,
                "汽车运距（km）": 15.0,
            },
            "prov": {
                "单项工程名称": make_prov("extract", status="confirmed", machine_value="庄乔变～龙泉山变220kV线路"),
            },
        },
        {
            "row_id": "B3",
            "project_id": "proj_2",
            "sub_project_idx": 2,
            "out": {
                "单项工程名称": "红早线“π”接入龙泉山变110kV线路",
                "电压等级": "110kV",
                "设计阶段": "施工图预算",
                "线路段名称": "线路段2（110kV双回π接段）",
                "回路类型": "双回路",
                "导线型号": "JL/G1A-240/30",
                "线路亘长（km）": 4.2,
                "人力运距（km）": 0.3,
                "汽车运距（km）": 0.015,
                "丘陵（%）": 30.0,
                "泥沼（%）": 10.0,
            },
            "prov": {
                "单项工程名称": make_prov("extract", status="confirmed", machine_value="红早线“π”接入龙泉山变110kV线路"),
                "汽车运距（km）": {
                    **make_prov(
                        "extract",
                        status="conflict",
                        machine_value=0.015,
                        note="疑似单位笔误：0.015km 低于人力运距，请人工裁决",
                        conflict_candidates=[
                            {"label": "疑似笔误改按公里 (15km)", "value": 15.0},
                            {"label": "按原文单位换算 (15m → 0.015km)", "value": 0.015},
                        ],
                    ),
                    "require_explicit_choice": True,
                },
            },
        },
    ])

    store.set_sheet("杆塔明细表", [
        {
            "row_id": "T1",
            "out": {"线路段名称": "线路段1（220kV主干段）·10mm冰区", "杆塔号": "NA1", "杆塔型号": "1E2-ZM1", "基数": 1, "杆塔.全重(t)": 10.2},
            "prov": {"杆塔号": make_prov("extract", status="confirmed", machine_value="NA1")},
        },
        {
            "row_id": "T2",
            "out": {"线路段名称": "线路段2（110kV双回π接段）", "杆塔号": "NE1", "杆塔型号": "2B2-SJ1", "基数": 1, "杆塔.全重(t)": 8.5},
            "prov": {"杆塔号": make_prov("extract", status="confirmed", machine_value="NE1")},
        },
    ])

    store.set_sheet("基础明细表", [
        {
            "row_id": "F1",
            "out": {
                "线路段名称": "线路段1（220kV主干段）·10mm冰区",
                "杆塔号": "NA1",
                "基数": 1,
                "基础型号.A腿": "WZ100",
                "基础型号.B腿": "WZ100",
                "基础型号.C腿": "SHARED-01",
                "基础型号.D腿": "SHARED-01",
            },
            "prov": {},
        },
        {
            "row_id": "F2",
            "out": {
                "线路段名称": "",
                "杆塔号": "NE1",
                "基数": 1,
                "基础型号.A腿": "SHARED-01",
                "基础型号.B腿": "WZ200",
                "基础型号.C腿": "WZ200",
                "基础型号.D腿": "WZ200",
            },
            "prov": {},
        },
    ])

    store.set_sheet("基础库", [
        {"row_id": "L1", "out": {"基础型号": "WZ100", "基础类型": "掏挖基础", "基础.砼量(m³)": 12.0}, "prov": {}},
        {"row_id": "L2", "out": {"基础型号": "SHARED-01", "基础类型": "掏挖基础", "基础.砼量(m³)": 15.0}, "prov": {}},
        {"row_id": "L3", "out": {"基础型号": "WZ200", "基础类型": "掏挖基础", "基础.砼量(m³)": 9.5}, "prov": {}},
        {"row_id": "L4", "out": {"基础型号": "UNUSED-99", "基础类型": "掏挖基础", "基础.砼量(m³)": 5.0}, "prov": {}},
    ])

    store.set_sheet("串型汇总表", [
        {"row_id": "S1", "out": {"线路段名称": "线路段1（220kV主干段）·10mm冰区", "导线悬垂串.型号": "SX-1"}, "prov": {}},
        {"row_id": "S2", "out": {"线路段名称": "线路段2（110kV双回π接段）", "导线悬垂串.型号": "SX-2"}, "prov": {}},
    ])

    store.set_sheet("勘测信息一览表", [
        {"row_id": "K1", "out": {"杆塔号": "NA1", "基础土质.土质类型": "普通土", "基础土质.比例（%）": 100}, "prov": {}},
        {"row_id": "K2", "out": {"杆塔号": "NE1", "基础土质.土质类型": "松砂石", "基础土质.比例（%）": 100}, "prov": {}},
    ])

    store.set_sheet("结构设备材料表", [
        {"row_id": "M1", "out": {"材料名称": "杆塔", "规格": "角钢（含高强钢）", "单位": "t", "数量（不含损耗）": 18.7}, "prov": {}},
    ])

    store.set_sheet("电气设备材料表", [
        {"row_id": "E1", "out": {"线路段名称": "线路段1（220kV主干段）·15mm冰区", "材料名称": "导线", "规格型号": "JL/G1A-400/35"}, "prov": {}},
        {"row_id": "E2", "out": {"线路段名称": "线路段2（110kV双回π接段）", "材料名称": "导线", "规格型号": "JL/G1A-240/30"}, "prov": {}},
    ])

    store.set_sheet("光缆设备材料表", [
        {"row_id": "O1", "out": {"线路段名称": "线路段2（110kV双回π接段）", "材料名称": "OPGW光缆", "规格型号": "OPGW-24B1"}, "prov": {}},
    ])

    store.sync_project_metadata_and_links()
    return store


class ProjectLinkingSchemaAndPropagationTests(unittest.TestCase):
    def test_schema_virtual_columns_do_not_shift_physical_col_idx(self):
        basic_sc = SHEET_SCHEMAS["基本信息"]
        self.assertEqual(basic_sc["view_mode"], "basic_table")
        keys = [c["key"] for c in basic_sc["columns"]]
        t_start = keys.index("丘陵（%）")
        self.assertEqual(tuple(keys[t_start:t_start + 7]), TERRAIN_COLS)
        self.assertEqual(keys[t_start + 7], "平地（%）")
        flat_col = basic_sc["columns"][t_start + 7]
        self.assertTrue(flat_col["virtual"])
        self.assertIsNone(flat_col["col_idx"])

        # 下游 6 表首列均为 virtual=True, col_idx=None 的 单项工程名称，物理 col_idx 1 保持不变
        for sname in PROJECT_LINKED_SHEETS:
            cols = SHEET_SCHEMAS[sname]["columns"]
            self.assertEqual(cols[0]["key"], "单项工程名称", msg=sname)
            self.assertTrue(cols[0]["virtual"], msg=sname)
            self.assertIsNone(cols[0]["col_idx"], msg=sname)
            self.assertEqual(cols[1]["col_idx"], 1, msg=f"{sname} col[1] shifted!")

        # 基础库与结构设备材料表首列均为 virtual=True, col_idx=None 的 所属单项工程，物理 col_idx 1 保持不变
        for sname in PROJECT_OWNERSHIP_SHEETS:
            cols = SHEET_SCHEMAS[sname]["columns"]
            self.assertEqual(cols[0]["key"], "所属单项工程", msg=sname)
            self.assertTrue(cols[0]["virtual"], msg=sname)
            self.assertIsNone(cols[0]["col_idx"], msg=sname)
            self.assertEqual(cols[1]["col_idx"], 1, msg=f"{sname} col[1] shifted!")

    def test_basic_info_schema_matches_template_1_to_1_with_all_defaults_and_scopes(self):
        """校验《基本信息》Schema 1:1 完整覆盖母版 line_tizi_template.xlsx 全部 113 物理列 + 虚拟平地列，且 scope 与 R4:R15 合并精确对齐。"""
        wb = openpyxl.load_workbook(DEFAULT_TEMPLATE_PATH, data_only=False)
        try:
            ws = wb["基本信息"]
            max_col = ws.max_column
            self.assertEqual(max_col, 113)
            # 推导母版 R4:R15 合并范围
            merged_full = set()
            merged_terrain = set()
            for rng in ws.merged_cells.ranges:
                if rng.min_col == rng.max_col and rng.min_row == 4 and rng.max_row == 15:
                    merged_full.add(rng.min_col)
                elif rng.min_col == rng.max_col and 12 <= rng.min_col <= 19 and 4 <= rng.min_row <= 15:
                    merged_terrain.add(rng.min_col)
        finally:
            wb.close()

        cols = SHEET_SCHEMAS["基本信息"]["columns"]
        phys_cols = [c for c in cols if not c.get("virtual")]
        virt_cols = [c for c in cols if c.get("virtual")]

        # 全部 1..113 物理列连续无遗漏，且无重复 key / col_idx
        self.assertEqual([c["col_idx"] for c in phys_cols], list(range(1, max_col + 1)))
        self.assertEqual(len(virt_cols), 1)
        self.assertEqual(virt_cols[0]["key"], "平地（%）")
        self.assertEqual(virt_cols[0]["scope"], "terrain")
        keys = [c["key"] for c in cols]
        self.assertEqual(len(keys), len(set(keys)), "Duplicate column keys in 基本信息 schema")

        # 校验所有列都有合法 scope 与 default_value 键，且与母版合并区域 1:1 匹配
        for c in phys_cols:
            ci = c["col_idx"]
            self.assertIn("scope", c, msg=c["key"])
            self.assertIn("default_value", c, msg=c["key"])
            self.assertEqual(bool(c["is_default"]), ci >= 20, msg=f"col {ci} {c['key']} is_default mismatch")
            if ci in merged_full:
                self.assertEqual(c["scope"], "project", msg=f"col {ci} {c['key']} expected scope=project")
            elif ci in merged_terrain:
                self.assertEqual(c["scope"], "terrain", msg=f"col {ci} {c['key']} expected scope=terrain")
            else:
                self.assertEqual(c["scope"], "segment", msg=f"col {ci} {c['key']} expected scope=segment")

        # PROJECT_LEVEL_COLS / BASIC_PROJECT_COLS 必须包含全部 40 个 project-scoped 列
        self.assertEqual(len(PROJECT_LEVEL_COLS), len(merged_full))
        self.assertEqual(set(BASIC_PROJECT_COLS), {c["key"] for c in phys_cols if c["scope"] == "project"})
        self.assertIn("省份和地区", PROJECT_LEVEL_COLS)
        self.assertIn("市场价来源", PROJECT_LEVEL_COLS)
        self.assertIn("是否为大跨越", PROJECT_LEVEL_COLS)
        self.assertIn("建贷利息.贷款比例（%）", PROJECT_LEVEL_COLS)
        self.assertIn("设计费.三维设计", PROJECT_LEVEL_COLS)
        self.assertIn("项目前期工作费.可行性研究费用（万元）", PROJECT_LEVEL_COLS)

    def test_basic_info_3row_headers_match_template_1_to_1(self):
        """校验《基本信息》全部 113 物理列的 R1/R2/R3 表头文字与合并跨度与母版 line_tizi_template.xlsx 严格 1:1 一致。"""
        wb = openpyxl.load_workbook(DEFAULT_TEMPLATE_PATH, data_only=False)
        try:
            ws = wb["基本信息"]
            merge_lookup = {}
            r23_merged_cols = set()
            for rng in ws.merged_cells.ranges:
                if rng.min_row <= 3:
                    val = str(ws.cell(rng.min_row, rng.min_col).value or "").strip()
                    for r in range(rng.min_row, min(rng.max_row, 3) + 1):
                        for c_idx in range(rng.min_col, rng.max_col + 1):
                            merge_lookup[(r, c_idx)] = val
                    if rng.min_row == 2 and rng.max_row == 3 and rng.min_col == rng.max_col:
                        r23_merged_cols.add(rng.min_col)

            expected = {}
            for ci in range(1, ws.max_column + 1):
                r1 = merge_lookup.get((1, ci), str(ws.cell(1, ci).value or "").strip())
                r2 = merge_lookup.get((2, ci), str(ws.cell(2, ci).value or "").strip())
                r3 = "" if ci in r23_merged_cols else merge_lookup.get((3, ci), str(ws.cell(3, ci).value or "").strip())
                expected[ci] = (r1, r2, r3)
        finally:
            wb.close()

        cols = SHEET_SCHEMAS["基本信息"]["columns"]
        phys_cols = [c for c in cols if not c.get("virtual")]
        self.assertEqual(len(phys_cols), 113)
        for c in phys_cols:
            ci = c["col_idx"]
            exp_r1, exp_r2, exp_r3 = expected[ci]
            self.assertEqual(c.get("header_r1"), exp_r1, msg=f"col {ci} {c['key']} R1 mismatch")
            self.assertEqual(c.get("header_r2"), exp_r2, msg=f"col {ci} {c['key']} R2 mismatch")
            self.assertEqual(c.get("header_r3"), exp_r3, msg=f"col {ci} {c['key']} R3 mismatch")
            if exp_r3 == "":
                self.assertEqual(c["group"], "", msg=f"col {ci} {c['key']} expected rowspan=2 empty group")
                self.assertEqual(c["label"], exp_r2, msg=f"col {ci} {c['key']} label mismatch")
            else:
                self.assertEqual(c["group"], exp_r2, msg=f"col {ci} {c['key']} group mismatch")
                self.assertEqual(c["label"], exp_r3, msg=f"col {ci} {c['key']} label mismatch")

        # 虚拟平地列位于基本信息 -> 地形比例下
        flat_col = next(c for c in cols if c.get("virtual"))
        self.assertEqual(flat_col.get("header_r1"), "基本信息")
        self.assertEqual(flat_col.get("header_r2"), "地形比例")
        self.assertEqual(flat_col.get("header_r3"), "平地*（%）")

    def test_project_metadata_flat_pct_and_downstream_propagation(self):
        store = _build_multi_project_store()
        basic_sd = store.get_sheet("基本信息")
        projs = basic_sd["meta"]["projects"]
        self.assertEqual(list(projs.keys()), ["proj_1", "proj_2"])
        self.assertEqual(projs["proj_1"]["segment_count"], 2)
        self.assertEqual(projs["proj_1"]["total_length_km"], 20.0)
        self.assertEqual(projs["proj_1"]["row_indices"], [0, 1])
        self.assertEqual(projs["proj_2"]["segment_count"], 1)
        self.assertEqual(projs["proj_2"]["total_length_km"], 4.2)

        # 动态计算 平地（%） = 100 - sum(7 terrain cols)
        self.assertEqual(basic_sd["rows"][0]["out"]["平地（%）"], 20.0)
        self.assertEqual(basic_sd["rows"][1]["out"]["平地（%）"], 20.0)
        self.assertEqual(basic_sd["rows"][2]["out"]["平地（%）"], 60.0)

        # 全下游表主外键贯通
        towers = store.get_sheet("杆塔明细表")["rows"]
        self.assertEqual(towers[0]["out"]["单项工程名称"], "庄乔变～龙泉山变220kV线路")
        self.assertEqual(towers[0]["project_id"], "proj_1")
        self.assertEqual(towers[1]["out"]["单项工程名称"], "红早线“π”接入龙泉山变110kV线路")
        self.assertEqual(towers[1]["project_id"], "proj_2")

        # 基础明细表 F2 无 线路段名称，通过 杆塔号 NE1 -> 杆塔明细表 贯通
        fdns = store.get_sheet("基础明细表")["rows"]
        self.assertEqual(fdns[0]["out"]["单项工程名称"], "庄乔变～龙泉山变220kV线路")
        self.assertEqual(fdns[1]["out"]["单项工程名称"], "红早线“π”接入龙泉山变110kV线路")
        self.assertEqual(fdns[1]["project_id"], "proj_2")

        # 勘测信息一览表通过 杆塔号 -> 杆塔明细表 贯通
        surveys = store.get_sheet("勘测信息一览表")["rows"]
        self.assertEqual(surveys[0]["out"]["单项工程名称"], "庄乔变～龙泉山变220kV线路")
        self.assertEqual(surveys[1]["out"]["单项工程名称"], "红早线“π”接入龙泉山变110kV线路")

        # 串型汇总 / 电气 / 光缆
        self.assertEqual(store.get_sheet("串型汇总表")["rows"][0]["out"]["单项工程名称"], "庄乔变～龙泉山变220kV线路")
        self.assertEqual(store.get_sheet("串型汇总表")["rows"][1]["out"]["单项工程名称"], "红早线“π”接入龙泉山变110kV线路")
        self.assertEqual(store.get_sheet("电气设备材料表")["rows"][0]["out"]["单项工程名称"], "庄乔变～龙泉山变220kV线路")
        self.assertEqual(store.get_sheet("光缆设备材料表")["rows"][0]["out"]["单项工程名称"], "红早线“π”接入龙泉山变110kV线路")

        # 基础库：单工程 / 共用(2个工程) / 未引用("")
        lib = store.get_sheet("基础库")["rows"]
        self.assertEqual(lib[0]["out"]["所属单项工程"], "庄乔变～龙泉山变220kV线路")
        self.assertEqual(lib[1]["out"]["所属单项工程"], "共用 (2个工程)")
        self.assertEqual(lib[2]["out"]["所属单项工程"], "红早线“π”接入龙泉山变110kV线路")
        self.assertEqual(lib[3]["out"]["所属单项工程"], "")

        # 结构设备材料表：多单项工程 -> 全工程汇总
        struct_rows = store.get_sheet("结构设备材料表")["rows"]
        self.assertEqual(struct_rows[0]["out"]["所属单项工程"], "全工程汇总")

    def test_from_dict_synthesizes_projects_from_legacy_workbook(self):
        legacy_payload = {
            "version": 1,
            "sheets": {
                "基本信息": {
                    "rows": [
                        {
                            "row_id": "L1",
                            "out": {
                                "单项工程名称": "老工程A线路",
                                "电压等级": "110kV",
                                "线路段名称": "段A",
                                "线路亘长（km）": 5.5,
                                "丘陵（%）": 40,
                            },
                            "prov": {},
                        }
                    ],
                    "meta": {},
                },
                "杆塔明细表": {
                    "rows": [
                        {"row_id": "T1", "out": {"线路段名称": "段A", "杆塔号": "N1"}, "prov": {}}
                    ],
                    "meta": {},
                },
                "结构设备材料表": {
                    "rows": [
                        {"row_id": "S1", "out": {"材料名称": "杆塔", "规格": "角钢（含高强钢）"}, "prov": {}}
                    ],
                    "meta": {},
                },
            },
        }
        store = ProjectTiziStore.from_dict(legacy_payload)
        projs = store.get_projects_list()
        self.assertEqual(len(projs), 1)
        self.assertEqual(projs[0]["project_name"], "老工程A线路")
        self.assertEqual(projs[0]["terrain_blocks"]["架线地形"]["丘陵（%）"], 40)
        self.assertEqual(projs[0]["terrain_blocks"]["运输地形"]["丘陵（%）"], 40)
        self.assertEqual(store.get_sheet("基本信息")["rows"][0]["out"]["平地（%）"], 60.0)
        self.assertEqual(store.get_sheet("杆塔明细表")["rows"][0]["out"]["单项工程名称"], "老工程A线路")
        self.assertEqual(store.get_sheet("结构设备材料表")["rows"][0]["out"]["所属单项工程"], "老工程A线路")


class CascadeRenameTerrainAndRowsTests(unittest.TestCase):
    def _make_job(self, tmp_dir: str) -> TiziJob:
        proj_dir = Path(tmp_dir) / "drawings"
        proj_dir.mkdir(exist_ok=True)
        job = TiziJob(Path(tmp_dir) / "job")
        job.open_folder(str(proj_dir))
        store = _build_multi_project_store()
        job.pipe.store = store
        return job

    def test_cascade_rename_and_project_level_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = self._make_job(tmp)
            # 在 proj_1 第 1 条子行（row=0）修改 单项工程名称 与 人力运距
            res = job.edit_cell(0, "单项工程名称", "庄乔至龙泉山220kV主干线（新名）", sheet="基本信息")
            self.assertTrue(res["ok"])
            job.edit_cell(0, "人力运距（km）", 0.65, sheet="基本信息")

            basic_rows = job.pipe.store.get_sheet("基本信息")["rows"]
            # proj_1 的两条子行同步更新，proj_2 不受影响
            self.assertEqual(basic_rows[0]["out"]["单项工程名称"], "庄乔至龙泉山220kV主干线（新名）")
            self.assertEqual(basic_rows[1]["out"]["单项工程名称"], "庄乔至龙泉山220kV主干线（新名）")
            self.assertEqual(basic_rows[1]["out"]["人力运距（km）"], 0.65)
            self.assertEqual(basic_rows[2]["out"]["单项工程名称"], "红早线“π”接入龙泉山变110kV线路")
            self.assertEqual(job.pipe.store.get_sheet("基本信息")["meta"]["projects"]["proj_1"]["project_name"], "庄乔至龙泉山220kV主干线（新名）")

            # 下游全表级联刷新
            self.assertEqual(job.pipe.store.get_sheet("杆塔明细表")["rows"][0]["out"]["单项工程名称"], "庄乔至龙泉山220kV主干线（新名）")
            self.assertEqual(job.pipe.store.get_sheet("基础明细表")["rows"][0]["out"]["单项工程名称"], "庄乔至龙泉山220kV主干线（新名）")
            self.assertEqual(job.pipe.store.get_sheet("勘测信息一览表")["rows"][0]["out"]["单项工程名称"], "庄乔至龙泉山220kV主干线（新名）")
            self.assertEqual(job.pipe.store.get_sheet("基础库")["rows"][0]["out"]["所属单项工程"], "庄乔至龙泉山220kV主干线（新名）")
            self.assertEqual(job.pipe.store.get_sheet("基础库")["rows"][1]["out"]["所属单项工程"], "共用 (2个工程)")

    def test_per_project_terrain_edit_and_sync_from_stringing(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = self._make_job(tmp)
            # 1) 单独编辑 proj_1 的 运输地形.丘陵（%） -> 不影响 架线地形 与 proj_2
            r1 = job.edit_cell(0, "丘陵（%）", 35, sheet="基本信息", terrain_type="运输地形", project_id="proj_1")
            self.assertTrue(r1["ok"])
            p1_tb = job.pipe.store.get_sheet("基本信息")["meta"]["projects"]["proj_1"]["terrain_blocks"]
            p2_tb = job.pipe.store.get_sheet("基本信息")["meta"]["projects"]["proj_2"]["terrain_blocks"]
            self.assertEqual(p1_tb["运输地形"]["丘陵（%）"], 35)
            self.assertEqual(p1_tb["架线地形"]["丘陵（%）"], 20.0)
            self.assertEqual(p2_tb["运输地形"]["丘陵（%）"], 30.0)

            # 2) 编辑 proj_1 的 架线地形.丘陵（%） -> 同步到 proj_1 所有子行并重算 平地（%）
            r2 = job.edit_cell(0, "丘陵（%）", 25, sheet="基本信息", terrain_type="架线地形", project_id="proj_1")
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["flat_pct"], 15.0)
            basic_rows = job.pipe.store.get_sheet("基本信息")["rows"]
            self.assertEqual(basic_rows[0]["out"]["丘陵（%）"], 25)
            self.assertEqual(basic_rows[1]["out"]["丘陵（%）"], 25)
            self.assertEqual(basic_rows[0]["out"]["平地（%）"], 15.0)

            # 3) 通过 POST /api/tizi/meta 触发 sync_terrain_from_stringing=True
            handled, r3 = dispatch_harness_post(job, "/api/tizi/meta", {
                "sheet": "基本信息",
                "project_id": "proj_1",
                "sync_terrain_from_stringing": True,
            })
            self.assertTrue(handled)
            self.assertTrue(r3["ok"])
            p1_tb_after = job.pipe.store.get_sheet("基本信息")["meta"]["projects"]["proj_1"]["terrain_blocks"]
            self.assertEqual(p1_tb_after["运输地形"]["丘陵（%）"], 25)
            self.assertEqual(p1_tb_after["杆塔地形"]["丘陵（%）"], 25)
            # proj_2 独立不受影响
            self.assertEqual(job.pipe.store.get_sheet("基本信息")["meta"]["projects"]["proj_2"]["terrain_blocks"]["架线地形"]["丘陵（%）"], 30.0)

    def test_add_row_project_vs_segment_and_12_row_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = self._make_job(tmp)
            # 1) 新增单项工程 mode="project"
            handled, res_p = dispatch_harness_post(job, "/api/tizi/row", {
                "sheet": "基本信息",
                "mode": "project",
                "initial_out": {"单项工程名称": "新增测试110kV线路", "电压等级": "110kV"},
            })
            self.assertTrue(handled)
            self.assertTrue(res_p["ok"])
            self.assertEqual(res_p["project_id"], "proj_3")
            p3 = job.pipe.store.get_sheet("基本信息")["meta"]["projects"]["proj_3"]
            self.assertEqual(p3["project_name"], "新增测试110kV线路")
            self.assertTrue(all(v is None for v in p3["terrain_blocks"]["架线地形"].values()))

            # 2) 为 proj_3 追加线路类型直至 12 条上限
            for i in range(11):
                handled_s, res_s = dispatch_harness_post(job, "/api/tizi/row", {
                    "sheet": "基本信息",
                    "mode": "segment",
                    "project_id": "proj_3",
                    "initial_out": {"线路段名称": f"新增段{i + 2}", "线路亘长（km）": 1.0},
                })
                self.assertTrue(handled_s)
                self.assertTrue(res_s["ok"])
                new_r = job.pipe.store.get_sheet("基本信息")["rows"][res_s["row"]]
                self.assertEqual(new_r["project_id"], "proj_3")
                self.assertEqual(new_r["out"]["单项工程名称"], "新增测试110kV线路")
                self.assertEqual(new_r["out"]["电压等级"], "110kV")

            # 第 13 条应被拒绝
            with self.assertRaises(TiziError) as ctx:
                dispatch_harness_post(job, "/api/tizi/row", {
                    "sheet": "基本信息",
                    "mode": "segment",
                    "project_id": "proj_3",
                })
            self.assertIn("12", str(ctx.exception))

    def test_project_scoped_default_cols_sync_and_slot_materialization_via_row_dict(self):
        """验证 project-scoped 默认值列跨子行原子同步、回退，以及空槽位通过 row dict 直接落格。"""
        with tempfile.TemporaryDirectory() as tmp:
            job = self._make_job(tmp)

            # 1) GET /api/tizi/table (show_defaults=False) 对 基本信息 仍默认返回全部 114 列（含 scope 与 default_value）
            page = job.table_page(sheet="基本信息", show_defaults=False)
            self.assertTrue(page["show_defaults"])
            self.assertEqual(len(page["columns"]), 114)
            col_by_key = {c["key"]: c for c in page["columns"]}
            self.assertEqual(col_by_key["市场价来源"]["scope"], "project")
            self.assertEqual(col_by_key["市场价来源"]["default_value"], "框招价")
            self.assertEqual(col_by_key["导线架设.盘长(公里)"]["scope"], "segment")
            self.assertEqual(col_by_key["导线架设.盘长(公里)"]["default_value"], 2.5)

            # 2) 修改 proj_1 第 1 行（row=0）上的 project-scoped 默认列，应同步至 proj_1 全部子行与 meta.projects.proj_1.project_defaults
            r1 = job.edit_cell(0, "是否为大跨越", "大跨越", sheet="基本信息")
            self.assertTrue(r1["ok"])
            r2 = job.edit_cell(0, "建贷利息.贷款比例（%）", 75, sheet="基本信息")
            self.assertTrue(r2["ok"])
            r3 = job.edit_cell(0, "设计费.三维设计", "是", sheet="基本信息")
            self.assertTrue(r3["ok"])

            basic_rows = job.pipe.store.get_sheet("基本信息")["rows"]
            # proj_1 的 2 条子行同步更新，proj_2 独立不受影响
            self.assertEqual(basic_rows[0]["out"]["是否为大跨越"], "大跨越")
            self.assertEqual(basic_rows[1]["out"]["是否为大跨越"], "大跨越")
            self.assertEqual(basic_rows[1]["out"]["建贷利息.贷款比例（%）"], 75)
            self.assertEqual(basic_rows[1]["out"]["设计费.三维设计"], "是")
            self.assertIsNone(basic_rows[2]["out"].get("是否为大跨越"))
            p1_defs = job.pipe.store.get_sheet("基本信息")["meta"]["projects"]["proj_1"]["project_defaults"]
            self.assertEqual(p1_defs["是否为大跨越"], "大跨越")
            self.assertEqual(p1_defs["建贷利息.贷款比例（%）"], 75)
            self.assertEqual(p1_defs["设计费.三维设计"], "是")

            # 3) 双击空槽位（线路类型四）通过 POST /api/tizi/row 携带 row dict + slot_label 直接落格
            handled, mat = dispatch_harness_post(job, "/api/tizi/row", {
                "sheet": "基本信息",
                "mode": "segment",
                "project_id": "proj_1",
                "slot_label": "线路类型四",
                "row": {
                    "导线型号": "JL/G1A-300/40",
                    "线路亘长（km）": 3.2,
                    "导线架设.建设类型": "改建",
                },
            })
            self.assertTrue(handled)
            self.assertTrue(mat["ok"])
            new_idx = mat["row_idx"]
            self.assertEqual(mat["row"], new_idx)
            mat_row = job.pipe.store.get_sheet("基本信息")["rows"][new_idx]
            self.assertEqual(mat_row["project_id"], "proj_1")
            self.assertEqual(mat_row["out"]["线路段名称"], "线路类型四")
            self.assertEqual(mat_row["out"]["导线型号"], "JL/G1A-300/40")
            self.assertEqual(mat_row["out"]["线路亘长（km）"], 3.2)
            self.assertEqual(mat_row["out"]["导线架设.建设类型"], "改建")
            # 自动继承 proj_1 全部工程级字段（含 project_defaults）
            self.assertEqual(mat_row["out"]["单项工程名称"], "庄乔变～龙泉山变220kV线路")
            self.assertEqual(mat_row["out"]["是否为大跨越"], "大跨越")
            self.assertEqual(mat_row["out"]["建贷利息.贷款比例（%）"], 75)
            self.assertEqual(mat_row["out"]["设计费.三维设计"], "是")

            # 4) 回退 project-scoped 默认列同步回退所有子行
            rev = job.revert_cell(0, "是否为大跨越", sheet="基本信息")
            self.assertTrue(rev["ok"])
            basic_rows_after = job.pipe.store.get_sheet("基本信息")["rows"]
            for i in (0, 1, new_idx):
                self.assertIsNone(basic_rows_after[i]["out"].get("是否为大跨越"))

    def test_require_explicit_choice_blocks_bare_confirm(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = self._make_job(tmp)
            # row=2 的 汽车运距（km）= 0.015 带有 require_explicit_choice=True，空值直接确认必须报错拦截
            with self.assertRaises(TiziError) as ctx:
                job.edit_cell(2, "汽车运距（km）", value=None, sheet="基本信息", action="confirm")
            self.assertIn("禁止直接确认", str(ctx.exception))
            self.assertEqual(job.pipe.store.get_sheet("基本信息")["rows"][2]["out"]["汽车运距（km）"], 0.015)

            # 明确选择候选值 15.0 后允许确认通过
            ok_res = job.edit_cell(2, "汽车运距（km）", value=15.0, sheet="基本信息", action="confirm")
            self.assertTrue(ok_res["ok"])
            self.assertEqual(job.pipe.store.get_sheet("基本信息")["rows"][2]["out"]["汽车运距（km）"], 15)
            self.assertEqual(job.pipe.store.get_sheet("基本信息")["rows"][2]["prov"]["汽车运距（km）"]["status"], "confirmed")

    def test_table_and_status_projects_and_project_id_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = self._make_job(tmp)
            st = job.status_payload()
            self.assertEqual(len(st["projects"]), 2)
            self.assertEqual(st["projects"][0]["project_id"], "proj_1")
            self.assertEqual(st["projects"][1]["project_id"], "proj_2")

            # 不传筛选 -> 合并返回全部行
            all_towers = job.table_page(sheet="杆塔明细表")
            self.assertEqual(all_towers["filtered_total"], 2)
            self.assertEqual(len(all_towers["projects"]), 2)

            # 按 project_id=proj_1 筛选杆塔明细表
            p1_towers = job.table_page(sheet="杆塔明细表", project_id="proj_1")
            self.assertEqual(p1_towers["filtered_total"], 1)
            self.assertEqual(p1_towers["rows"][0]["cells"]["杆塔号"]["value"], "NA1")
            self.assertEqual(p1_towers["rows"][0]["cells"]["单项工程名称"]["value"], "庄乔变～龙泉山变220kV线路")

            # 按 project_id=proj_2 筛选基础库：应返回 proj_2 独占基础 + 共用基础（共 2 条）
            p2_lib = job.table_page(sheet="基础库", project_id="proj_2")
            lib_models = [r["cells"]["基础型号"]["value"] for r in p2_lib["rows"]]
            self.assertEqual(lib_models, ["SHARED-01", "WZ200"])

            # 按 project_name 筛选基本信息
            p2_basic = job.table_page(sheet="基本信息", project_name="红早线“π”接入龙泉山变110kV线路")
            self.assertEqual(p2_basic["filtered_total"], 1)
            self.assertEqual(p2_basic["rows"][0]["project_id"], "proj_2")

            # 结构设备材料表筛选 proj_1 时仍保留全工程汇总行
            p1_struct = job.table_page(sheet="结构设备材料表", project_id="proj_1")
            self.assertEqual(p1_struct["filtered_total"], 1)

    def test_excel_export_does_not_crash_with_virtual_columns(self):
        store = _build_multi_project_store()
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(export_single_workbook(store, [], tmp, audit_mode=False, include_aux_sheets=True))
            self.assertTrue(out_path.is_file())
            wb = openpyxl.load_workbook(out_path)
            # 验证物理列位没有被前导 virtual 列挤偏移：杆塔明细表 A4=线路段名称, B4=杆塔号
            ws_tower = wb["杆塔明细表"]
            self.assertEqual(ws_tower.cell(4, 1).value, "线路段1（220kV主干段）·10mm冰区")
            self.assertEqual(ws_tower.cell(4, 2).value, "NA1")
            # 基础库 A4=基础型号
            ws_lib = wb["基础库"]
            self.assertEqual(ws_lib.cell(4, 1).value, "WZ100")
            wb.close()
            # 复核溯源版导出同样不崩溃
            audit_path = Path(export_single_workbook(store, [], tmp, audit_mode=True, include_aux_sheets=True))
            self.assertTrue(audit_path.is_file())

    def test_line_segment_registry_multi_segment_project_index(self):
        basic_rows = [
            {
                "project_id": "proj_1", "sub_project_idx": 1,
                "out": {"单项工程名称": "工程一", "电压等级": "220kV", "线路段名称": "工程一·10mm", "回路类型": "单回路"},
            },
            {
                "project_id": "proj_1", "sub_project_idx": 1,
                "out": {"单项工程名称": "工程一", "电压等级": "220kV", "线路段名称": "工程一·15mm", "回路类型": "单回路"},
            },
            {
                "project_id": "proj_2", "sub_project_idx": 2,
                "out": {"单项工程名称": "工程二", "电压等级": "110kV", "线路段名称": "工程二·单回段", "回路类型": "单回路"},
            },
            {
                "project_id": "proj_2", "sub_project_idx": 2,
                "out": {"单项工程名称": "工程二", "电压等级": "110kV", "线路段名称": "工程二·双回段", "回路类型": "双回路"},
            },
        ]
        raw_towers = [
            {"out": {"杆塔号": "NA1", "杆塔型号": "1E2-ZM1"}},
            {"out": {"杆塔号": "NE1", "杆塔型号": "2B2-SJ1"}},
            {"out": {"杆塔号": "NF1", "杆塔型号": "1B2-ZM1"}},
        ]
        reg = LineSegmentRegistry.from_basic_and_towers(basic_rows, raw_towers)
        self.assertEqual(len(reg.segments), 4)
        # idx=2 必须落到 工程二，不能错位落到 工程一·15mm
        self.assertEqual(reg.for_subproject_index(2, "110kV"), "工程二·单回段")
        # 110kV 双回塔前缀 E -> 工程二·双回段，110kV 单回塔前缀 F -> 工程二·单回段
        self.assertEqual(reg.for_tower_prefix("E"), "工程二·双回段")
        self.assertEqual(reg.for_tower_prefix("F"), "工程二·单回段")
        self.assertEqual(reg.project_for_segment("工程二·双回段"), ("proj_2", "工程二"))

    def test_generator_transfer_hydrates_into_projects_and_materialized_rows(self):
        store = _build_multi_project_store()
        basic_sd = store.get_sheet("基本信息")
        # 模拟停电及转供电报告提取结果（24, 8, 23 台班）挂载在顶层 meta["generator_transfer"]
        basic_sd["meta"]["projects"] = {}
        basic_sd["meta"]["generator_transfer"] = {
            "available": True,
            "rel": "outage.pdf",
            "vehicle_items": [
                {"line": "庄乔变～龙泉山变220kV线路", "voltage_kv": "220kV", "qty": 24, "price_wan": None},
                {"line": "庄乔变～龙泉山变220kV线路·二段", "voltage_kv": "220kV", "qty": 8, "price_wan": 1.2},
                {"line": "红早线“π”接入龙泉山变110kV线路", "voltage_kv": "110kV", "qty": 23, "price_wan": None},
            ],
            "diesel_items": [],
        }

        store.sync_project_metadata_and_links()

        projs = basic_sd["meta"]["projects"]
        p1_gt = projs["proj_1"]["generator_transfer"]
        p2_gt = projs["proj_2"]["generator_transfer"]
        for gt in (p1_gt, p2_gt):
            self.assertIsInstance(gt, dict)
            self.assertIn("vehicle_items", gt)
            self.assertIn("diesel_items", gt)
            self.assertIsInstance(gt["confirmed"], bool)
            self.assertIn("note", gt)

        self.assertEqual([it["qty"] for it in p1_gt["vehicle_items"]], [24, 8])
        self.assertEqual([it["price_wan"] for it in p1_gt["vehicle_items"]], [None, 1.2])
        self.assertEqual([it["qty"] for it in p2_gt["vehicle_items"]], [23])

        # 已物化子行 out 中同步镜像 CS:CU 槽位值
        rows = basic_sd["rows"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["out"]["发电机转供.类型"], "发电车（台班）")
        self.assertEqual(rows[0]["out"]["发电机转供.数量"], 24)
        self.assertIsNone(rows[0]["out"]["发电机转供.价格（万元）"])
        self.assertEqual(rows[1]["out"]["发电机转供.类型"], "发电车（台班）")
        self.assertEqual(rows[1]["out"]["发电机转供.数量"], 8)
        self.assertEqual(rows[1]["out"]["发电机转供.价格（万元）"], 1.2)
        self.assertEqual(rows[2]["out"]["发电机转供.类型"], "发电车（台班）")
        self.assertEqual(rows[2]["out"]["发电机转供.数量"], 23)

        # 顶层 meta["generator_transfer"] 保持完整聚合（24 + 8 + 23 = 55）
        top_gt = basic_sd["meta"]["generator_transfer"]
        self.assertEqual([it["qty"] for it in top_gt["vehicle_items"]], [24, 8, 23])
        self.assertEqual(top_gt["vehicle_total_qty"], 55)

    def test_edit_generator_transfer_slots_without_bogus_segment_rows_and_export_excel(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = self._make_job(tmp)
            basic_sd = job.pipe.store.get_sheet("基本信息")
            initial_row_count = len(basic_sd["rows"])
            self.assertEqual(initial_row_count, 3)

            # 1) 编辑 proj_1 槽位 1（发电车）数量与价格（万元）
            r1 = job.edit_cell(
                0, "发电机转供.数量", 16,
                sheet="基本信息", project_id="proj_1", slot_idx=1,
            )
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["slot_idx"], 1)
            r2 = job.edit_cell(
                0, "发电机转供.价格（万元）", 0.85,
                sheet="基本信息", project_id="proj_1", slot_idx=1,
            )
            self.assertTrue(r2["ok"])

            # 2) 编辑 proj_1 槽位 6（柴油发电机，超出当前 2 条线路类型）-> 绝不新增虚假线路类型行
            r3 = job.edit_cell(
                0, "发电机转供.数量", 5,
                sheet="基本信息", project_id="proj_1", slot_idx=6,
            )
            self.assertTrue(r3["ok"])
            self.assertEqual(r3["slot_idx"], 6)
            self.assertEqual(r3["cell"]["value"], 5)
            r4 = job.edit_cell(
                0, "发电机转供.价格（万元）", 0.45,
                sheet="基本信息", project_id="proj_1", slot_idx=6,
            )
            self.assertTrue(r4["ok"])

            # 3) 确认槽位 1（action="confirm"）
            r5 = job.edit_cell(
                0, "发电机转供.数量", None,
                sheet="基本信息", action="confirm", project_id="proj_1", slot_idx=1,
            )
            self.assertTrue(r5["ok"])
            self.assertEqual(r5["status"], "confirmed")

            # 确认行数严格未增加，无虚假 线路类型 行
            self.assertEqual(len(basic_sd["rows"]), initial_row_count)

            # 校验 proj_1["generator_transfer"] 与 seg_rows[1]["out"]
            p1_gt = basic_sd["meta"]["projects"]["proj_1"]["generator_transfer"]
            self.assertTrue(p1_gt["confirmed"])
            self.assertEqual(len(p1_gt["vehicle_items"]), 2)
            self.assertIsNone(p1_gt["vehicle_items"][0]["qty"])
            self.assertEqual(p1_gt["vehicle_items"][1]["qty"], 16)
            self.assertEqual(p1_gt["vehicle_items"][1]["price_wan"], 0.85)
            self.assertEqual(len(p1_gt["diesel_items"]), 1)
            self.assertEqual(p1_gt["diesel_items"][0]["qty"], 5)
            self.assertEqual(p1_gt["diesel_items"][0]["price_wan"], 0.45)

            self.assertEqual(basic_sd["rows"][1]["out"]["发电机转供.类型"], "发电车（台班）")
            self.assertEqual(basic_sd["rows"][1]["out"]["发电机转供.数量"], 16)
            self.assertEqual(basic_sd["rows"][1]["out"]["发电机转供.价格（万元）"], 0.85)

            # 校验顶层 meta["generator_transfer"] 准确聚合（跳过空占位，避免污染 CS4:CU15）
            top_gt = basic_sd["meta"]["generator_transfer"]
            self.assertEqual(len(top_gt["vehicle_items"]), 1)
            self.assertEqual(top_gt["vehicle_items"][0]["qty"], 16)
            self.assertEqual(top_gt["vehicle_items"][0]["price_wan"], 0.85)
            self.assertEqual(len(top_gt["diesel_items"]), 1)
            self.assertEqual(top_gt["diesel_items"][0]["qty"], 5)
            self.assertEqual(top_gt["diesel_items"][0]["price_wan"], 0.45)

            # 4) 校验 Excel 标准版与复核版导出成功且 CS4:CU15 回填准确
            std_path = Path(export_single_workbook(job.pipe.store, [], tmp, audit_mode=False, include_aux_sheets=True))
            self.assertTrue(std_path.is_file())
            wb = openpyxl.load_workbook(std_path)
            try:
                ws = wb["基本信息"]
                self.assertEqual(ws.cell(4, 97).value, "发电车（台班）")
                self.assertEqual(ws.cell(4, 98).value, 16)
                self.assertAlmostEqual(ws.cell(4, 99).value, 0.85, places=4)
                self.assertEqual(ws.cell(10, 97).value, "柴油发电机")
                self.assertEqual(ws.cell(10, 98).value, 5)
                self.assertAlmostEqual(ws.cell(10, 99).value, 0.45, places=4)
            finally:
                wb.close()
            audit_path = Path(export_single_workbook(job.pipe.store, [], tmp, audit_mode=True, include_aux_sheets=True))
            self.assertTrue(audit_path.is_file())

            # 5) 清空槽位 6 后应自动裁剪尾部全空项
            job.edit_cell(0, "发电机转供.数量", "", sheet="基本信息", project_id="proj_1", slot_idx=6)
            job.edit_cell(0, "发电机转供.价格（万元）", "", sheet="基本信息", project_id="proj_1", slot_idx=6)
            self.assertEqual(basic_sd["meta"]["projects"]["proj_1"]["generator_transfer"]["diesel_items"], [])
            self.assertEqual(basic_sd["meta"]["generator_transfer"]["diesel_items"], [])


if __name__ == "__main__":
    unittest.main()
