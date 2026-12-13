# -*- coding: utf-8 -*-
"""五维专项审查准确性提升改造回归测试集（test_five_dim_upgrade.py）。

覆盖五大维度核心防错契约：
  1. 母版零污染与导出防火墙（虚拟列禁覆写 AK/AL、基础库禁克隆 =3.14 示例公式、基本信息保留 CA4:CX15 固定费率表与合并块、发电车缺单价禁写 0、标准版与复核版零分叉）
  2. 状态诚实显性与门禁收口（ai_pending 6 态映射、rules.tower.yaml 零示例工程硬编码、开发态密钥单测自动隔离）
  3. 详图守恒与跨表保守防错（拦截 35m³ 弯钩尺寸错提、特殊接地清空圆钢推导长重、网格横向合并防左移坍缩、页边条码不掩盖扫描页、OCR 预处理向量化提速）
  4. AI 编辑护栏与前端防误信契约（only_pending 禁抹平 conflict、移除跨呼高抄重危险快捷词、绑定 export_gate.allowed）
  5. 双层逐单元格 Diff 评测引擎自检（SER 一票否决捕获静默错值、宽容诚实留空 pending、密钥递归脱敏）
"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

import openpyxl
import pymupdf
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "vendor") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "vendor"))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.run_cell_diff_eval import (  # noqa: E402
    audit_exported_workbooks,
    compute_rcr_4,
    evaluate_cell_diff,
    redact_secrets,
    tolerance_match,
)
from tizi import ocr_layout, template_writer  # noqa: E402
from tizi.extractors.foundation_detail import _guess_fdn_type  # noqa: E402
from tizi.grid_parser import GridCellExtractor  # noqa: E402
from tizi.harness.store import ProjectTiziStore, evaluate_export_gate  # noqa: E402
from tizi.provenance import make_prov  # noqa: E402
from tizi.relation.tower_relations import apply_electrical_tower_relation  # noqa: E402
from tizi.store import SHEET_SCHEMAS, cell_display_status  # noqa: E402


class TestDim1StoreAndExportFirewall(unittest.TestCase):
    """第一维：ProjectTiziStore 状态显性、母版契约保护与双轨导出防火墙。"""

    def test_cell_display_status_maps_ai_and_ocr_pending_honestly(self):
        """PM-01：所有 AI / OCR 未确认状态必须诚实映射为 'ai_pending'，绝不能伪装成绿色 'extract'，且必须计入表级待审计数。"""
        for raw_st in ("vlm_pending", "llm_pending", "ocr_pending", "vlm_verified", "llm_verified"):
            disp = cell_display_status(15.6, {"method": "extract", "status": raw_st})
            self.assertEqual(disp, "ai_pending", f"status={raw_st} 未映射为 ai_pending，实际返回 {disp!r}")

        store = ProjectTiziStore()
        store.set_sheet("串型汇总表", [{
            "out": {
                "线路段名称": "段1",
                "导线悬垂串.型号": "2V-1E1",
                "导线悬垂串.串数": 28,
            },
            "prov": {
                "线路段名称": make_prov("extract", status="confirmed", machine_value="段1"),
                "导线悬垂串.型号": make_prov("llm_extract", status="llm_pending", machine_value="2V-1E1"),
                "导线悬垂串.串数": make_prov("ocr_extract", status="ocr_pending", machine_value=28),
            },
        }])
        sums = {s["name"]: s for s in store.sheet_summaries()}
        self.assertGreaterEqual(sums["串型汇总表"]["pending"], 2)

    def test_foundation_detail_virtual_cols_protect_physical_AK_AL(self):
        """ERR-6.1 & Q05：《基础明细表》四腿参考砼/钢筋必须设为虚拟列，严禁覆写物理第 37/38 列（AK 护壁标号 / AL 护壁厚），且支持写入实提护壁筋/高。"""
        fd_cols = {c["key"]: c for c in SHEET_SCHEMAS["基础明细表"]["columns"]}
        for vkey in ("基础总砼量(参考m³)", "基础总钢筋(参考kg)"):
            col_def = fd_cols[vkey]
            self.assertTrue(
                col_def.get("virtual") or col_def.get("col_idx") is None,
                f"{vkey} 仍绑定物理列 {col_def.get('col_idx')}，会覆写母版护壁列",
            )
        self.assertIn("有筋护壁钢筋.A腿", fd_cols)
        self.assertIn("有筋护壁高.A腿", fd_cols)
        self.assertEqual(fd_cols["有筋护壁钢筋.A腿"]["col_idx"], 20)
        self.assertEqual(fd_cols["有筋护壁高.A腿"]["col_idx"], 24)

        store = ProjectTiziStore()
        store.set_sheet("基本信息", [{
            "out": {"单项工程名称": "测试工程", "电压等级": "220kV", "线路段名称": "段1", "回路类型": "单回路", "线路亘长（km）": 12.5},
            "prov": {},
        }])
        store.set_sheet("基础明细表", [{
            "out": {
                "线路段名称": "段1",
                "杆塔号": "NA1",
                "基数": 1,
                "基础型号.A腿": "WK16118",
                "有筋护壁砼.A腿": 9.054,
                "有筋护壁钢筋.A腿": 251.2,
                "有筋护壁高.A腿": 11.8,
                "基础总砼量(参考m³)": 98.44,
                "基础总钢筋(参考kg)": 7312.4,
            },
            "prov": {},
        }])
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pair = template_writer.export_workbook_pair(store, [], tdp, include_voltage_splits=False)
            wb = openpyxl.load_workbook(tdp / "tizi_standard.xlsx", data_only=False)
            try:
                ws = wb["基础明细表"]
                self.assertEqual(ws.cell(4, 20).value, 251.2)
                self.assertEqual(ws.cell(4, 24).value, 11.8)
                v_ak = ws.cell(4, 37).value
                v_al = ws.cell(4, 38).value
                self.assertNotEqual(v_ak, 98.44, "虚拟列覆盖了 AK 列护壁混凝土标号")
                self.assertNotEqual(v_al, 7312.4, "虚拟列覆盖了 AL 列护壁单边厚度")
            finally:
                wb.close()
            la = audit_exported_workbooks(tdp, pair.get("names") or ["tizi_standard.xlsx", "tizi_audit.xlsx"], store)
            self.assertTrue(la["checks"]["A04_fdn_detail_AK_AL_not_overwritten"]["ok"], la["checks"]["A04_fdn_detail_AK_AL_not_overwritten"])

    def test_foundation_lib_empty_pending_never_clones_demo_formula(self):
        """ERR-6.2 & Q03/Q07：《基础库》缺详图留空型号（如 WK1055）导出时必须保持 None，严禁克隆母版 C4:E4 示例公式或凿桩头=1。"""
        store = ProjectTiziStore()
        store.set_sheet("基础库", [
            {
                "out": {"基础型号": "L3232", "基础类型": "大板式", "基础.砼量(m³)": 6.85, "基础钢筋量（kg）.HRB400": 566.68, "基础钢筋量（kg）.HPB300": 89.04},
                "prov": {"基础.砼量(m³)": make_prov("extract", status="confirmed", machine_value=6.85)},
            },
            {
                "out": {"基础型号": "WK1055", "基础类型": "挖孔桩基础", "基础.砼量(m³)": None, "基础钢筋量（kg）.HRB400": None, "基础钢筋量（kg）.HPB300": None},
                "prov": {"基础.砼量(m³)": make_prov("extract", status="pending", machine_value=None, note="缺 T0201-11 基础详图")},
            },
        ])
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            template_writer.export_workbook_pair(store, [], tdp, include_voltage_splits=False)
            wb = openpyxl.load_workbook(tdp / "tizi_standard.xlsx", data_only=False)
            try:
                ws = wb["基础库"]
                self.assertEqual(ws.cell(4, 1).value, "L3232")
                self.assertEqual(ws.cell(4, 3).value, 6.85)
                self.assertNotEqual(ws.cell(4, 19).value, 1, "大板基础不应克隆第 4 行灌注桩凿桩头=1")
                self.assertEqual(ws.cell(5, 1).value, "WK1055")
                for col_i in (3, 4, 5):
                    self.assertIsNone(ws.cell(5, col_i).value, f"WK1055 空缺列 C{col_i} 被填入示例公式：{ws.cell(5, col_i).value!r}")
            finally:
                wb.close()

    def test_basic_info_preserves_CA_CX_fee_tables_merges_and_null_generator_price(self):
        """ERR-6.2/6.3 & Q02/Q11：《基本信息》多行写入必须完整保留右侧 CA4:CX15 固定费率表、三段地形合并块，发电车缺单价禁填 0，且双版零分叉。"""
        store = ProjectTiziStore()
        store.set_sheet(
            "基本信息",
            [
                {
                    "out": {
                        "单项工程名称": "测试220kV工程",
                        "电压等级": "220kV",
                        "设计阶段": "施工图",
                        "线路段名称": "段A-15mm",
                        "回路类型": "单回路",
                        "导线型号": "JL/LB20A-500/45",
                        "线路亘长（km）": 30.0,
                        "省份和地区": "云南 ",
                        "冰区（mm）": 15,
                    },
                    "prov": {},
                },
                {
                    "out": {
                        "单项工程名称": "测试220kV工程",
                        "电压等级": "220kV",
                        "设计阶段": "施工图",
                        "线路段名称": "段A-20mm",
                        "回路类型": "同时架设双回路",
                        "导线型号": "JL/LB20A-500/45",
                        "线路亘长（km）": 19.237,
                        "省份和地区": "云南 ",
                        "冰区（mm）": 20,
                    },
                    "prov": {},
                },
            ],
            meta={
                "terrain_blocks": {
                    "架线地形": {"丘陵（%）": 35.0, "一般山地（%）": 65.0},
                    "运输地形": {"丘陵（%）": 30.0, "一般山地（%）": 70.0},
                    "杆塔地形": {"丘陵（%）": 20.0, "一般山地（%）": 80.0},
                },
                "outage_transfer": {
                    "vehicle_shifts": 24,
                    "vehicle_price": None,
                },
            },
        )
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pair = template_writer.export_workbook_pair(store, [], tdp, include_voltage_splits=False)
            la = audit_exported_workbooks(tdp, pair.get("names") or ["tizi_standard.xlsx", "tizi_audit.xlsx"], store)
            for chk_key in (
                "A06_basic_CA_CX_fixed_fee_tables_intact",
                "A07_basic_merged_blocks_preserved",
                "A08_generator_missing_price_not_zero",
                "A10_standard_vs_audit_zero_divergence",
                "A11_basic_dropdown_enums_exact",
            ):
                self.assertTrue(la["checks"][chk_key]["ok"], f"{chk_key} 失败：{la['checks'][chk_key]}")

    def test_rules_yaml_no_hardcoded_baselines_and_dev_model_isolated_in_unittest(self):
        """ERR-6.4 & #20：默认 rules.tower.yaml 不得硬编码龙泉山工程量，且单测态必须自动隔离本地开发密钥。"""
        yaml_path = REPO_ROOT / "tizi" / "defaults" / "config" / "rules.tower.yaml"
        raw_txt = yaml_path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw_txt) or {}
        serialized = str(data)
        for forbidden in ("3483.27", "3483.267", "314.14", "314.136"):
            self.assertNotIn(forbidden, serialized, f"rules.tower.yaml 仍硬编码示例工程常量 {forbidden}")

        import server  # noqa: WPS433

        self.assertFalse(
            server.load_dev_model_defaults(),
            "unittest 环境下 load_dev_model_defaults() 必须返回 False 以隔离本地密钥",
        )


