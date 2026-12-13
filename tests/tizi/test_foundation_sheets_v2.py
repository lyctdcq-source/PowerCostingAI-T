# -*- coding: utf-8 -*-
"""《基础库》47 列 + 《基础明细表》145 列母版 Schema、免 OCR 停用、双态 CHK-08/10、
全量单工程统计、1:1 稳定排序联动与零盲克隆导出单元测试。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import openpyxl

from tizi.api.routes import dispatch_harness_post
from tizi.extractors.foundation import recalc_foundation_links
from tizi.harness.store import evaluate_export_gate
from tizi.job import TiziJob
from tizi.nodes.n3v_extract_vis import _infer_scan_target_sheet
from tizi.nodes.n4_validate import _is_check_passed, _record_aggregate_checks
from tizi.provenance import make_prov
from tizi.store import SHEET_SCHEMAS, ProjectTiziStore
from tizi.template_writer import DEFAULT_TEMPLATE_PATH, FORBIDDEN_PROTO_DEFAULT_COLS, export_single_workbook
from tizi.tools.validator import build_conflict_report


def _excel_resolved_cell(ws, r: int, c: int):
    v = ws.cell(r, c).value
    if v is not None:
        return v
    for m in ws.merged_cells.ranges:
        if m.min_row <= r <= m.max_row and m.min_col <= c <= m.max_col:
            return ws.cell(m.min_row, m.min_col).value
    return None


def _build_multi_project_fdn_job(tmp_dir: str) -> TiziJob:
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

    # 故意打乱基础明细表顺序（NE1 在前、NA2 次之、NA1 在后）以验证与杆塔明细表 1:1 稳定排序对齐
    store.set_sheet("基础明细表", [
        {
            "row_id": "F3",
            "out": {
                "线路段名称": "线路段2·双回段",
                "杆塔号": "NE1",
                "基数": 1,
                "基础型号.A腿": "GZZ24168",
                "露头高度.A腿": 0.3,
                "本体附加砼.A腿": 1.2,
                "排水沟.长度（m）": 8.0,
                "桩基检测.A腿是否声波透射": "是",
            },
            "prov": {
                "排水沟.长度（m）": make_prov("extract", status="confirmed", machine_value=8.0),
            },
        },
        {
            "row_id": "F2",
            "out": {
                "线路段名称": "线路段1·15mm冰区",
                "杆塔号": "NA2",
                "基数": 1,
                "基础型号.A腿": "WK100",
                "基础型号.B腿": "WK100",
                "基础型号.C腿": "WK100",
                "基础型号.D腿": "WK100",
                "本体附加砼.A腿": 0.5,
                "本体附加砼.B腿": 0.5,
                "有筋护壁砼.A腿": 2.0,
                "有筋护壁砼.B腿": 2.0,
                "有筋护壁钢筋.A腿": 120.0,
                "有筋护壁钢筋.B腿": 120.0,
                "有筋护壁高.A腿": 3.5,
                "有筋护壁高.B腿": 3.5,
                "护坡.面积或方量": 15.0,
                "挡土墙.规格说明": 12.0,
                "尖峰及施工基面.挖土方量(m³)": 65.0,
            },
            "prov": {
                "挡土墙.规格说明": make_prov("extract", status="pending", machine_value=12.0),
            },
        },
        {
            "row_id": "F1",
            "out": {
                "线路段名称": "线路段1·10mm冰区",
                "杆塔号": "NA1",
                "基数": 1,
                "基础型号.A腿": "TW100",
                "基础型号.B腿": "TW100",
                "基础型号.C腿": "TW100",
                "基础型号.D腿": "TW100",
                "露头高度.A腿": 0.2,
                "露头高度.B腿": 0.2,
                "露头高度.C腿": 0.2,
                "露头高度.D腿": 0.2,
                "本体附加砼.A腿": 0.3,
                "排水沟.长度（m）": 10.0,
                "保护帽.用量（m³/腿）": 0.15,
                "保护帽.标号": "C25",
            },
            "prov": {
                "排水沟.长度（m）": make_prov("extract", status="conflict", machine_value=10.0),
            },
        },
    ])

    # 基础库默认留空（客户规范 manual_template_only）
    store.set_sheet("基础库", [], meta={"manual_template_only": True})
    store.set_sheet("结构设备材料表", [], meta={
        "concrete_body_m3": 120.0,
        "rebar_body_t": 8.5,
        "concrete_wall_m3": 4.0,
    })
    store.sync_project_metadata_and_links()
    recalc_foundation_links(store)

    proj_dir = Path(tmp_dir) / "drawings"
    proj_dir.mkdir(exist_ok=True)
    job = TiziJob(Path(tmp_dir) / "job")
    job.open_folder(str(proj_dir))
    job.pipe.store = store
    job.pipe.workbook_checks = job.pipe.recompute_workbook_checks()
    return job


class TestFoundationSheetsV2(unittest.TestCase):
    def test_foundation_lib_47_cols_and_detail_145_cols_exact_match_template(self):
        lib_sc = SHEET_SCHEMAS["基础库"]
        self.assertTrue(lib_sc.get("manual_template_only"))
        lib_cols = lib_sc["columns"]
        self.assertEqual(len(lib_cols), 48)  # 1 virtual + 47 physical
        self.assertTrue(lib_cols[0]["virtual"])
        self.assertEqual(lib_cols[0]["key"], "所属单项工程")
        lib_phys = [c for c in lib_cols if not c.get("virtual")]
        self.assertEqual(len(lib_phys), 47)
        self.assertEqual([c["col_idx"] for c in lib_phys], list(range(1, 48)))

        det_sc = SHEET_SCHEMAS["基础明细表"]
        det_cols = det_sc["columns"]
        self.assertEqual(len(det_cols), 148)  # 1 leading virtual + 145 physical + 2 trailing virtual
        self.assertTrue(det_cols[0]["virtual"])
        self.assertEqual(det_cols[0]["key"], "单项工程名称")
        det_phys = [c for c in det_cols if not c.get("virtual")]
        self.assertEqual(len(det_phys), 145)
        self.assertEqual([c["col_idx"] for c in det_phys], list(range(1, 146)))

        trailing_virt = [c for c in det_cols[1:] if c.get("virtual")]
        self.assertEqual([c["key"] for c in trailing_virt], ["基础总砼量(参考m³)", "基础总钢筋(参考kg)"])
        for vc in trailing_virt:
            self.assertTrue(vc.get("requires_foundation_lib"))
            self.assertIsNone(vc.get("col_idx"))

        wb = openpyxl.load_workbook(DEFAULT_TEMPLATE_PATH, data_only=True)
        try:
            for sname, phys, def_start in (
                ("基础库", lib_phys, 16),
                ("基础明细表", det_phys, 37),
            ):
                ws = wb[sname]
                self.assertEqual(ws.max_column, len(phys))
                for c in phys:
                    ci = c["col_idx"]
                    exp_r1 = str(_excel_resolved_cell(ws, 1, ci) or "").strip()
                    exp_r2 = str(_excel_resolved_cell(ws, 2, ci) or "").strip()
                    raw_r3 = ws.cell(3, ci).value
                    exp_r3 = str(raw_r3).strip() if raw_r3 is not None else ""
                    self.assertEqual(c["header_r1"], exp_r1, f"{sname} Col {ci} header_r1 mismatch")
                    self.assertEqual(c["header_r2"], exp_r2, f"{sname} Col {ci} header_r2 mismatch")
                    self.assertEqual(c["header_r3"], exp_r3, f"{sname} Col {ci} header_r3 mismatch")
                    self.assertEqual(c["is_default"], ci >= def_start, f"{sname} Col {ci} is_default mismatch")
        finally:
            wb.close()

        # 核对重点列 key 与 DV 下拉选项
        det_by_key = {c["key"]: c for c in det_phys}
        self.assertEqual(det_by_key["尖峰及施工基面.挖土方量(m³)"]["col_idx"], 49)  # AW
        self.assertEqual(det_by_key["护壁.标号"]["col_idx"], 37)  # AK
        self.assertEqual(len(det_by_key["护壁.标号"]["options"]), 13)
        self.assertEqual(det_by_key["护坡.面积或方量"]["header_r2"], "护坡")
        self.assertEqual(det_by_key["护坡.面积或方量"]["header_r3"], "长度（m）")
        self.assertEqual(det_by_key["挡土墙.规格说明"]["header_r2"], "挡土墙")
        self.assertEqual(det_by_key["挡土墙.规格说明"]["header_r3"], "长度（m）")
        self.assertEqual(det_by_key["桩基检测.A腿是否声波透射"]["col_idx"], 90)  # CL
        self.assertEqual(det_by_key["桩基检测.A腿是否声波透射"]["options"], ["是", "否"])
        self.assertEqual(det_by_key["基础垫层.A腿垫层.类型"]["col_idx"], 73)  # BU
        self.assertEqual(len(det_by_key["基础垫层.A腿垫层.标号"]["options"]), 20)
        self.assertGreaterEqual(sum(1 for c in det_phys if c.get("options")), 45)

        lib_by_key = {c["key"]: c for c in lib_phys}
        self.assertEqual(len(lib_by_key["基础类型"]["options"]), 9)
        self.assertEqual(len(lib_by_key["混凝土标号"]["options"]), 13)
        self.assertEqual(lib_by_key["预制桩基础.接桩类型"]["options"], ["焊接桩", "硫磺胶泥接桩"])
        self.assertEqual(lib_by_key["灌注桩.挤扩支盘桩"]["options"], ["是", "否"])

    def test_table_page_show_defaults_false_returns_all_cols_and_untruncated_stats(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_multi_project_fdn_job(td)

            # 1) 基础库即使 show_defaults=False 也返回全部 48 列且带 template_only=True
            lib_page = job.table_page(sheet="基础库", show_defaults=False)
            self.assertTrue(lib_page["show_defaults"])
            self.assertTrue(lib_page["template_only"])
            self.assertEqual(lib_page["foundation_lib_count"], 0)
            self.assertEqual(len(lib_page["columns"]), 48)

            # 2) 基础明细表即使 show_defaults=False 且 limit=1 分页截断，仍返回全部 148 列与全量 project_stats
            det_page = job.table_page(sheet="基础明细表", offset=0, limit=1, show_defaults=False)
            self.assertTrue(det_page["show_defaults"])
            self.assertFalse(det_page["template_only"])
            self.assertEqual(det_page["foundation_lib_count"], 0)
            self.assertEqual(len(det_page["columns"]), 148)
            self.assertEqual(len(det_page["rows"]), 1)

            # 3) 验证基础明细表与杆塔明细表 1:1 稳定排序对齐
            fdn_rows = job.pipe.store.get_sheet("基础明细表")["rows"]
            self.assertEqual([r["out"]["杆塔号"] for r in fdn_rows], ["NA1", "NA2", "NE1"])
            self.assertEqual([r["project_id"] for r in fdn_rows], ["proj_1", "proj_1", "proj_2"])

            # 4) 验证 project_stats 跨分页未截断聚合
            pstats = det_page["project_stats"]
            self.assertEqual(set(pstats.keys()), {"proj_1", "proj_2"})
            p1 = pstats["proj_1"]
            self.assertEqual(p1["tower_count"], 2)
            self.assertAlmostEqual(p1["extra_conc_m3"], 1.3, places=3)
            self.assertAlmostEqual(p1["wall_conc_m3"], 4.0, places=3)
            self.assertAlmostEqual(p1["wall_rebar_kg"], 240.0, places=2)
            self.assertAlmostEqual(p1["drain_m"], 10.0, places=2)
            self.assertAlmostEqual(p1["slope_m"], 15.0, places=2)
            self.assertAlmostEqual(p1["retaining_m"], 12.0, places=2)
            self.assertEqual(p1["pending_count"], 1)
            self.assertEqual(p1["conflict_count"], 1)
            self.assertEqual(p1["segments"], ["线路段1·10mm冰区", "线路段1·15mm冰区"])

            p2 = pstats["proj_2"]
            self.assertEqual(p2["tower_count"], 1)
            self.assertAlmostEqual(p2["extra_conc_m3"], 1.2, places=3)
            self.assertAlmostEqual(p2["drain_m"], 8.0, places=2)
            self.assertEqual(p2["segments"], ["线路段2·双回段"])

    def test_manual_template_only_core_ready_4_of_4_and_dual_mode_chk08_chk10(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_multi_project_fdn_job(td)

            # 1) sheet_summaries: 基础库为 manual_only/template_only/ready=True，core_sheets_ready=4/4
            sums = {s["name"]: s for s in job.pipe.store.sheet_summaries()}
            self.assertTrue(sums["基础库"]["manual_only"])
            self.assertTrue(sums["基础库"]["template_only"])
            self.assertTrue(sums["基础库"]["ready"])
            wb_sum = job.summary_state()["workbook_summary"]
            self.assertEqual(wb_sum["core_sheets_ready"], 4)

            # 2) CHK-08 & CHK-10 处于 skipped_manual_lib (ok=True, required_for_export=False)
            chks = {c["code"]: c for c in job.pipe.workbook_checks}
            for code in ("CHK-08", "CHK-10"):
                self.assertIn(code, chks)
                self.assertTrue(chks[code]["ok"])
                self.assertEqual(chks[code]["kind"], "skipped_manual_lib")
                self.assertFalse(chks[code]["required_for_export"])
                self.assertTrue(_is_check_passed(chks[code]))
            # CHK-07 & CHK-11 仍保持激活！
            self.assertIn("CHK-07", chks)
            self.assertTrue(chks["CHK-07"]["ok"])
            self.assertIn("CHK-11", chks)
            self.assertTrue(chks["CHK-11"]["ok"])

            # 3) 校验器、N3-V 扫描路由、N4 归因均不产生基础库误报
            self.assertEqual(_infer_scan_target_sheet("基础库汇总.pdf", "基础库汇总.pdf"), "")
            rep = build_conflict_report(job.pipe.store, job.pipe.workbook_checks)
            self.assertEqual([g for g in rep.revisitable_gaps if g.sheet == "基础库"], [])
            self.assertEqual([c for c in rep.conflicts if c.chk_code == "CHK-08"], [])
            self.assertEqual(_record_aggregate_checks(job.pipe.store, [chks["CHK-08"]]), 0)

            # 4) 编辑基础明细表.基础型号.* 绝不自动向基础库追加 pending 行
            job.edit_cell(row=0, column="基础型号.A腿", value="NEW999", sheet="基础明细表")
            self.assertEqual(len(job.pipe.store.get_sheet("基础库")["rows"]), 0)

            # 5) 人工通过 POST /api/tizi/row 向基础库录入一行后，CHK-08/10 自动重新激活！
            handled, res_add = dispatch_harness_post(job, "/api/tizi/row", {
                "sheet": "基础库",
                "row": {
                    "基础型号": "TW100",
                    "基础类型": "掏挖基础",
                    "基础.砼量(m³)": 10.0,
                    "基础钢筋量（kg）.HRB400": 500.0,
                },
            })
            self.assertTrue(handled)
            self.assertTrue(res_add["ok"])
            self.assertEqual(res_add["foundation_lib_count"], 1)
            chks_after = {c["code"]: c for c in job.pipe.workbook_checks}
            self.assertNotEqual(chks_after["CHK-08"]["kind"], "skipped_manual_lib")
            self.assertFalse(chks_after["CHK-08"]["ok"])
            self.assertTrue(chks_after["CHK-08"]["required_for_export"])
            self.assertNotEqual(chks_after["CHK-10"]["kind"], "skipped_manual_lib")

    def test_tower_edits_sync_to_foundation_detail_and_row_insert_binds_project(self):
        with tempfile.TemporaryDirectory() as td:
            job = _build_multi_project_fdn_job(td)

            # 1) 杆塔明细表编辑 杆塔号 / 线路段名称 向下同步至基础明细表
            job.edit_cell(row=0, column="杆塔号", value="NA1-NEW", sheet="杆塔明细表")
            fdn_rows = job.pipe.store.get_sheet("基础明细表")["rows"]
            self.assertEqual(fdn_rows[0]["out"]["杆塔号"], "NA1-NEW")

            job.edit_cell(row=0, column="线路段名称", value="线路段1·15mm冰区", sheet="杆塔明细表")
            fdn_rows = job.pipe.store.get_sheet("基础明细表")["rows"]
            self.assertEqual(fdn_rows[0]["out"]["线路段名称"], "线路段1·15mm冰区")

            # 2) POST /api/tizi/row 支持 { sheet: "基础明细表", project_id: "proj_2" } 绑定工程与首段线路段
            handled, res_fdn = dispatch_harness_post(job, "/api/tizi/row", {
                "sheet": "基础明细表",
                "project_id": "proj_2",
            })
            self.assertTrue(handled)
            self.assertTrue(res_fdn["ok"])
            self.assertEqual(res_fdn["project_id"], "proj_2")
            new_row = job.pipe.store.get_sheet("基础明细表")["rows"][res_fdn["row"]]
            self.assertEqual(new_row["project_id"], "proj_2")
            self.assertEqual(new_row["out"]["单项工程名称"], "110kV红早π接线")
            self.assertEqual(new_row["out"]["线路段名称"], "线路段2·双回段")
            self.assertEqual(new_row["out"]["基数"], 1)

    def test_export_no_blind_default_cloning_and_a4_dv_extended_and_clean_empty_lib(self):
        self.assertEqual(FORBIDDEN_PROTO_DEFAULT_COLS["基础明细表"], set(range(37, 146)))
        self.assertEqual(FORBIDDEN_PROTO_DEFAULT_COLS["基础库"], set(range(16, 48)))

        with tempfile.TemporaryDirectory() as td:
            job = _build_multi_project_fdn_job(td)
            out_path = export_single_workbook(
                job.pipe.store, job.pipe.workbook_checks, td, audit_mode=False,
            )
            wb = openpyxl.load_workbook(out_path, data_only=False)
            try:
                # 1) 基础明细表：AK..EO(37..145) 仅写入显式提供值，绝无母版 R4 草方格/索道/垫层/阳极污染
                ws_det = wb["基础明细表"]
                # Row 4 = NA1（显式给了 AM=0.15, AN=C25，其余 AK..EO 必须全为 None！）
                self.assertEqual(ws_det.cell(4, 2).value, "NA1")
                self.assertEqual(ws_det.cell(4, 39).value, 0.15)
                self.assertEqual(ws_det.cell(4, 40).value, "C25")
                for ci in range(37, 146):
                    if ci in (39, 40):
                        continue
                    self.assertIsNone(
                        ws_det.cell(4, ci).value,
                        f"Row 4 Col {ci} unexpectedly cloned from template proto!",
                    )
                # Row 5 = NA2（显式给了 AW=65.0，其余 AK..EO 必须全为 None！）
                self.assertEqual(ws_det.cell(5, 49).value, 65.0)
                for ci in range(37, 146):
                    if ci == 49:
                        continue
                    self.assertIsNone(
                        ws_det.cell(5, ci).value,
                        f"Row 5 Col {ci} unexpectedly cloned from template proto!",
                    )
                # Row 6 = NE1（显式给了 CL='是'，其余 AK..EO 必须全为 None！）
                self.assertEqual(ws_det.cell(6, 90).value, "是")
                for ci in range(37, 146):
                    if ci == 90:
                        continue
                    self.assertIsNone(
                        ws_det.cell(6, ci).value,
                        f"Row 6 Col {ci} unexpectedly cloned from template proto!",
                    )

                # 2) 基础明细表 A 列 DV 已从 A4:A8 扩展至 A4:A1048576
                a_dvs = [str(dv.sqref) for dv in ws_det.data_validations.dataValidation if "基本信息!$D$4:$D$15" in str(dv.formula1 or "")]
                self.assertTrue(any("A4:A1048576" in sq for sq in a_dvs), f"A4 DV not extended: {a_dvs}")

                # 3) 空基础库导出：保留 47 列模板表头与全部 DV，数据区 (>=4 行) 0 示例行污染
                ws_lib = wb["基础库"]
                self.assertEqual(ws_lib.max_column, 47)
                self.assertEqual(ws_lib.cell(2, 1).value, "基础型号")
                self.assertGreaterEqual(len(ws_lib.data_validations.dataValidation), 4)
                for r in range(4, ws_lib.max_row + 1):
                    for c in range(1, 48):
                        self.assertIsNone(ws_lib.cell(r, c).value, f"Empty 基础库 leaked sample at R{r}C{c}")
            finally:
                wb.close()

            # 4) 手动录入 1 行基础库后导出：P..AU(16..47) 绝不盲克隆 R4 默认值
            dispatch_harness_post(job, "/api/tizi/row", {
                "sheet": "基础库",
                "row": {"基础型号": "TW100", "基础类型": "掏挖基础", "基础.砼量(m³)": 12.5, "混凝土标号": "C30"},
            })
            out_path2 = export_single_workbook(
                job.pipe.store, job.pipe.workbook_checks, td, audit_mode=False, filename="tizi_std_lib.xlsx",
            )
            wb2 = openpyxl.load_workbook(out_path2, data_only=False)
            try:
                ws_lib2 = wb2["基础库"]
                self.assertEqual(ws_lib2.cell(4, 1).value, "TW100")
                self.assertEqual(ws_lib2.cell(4, 17).value, "C30")
                for ci in range(16, 48):
                    if ci == 17:
                        continue
                    self.assertIsNone(
                        ws_lib2.cell(4, ci).value,
                        f"基础库 Row 4 Col {ci} unexpectedly cloned from template proto!",
                    )
            finally:
                wb2.close()


if __name__ == "__main__":
    unittest.main()
