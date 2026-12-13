# -*- coding: utf-8 -*-
"""《杆塔明细表》58 列母版 Schema、单工程统计、双层校验、多跨越 CRUD、BC:BF 编辑与无污染导出单测。"""
from __future__ import annotations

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
    export_single_workbook,
    get_cached_template_enums,
)


def _excel_resolved_cell(ws, r: int, c: int):
    v = ws.cell(r, c).value
    if v is not None:
        return v
    for m in ws.merged_cells.ranges:
        if m.min_row <= r <= m.max_row and m.min_col <= c <= m.max_col:
            return ws.cell(m.min_row, m.min_col).value
    return None


def _build_job_with_multi_project_towers(tmp_dir: str) -> TiziJob:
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

    # 故意交错 proj_2 与 proj_1 的塔位顺序以验证按单项工程稳定排序
    store.set_sheet(
        "杆塔明细表",
        [
            {
                "row_id": "T_P2_1",
                "out": {
                    "线路段名称": "线路段2·双回段",
                    "杆塔号": "D1",
                    "杆塔型号": "V3-1B2Y7-GFJ",
                    "基数": 1,
                    "杆塔.全重(t)": 12.5,
                    "地脚螺栓（kg）": 400,
                    "接地装置.常规接地镀锌接地材料重量（t）": 0.25,
                    "杆塔类型": "钢管杆",
                    "钢管杆.分段数": 3,
                    "钢管杆.杆数": "单杆",
                    "钢管杆.杆结构型式": "分段式",
                    "是否含高强钢": "否",
                },
                "prov": {
                    "杆塔号": make_prov("extract", status="confirmed", machine_value="D1"),
                    "地脚螺栓（kg）": make_prov("derive", status="pending", machine_value=400),
                },
            },
            {
                "row_id": "T_P1_1",
                "out": {
                    "线路段名称": "线路段1·10mm冰区",
                    "杆塔号": "A1",
                    "杆塔型号": "V3-2E1Y7-Z2",
                    "基数": 1,
                    "杆塔.全重(t)": 8.0,
                    "地脚螺栓（kg）": 300,
                    "接地装置.常规接地镀锌接地材料重量（t）": 0.20,
                    "交叉跨越.障碍物种类": "高压电力线",
                    "交叉跨越.电压等级": "35kV",
                    "交叉跨越.回路类型": "单回路",
                    "交叉跨越.跨越方式": "脚手架带电跨越",
                    "交叉跨越.跨越数量": 1,
                    "杆塔类型": "角钢塔",
                    "是否含高强钢": "是",
                    "高强钢型号": "Q420",
                    "是否刷漆": "否",
                    "紧凑型塔": "否",
                    "拉线塔": "否",
                    "水平接地体.类型": "一般接地体",
                },
                "prov": {
                    "杆塔号": make_prov("extract", status="confirmed", machine_value="A1"),
                    "交叉跨越.障碍物种类": make_prov("extract", status="confirmed", machine_value="高压电力线"),
                },
                "crossing_items": [
                    {
                        "obstacle": "高压电力线",
                        "voltage": "35kV",
                        "circuit": "单回路",
                        "method": "脚手架带电跨越",
                        "count": 1,
                    },
                    {
                        "obstacle": "一般公路(双向4车道以内)",
                        "voltage": None,
                        "circuit": None,
                        "method": "脚手架普通跨越",
                        "count": 2,
                    },
                ],
            },
            {
                "row_id": "T_P1_2",
                "out": {
                    "线路段名称": "线路段1·15mm冰区",
                    "杆塔号": "A2",
                    "杆塔型号": "V3-2E1Y5-J1",
                    "基数": 1,
                    "线路转角度数（耐张），直线塔不填": 15,
                    "杆塔.全重(t)": 10.0,
                    "地脚螺栓（kg）": 500,
                    "接地装置.常规接地镀锌接地材料重量（t）": 0.30,
                    "杆塔类型": "角钢塔",
                },
                "prov": {
                    "杆塔号": make_prov("extract", status="confirmed", machine_value="A2"),
                    "杆塔.全重(t)": make_prov("extract", status="conflict", machine_value=10.0),
                },
            },
            {
                "row_id": "T_P2_2",
                "out": {
                    "线路段名称": "线路段2·双回段",
                    "杆塔号": "D2",
                    "杆塔型号": "V3-1B2Y7-Z1",
                    "基数": 1,
                    "杆塔.全重(t)": 6.5,
                    "地脚螺栓（kg）": 200,
                    "接地装置.常规接地镀锌接地材料重量（t）": 0.15,
                    "杆塔类型": "角钢塔",
                },
                "prov": {
                    "杆塔号": make_prov("extract", status="confirmed", machine_value="D2"),
                },
            },
        ],
        meta={
            "online_monitors": {
                "devices": [
                    {
                        "device_type": "覆冰在线监测装置",
                        "qty": 3,
                        "by_segment": {"线路段1·15mm冰区": 2, "线路段2·双回段": 1},
                    }
                ],
                "components": [],
                "total_device_qty": 3,
                "components_itemized": False,
            }
        },
    )

    store.set_sheet("基础明细表", [
        {
            "row_id": "F1",
            "out": {"线路段名称": "线路段1·10mm冰区", "杆塔号": "A1", "基数": 1},
            "prov": {},
        }
    ])
    store.set_sheet("勘测信息一览表", [
        {
            "row_id": "S1",
            "out": {"线路段名称": "线路段1·10mm冰区", "杆塔号": "A1"},
            "prov": {},
        }
    ])
    store.set_sheet(
        "结构设备材料表",
        [],
        meta={
            "angle_tower_t": 24.5,
            "steel_pole_t": 12.5,
            "anchor_bolt_t": 1.4,
            "per_project_struct_bench": {
                "proj_1": {
                    "project_id": "proj_1",
                    "project_name": "220kV庄龙主干线",
                    "angle_tower_t": 18.0,
                    "steel_pole_t": 0.0,
                    "anchor_bolt_t": 0.8,
                },
                "proj_2": {
                    "project_id": "proj_2",
                    "project_name": "110kV红早π接线",
                    "angle_tower_t": 6.5,
                    "steel_pole_t": 12.5,
                    "anchor_bolt_t": 0.6,
                },
            },
        },
    )
    store.sync_project_metadata_and_links()

    proj_dir = Path(tmp_dir) / "drawings"
    proj_dir.mkdir(exist_ok=True)
    job = TiziJob(Path(tmp_dir) / "job")
    job.open_folder(str(proj_dir))
    job.pipe.store = store
    job.pipe.workbook_checks = job.pipe.recompute_workbook_checks()
    return job