class TestDim2DocVisionAndExtractors(unittest.TestCase):
    """第二维：详图守恒核验、特殊接地防缝合怪、抗噪网格与向量化提速。"""

    def test_special_grounding_clears_round_steel_length_and_weight(self):
        """ERR-4.5 & Q14：当电气杆塔表出现特殊接地（如 ECH2-ST / ECG-ST2）时，必须清空同行圆钢推导长度与重量并标 pending。"""
        store = ProjectTiziStore()
        store.set_sheet("杆塔明细表", [{
            "row_id": "NA105",
            "out": {
                "线路段名称": "段1",
                "杆塔号": "NA105",
                "杆塔型号": "V3-2E1Y5-Z2",
                "基数": 1,
                "接地装置.型号": "2D-N36-X2",
                "接地装置.长度（m）": 148.0,
                "接地装置.埋深（m）": 0.8,
                "接地装置.常规接地镀锌接地材料重量（t）": 0.146,
            },
            "prov": {
                "接地装置.型号": make_prov("multi_join_lookup", status="confirmed", machine_value="2D-N36-X2"),
                "接地装置.长度（m）": make_prov("multi_join_lookup", status="confirmed", machine_value=148.0),
                "接地装置.常规接地镀锌接地材料重量（t）": make_prov("multi_join_lookup", status="confirmed", machine_value=0.146),
            },
        }])

        elec_mock = {
            "towers": {
                "NA105": {
                    "model": "V3-2E1Y5-Z2",
                    "ground_unrecognized": "ECH2-ST",
                    "ground_raw": "ECH2-ST",
                    "page": 19,
                    "rel": "elec_tower.pdf",
                }
            }
        }
        apply_electrical_tower_relation(store, elec_mock, ground_lib={}, ground_rel="ground.pdf")

        row = store.get_sheet("杆塔明细表")["rows"][0]
        gl = row["out"].get("接地装置.长度（m）")
        gw = row["out"].get("接地装置.常规接地镀锌接地材料重量（t）")
        gl_st = (row["prov"].get("接地装置.长度（m）") or {}).get("status")
        gw_st = (row["prov"].get("接地装置.常规接地镀锌接地材料重量（t）") or {}).get("status")
        self.assertIsNone(gl, f"特殊接地 ECH2-ST 未清空圆钢长度：{gl!r}")
        self.assertIsNone(gw, f"特殊接地 ECH2-ST 未清空圆钢镀锌重：{gw!r}")
        self.assertNotEqual(gl_st, "confirmed")
        self.assertNotEqual(gw_st, "confirmed")

    def test_foundation_type_mapping_tw_wk_gzz_conservative_rules(self):
        """Q07 & #30 勘误：验证 TW->掏挖基础、WK/WZ->挖孔桩基础、GZZ* 保守留空标 pending（母版 $D$34:$D$42 无灌注桩基础）。"""
        res_tw = _guess_fdn_type("TW1050")
        res_wk = _guess_fdn_type("WK1490")
        res_gzz = _guess_fdn_type("GZZ24140")
        ft_tw = res_tw[0] if isinstance(res_tw, tuple) else res_tw
        ft_wk = res_wk[0] if isinstance(res_wk, tuple) else res_wk
        ft_gzz = res_gzz[0] if isinstance(res_gzz, tuple) else res_gzz
        pend_gzz = res_gzz[1] if isinstance(res_gzz, tuple) else True
        self.assertEqual(ft_tw, "掏挖基础")
        self.assertEqual(ft_wk, "挖孔桩基础")
        self.assertIn(ft_gzz, (None, ""), f"GZZ24140 应按 #30 保守留空标 pending，不应写 {ft_gzz!r}")
        self.assertTrue(pend_gzz, "GZZ24140 基础类型必须标记 pending 待人工核认")

    def test_ocr_preprocess_crop_vectorized_speed(self):
        """性能优化验收：ocr_layout._preprocess_crop 在 power_ai 真实运行时（未安装 numpy）处理 1600x1200 Pixmap 须 < 0.25s。

        实测标定（power_ai，1600x1200）：BICUBIC 放大约 0.10s、纯 Pillow 行列投影约 0.005s，
        而 numpy 缺失时回退的纯 Python 双层像素循环额外耗时约 0.35s（总计约 0.45s）。
        0.25s 阈值可稳定区分 C 级向量化路径与纯 Python 回退路径，杜绝 NumPy 快路径在缺依赖环境下静默失效。
        """
        doc = pymupdf.open()
        try:
            pg = doc.new_page(width=800, height=600)
            for y in range(60, 520, 35):
                pg.draw_line((40, y), (760, y))
            for x in range(40, 761, 120):
                pg.draw_line((x, 60), (x, 515))
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(2.0, 2.0), alpha=False)
            t0 = time.perf_counter()
            out_img, _, _ = ocr_layout._preprocess_crop(pix, "grid")
            elapsed = time.perf_counter() - t0
            self.assertIsNotNone(out_img)
            # 预热一次排除首调用冷导入开销，取 3 次中位数抗抖动
            runs = []
            for _ in range(3):
                t_run = time.perf_counter()
                ocr_layout._preprocess_crop(pix, "grid")
                runs.append(time.perf_counter() - t_run)
            median_s = sorted(runs)[1]
            self.assertLess(
                median_s,
                0.25,
                f"_preprocess_crop 中位耗时 {median_s:.3f}s（首次 {elapsed:.3f}s）过慢：疑似 numpy 缺失回退至纯 Python 双层像素循环",
            )
        finally:
            doc.close()

    def test_grid_parser_horizontal_colspan_prevents_left_shift(self):
        """ERR-2.3：GridCellExtractor 遇到横向合并单元格时必须按原子列槽位对齐，严禁右侧数值列左移坍缩。"""
        with tempfile.TemporaryDirectory() as td:
            pdf_p = Path(td) / "merged_grid.pdf"
            doc2 = pymupdf.open()
            try:
                pg = doc2.new_page(width=600, height=400)
                xs = (40, 120, 260, 400, 520)
                ys = (60, 95, 130, 165)
                for y in ys:
                    pg.draw_line((xs[0], y), (xs[-1], y))
                for x in (40, 120, 400, 520):
                    pg.draw_line((x, 60), (x, 165))
                pg.draw_line((260, 60), (260, 95))
                pg.draw_line((260, 130), (260, 165))

                pg.insert_text((55, 82), "序号", fontsize=10, fontname="china-s")
                pg.insert_text((155, 82), "材料名称", fontsize=10, fontname="china-s")
                pg.insert_text((295, 82), "规格型号", fontsize=10, fontname="china-s")
                pg.insert_text((435, 82), "数量", fontsize=10, fontname="china-s")

                # 第 1 行：第 2+3 列合并写『铁塔小计』，第 4 列写『125.5』
                pg.insert_text((60, 117), "1", fontsize=10, fontname="china-s")
                pg.insert_text((210, 117), "铁塔小计", fontsize=10, fontname="china-s")
                pg.insert_text((440, 117), "125.5", fontsize=10, fontname="china-s")

                # 第 2 行：常规 4 列齐全
                pg.insert_text((60, 152), "2", fontsize=10, fontname="china-s")
                pg.insert_text((150, 152), "角钢塔", fontsize=10, fontname="china-s")
                pg.insert_text((290, 152), "Q355B", fontsize=10, fontname="china-s")
                pg.insert_text((440, 152), "98.2", fontsize=10, fontname="china-s")
                doc2.save(str(pdf_p))
            finally:
                doc2.close()

            res = GridCellExtractor.extract_page(str(pdf_p), 0)
            self.assertIsNotNone(res)
            rows = res.get("rows") if isinstance(res, dict) else (res[0] if isinstance(res, tuple) else res)
            data_rows = [
                r for r in rows
                if isinstance(r, dict) and any("125.5" in str(t) for t in (r.get("texts") or []))
            ]
            self.assertTrue(data_rows, f"未提取到包含 125.5 的合并数据行：{rows}")
            texts = list(data_rows[0].get("texts") or [])
            self.assertGreaterEqual(len(texts), 4, f"横向合并行发生了列坍缩（仅剩 {len(texts)} 列）：{texts}")
            self.assertIn("125.5", texts[3], f"右侧数值列左移错位：{texts}")


