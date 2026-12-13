# -*- coding: utf-8 -*-
"""核心四表导出保真、project_id 分卷并行导出与批量审核接口单元测试。"""
from __future__ import annotations

import inspect
import json
import tempfile
import unittest
from pathlib import Path

import openpyxl

from tizi import template_writer
from tizi.api.routes import dispatch_harness_post
from tizi.job import MAX_PERSISTED_LOGS, TiziJob
from tizi.provenance import make_prov
from tizi.store import ProjectTiziStore
from tizi.template_writer import (
    export_project_split_workbooks,
    export_single_workbook,
    split_store_by_project,
)


def _make_job_with_store(tmp_dir: Path, store: ProjectTiziStore) -> TiziJob:
    job = TiziJob(tmp_dir)
    job._ensure_defaults(force=True)
    job.pipe = job._new_pipeline()
    job.pipe.store = store
    job.pipe.recompute_workbook_checks()
    return job


class TestCore4ExportAndBatchAPIs(unittest.TestCase):
    """覆盖 P0#2 导出保真、P2#7 project_id 分卷+并行导出+精简 job.json、P1#5/6 批量接口与去重计数。"""

    def test_basic_info_five_edits_persist_merged_and_split_p1(self):
        """P0#2：5 处曾静默丢失的《基本信息》编辑（含 80+ 默认列与分工程地形/发电车）在合卷与 P1 分卷中 100% 持久化。"""
        store = ProjectTiziStore()
        store.set_sheet(
            "基本信息",
            [
                {
                    "project_id": "proj_1",
                    "out": {
                        "单项工程名称": "220kV青山至绿水线路工程",
                        "电压等级": "220kV",
                        "设计阶段": "施工图预算",
                        "线路段名称": "220kV青山段（10mm冰区）",
                        "回路类型": "同塔双回路",
                        "导线型号": "JL/G1A-400/35",
                        "线路亘长（km）": 20.0,
                        "人力运距（km）": 0.5,
                        "汽车运距（km）": 12.0,
                        "省份和地区": "云南 ",
                        "丘陵（%）": 34.0,
                        "一般山地（%）": 66.0,
                        "冰区（mm）": 10,
                    },
                    "prov": {},
                },
                {
                    "project_id": "proj_1",
                    "out": {
                        "单项工程名称": "220kV青山至绿水线路工程",
                        "电压等级": "220kV",
                        "设计阶段": "施工图预算",
                        "线路段名称": "220kV青山段（15mm冰区）",
                        "回路类型": "同塔双回路",
                        "导线型号": "JL/G1A-400/35",
                        "线路亘长（km）": 10.0,
                        "人力运距（km）": 0.5,
                        "汽车运距（km）": 12.0,
                        "省份和地区": "云南 ",
                        "丘陵（%）": 34.0,
                        "一般山地（%）": 66.0,
                        "冰区（mm）": 15,
                    },
                    "prov": {},
                },
                {
                    "project_id": "proj_2",
                    "out": {
                        "单项工程名称": "110kV白云支线工程",
                        "电压等级": "110kV",
                        "设计阶段": "施工图预算",
                        "线路段名称": "110kV白云段",
                        "回路类型": "单回路",
                        "导线型号": "JL/G1A-240/30",
                        "线路亘长（km）": 10.0,
                        "人力运距（km）": 0.4,
                        "汽车运距（km）": 8.0,
                        "省份和地区": "云南 ",
                        "丘陵（%）": 30.0,
                        "一般山地（%）": 70.0,
                        "冰区（mm）": 10,
                    },
                    "prov": {},
                },
            ],
            meta={
                "generator_transfer": {
                    "vehicle_items": [
                        {"kind": "发电车（台班）", "qty": 24, "price_wan": None, "project_id": "proj_1", "line": "220kV青山至绿水线路工程"},
                        {"kind": "发电车（台班）", "qty": 8, "price_wan": None, "project_id": "proj_2", "line": "110kV白云支线工程"},
                    ],
                    "diesel_items": [],
                }
            },
        )
        store.sync_project_metadata_and_links()

        # 模拟 5 处人工编辑 + proj_1 发电车单价补录
        store.edit_cell("基本信息", 0, "编制基准期", "2026年09月")
        store.edit_cell("基本信息", 0, "导线架设.引绳展放方式", "动力伞展放")
        store.edit_cell("基本信息", 0, "勘察费.工程复杂程度.地形", "Ⅱ")
        store.edit_cell("基本信息", 0, "设计费.三维设计", "是")
        store.edit_cell(
            "基本信息", 0, "丘陵（%）", 45.0,
            terrain_type="运输地形", project_id="proj_1",
        )
        store.edit_cell(
            "基本信息", 0, "发电机转供.价格（万元）", 1.8,
            slot_idx=0, project_id="proj_1",
        )

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            merged_path = export_single_workbook(store, [], out_dir, audit_mode=False, filename="tizi_standard.xlsx")
            split_paths = export_project_split_workbooks(store, [], out_dir)
            self.assertEqual(len(split_paths), 2)

            # 1) 验证合卷 tizi_standard.xlsx
            wb_m = openpyxl.load_workbook(merged_path)
            try:
                ws_m = wb_m["基本信息"]
                self.assertEqual(ws_m.cell(4, 21).value, "2026年09月")       # U4 编制基准期
                self.assertEqual(ws_m.cell(4, 31).value, "动力伞展放")       # AE4 引绳展放方式(行0已改)
                self.assertEqual(ws_m.cell(5, 31).value, "飞行器展放")       # AE5 行1保留良性默认
                self.assertEqual(ws_m.cell(4, 74).value, "Ⅱ")               # BV4 勘察费.复杂程度.地形
                self.assertEqual(ws_m.cell(4, 87).value, "是")              # CI4 设计费.三维设计
                # 合卷地形：架线=(30*34+10*30)/40=33.0，运输=(30*45+10*30)/40=41.2 (round 41.2/41.3)
                self.assertAlmostEqual(float(ws_m.cell(4, 13).value), 33.0, places=1)
                self.assertAlmostEqual(float(ws_m.cell(8, 13).value), 41.2, delta=0.11)
                self.assertNotEqual(ws_m.cell(8, 13).value, ws_m.cell(4, 13).value)
                # 保护 CA4:CC15 / CN4:CP15 / CW4:CX15 固定模板文本
                self.assertEqual(ws_m.cell(4, 79).value, "35kV及以下送电工程")
                self.assertEqual(ws_m.cell(4, 92).value, "气象组合种类")
                self.assertEqual(ws_m.cell(4, 101).value, "环境影响评价费用")
            finally:
                wb_m.close()

            # 2) 验证分卷 P1 (proj_1) 完整保留 5 项修改 + 独立运输地形 45% + 独立发电车单价 1.8
            p1_path = next(p for p in split_paths if "_P1_" in Path(p).name)
            p2_path = next(p for p in split_paths if "_P2_" in Path(p).name)
            wb_p1 = openpyxl.load_workbook(p1_path)
            try:
                ws_p1 = wb_p1["基本信息"]
                self.assertEqual(ws_p1.cell(4, 21).value, "2026年09月")
                self.assertEqual(ws_p1.cell(4, 31).value, "动力伞展放")
                self.assertEqual(ws_p1.cell(5, 31).value, "飞行器展放")
                self.assertEqual(ws_p1.cell(4, 74).value, "Ⅱ")
                self.assertEqual(ws_p1.cell(4, 87).value, "是")
                # P1 架线地形保持 34%，运输地形独立保留 45%
                self.assertEqual(ws_p1.cell(4, 13).value, 34.0)
                self.assertEqual(ws_p1.cell(8, 13).value, 45.0)
                # P1 发电车独立保留 24 台班 / 1.8 万元（绝不混入 P2 的 8 台班）
                self.assertEqual(ws_p1.cell(4, 98).value, 24)
                self.assertEqual(ws_p1.cell(4, 99).value, 1.8)
                self.assertIsNone(ws_p1.cell(5, 98).value)
            finally:
                wb_p1.close()

            # 3) 验证分卷 P2 (proj_2) 无跨工程污染
            wb_p2 = openpyxl.load_workbook(p2_path)
            try:
                ws_p2 = wb_p2["基本信息"]
                self.assertEqual(ws_p2.cell(4, 13).value, 30.0)
                self.assertEqual(ws_p2.cell(8, 13).value, 30.0)
                self.assertEqual(ws_p2.cell(4, 98).value, 8)
                self.assertIsNone(ws_p2.cell(4, 99).value)
                # P2 未修改三维设计，保留母版默认 "否"
                self.assertEqual(ws_p2.cell(4, 87).value, "否")
            finally:
                wb_p2.close()

    def test_split_by_project_id_generic_names_parallel_export_and_lean_job_json(self):
        """P2#7：split_store_by_project 严格按 project_id 分组（无硬编码站名）+ 并行分卷导出 + job.json 限制 logs。"""
        # 确认已彻底移除龙泉山硬编码站名正则
        src_txt = inspect.getsource(template_writer)
        for hard_station in ("雄关变侧", "宁州变侧", "早街变侧", "红塔山变侧"):
            self.assertNotIn(hard_station, src_txt, f"template_writer.py 不应残留硬编码站名：{hard_station}")

        store = ProjectTiziStore()
        store.set_sheet(
            "基本信息",
            [
                {
                    "project_id": "proj_east",
                    "out": {
                        "单项工程名称": "500kV华东甲乙一线",
                        "电压等级": "500kV",
                        "线路段名称": "甲乙一线·轻冰段",
                        "回路类型": "同塔双回路",
                        "线路亘长（km）": 15.2,
                    },
                    "prov": {},
                },
                {
                    "project_id": "proj_east",
                    "out": {
                        "单项工程名称": "500kV华东甲乙一线",
                        "电压等级": "500kV",
                        "线路段名称": "甲乙一线·重冰段",
                        "回路类型": "同塔双回路",
                        "线路亘长（km）": 6.8,
                    },
                    "prov": {},
                },
                {
                    "project_id": "proj_west",
                    "out": {
                        "单项工程名称": "220kV川西改接工程",
                        "电压等级": "220kV",
                        "线路段名称": "川西改接A段",
                        "回路类型": "单回路",
                        "线路亘长（km）": 4.5,
                    },
                    "prov": {},
                },
                {
                    "project_id": "proj_west_dup",
                    "out": {
                        "单项工程名称": "220kV川西改接工程",
                        "电压等级": "220kV",
                        "线路段名称": "川西改接B段",
                        "回路类型": "单回路",
                        "线路亘长（km）": 3.2,
                    },
                    "prov": {},
                },
            ],
        )
        store.sync_project_metadata_and_links()

        splits = split_store_by_project(store)
        self.assertEqual(len(splits), 3)
        row_counts = sorted(len(sub.get_sheet("基本信息")["rows"]) for sub in splits.values())
        self.assertEqual(row_counts, [1, 1, 2])

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            paths = export_project_split_workbooks(store, [], out_dir)
            self.assertEqual(len(paths), 3)
            for p in paths:
                self.assertTrue(Path(p).is_file())
                wb = openpyxl.load_workbook(p)
                try:
                    self.assertIn("基本信息", wb.sheetnames)
                    self.assertTrue(wb["基本信息"].cell(4, 1).value)
                finally:
                    wb.close()

            # 验证 job.json 限制 persisted logs 数量同时完整保留 stream_trace 与 store
            job = _make_job_with_store(Path(td) / "job", store)
            job.logs = [{"time": "10:00:00", "step": "parse", "text": f"log-{i}"} for i in range(520)]
            job._push_stream_event("stage_done", {"stage": "parse", "summary": "ok"})
            job._save()
            saved = json.loads(job.job_file.read_text(encoding="utf-8"))
            self.assertLessEqual(len(saved["logs"]), MAX_PERSISTED_LOGS)
            self.assertEqual(len(saved["logs"]), MAX_PERSISTED_LOGS)
            self.assertEqual(saved["logs"][-1]["text"], "log-519")
            self.assertTrue(saved["stream_trace"]["events"])
            self.assertEqual(len(saved["pipeline"]["store"]["sheets"]["基本信息"]["rows"]), 4)

    def test_seed_models_and_batch_paste_reactivates_chk08(self):
        """P1#5：seed-models 一键去重排序带入型号骨架 + batch-paste 多行矩阵粘贴并重新激活 CHK-08。"""
        store = ProjectTiziStore()
        store.set_sheet("基本信息", [{
            "project_id": "proj_1",
            "out": {"单项工程名称": "测试工程", "电压等级": "110kV", "线路段名称": "测试段", "线路亘长（km）": 5.0},
            "prov": {},
        }])
        store.set_sheet("杆塔明细表", [
            {"out": {"线路段名称": "测试段", "杆塔号": "N1", "基数": 1, "杆塔类型": "角钢塔"}, "prov": {}},
            {"out": {"线路段名称": "测试段", "杆塔号": "N2", "基数": 1, "杆塔类型": "角钢塔"}, "prov": {}},
        ])
        store.set_sheet("基础明细表", [
            {
                "out": {
                    "线路段名称": "测试段", "杆塔号": "N1", "基数": 1,
                    "基础型号.A腿": "ZJB2-30", "基础型号.B腿": "ZJB1-24",
                    "基础型号.C腿": "ZJB1-24", "基础型号.D腿": "ZJB1-24",
                },
                "prov": {},
            },
            {
                "out": {
                    "线路段名称": "测试段", "杆塔号": "N2", "基数": 1,
                    "基础型号.A腿": "ZJB2-30", "基础型号.B腿": "ZJB2-30",
                    "基础型号.C腿": "ZJB2-30", "基础型号.D腿": "ZJB1-24",
                },
                "prov": {},
            },
        ])
        store.set_sheet("结构设备材料表", [], meta={"concrete_body_m3": 100.0})
        store.sync_project_metadata_and_links()

        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(Path(td), store)
            # 初始基础库为空，CHK-08 为 skipped_manual_lib
            chk08_before = next(c for c in job.pipe.workbook_checks if c["code"] == "CHK-08")
            self.assertEqual(chk08_before["kind"], "skipped_manual_lib")

            # 1) POST /api/tizi/foundation-lib/seed-models
            handled, res_seed = dispatch_harness_post(job, "/api/tizi/foundation-lib/seed-models", {})
            self.assertTrue(handled)
            self.assertTrue(res_seed["ok"])
            self.assertEqual(res_seed["added"], 2)
            self.assertEqual(res_seed["total"], 2)
            self.assertEqual(res_seed["models"], ["ZJB1-24", "ZJB2-30"])
            lib_rows = job.pipe.store.get_sheet("基础库")["rows"]
            self.assertIn("被基础明细表引用 4 腿次", lib_rows[0]["prov"]["基础型号"]["note"])
            self.assertIn("被基础明细表引用 4 腿次", lib_rows[1]["prov"]["基础型号"]["note"])

            # 重复调用应幂等跳过已有型号
            handled2, res_seed2 = dispatch_harness_post(job, "/api/tizi/foundation-lib/seed-models", {})
            self.assertTrue(handled2)
            self.assertEqual(res_seed2["added"], 0)
            self.assertEqual(res_seed2["total"], 2)

            # 2) POST /api/tizi/batch-paste 批量粘贴基础参数（A 基础型号 / B 基础类型 / C 基础.砼量 / D HRB400）并自动追加第 3 行
            paste_body = {
                "sheet": "基础库",
                "start_row": 0,
                "start_col": "基础型号",
                "matrix": [
                    ["ZJB1-24", "掏挖基础", 10.0, 800],
                    ["ZJB2-30", "掏挖基础", 15.0, 1200],
                    ["ZJB3-36", "阶梯式", 18.0, 1500],
                ],
            }
            handled_p, res_p = dispatch_harness_post(job, "/api/tizi/batch-paste", paste_body)
            self.assertTrue(handled_p)
            self.assertTrue(res_p["ok"])
            self.assertEqual(res_p["added_rows"], 1)
            self.assertEqual(res_p["updated"], 12)  # 3 rows * 4 cells each
            self.assertEqual(len(job.pipe.store.get_sheet("基础库")["rows"]), 3)

            # CHK-08 自动重新激活且 4*10 + 4*15 = 100.0 m³ 与基准 100.0 m³ 100% 闭合！
            chk08_after = next(c for c in job.pipe.workbook_checks if c["code"] == "CHK-08")
            self.assertNotEqual(chk08_after["kind"], "skipped_manual_lib")
            self.assertTrue(chk08_after["ok"])
            self.assertAlmostEqual(chk08_after["actual"], 100.0, places=2)

            # 验证 batch-paste 严格跳过 conflict 单元格
            job.pipe.store.get_sheet("基础库")["rows"][0]["prov"]["基础.砼量(m³)"] = make_prov(
                "extract", status="conflict", machine_value=10.0, note="冲突待人工裁决"
            )
            _, res_skip = dispatch_harness_post(job, "/api/tizi/batch-paste", {
                "sheet": "基础库",
                "start_row": 0,
                "start_col": "基础.砼量(m³)",
                "matrix": [[999.0]],
            })
            self.assertEqual(res_skip["updated"], 0)
            self.assertEqual(res_skip["skipped"], 1)
            self.assertEqual(job.pipe.store.get_sheet("基础库")["rows"][0]["out"]["基础.砼量(m³)"], 10.0)

    def test_batch_confirm_col_skips_conflicts_and_dedup_basic_pending(self):
        """P1#6：batch-confirm-col 批量签认非冲突待核格（严跳过冲突/显式裁决），且《基本信息》工程级列 pending 按 project_id 去重。"""
        store = ProjectTiziStore()
        store.set_sheet("基本信息", [
            {
                "project_id": "proj_1",
                "out": {
                    "单项工程名称": "测试工程1", "电压等级": "220kV", "线路段名称": "段1-10mm",
                    "汽车运距（km）": 0.015, "编制基准期": "2026年09月", "冰区（mm）": 10,
                },
                "prov": {
                    "汽车运距（km）": make_prov("extract", status="conflict", machine_value=0.015, note="疑似单位笔误"),
                    "编制基准期": make_prov("extract", status="pending", machine_value="2026年09月"),
                    "冰区（mm）": make_prov("extract", status="pending", machine_value=10),
                },
            },
            {
                "project_id": "proj_1",
                "out": {
                    "单项工程名称": "测试工程1", "电压等级": "220kV", "线路段名称": "段1-15mm",
                    "汽车运距（km）": 0.015, "编制基准期": "2026年09月", "冰区（mm）": 15,
                },
                "prov": {
                    "汽车运距（km）": make_prov("extract", status="conflict", machine_value=0.015, note="疑似单位笔误"),
                    "编制基准期": make_prov("extract", status="pending", machine_value="2026年09月"),
                    "冰区（mm）": make_prov("extract", status="pending", machine_value=15),
                },
            },
            {
                "project_id": "proj_1",
                "out": {
                    "单项工程名称": "测试工程1", "电压等级": "220kV", "线路段名称": "段1-20mm",
                    "汽车运距（km）": 0.015, "编制基准期": "2026年09月", "冰区（mm）": 20,
                },
                "prov": {
                    "汽车运距（km）": make_prov("extract", status="conflict", machine_value=0.015, note="疑似单位笔误"),
                    "编制基准期": make_prov("extract", status="pending", machine_value="2026年09月"),
                    "冰区（mm）": make_prov("extract", status="confirmed", machine_value=20),
                },
            },
        ])
        pv_explicit = make_prov("extract", status="pending", machine_value="G2")
        pv_explicit["require_explicit_choice"] = True
        store.set_sheet("杆塔明细表", [
            {
                "out": {"线路段名称": "段1-10mm", "杆塔号": "N1", "接地装置.型号": "G1"},
                "prov": {"接地装置.型号": make_prov("llm_semantic", status="llm_pending", machine_value="G1")},
            },
            {
                "out": {"线路段名称": "段1-10mm", "杆塔号": "N2", "接地装置.型号": "G2"},
                "prov": {"接地装置.型号": pv_explicit},
            },
            {
                "out": {"线路段名称": "段1-10mm", "杆塔号": "N3", "接地装置.型号": "G3"},
                "prov": {"接地装置.型号": make_prov("extract", status="conflict", machine_value="G3")},
            },
            {
                "out": {"线路段名称": "段1-10mm", "杆塔号": "N4", "接地装置.型号": "G4"},
                "prov": {"接地装置.型号": make_prov("extract", status="pending", machine_value="G4")},
            },
        ])
        store.sync_project_metadata_and_links()

        # 1) 验证《基本信息》sheet_summaries 按 project_id 去重计数：
        #    proj_1 有 3 行，但 编制基准期(project) 仅计 1 次 pending + 2 行 冰区(segment) pending = 3 pending；
        #    汽车运距(project) 仅计 1 次 conflict（而非 3 次！）
        sums_before = {s["name"]: s for s in store.sheet_summaries()}
        self.assertEqual(sums_before["基本信息"]["pending"], 3)
        self.assertEqual(sums_before["基本信息"]["conflict"], 1)

        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(Path(td), store)

            # 2) 《基本信息》批量签认 project 级冲突列 汽车运距（km）-> 严格跳过！
            h1, r1 = dispatch_harness_post(job, "/api/tizi/batch-confirm-col", {
                "sheet": "基本信息", "column": "汽车运距（km）",
            })
            self.assertTrue(h1)
            self.assertEqual(r1["confirmed"], 0)
            self.assertEqual(r1["skipped_conflict"], 1)
            for row in job.pipe.store.get_sheet("基本信息")["rows"]:
                self.assertEqual(row["prov"]["汽车运距（km）"]["status"], "conflict")

            # 3) 《基本信息》批量签认 project 级待核列 编制基准期 -> 一次签认同步 3 个子行！
            h2, r2 = dispatch_harness_post(job, "/api/tizi/batch-confirm-col", {
                "sheet": "基本信息", "column": "编制基准期",
            })
            self.assertTrue(h2)
            self.assertEqual(r2["confirmed"], 1)
            for row in job.pipe.store.get_sheet("基本信息")["rows"]:
                self.assertEqual(row["prov"]["编制基准期"]["status"], "confirmed")
            sums_after_b = {s["name"]: s for s in job.pipe.store.sheet_summaries()}
            self.assertEqual(sums_after_b["基本信息"]["pending"], 2)

            # 4) 《杆塔明细表》批量签认 接地装置.型号 -> 签认 N1(llm_pending) & N4(pending)，严格跳过 N2(explicit) & N3(conflict)！
            h3, r3 = dispatch_harness_post(job, "/api/tizi/batch-confirm-col", {
                "sheet": "杆塔明细表", "column": "接地装置.型号",
            })
            self.assertTrue(h3)
            self.assertEqual(r3["confirmed"], 2)
            self.assertEqual(r3["skipped_conflict"], 2)
            t_rows = job.pipe.store.get_sheet("杆塔明细表")["rows"]
            self.assertEqual(t_rows[0]["prov"]["接地装置.型号"]["status"], "confirmed")
            self.assertEqual(t_rows[1]["prov"]["接地装置.型号"]["status"], "pending")
            self.assertEqual(t_rows[2]["prov"]["接地装置.型号"]["status"], "conflict")
            self.assertEqual(t_rows[3]["prov"]["接地装置.型号"]["status"], "confirmed")


if __name__ == "__main__":
    unittest.main()