class TestTowerTableV2(unittest.TestCase):
    def test_schema_58_physical_cols_exact_match_template(self):
        cols = SHEET_SCHEMAS["杆塔明细表"]["columns"]
        self.assertEqual(len(cols), 59)  # 1 virtual + 58 physical
        self.assertTrue(cols[0]["virtual"])
        self.assertEqual(cols[0]["key"], "单项工程名称")
        self.assertIsNone(cols[0]["col_idx"])

        phys = [c for c in cols if not c.get("virtual")]
        self.assertEqual(len(phys), 58)
        self.assertEqual([c["col_idx"] for c in phys], list(range(1, 59)))

        wb = openpyxl.load_workbook(DEFAULT_TEMPLATE_PATH, data_only=True)
        try:
            ws = wb["杆塔明细表"]
            for c in phys:
                ci = c["col_idx"]
                exp_r1 = str(_excel_resolved_cell(ws, 1, ci) or "").strip()
                exp_r2 = str(_excel_resolved_cell(ws, 2, ci) or "").strip()
                raw_r3 = ws.cell(3, ci).value
                exp_r3 = str(raw_r3).strip() if raw_r3 is not None else ""
                self.assertEqual(c["header_r1"], exp_r1, f"Col {ci} header_r1 mismatch")
                self.assertEqual(c["header_r2"], exp_r2, f"Col {ci} header_r2 mismatch")
                self.assertEqual(c["header_r3"], exp_r3, f"Col {ci} header_r3 mismatch")
                self.assertEqual(c["is_default"], ci >= 20, f"Col {ci} is_default mismatch")
                self.assertEqual(
                    c["scope"],
                    "project_monitor" if ci >= 55 else "tower",
                    f"Col {ci} scope mismatch",
                )
        finally:
            wb.close()

        by_key = {c["key"]: c for c in phys}
        self.assertEqual(by_key["是否高低腿"]["options"], ["是", "否"])
        self.assertEqual(by_key["交叉跨越.障碍物种类"]["header_r2"], "交叉跨越障碍物种类")
        self.assertEqual(by_key["交叉跨越.障碍物种类"]["header_r3"], "")
        self.assertEqual(by_key["交叉跨越.电压等级"]["header_r2"], "电力线障碍物专有属性")
        self.assertEqual(by_key["交叉跨越.回路类型"]["header_r2"], "电力线障碍物专有属性")
        self.assertEqual(by_key["交叉跨越.跨越方式"]["header_r2"], "跨越方式")
        self.assertEqual(by_key["交叉跨越.跨越数量"]["header_r2"], "跨越数量（处）")
        self.assertEqual(by_key["高强钢型号"]["options"], ["Q345", "Q390", "Q420"])
        self.assertEqual(len(by_key["在线监测装置.安装组件类型"]["options"]), 7)
        self.assertGreaterEqual(sum(1 for c in phys if c.get("options")), 20)

    def test_table_page_always_59_cols_project_order_and_untruncated_stats(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_job_with_multi_project_towers(td)

            # 1) 即使 show_defaults=False 且 limit=2 分页截断，也固定返回全部 59 列与全量 project_stats
            page = job.table_page(sheet="杆塔明细表", offset=0, limit=2, show_defaults=False)
            self.assertTrue(page["show_defaults"])
            self.assertEqual(len(page["columns"]), 59)
            self.assertEqual(len(page["rows"]), 2)

            # 验证稳定排序：proj_1 (A1, A2) 在前，proj_2 (D1, D2) 在后
            all_rows = job.pipe.store.get_sheet("杆塔明细表")["rows"]
            self.assertEqual([r["out"]["杆塔号"] for r in all_rows], ["A1", "A2", "D1", "D2"])
            self.assertEqual([r["project_id"] for r in all_rows], ["proj_1", "proj_1", "proj_2", "proj_2"])

            # 验证 crossing_items 已返回在分页行上
            row0_cross = page["rows"][0]["crossing_items"]
            self.assertEqual(len(row0_cross), 2)
            self.assertEqual(row0_cross[0]["obstacle"], "高压电力线")
            self.assertEqual(row0_cross[0]["交叉跨越.障碍物种类"], "高压电力线")
            self.assertEqual(row0_cross[1]["count"], 2)

            # 验证 project_stats 覆盖所有工程（不受 limit=2 截断）
            pstats = page["project_stats"]
            self.assertIn("proj_1", pstats)
            self.assertIn("proj_2", pstats)
            s1 = pstats["proj_1"]
            self.assertEqual(s1["tower_count"], 2)
            self.assertAlmostEqual(s1["total_weight_t"], 18.0)
            self.assertAlmostEqual(s1["angle_weight_t"], 18.0)
            self.assertAlmostEqual(s1["pole_weight_t"], 0.0)
            self.assertAlmostEqual(s1["bolt_kg"], 800.0)
            self.assertAlmostEqual(s1["ground_weight_t"], 0.5)
            self.assertEqual(s1["crossing_count"], 3)  # 1 + 2
            self.assertEqual(s1["conflict_count"], 1)

            s2 = pstats["proj_2"]
            self.assertEqual(s2["tower_count"], 2)
            self.assertAlmostEqual(s2["total_weight_t"], 19.0)
            self.assertAlmostEqual(s2["angle_weight_t"], 6.5)
            self.assertAlmostEqual(s2["pole_weight_t"], 12.5)
            self.assertAlmostEqual(s2["bolt_kg"], 600.0)
            self.assertEqual(s2["pending_count"], 1)

            # 验证 legacy online_monitors 已按 by_segment 水合至 online_monitors_by_project
            mon_bp = page["meta"]["online_monitors_by_project"]
            self.assertEqual(mon_bp["proj_1"]["total_device_qty"], 2)
            self.assertEqual(mon_bp["proj_2"]["total_device_qty"], 1)

    def test_edit_bc_bf_monitors_per_project_and_mirror(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_job_with_multi_project_towers(td)

            res1 = job.edit_cell(
                0, "在线监测装置.装置类型", "微气象在线监测装置",
                sheet="杆塔明细表", project_id="proj_1", slot_idx=1,
            )
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["project_id"], "proj_1")
            self.assertEqual(res1["slot_idx"], 1)

            res2 = job.edit_cell(
                0, "在线监测装置.装置数量", 4,
                sheet="杆塔明细表", project_id="proj_1", slot_idx=1,
            )
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["meta"]["online_monitors_by_project"]["proj_1"]["total_device_qty"], 6)
            # 顶层 online_monitors 镜像同步（proj_1: 2+4 + proj_2: 1 = 7）
            self.assertEqual(res2["meta"]["online_monitors"]["total_device_qty"], 7)

            res3 = job.edit_cell(
                0, "在线监测装置.组件数量", 6,
                sheet="杆塔明细表", project_id="proj_1", slot_idx=0,
            )
            self.assertTrue(res3["ok"])
            comp0 = res3["meta"]["online_monitors_by_project"]["proj_1"]["components"][0]
            self.assertEqual(comp0["component_type"], "蓄电池")
            self.assertEqual(comp0["qty"], 6)
            self.assertTrue(comp0["explicit"])

    def test_crossing_crud_and_bidirectional_sync(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_job_with_multi_project_towers(td)

            # 1) add 第 3 条跨越 via HTTP 路由分发
            handled, add_res = dispatch_harness_post(job, "/api/tizi/crossing", {
                "row": 0,
                "op": "add",
                "data": {
                    "交叉跨越.障碍物种类": "河流(河宽50m以内)",
                    "交叉跨越.跨越方式": "无跨越架索道封网式跨越",
                    "交叉跨越.跨越数量": 1,
                },
            })
            self.assertTrue(handled)
            self.assertTrue(add_res["ok"])
            self.assertEqual(len(add_res["crossing_items"]), 3)
            self.assertEqual(add_res["project_stats"]["proj_1"]["crossing_count"], 4)

            # 2) edit 首条跨越，验证反向同步主行 out O:S 且保留 revisions
            handled, ed_res = dispatch_harness_post(job, "/api/tizi/crossing", {
                "row": 0,
                "op": "edit",
                "crossing_idx": 0,
                "data": {"交叉跨越.电压等级": "110kV", "交叉跨越.跨越数量": 2},
            })
            self.assertTrue(handled)
            self.assertEqual(ed_res["out"]["交叉跨越.电压等级"], "110kV")
            self.assertEqual(ed_res["out"]["交叉跨越.跨越数量"], 2)
            self.assertTrue(ed_res["prov"]["交叉跨越.电压等级"]["revisions"])

            # 3) delete 首条跨越，原第 2 条提升为 crossing_items[0] 并同步至 out O:S
            handled, del_res = dispatch_harness_post(job, "/api/tizi/crossing", {
                "row": 0,
                "op": "delete",
                "crossing_idx": 0,
            })
            self.assertTrue(handled)
            self.assertEqual(len(del_res["crossing_items"]), 2)
            self.assertEqual(del_res["out"]["交叉跨越.障碍物种类"], "一般公路(双向4车道以内)")
            self.assertEqual(del_res["out"]["交叉跨越.跨越数量"], 2)

    def test_add_row_project_bound_and_segment_cascade(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_job_with_multi_project_towers(td)

            # 1) [+ 本工程增塔] 绑定 proj_2
            handled, res = dispatch_harness_post(job, "/api/tizi/row", {
                "sheet": "杆塔明细表",
                "project_id": "proj_2",
                "initial_out": {"杆塔号": "D3"},
            })
            self.assertTrue(handled)
            self.assertTrue(res["ok"])
            self.assertEqual(res["project_id"], "proj_2")
            t_rows = job.pipe.store.get_sheet("杆塔明细表")["rows"]
            new_r = t_rows[res["row"]]
            self.assertEqual(new_r["project_id"], "proj_2")
            self.assertEqual(new_r["out"]["单项工程名称"], "110kV红早π接线")
            self.assertEqual(new_r["out"]["线路段名称"], "线路段2·双回段")
            self.assertEqual(new_r["out"]["基数"], 1)

            # 2) 编辑 A1 的线路段名称 -> 迁至 proj_2，级联更新基础明细表/勘测信息一览表
            res_mv = job.edit_cell(0, "线路段名称", "线路段2·双回段", sheet="杆塔明细表")
            self.assertTrue(res_mv["ok"])
            self.assertEqual(res_mv["project_id"], "proj_2")
            fdn_r0 = job.pipe.store.get_sheet("基础明细表")["rows"][0]
            surv_r0 = job.pipe.store.get_sheet("勘测信息一览表")["rows"][0]
            self.assertEqual(fdn_r0["project_id"], "proj_2")
            self.assertEqual(fdn_r0["out"]["单项工程名称"], "110kV红早π接线")
            self.assertEqual(surv_r0["project_id"], "proj_2")
            self.assertEqual(surv_r0["out"]["单项工程名称"], "110kV红早π接线")

    def test_per_project_checks_chk01_03_04_09(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_job_with_multi_project_towers(td)
            by_code = {c["code"]: c for c in job.pipe.recompute_workbook_checks()}

            for code in ("CHK-01", "CHK-03", "CHK-04", "CHK-09"):
                self.assertIn(code, by_code, f"Missing {code}")
                pp = by_code[code].get("per_project")
                self.assertIsInstance(pp, list)
                self.assertEqual([x["project_id"] for x in pp], ["proj_1", "proj_2"])

            chk03_p = {x["project_id"]: x for x in by_code["CHK-03"]["per_project"]}
            self.assertAlmostEqual(chk03_p["proj_1"]["actual"], 18.0)
            self.assertAlmostEqual(chk03_p["proj_1"]["expect"], 18.0)
            self.assertTrue(chk03_p["proj_1"]["ok"])
            self.assertAlmostEqual(chk03_p["proj_2"]["actual"], 6.5)
            self.assertTrue(chk03_p["proj_2"]["ok"])

            chk04_p = {x["project_id"]: x for x in by_code["CHK-04"]["per_project"]}
            self.assertAlmostEqual(chk04_p["proj_2"]["actual"], 12.5)
            self.assertAlmostEqual(chk04_p["proj_2"]["expect"], 12.5)
            self.assertTrue(chk04_p["proj_2"]["ok"])

            chk09_p = {x["project_id"]: x for x in by_code["CHK-09"]["per_project"]}
            self.assertAlmostEqual(chk09_p["proj_1"]["actual"], 0.8)
            self.assertAlmostEqual(chk09_p["proj_1"]["expect"], 0.8)
            self.assertTrue(chk09_p["proj_1"]["ok"])
            self.assertAlmostEqual(chk09_p["proj_2"]["actual"], 0.6)
            self.assertTrue(chk09_p["proj_2"]["ok"])

    def test_export_no_blind_ac_al_contamination_and_dv_enums(self):
        enums = get_cached_template_enums()
        for col_key in (
            "是否高低腿",
            "钢管杆.杆数",
            "钢管杆.杆结构型式",
            "混凝土杆.杆数",
            "混凝土杆.杆结构型式",
            "混凝土杆.是否套筒",
            "拉线.连接方式",
            "是否含高强钢",
            "高强钢型号",
            "是否刷漆",
            "紧凑型塔",
            "拉线塔",
            "水平接地体.类型",
            "水平接地体.是否使用降阻剂",
            "垂直接地体.类型",
            "在线监测装置.安装组件类型",
        ):
            self.assertIn(("杆塔明细表", col_key), enums, f"Enum missing for {col_key}")

        with tempfile.TemporaryDirectory() as td:
            job = _build_job_with_multi_project_towers(td)
            out_xlsx = export_single_workbook(
                job.pipe.store,
                job.pipe.workbook_checks,
                td,
                audit_mode=False,
                filename="standard.xlsx",
            )

            wb = openpyxl.load_workbook(out_xlsx, data_only=False)
            try:
                ws = wb["杆塔明细表"]
                # Row 4 = A1 (角钢塔, 含2条跨越 -> Row 5 为跨越续行), Row 6 = A2 (角钢塔), Row 7 = D1 (钢管杆)
                self.assertEqual(ws.cell(4, 2).value, "A1")
                # 角钢塔 AC..AL (Col 29..38) 和 AM..AP (Col 39..42) 必须全部留空，绝不被 R4 样例污染
                for col_i in range(29, 43):
                    self.assertIsNone(
                        ws.cell(4, col_i).value,
                        f"Angle tower A1 col {col_i} contaminated with {ws.cell(4, col_i).value!r}",
                    )
                # 角钢塔显式值 AQ/AR/AW 正常写出
                self.assertEqual(ws.cell(4, 43).value, "是")
                self.assertEqual(ws.cell(4, 44).value, "Q420")
                self.assertEqual(ws.cell(4, 49).value, "一般接地体")

                # A2 (Row 6, 角钢塔，未填 AQ/AR/AW) 不应被 R4 盲目写入 AQ='是' 或 AC='3'
                self.assertEqual(ws.cell(6, 2).value, "A2")
                self.assertIsNone(ws.cell(6, 29).value)
                self.assertIsNone(ws.cell(6, 43).value)

                # D1 (Row 7, 钢管杆) 保留显式 AC:AE，但混凝土杆 AH:AL 留空
                self.assertEqual(ws.cell(7, 2).value, "D1")
                self.assertEqual(ws.cell(7, 29).value, 3)
                self.assertEqual(ws.cell(7, 30).value, "单杆")
                self.assertEqual(ws.cell(7, 31).value, "分段式")
                self.assertEqual(ws.cell(7, 43).value, "否")
                for col_i in range(34, 39):
                    self.assertIsNone(ws.cell(7, col_i).value)

                # 验证 J 列 是否高低腿 DataValidation 修复为 "是,否"
                j_dvs = [dv for dv in ws.data_validations.dataValidation if "J4" in str(dv.sqref)]
                self.assertTrue(j_dvs)
                self.assertEqual(j_dvs[0].formula1, '"是,否"')
            finally:
                wb.close()


if __name__ == "__main__":
    unittest.main()