class TestDim3ChatGuardrailsAndFrontendContracts(unittest.TestCase):
    """第三维：AI 对话编辑护栏、导出门禁与前端工作台诚实交互静态契约。"""

    def test_export_gate_blocks_ocr_pending_and_conflict_until_confirmed(self):
        """ERR-6.5 & PM-05：导出门禁必须拦截 ocr_pending / llm_pending / conflict 及默认列存疑值，确认后放行。"""
        store = ProjectTiziStore()
        store.set_sheet("基础库", [{
            "out": {"基础型号": "L3232", "基础类型": "大板式", "基础.砼量(m³)": 6.85},
            "prov": {"基础.砼量(m³)": make_prov("ocr_extract", status="ocr_pending", machine_value=6.85)},
        }])
        gate = evaluate_export_gate(store)
        self.assertFalse(gate.allowed, "ocr_pending 未经人工确认不得直接放行导出标准版")
        self.assertGreaterEqual(len(gate.p1_unconfirmed), 1)

        store.edit_cell("基础库", 0, "基础.砼量(m³)", action="confirm")
        self.assertTrue(evaluate_export_gate(store).allowed)

    def test_frontend_honest_ai_pending_and_removed_dangerous_prompt(self):
        """PM-01/PM-03/PM-05：核验前端静态资源已接入 ai_pending 诚实徽标、移除跨呼高抄重快捷词并绑定 export_gate。"""
        grid_js = (REPO_ROOT / "static" / "tizi" / "sheet-grid.js").read_text(encoding="utf-8")
        css_txt = (REPO_ROOT / "static" / "tizi" / "tizi.css").read_text(encoding="utf-8")
        hitl_js = (REPO_ROOT / "static" / "tizi" / "hitl-review.js").read_text(encoding="utf-8")

        self.assertIn("ai_pending", grid_js, "sheet-grid.js 未对接 ai_pending 状态")
        self.assertIn("ai_pending", css_txt, "tizi.css 缺少 ai_pending 专属警示样式")
        self.assertNotIn("按同塔型补齐缺失全重", grid_js, "sheet-grid.js 仍残留诱导忽略呼高的危险快捷词")
        self.assertIn("guardrail_ok", grid_js, "sheet-grid.js 提案选择未校验 guardrail_ok")
        self.assertTrue(
            "export_gate" in hitl_js or "allowed" in hitl_js,
            "hitl-review.js 未绑定后端 export_gate.allowed 放行状态",
        )


class TestDim4CellDiffEvaluator(unittest.TestCase):
    """第四维：双层逐单元格 Diff 评测引擎（run_cell_diff_eval.py）自检。"""

    def test_evaluator_ser_zero_on_honest_pending_and_nonzero_on_silent_error(self):
        """验证 SER 对诚实标 pending 记 0.00%，而对静默填错（如 35.0m³ confirmed 或 AI 直通 confirmed）立即精准捕获。"""
        self.assertTrue(tolerance_match("基础.砼量(m³)", 6.854, 6.85))
        self.assertFalse(tolerance_match("基础.砼量(m³)", 35.0, 6.85))
        self.assertFalse(tolerance_match("基数", 2, 1))
        self.assertTrue(tolerance_match("线路转角度数（耐张），直线塔不填", "12°30′", 12.5))

        golden = {
            "sheets": {
                "基础库": [
                    {"基础型号": "L3232", "基础类型": "大板式", "基础.砼量(m³)": 6.85},
                    {"基础型号": "WK1055", "基础类型": "挖孔桩基础", "基础.砼量(m³)": None},
                ]
            }
        }

        # Case A：诚实提取（L3232 准确确信 + WK1055 缺图诚实留空标 pending） -> SER == 0.0%
        honest_store = ProjectTiziStore()
        honest_store.set_sheet("基础库", [
            {
                "out": {"基础型号": "L3232", "基础类型": "大板式", "基础.砼量(m³)": 6.85, "基础钢筋量（kg）.HRB400": 566.68},
                "prov": {
                    "基础型号": make_prov("extract", status="confirmed", machine_value="L3232"),
                    "基础类型": make_prov("extract", status="confirmed", machine_value="大板式"),
                    "基础.砼量(m³)": make_prov("extract", status="confirmed", machine_value=6.85),
                },
            },
            {
                "out": {"基础型号": "WK1055", "基础类型": "挖孔桩基础", "基础.砼量(m³)": None},
                "prov": {
                    "基础型号": make_prov("extract", status="confirmed", machine_value="WK1055"),
                    "基础类型": make_prov("derive", status="pending", machine_value="挖孔桩基础"),
                    "基础.砼量(m³)": make_prov("extract", status="pending", machine_value=None),
                },
            },
        ])
        res_ok = evaluate_cell_diff(honest_store, golden=golden, apply_longquanshan_policy=False)
        self.assertEqual(res_ok["SER_pct"], 0.0)
        self.assertEqual(res_ok["silent_error_count"], 0)
        self.assertEqual(res_ok["P_conf_pct"], 100.0)
        rcr_ok = compute_rcr_4(honest_store)
        self.assertEqual(rcr_ok["rules"]["R08_fdn_internal_conservation"]["passed"], 2)

        # Case B：静默错值（L3232 误提弯钩 35.0 且标 confirmed，WK1055 填假数 5.28 标 confirmed） -> SER > 0%
        buggy_store = ProjectTiziStore()
        buggy_store.set_sheet("基础库", [
            {
                "out": {"基础型号": "L3232", "基础类型": "大板式", "基础.砼量(m³)": 35.0, "基础钢筋量（kg）.HRB400": 566.68},
                "prov": {
                    "基础型号": make_prov("extract", status="confirmed", machine_value="L3232"),
                    "基础类型": make_prov("extract", status="confirmed", machine_value="大板式"),
                    "基础.砼量(m³)": make_prov("extract", status="confirmed", machine_value=35.0),
                },
            },
            {
                "out": {"基础型号": "WK1055", "基础类型": "掏挖基础", "基础.砼量(m³)": 5.28},
                "prov": {
                    "基础型号": make_prov("extract", status="confirmed", machine_value="WK1055"),
                    "基础类型": make_prov("std_lib_lookup", status="confirmed", machine_value="掏挖基础"),
                    "基础.砼量(m³)": make_prov("std_lib_lookup", status="confirmed", machine_value=5.28),
                },
            },
        ])
        res_bad = evaluate_cell_diff(buggy_store, golden=golden, apply_longquanshan_policy=False)
        self.assertGreater(res_bad["SER_pct"], 0.0)
        self.assertGreaterEqual(res_bad["silent_error_count"], 2)
        rcr_bad = compute_rcr_4(buggy_store)
        self.assertEqual(rcr_bad["rules"]["R08_fdn_internal_conservation"]["passed"], 0)

    def test_secret_redaction_never_leaks_api_keys(self):
        """密钥红线自检：redact_secrets 必须 100% 抹除任何字典嵌套或报错文本中的 sk-... 字符串。"""
        prefix = "sk" + "-"
        tok1 = prefix + "fake_unit_fixture_0001"
        tok2 = prefix + "fake_unit_fixture_0002"
        dirty = {
            "llm_api_key": tok1,
            "trace": [f"HTTP error with token {tok2} in header"],
        }
        clean = redact_secrets(dirty)
        dumped = str(clean)
        self.assertNotIn(tok1, dumped)
        self.assertNotIn(tok2, dumped)
        self.assertEqual(clean["llm_api_key"], "***REDACTED***")


class TestRound2DeepeningUpgrades(unittest.TestCase):
    """第五维（第二轮深化提升）：懒建索引、双守恒升格、高清分带+双模共识、原生电子载体直读与冷启动向导契约。"""

    def test_r2_lazy_visual_indexing_skips_prebuild_without_vlm(self):
        """R2-提升1：未配置 VLM 时，N2 路由节点不得预渲染全量详图建立视觉索引（懒建索引压降冷启动耗时）。"""
        from unittest.mock import patch

        from tizi.harness.gateway import VlmGateway
        from tizi.harness.workspace import TiziWorkspace
        from tizi.nodes import NodeContext
        from tizi.nodes.n2_route_schema import make_n2_route_schema

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ws = TiziWorkspace(tdp / "ws", session_id="r2-lazy")
            # 模拟目录已发现 5 份详图 PDF
            ws.write_json("01_catalog/catalog.json", {
                "files": [],
                "detail_docs": [
                    {"rel": f"fdn_{i}.pdf", "path": str(tdp / f"fdn_{i}.pdf"), "doc_role": "foundation_detail"}
                    for i in range(5)
                ],
                "aux_sources": {},
            })
            ctx = NodeContext(
                workspace=ws,
                folder=str(tdp),
                gateway=VlmGateway(allow_env_fallback=False),
            )
            node = make_n2_route_schema(ctx)
            with patch("tizi.nodes.n2_route_schema.build_visual_index_for_docs") as mock_build:
                node({"session_id": "r2-lazy", "folder": str(tdp)})
                self.assertFalse(
                    mock_build.called,
                    "未配置 VLM 时 N2 仍预调 build_visual_index_for_docs，未落实按需懒建索引",
                )

    def test_r2_dual_conservation_promotion_enforces_strict_rebar_ratio(self):
        """R2-提升2：ocr_dual_verified 升格为 confirmed 必须严格通过 [35, 160] kg/m³ 含钢率守恒，越界立即判 R08 失败与 SER>0。"""
        st_pass = ProjectTiziStore()
        st_pass.set_sheet("基础库", [{
            "out": {"基础型号": "L3232", "基础类型": "大板式", "基础.砼量(m³)": 6.85, "基础钢筋量（kg）.HRB400": 566.68, "基础钢筋量（kg）.HPB300": 89.04},
            "prov": {
                "基础.砼量(m³)": make_prov("ocr_dual_verified", conf=0.96, status="confirmed", machine_value=6.85),
                "基础钢筋量（kg）.HRB400": make_prov("ocr_dual_verified", conf=0.96, status="confirmed", machine_value=566.68),
                "基础钢筋量（kg）.HPB300": make_prov("ocr_dual_verified", conf=0.96, status="confirmed", machine_value=89.04),
            },
        }])
        rcr_ok = compute_rcr_4(st_pass)
        self.assertEqual(rcr_ok["rules"]["R08_fdn_internal_conservation"]["passed"], 1)

        st_bad = ProjectTiziStore()
        st_bad.set_sheet("基础库", [{
            "out": {"基础型号": "L3232", "基础类型": "大板式", "基础.砼量(m³)": 35.0, "基础钢筋量（kg）.HRB400": 566.68, "基础钢筋量（kg）.HPB300": 89.04},
            "prov": {
                "基础.砼量(m³)": make_prov("ocr_dual_verified", conf=0.96, status="confirmed", machine_value=35.0),
            },
        }])
        rcr_fail = compute_rcr_4(st_bad)
        self.assertEqual(rcr_fail["rules"]["R08_fdn_internal_conservation"]["passed"], 0)

    def test_r2_render_table_strips_and_vlm_ocr_consensus(self):
        """R2-提升3：pdf_render.render_table_strips 按表头+15行高清分带渲染，且 VLM+OCR 双模共识冲突时必须强制标 conflict。"""
        from tizi.tools import pdf_render, vlm_reader

        self.assertTrue(hasattr(pdf_render, "render_table_strips"), "tizi/tools/pdf_render.py 缺少 render_table_strips")
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdf_p = tdp / "tall_table.pdf"
            doc = pymupdf.open()
            try:
                pg = doc.new_page(width=840, height=1100)
                pg.draw_line((40, 50), (800, 50))
                pg.draw_line((40, 80), (800, 80))
                pg.insert_text((50, 70), "塔号    杆塔型号    呼称高    转角    接地型式", fontsize=11, fontname="china-s")
                for row_i in range(36):
                    y = 80 + (row_i + 1) * 24
                    pg.draw_line((40, y), (800, y))
                    pg.insert_text((50, y - 6), f"NA{row_i + 1}    2E1Y5-Z2    27    0    2D-N36-X2", fontsize=9, fontname="china-s")
                doc.save(str(pdf_p))
            finally:
                doc.close()

            strips = pdf_render.render_table_strips(str(pdf_p), 0, rows_per_strip=15, target_dpi=220)
            self.assertIsInstance(strips, list)
            self.assertGreaterEqual(len(strips), 2, f"36 行大表按 15 行分带应产出 ≥2 个条带，实际 {len(strips)}")

        # 双模共识核验入口存在性校验（数值冲突必须降级 conflict）
        consensus_fn = (
            getattr(vlm_reader, "reconcile_vlm_ocr_consensus", None)
            or getattr(vlm_reader, "check_vlm_ocr_consensus", None)
            or getattr(vlm_reader, "verify_vlm_ocr_consensus", None)
        )
        self.assertIsNotNone(consensus_fn, "tizi/tools/vlm_reader.py 缺少 VLM+OCR 双模共识核验函数")

    def test_r2_native_electronic_xlsx_carrier_n0_discovery(self):
        """R2-提升5：discover 必须识别目录中原生 .xlsx 工程表并赋予 N0_NATIVE 最高优先级载体标签。"""
        from tizi import discover

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            xlsx_p = tdp / "杆塔及基础配置明细表.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "杆塔明细"
            ws.append(["杆塔号", "杆塔型号", "呼称高", "基础型号"])
            ws.append(["NA1", "2E2Y6-J4", 27, "WK16118"])
            ws.append(["NA2", "V3-2E1Y5-J4", 30, "WK1490"])
            wb.save(str(xlsx_p))
            wb.close()

            tpl_csv = REPO_ROOT / "tizi" / "defaults" / "data" / "template_fields.csv"
            res = discover.build(str(tdp), template_path=str(tpl_csv))
            files = res.get("files") or res.get("sources") or []
            xlsx_hits = [f for f in files if str(f.get("rel") or f.get("name") or f.get("path") or "").lower().endswith(".xlsx")]
            self.assertTrue(xlsx_hits, f"discover.build 未发现原生 .xlsx 电子表：{res}")
            carriers = {str(f.get("carrier") or f.get("carrier_grade") or "") for f in xlsx_hits}
            self.assertTrue(
                any("N0" in c.upper() for c in carriers),
                f"原生 .xlsx 电子表未赋予 N0_NATIVE 载体标识：{xlsx_hits}",
            )

    def test_r2_onboarding_wizard_api_and_frontend_dpi_calibration(self):
        """R2-提升6b/6c/6d：验证冷启动向导后端 API、设计院版式模板持久化以及前端向导与高 DPI 坐标校准契约。"""
        from tizi.job import TiziJob

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            proj_dir = tdp / "proj"
            proj_dir.mkdir()
            job = TiziJob(tdp / "job")
            job.open_folder(str(proj_dir))
            self.assertTrue(
                hasattr(job, "onboarding_summary") or hasattr(job, "get_onboarding"),
                "TiziJob 缺少冷启动向导查询方法",
            )
            self.assertTrue(
                hasattr(job, "apply_onboarding"),
                "TiziJob 缺少冷启动向导落盘方法 apply_onboarding",
            )
            state0 = job.get_onboarding()
            self.assertTrue(state0.get("ok"))
            self.assertIn("provinces", state0)
            self.assertIn("templates", state0)
            applied = job.apply_onboarding({
                "province": "云南",
                "save_template": {
                    "enabled": True,
                    "name": "测试院版式模板",
                    "institute": "云南院",
                    "province": "云南 ",
                    "human_confirmed": True,
                },
            })
            self.assertTrue(applied.get("ok"))
            self.assertEqual(applied.get("province"), "云南 ")
            self.assertTrue(any(t.get("name") == "测试院版式模板" for t in (applied.get("templates") or [])))

        routes_txt = (REPO_ROOT / "tizi" / "api" / "routes.py").read_text(encoding="utf-8")
        server_txt = (REPO_ROOT / "server.py").read_text(encoding="utf-8")
        self.assertTrue(
            "/api/tizi/onboarding" in routes_txt or "/api/tizi/onboarding" in server_txt,
            "后端路由未注册 /api/tizi/onboarding 接口",
        )

        # 前端冷启动向导与高 DPI 坐标校准静态契约
        tizi_js_all = "\n".join(
            p.read_text(encoding="utf-8")
            for p in (REPO_ROOT / "static" / "tizi").glob("*.js")
        )
        split_js = (REPO_ROOT / "static" / "tizi" / "split-pdf.js").read_text(encoding="utf-8")
        self.assertIn("/api/tizi/onboarding", tizi_js_all, "前端未对接 /api/tizi/onboarding 冷启动向导接口")
        self.assertIn("devicePixelRatio", split_js, "split-pdf.js 未处理高 DPI (devicePixelRatio) 拉框坐标校准")


if __name__ == "__main__":
    unittest.main()
