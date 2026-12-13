# -*- coding: utf-8 -*-
"""OCR 结构化四层引擎、红章/SHX 预处理、<18px 双源交叉印证、Sidecar 与多源溯源专项测试。

同时兼容 `D:\\Programs\\miniconda3\\envs\\power_ai\\python.exe -m unittest` 与 `pytest`。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import pymupdf
except ImportError:  # PyMuPDF < 1.24 兼容
    import fitz as pymupdf  # type: ignore[no-redef]
    sys.modules.setdefault("pymupdf", pymupdf)

from PIL import Image, ImageDraw
from pydantic import ValidationError

from build_sidecar_ocr_cad import assert_zero_py_files, build_spec_text
from eval.run_ocr_table_eval import (
    build_smoke_datasets,
    check_strict_gate,
    compute_bbox_metrics,
    compute_merge_acc,
    compute_teds_struct,
    evaluate_dataset_b,
    evaluate_dataset_c,
)
from sidecar.ocr_cad_worker import handle_jsonrpc_request
from tizi.extractors.electrical_tower import parse_structured_table_block
from tizi.extractors.foundation_detail import parse_foundation_table_block
from tizi.grid_parser import GridCellExtractor, StructuredGridAdapter
from tizi.job import TiziJob
from tizi.ocr_layout import OCR_LAYOUT_VERSION, engine_cache_version
from tizi.ocr_local import clean_ocr_engineering_text
from tizi.ocr_preprocess import clean_engineering_stamp, enhance_shx_strokes, tile_large_drawing
from tizi.ocr_structured import (
    StructuredOcrRouter,
    ensure_offline_ocr_env,
    get_ocr_engines_status,
    html_and_bboxes_to_table_block,
    pixel_bbox_to_pdf_bbox,
    verify_models_manifest,
)
from tizi.provenance import make_evidence, make_prov, normalize_evidences
from tizi.schemas.structured_doc import (
    StructuredPageResult,
    StructuredTableBlock,
    StructuredTableCell,
)
from tizi.tools.cv_layout import segment_page_regions
from tizi.tools.vlm_reader import reconcile_vlm_and_ocr


class TestStructuredOcrAndReconcile(unittest.TestCase):
    """覆盖四层解析引擎、红章/SHX预处理、<18px双源交叉印证、Sidecar 与多源溯源。"""

    # ------------------------------------------------------------------
    # 1. Pydantic v2 (extra="forbid") 契约与合并单元格还原
    # ------------------------------------------------------------------
    def test_structured_doc_schema_forbids_extra_and_restores_merged_matrix(self):
        with self.assertRaises(ValidationError):
            StructuredTableCell(row=0, col=0, text="x", unknown_field="bad")  # type: ignore[call-arg]
        with self.assertRaises(ValidationError):
            StructuredTableBlock(table_id="t1", bogus_key=123)  # type: ignore[call-arg]
        with self.assertRaises(ValidationError):
            StructuredPageResult(source_file="a.pdf", unexpected=True)  # type: ignore[call-arg]

        cells = [
            StructuredTableCell(
                row=0, col=0, rowspan=2, colspan=1,
                text="基础型号", bbox_pdf=[10, 10, 90, 50], engine="rapid_onnx_wired",
            ),
            StructuredTableCell(
                row=0, col=1, rowspan=1, colspan=2,
                text="钢筋量(kg)", bbox_pdf=[90, 10, 250, 30], engine="rapid_onnx_wired",
            ),
            StructuredTableCell(
                row=1, col=1, header_path=["钢筋量(kg)", "HRB400"], unit="kg",
                text="HRB400", bbox_pdf=[90, 30, 170, 50], engine="rapid_onnx_wired",
            ),
            StructuredTableCell(
                row=1, col=2, header_path=["钢筋量(kg)", "HPB300"], unit="kg",
                text="HPB300", bbox_pdf=[170, 30, 250, 50], engine="rapid_onnx_wired",
            ),
            StructuredTableCell(
                row=2, col=0, text="WK1490(8.5)", bbox_pdf=[10, 50, 90, 70], engine="rapid_onnx_wired",
            ),
            StructuredTableCell(
                row=2, col=1, header_path=["钢筋量(kg)", "HRB400"], unit="kg",
                text="1185.5", bbox_pdf=[90, 50, 170, 70], engine="rapid_onnx_wired", stamp_cleaned=True,
            ),
            StructuredTableCell(
                row=2, col=2, header_path=["钢筋量(kg)", "HPB300"], unit="kg",
                text="215.2", bbox_pdf=[170, 50, 250, 70], engine="rapid_onnx_wired",
            ),
        ]
        blk = StructuredTableBlock(
            table_id="t_fdn_1",
            page_index=0,
            bbox_pdf=[10, 10, 250, 70],
            rows=3,
            cols=3,
            cells=cells,
            engine="rapid_onnx_wired",
            confidence=0.95,
        )
        mat_fill = blk.to_grid_matrix(fill_merged=True)
        self.assertEqual(mat_fill[0], ["基础型号", "钢筋量(kg)", "钢筋量(kg)"])
        self.assertEqual(mat_fill[1], ["基础型号", "HRB400", "HPB300"])
        self.assertEqual(mat_fill[2], ["WK1490(8.5)", "1185.5", "215.2"])

        md = blk.to_markdown()
        self.assertIn("WK1490(8.5)", md)
        self.assertIn("1185.5", md)
        html_out = blk.to_html()
        self.assertIn('rowspan="2"', html_out)
        self.assertIn('colspan="2"', html_out)

        # 兼容 §3.4 别名 page/row_count/col_count/pred_html
        blk_alias = StructuredTableBlock(
            table_id="t_alias",
            page=2,
            row_count=3,
            col_count=3,
            pred_html=html_out,
            cells=cells,
            engine="rapid_onnx_wired",
        )
        self.assertEqual(blk_alias.page_index, 1)
        self.assertEqual(blk_alias.page, 2)
        self.assertEqual(blk_alias.rows, 3)
        self.assertEqual(blk_alias.cols, 3)

        page_res = StructuredPageResult(
            source_file="demo.pdf",
            page_index=0,
            width_pt=842.0,
            height_pt=595.0,
            engine="rapid_onnx_wired",
            confidence_tier="direct_extract",
            tables=[blk],
            stamp_cleaned=True,
        )
        self.assertEqual(page_res.to_grid_matrix(0, fill_merged=True)[2][1], "1185.5")
        self.assertIn("WK1490(8.5)", page_res.to_markdown())

    def test_structured_grid_adapter_expands_rowspan_colspan_isomorphic_to_grid_parser(self):
        pred_html = (
            "<table><tbody>"
            '<tr><td rowspan="2">基础型号</td><td colspan="2">钢筋(kg)</td></tr>'
            "<tr><td>HRB400</td><td>HPB300</td></tr>"
            "<tr><td>WK1055</td><td>980.5</td><td>142.3</td></tr>"
            "</tbody></table>"
        )
        cell_boxes = [
            [10.0, 10.0, 100.0, 50.0],
            [100.0, 10.0, 260.0, 30.0],
            [100.0, 30.0, 180.0, 50.0],
            [180.0, 30.0, 260.0, 50.0],
            [10.0, 50.0, 100.0, 70.0],
            [100.0, 50.0, 180.0, 70.0],
            [180.0, 50.0, 260.0, 70.0],
        ]
        blk = html_and_bboxes_to_table_block(pred_html, cell_boxes, table_id="tbl_adapt", engine="rapid_onnx_wired")
        payload = StructuredGridAdapter.to_grid_payload(blk)

        self.assertEqual(payload["mode"], "structured_grid")
        self.assertEqual(payload["page"], 1)
        self.assertEqual(len(payload["rows"]), 3)
        self.assertEqual(payload["rows"][0]["cells"][1]["col_span"], 2)
        self.assertEqual(payload["rows"][0]["cells"][2]["col_span"], 0)
        self.assertTrue(payload["rows"][1]["cells"][0]["merged_from_above"])
        self.assertEqual(payload["rows"][1]["cells"][0]["text"], "基础型号")
        self.assertEqual(payload["rows"][2]["texts"], ["WK1055", "980.5", "142.3"])
        self.assertIn("钢筋(kg).HRB400", payload["composite_headers"])
        self.assertTrue(payload["header_fingerprint"])
        self.assertEqual(payload["cell_bbox"]["2,1"], [100.0, 50.0, 180.0, 70.0])

    # ------------------------------------------------------------------
    # 2. bbox_pdf 坐标反算精度 (误差 <= 3.0 pt)
    # ------------------------------------------------------------------
    def test_pixel_bbox_to_pdf_bbox_accuracy_within_3pt(self):
        dpi = 300.0
        page_w_pt, page_h_pt = 842.0, 595.0
        crop_offset = (120.5, 88.25)
        gt_boxes = [
            [140.0, 100.0, 220.0, 125.0],
            [220.0, 100.0, 340.5, 125.0],
            [340.5, 125.0, 480.2, 160.8],
            [510.0, 200.0, 790.0, 420.0],
        ]
        scale = dpi / 72.0
        pred_boxes = []
        for gb in gt_boxes:
            px0 = round((gb[0] - crop_offset[0]) * scale)
            py0 = round((gb[1] - crop_offset[1]) * scale)
            px1 = round((gb[2] - crop_offset[0]) * scale)
            py1 = round((gb[3] - crop_offset[1]) * scale)
            poly = [[px0, py0], [px1, py0], [px1, py1], [px0, py1]]
            pred_boxes.append(pixel_bbox_to_pdf_bbox(poly, dpi, page_w_pt, page_h_pt, crop_offset_pt=crop_offset))

        metrics = compute_bbox_metrics(pred_boxes, gt_boxes)
        self.assertLessEqual(metrics["p95_pt_err"], 3.0)
        self.assertLessEqual(metrics["max_pt_err"], 0.5)
        self.assertGreaterEqual(metrics["mean_iou"], 0.98)

    # ------------------------------------------------------------------
    # 3. 红章清理（RGB & HSV 增强）、SHX 增强、大图分片与工程符号纠偏
    # ------------------------------------------------------------------
    def test_red_stamp_clean_rgb_and_hsv_boost_preserves_black_text(self):
        img = Image.new("RGB", (400, 300), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        for x in range(140, 220, 10):
            draw.line([(x, 120), (x, 170)], fill=(20, 20, 20), width=2)
        draw.ellipse((110, 90, 250, 230), outline=(220, 30, 30), width=12)
        draw.rectangle((150, 145, 210, 160), fill=(215, 35, 35))
        for x in range(152, 208, 12):
            draw.line([(x, 140), (x, 168)], fill=(18, 18, 18), width=2)

        cleaned, has_stamp = clean_engineering_stamp(img, enable_hsv_boost=False)
        self.assertTrue(has_stamp)
        r_st, g_st, _ = cleaned.getpixel((115, 160))
        self.assertLess(r_st - g_st, 15)
        self.assertGreater(r_st, 200)
        r_bk, g_bk, b_bk = cleaned.getpixel((152, 150))
        self.assertLess(max(r_bk, g_bk, b_bk), 80)

        # 纯黑白无章图纸不应误触发去章
        bw_img = Image.new("RGB", (300, 200), (255, 255, 255))
        ImageDraw.Draw(bw_img).line([(30, 50), (260, 50)], fill=(15, 15, 15), width=3)
        bw_out, bw_stamp = clean_engineering_stamp(bw_img, enable_hsv_boost=True)
        self.assertFalse(bw_stamp)
        self.assertLess(max(bw_out.getpixel((100, 50))), 40)

        # 暗洋红/偏紫老旧印章测试 HSV 增强模式
        mag_img = Image.new("RGB", (400, 300), (255, 255, 255))
        mdraw = ImageDraw.Draw(mag_img)
        mdraw.ellipse((120, 80, 260, 220), outline=(165, 62, 130), width=12)
        mdraw.line([(160, 110), (160, 190)], fill=(20, 20, 20), width=2)
        mag_cleaned, mag_flag = clean_engineering_stamp(mag_img, enable_hsv_boost=True)
        self.assertTrue(mag_flag)
        self.assertLess(max(mag_cleaned.getpixel((160, 150))), 80)

    def test_enhance_shx_strokes_and_tile_large_drawing(self):
        tiny = Image.new("RGB", (200, 100), (255, 255, 255))
        ImageDraw.Draw(tiny).line([(20, 50), (180, 50)], fill=(90, 90, 90), width=1)
        enh = enhance_shx_strokes(tiny, target_dpi=350, src_dpi=175, white_border_px=16)
        self.assertEqual(enh.width, 432)
        self.assertEqual(enh.height, 232)
        self.assertEqual(enh.getpixel((0, 0)), (255, 255, 255))

        big = Image.new("RGB", (3200, 2000), (255, 255, 255))
        tiles = tile_large_drawing(big, max_side=1500, overlap=80)
        self.assertEqual(len(tiles), 6)
        for t in tiles:
            self.assertLessEqual(t["width"], 1500)
            self.assertLessEqual(t["height"], 1500)
            self.assertEqual(t["image"].size, (t["width"], t["height"]))
        self.assertEqual(max(t["bbox_px"][2] for t in tiles), 3200)
        self.assertEqual(max(t["bbox_px"][3] for t in tiles), 2000)

    def test_clean_ocr_engineering_text_shx_and_rebar_rules(self):
        self.assertEqual(clean_ocr_engineering_text("%%130 Ø12 / %%132 ∅18"), "HPB300 Φ12 / HRB400 Φ18")
        self.assertEqual(clean_ocr_engineering_text("%%133 Φ20 / 45%%d / %%p0.5"), "HRB500 Φ20 / 45° / ±0.5")
        self.assertEqual(clean_ocr_engineering_text("1,234.56"), "1234.56")
        self.assertEqual(clean_ocr_engineering_text("HPB3OO HRB4O0 HRB50O"), "HPB300 HRB400 HRB500")
        self.assertEqual(clean_ocr_engineering_text("018@200 / O16@150"), "Φ18@200 / Φ16@150")
        self.assertEqual(clean_ocr_engineering_text("HRB400 018"), "HRB400 Φ18")
        self.assertEqual(clean_ocr_engineering_text("018", col_hint="主筋直径"), "Φ18")
        self.assertEqual(clean_ocr_engineering_text("0.18", col_hint="主筋直径"), "0.18")
        self.assertEqual(clean_ocr_engineering_text("2018", col_hint="主筋直径"), "2018")
        # 电力造价专家边界回归：严禁误伤合法电力器材型号与钢号
        for legal_code in ("DX-016", "JLB20A-010", "2N-1U2-012", "Q25", "Q235"):
            self.assertEqual(clean_ocr_engineering_text(legal_code, col_hint="型号及规格"), legal_code)
            self.assertEqual(clean_ocr_engineering_text(legal_code, col_hint="规格"), legal_code)
            self.assertEqual(clean_ocr_engineering_text(legal_code, col_hint="钢筋直径"), legal_code)

    # ------------------------------------------------------------------
    # 4. <18px VLM + OCR 交叉印证（死守 SER = 0.00%）
    # ------------------------------------------------------------------
    def test_reconcile_vlm_and_ocr_intercepts_all_small_font_misreads(self):
        vlm_cells = {
            "tower_weight_range": "13.0-25.7t",
            "concrete_m3": 18.0,
            "hrb400_kg": 1165.5,
            "pile_len_m": 15.0,
            "bolt_dia": 17,
            "exact_match": 24.5,
            "vlm_only_small": 9.8,
        }
        ocr_cells = {
            "tower_weight_range": "13.9-28.7t",
            "concrete_m3": 18.8,
            "hrb400_kg": 1195.5,
            "pile_len_m": 13.0,
            "bolt_dia": 11,
            "exact_match": 24.5,
            "vlm_only_small": None,
        }
        res = reconcile_vlm_and_ocr(
            vlm_cells,
            ocr_cells,
            cell_height_px=15.0,
            min_safe_height_px=18.0,
        )
        for conflict_k in ("tower_weight_range", "concrete_m3", "hrb400_kg", "pile_len_m", "bolt_dia"):
            item = res[conflict_k]
            self.assertEqual(item["status"], "conflict", f"{conflict_k} 必须标 conflict")
            self.assertEqual(item["consensus"], "conflict")
            self.assertTrue(item["requires_high_dpi_recrop"])
            self.assertTrue(item["diff_reason"])
            self.assertEqual(len(item["conflict_candidates"]), 2)
            self.assertTrue(item["dual_source_evidence"]["small_font_guard_triggered"])

        self.assertEqual(res["exact_match"]["status"], "vlm_verified")
        self.assertEqual(res["exact_match"]["engine"], "ocr_vlm_reconciled")
        self.assertEqual(res["exact_match"]["confidence_tier"], "ai_multi_step")

        self.assertEqual(res["vlm_only_small"]["status"], "vlm_pending")
        self.assertTrue(res["vlm_only_small"]["requires_high_dpi_recrop"])
        self.assertTrue(all(v["status"] != "confirmed" for v in res.values()))

    # ------------------------------------------------------------------
    # 5. 离线环境变量、模型 SHA-256 清单、四层路由器与优雅降级 WinRT
    # ------------------------------------------------------------------
    def test_offline_env_guard_and_models_manifest_sha256(self):
        env_map = ensure_offline_ocr_env()
        self.assertEqual(os.environ["HF_HUB_OFFLINE"], "1")
        self.assertEqual(os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"], "True")
        self.assertEqual(os.environ["RAPIDOCR_OFFLINE"], "1")
        self.assertEqual(env_map["RAPIDOCR_OFFLINE"], "1")

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            model_file = tmp_path / "det.onnx"
            payload = b"mock-onnx-weights-v5"
            model_file.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            (tmp_path / "models_manifest.json").write_text(
                json.dumps({"files": [{"path": "det.onnx", "sha256": digest}]}),
                encoding="utf-8",
            )
            ok_res = verify_models_manifest(tmp_path)
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["checked"], 1)

            model_file.write_bytes(b"tampered-weights")
            bad_res = verify_models_manifest(tmp_path)
            self.assertFalse(bad_res["ok"])
            self.assertEqual(len(bad_res["mismatched"]), 1)

            (tmp_path / "models_manifest.json").write_text(
                json.dumps({"files": [{"path": "../escape.onnx", "sha256": digest}]}),
                encoding="utf-8",
            )
            trav_res = verify_models_manifest(tmp_path)
            self.assertFalse(trav_res["ok"])
            self.assertEqual(trav_res["mismatched"][0]["actual"], "PATH_TRAVERSAL_BLOCKED")

    def test_structured_router_tier2_tier3_semaphore_and_graceful_winrt_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            scan_pdf = tmp_path / "scanned.pdf"
            doc = pymupdf.open()
            pg = doc.new_page(width=595, height=842)
            pg.draw_rect(pymupdf.Rect(50, 50, 300, 150), color=(0, 0, 0), width=1)
            doc.save(str(scan_pdf))
            doc.close()

            # A) Tier 2 mock RapidONNX sidecar
            class _FakeBridge:
                def list_servers(self):
                    return [{"id": "rapid_onnx_ocr", "enabled": True, "circuit_state": "closed"}]

                def call_tool(self, qualified_name: str, arguments: dict):
                    return SimpleNamespace(
                        ok=True,
                        data={
                            "available": True,
                            "engine": "rapid_onnx_wired",
                            "tables": [
                                {
                                    "pred_html": (
                                        '<table><tr><td colspan="2">汇总</td></tr>'
                                        "<tr><td>HRB400</td><td>1,234.5</td></tr></table>"
                                    ),
                                    "cell_bboxes": [
                                        [100, 100, 500, 180],
                                        [100, 180, 300, 260],
                                        [300, 180, 500, 260],
                                    ],
                                }
                            ],
                            "text_blocks": [{"text": "018@200", "bbox_px": [100, 50, 260, 90], "conf": 0.95}],
                        },
                    )

            router_t2 = StructuredOcrRouter(mcp_bridge=_FakeBridge())
            res_t2 = router_t2.parse_pdf_page(str(scan_pdf), page=1, dpi=300, clean_stamp=False, prefer_vector=False)
            self.assertEqual(res_t2.carrier_tier, "tier2_onnx")
            self.assertEqual(res_t2.engine, "rapid_onnx_wired")
            self.assertEqual(len(res_t2.tables), 1)
            self.assertEqual(res_t2.tables[0].cells[2].text, "1234.5")
            self.assertEqual(res_t2.text_blocks[0]["text"], "Φ18@200")

            # B) Tier 3 PP-StructureV3 全局单并发锁验证
            active_cnt = 0
            peak_cnt = 0
            cnt_lock = threading.Lock()

            class _FakePpV3Bridge:
                def list_servers(self):
                    return [{"id": "pp_structure_v3", "enabled": True, "circuit_state": "closed"}]

                def call_tool(self, qualified_name: str, arguments: dict):
                    nonlocal active_cnt, peak_cnt
                    with cnt_lock:
                        active_cnt += 1
                        peak_cnt = max(peak_cnt, active_cnt)
                    time.sleep(0.05)
                    with cnt_lock:
                        active_cnt -= 1
                    return SimpleNamespace(
                        ok=True,
                        data={
                            "table_res_list": [
                                {"pred_html": "<table><tr><td>C25</td><td>12.4</td></tr></table>", "cell_box_list": []}
                            ]
                        },
                    )

            router_t3 = StructuredOcrRouter(
                mcp_bridge=_FakePpV3Bridge(),
                preferred_engine="pp_structure_v3",
                rules_cfg={"integrations": {"enable_pp_structure_v3": True, "enable_rapid_onnx": True}},
            )
            t3_results = []

            def _worker():
                t3_results.append(
                    router_t3.parse_pdf_page(str(scan_pdf), page=1, dpi=150, clean_stamp=False, prefer_vector=False)
                )

            th1 = threading.Thread(target=_worker)
            th2 = threading.Thread(target=_worker)
            th1.start()
            th2.start()
            th1.join()
            th2.join()
            self.assertEqual(peak_cnt, 1, "PP-StructureV3 必须受全局 Semaphore(1) 单并发锁保护")
            self.assertTrue(all(r.engine == "pp_structure_v3" for r in t3_results))

            # C) 无侧车且无进程内 ONNX 时，100% 平滑降级 WinRT
            with mock.patch("tizi.ocr_layout.available", return_value=True), mock.patch(
                "tizi.ocr_layout.ocr_pdf_pages",
                return_value={0: [{"text": "HRB4O0 1,050.0", "x0": 50, "y0": 60, "x1": 180, "y1": 80}]},
            ):
                router_fb = StructuredOcrRouter(mcp_bridge=None)
                router_fb._inproc_rapid_checked = True
                router_fb._inproc_rapid_ocr = None
                router_fb._inproc_table_checked = True
                router_fb._inproc_table_engine = None

                res_fb = router_fb.parse_pdf_page(str(scan_pdf), page=1, dpi=200, clean_stamp=False, prefer_vector=False)
                self.assertEqual(res_fb.carrier_tier, "fallback_winrt")
                self.assertEqual(res_fb.engine, "winrt_ocr")
                self.assertEqual(res_fb.text_blocks[0]["text"], "HRB400 1050.0")

            # D) 引擎状态探针与缓存版本隔离
            status = get_ocr_engines_status(mcp_bridge=_FakeBridge(), models_dir=tmp_path)
            self.assertTrue(status["ok"])
            self.assertTrue(status["tiers"]["tier2_onnx"])
            self.assertTrue(any(e["id"] == "rapid_onnx" and e["available"] for e in status["engines"]))
            self.assertEqual(engine_cache_version("winrt"), OCR_LAYOUT_VERSION)
            self.assertEqual(engine_cache_version("rapid_onnx_wired"), "rapid_onnx_wired-layout-v2")

    # ------------------------------------------------------------------
    # 6. cv_layout 融合、foundation_detail 与 electrical_tower 消费 StructuredTableBlock
    # ------------------------------------------------------------------
    def test_cv_layout_fusion_and_extractors_consume_structured_table_block(self):
        with tempfile.TemporaryDirectory() as td:
            pdf_p = Path(td) / "detail.pdf"
            doc = pymupdf.open()
            pg = doc.new_page(width=842, height=595)
            pg.insert_text((600, 500), "WK1490(8.5)")
            doc.save(str(pdf_p))
            doc.close()

            seg = segment_page_regions(
                str(pdf_p),
                0,
                layout_regions=[{"kind": "table", "bbox": [450.0, 40.0, 810.0, 320.0], "conf": 0.94}],
            )
            tbl_regs = [r for r in seg["regions"] if r["kind"] == "param_table"]
            self.assertTrue(
                any(r.get("engine") == "rapid_layout" and r["bbox"] == [450.0, 40.0, 810.0, 320.0] for r in tbl_regs)
            )

            # GridCellExtractor.extract_page_with_pdfplumber 无 pdfplumber 时静默回退 PyMuPDF
            g_out = GridCellExtractor.extract_page_with_pdfplumber(str(pdf_p), 0)
            self.assertIn("rows", g_out)

        fdn_blk = StructuredTableBlock(
            table_id="fdn_tbl",
            page_index=0,
            bbox_pdf=[450.0, 40.0, 810.0, 220.0],
            rows=4,
            cols=4,
            engine="rapid_onnx_wired",
            cells=[
                StructuredTableCell(row=0, col=0, text="混凝土(m³)", bbox_pdf=[450, 40, 620, 70], engine="rapid_onnx_wired"),
                StructuredTableCell(row=0, col=2, text="钢材(kg)", bbox_pdf=[620, 40, 810, 70], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=0, text="基础本体 C25", bbox_pdf=[450, 70, 540, 110], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=1, text="12.40", bbox_pdf=[540, 70, 620, 110], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=2, text="HRB400", bbox_pdf=[620, 70, 710, 110], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=3, text="1185.5", bbox_pdf=[710, 70, 810, 110], engine="rapid_onnx_wired"),
                StructuredTableCell(row=2, col=0, text="C15垫层", bbox_pdf=[450, 110, 540, 150], engine="rapid_onnx_wired"),
                StructuredTableCell(row=2, col=1, text="0.80", bbox_pdf=[540, 110, 620, 150], engine="rapid_onnx_wired"),
                StructuredTableCell(row=2, col=2, text="HPB300", bbox_pdf=[620, 110, 710, 150], engine="rapid_onnx_wired"),
                StructuredTableCell(row=2, col=3, text="215.2", bbox_pdf=[710, 110, 810, 150], engine="rapid_onnx_wired"),
                StructuredTableCell(row=3, col=0, text="合计", bbox_pdf=[450, 150, 540, 190], engine="rapid_onnx_wired"),
                StructuredTableCell(row=3, col=1, header_path=["混凝土(m³)"], text="13.20", bbox_pdf=[540, 150, 620, 190], engine="rapid_onnx_wired"),
                StructuredTableCell(row=3, col=3, header_path=["钢材(kg)"], text="1400.7", bbox_pdf=[710, 150, 810, 190], engine="rapid_onnx_wired"),
            ],
        )
        fdn_res = parse_foundation_table_block(fdn_blk, model_code="WK1490(8.5)")
        self.assertEqual(fdn_res["concrete_m3"], 12.4)
        self.assertEqual(fdn_res["cushion_concrete_m3"], 0.8)
        self.assertEqual(fdn_res["hrb400_kg"], 1185.5)
        self.assertEqual(fdn_res["hpb300_kg"], 215.2)
        self.assertEqual(fdn_res["field_bboxes"]["hrb400_kg"], [710.0, 70.0, 810.0, 110.0])

        et_blk = StructuredTableBlock(
            table_id="et_tbl",
            page_index=0,
            bbox_pdf=[20, 40, 760, 200],
            rows=2,
            cols=5,
            engine="rapid_onnx_wired",
            cells=[
                StructuredTableCell(row=0, col=0, text="杆塔号", bbox_pdf=[20, 40, 90, 70], engine="rapid_onnx_wired"),
                StructuredTableCell(row=0, col=1, text="杆塔型号", bbox_pdf=[90, 40, 240, 70], engine="rapid_onnx_wired"),
                StructuredTableCell(row=0, col=2, text="接地型号", bbox_pdf=[410, 40, 500, 70], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=0, text="NA1", bbox_pdf=[20, 90, 90, 120], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=1, text="V3-2E1Y5-J4-30", bbox_pdf=[90, 90, 240, 120], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=2, text="1S-N02-F1A", bbox_pdf=[410, 90, 500, 120], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=3, text="0.8m", bbox_pdf=[505, 90, 545, 120], engine="rapid_onnx_wired"),
            ],
        )
        et_res = parse_structured_table_block(et_blk, page_no=1)
        self.assertEqual(len(et_res["towers"]), 1)
        tw = et_res["towers"][0]
        self.assertEqual(tw["tower_no"], "NA1")
        self.assertEqual(tw["model"], "V3-2E1Y5-J4")
        self.assertEqual(tw["ground_model"], "1S-N02-F1A")
        self.assertEqual(tw["engine"], "rapid_onnx_wired")
        self.assertEqual(tw["cell_bboxes"]["model"], [90.0, 90.0, 240.0, 120.0])

    # ------------------------------------------------------------------
    # 7. 多源多图溯源透传与支持格式扩展（provenance.py & job.py）
    # ------------------------------------------------------------------
    def test_multi_source_provenance_passthrough_and_supported_extensions(self):
        ev1 = make_evidence(
            "主源", "电气/杆塔明细表.pdf", page=3, bbox=[50, 100, 140, 125], raw_text="WK1490(8.5)",
            cell_ref={"table_id": "t1", "row": 2, "col": 3, "rowspan": 1, "colspan": 1, "header_path": ["基础型号"]},
            relation_tag="主源:电气塔位表",
            logic_bubble="由电气塔位表明确基础型号为 WK1490(8.5)",
            engine="rapid_onnx_wired",
            confidence_tier="direct_extract",
        )
        ev2 = make_evidence(
            "核对源", "结构/基础详图_WK1490.png", page=1, bbox=[480, 120, 560, 150], raw_text="12.40",
            relation_tag="推导输入:基础库砼量",
            logic_bubble="基础库单腿 12.4m³ × 4腿 = 49.6m³",
            engine="rapid_onnx_wired",
            confidence_tier="rule_derived",
        )
        ev3 = make_evidence(
            "矢量源", "CAD/WK1490.dxf", page=1, bbox=[10, 20, 80, 40], raw_text="C25 12.4",
            relation_tag="矢量印证:DXF材料表",
            engine="cad_dxf",
            confidence_tier="direct_extract",
        )
        pv = make_prov(
            "derived",
            evidences=[ev1, ev2, ev3],
            engine="rapid_onnx_wired",
            confidence_tier="rule_derived",
            formula_trace="12.4 × 4 = 49.6 m³",
        )
        norm = normalize_evidences(pv)
        self.assertEqual(len(norm), 3)
        self.assertEqual(norm[0]["cell_ref"]["table_id"], "t1")
        self.assertTrue(norm[1]["logic_bubble"].startswith("基础库单腿"))
        self.assertTrue(norm[2]["file"].endswith(".dxf"))

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            data_dir = tmp_path / "inputs"
            data_dir.mkdir()
            job = TiziJob(str(tmp_path / "job_ws"))
            job.folder = str(data_dir)
            cell_ser = job._serialize_sheet_cell(49.6, pv)
            self.assertEqual(len(cell_ser["evidences"]), 3)
            self.assertEqual(len(cell_ser["locate_evidences"]), 3)
            self.assertEqual(cell_ser["multi_source_count"], 3)
            self.assertEqual(cell_ser["locate_rel"], "电气/杆塔明细表.pdf")
            self.assertEqual(cell_ser["locate_page"], 3)
            self.assertEqual(cell_ser["engine"], "rapid_onnx_wired")
            self.assertEqual(cell_ser["confidence_tier"], "rule_derived")

            for fname in ("a.pdf", "b.xlsx", "c.png", "d.jpg", "e.tif", "f.dxf", "g.dwg"):
                (data_dir / fname).write_bytes(b"placeholder")
            docs = job._scan_onboarding_documents()
            by_name = {d["name"]: d for d in docs}
            self.assertTrue({"a.pdf", "b.xlsx", "c.png", "d.jpg", "e.tif", "f.dxf", "g.dwg"}.issubset(by_name.keys()))
            self.assertEqual(by_name["f.dxf"]["carrier"], "N1_CAD_DXF")
            self.assertEqual(by_name["g.dwg"]["carrier"], "N1_CAD_DWG")
            self.assertEqual(by_name["c.png"]["carrier"], "T0_IMAGE")

    # ------------------------------------------------------------------
    # 8. Sidecar JSON-RPC 2.0 协议、构建守卫与评测 CLI
    # ------------------------------------------------------------------
    def test_sidecar_jsonrpc_and_build_script_zero_py_guard(self):
        init_resp = handle_jsonrpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertIsNotNone(init_resp)
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "powercosting-ocr-cad-sidecar")

        list_resp = handle_jsonrpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertEqual(
            tool_names,
            {
                "ocr_parse_page",
                "ocr_parse_table_region",
                "layout_detect_regions",
                "cad_parse_dxf",
                "sidecar_health",
            },
        )

        health_resp = handle_jsonrpc_request({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "sidecar_health", "arguments": {}},
        })
        sc = health_resp["result"]["structuredContent"]
        self.assertTrue(sc["ok"])
        self.assertEqual(sc["env"]["OMP_NUM_THREADS"], "4")
        self.assertEqual(sc["env"]["ORT_INTRA_OP_NUM_THREADS"], "4")
        self.assertEqual(sc["env"]["HF_HUB_OFFLINE"], "1")

        # 真实子进程 stdio 冒烟测试
        worker_path = ROOT / "sidecar" / "ocr_cad_worker.py"
        stdin_payload = (
            json.dumps({"jsonrpc": "2.0", "id": 10, "method": "ping"}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 11, "method": "shutdown"}) + "\n"
        )
        proc = subprocess.run(
            [sys.executable, str(worker_path), "--mcp-stdio"],
            input=stdin_payload,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0)
        out_lines = [json.loads(ln) for ln in proc.stdout.strip().splitlines() if ln.strip()]
        self.assertEqual(out_lines[0]["id"], 10)
        self.assertTrue(out_lines[0]["result"]["ok"])

        # build_sidecar_ocr_cad.py 过滤 .py/.pyi 与零 .py 硬断言验证
        spec_txt = build_spec_text()
        self.assertIn(".py", spec_txt)
        self.assertIn(".pyi", spec_txt)
        self.assertIn("pandas", spec_txt)

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            clean_dir = tmp_path / "clean_dist"
            clean_dir.mkdir()
            (clean_dir / "PowerCostOcrCadWorker.exe").write_bytes(b"MZ")
            assert_zero_py_files(clean_dir)

            dirty_dir = tmp_path / "dirty_dist"
            dirty_dir.mkdir()
            (dirty_dir / "leak.py").write_text("x = 1\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                assert_zero_py_files(dirty_dir)

    def test_eval_ocr_table_cli_metrics_and_strict_gate(self):
        bench_b, bench_c = build_smoke_datasets()
        rb = evaluate_dataset_b(bench_b)
        rc = evaluate_dataset_c(bench_c)
        self.assertEqual(rb["teds_struct"], 1.0)
        self.assertEqual(rb["merge_acc"], 1.0)
        self.assertGreaterEqual(rb["bbox"]["mean_iou"], 0.90)
        self.assertLessEqual(rb["bbox"]["p95_pt_err"], 3.0)
        self.assertEqual(rc["intercept_rate"], 1.0)
        self.assertIsNone(rc["ser"])  # 互证函数没有自动确认格，无法计算自动确认错误率
        self.assertEqual(rc["auto_count"], 0)
        self.assertEqual(rc["false_consensus"], 0)
        ok, fails = check_strict_gate({"dataset_b": rb, "dataset_c": rc})
        self.assertTrue(ok)
        self.assertEqual(fails, [])

        # 非对称结构测试 compute_teds_struct 与 compute_merge_acc
        sim = compute_teds_struct(
            "<table><tr><td>A</td><td>B</td></tr></table>",
            '<table><tr><td colspan="2">A</td></tr></table>',
        )
        self.assertLess(sim, 1.0)
        self.assertGreater(sim, 0.0)
        m_acc = compute_merge_acc(
            [{"row": 0, "col": 0, "rowspan": 2, "colspan": 1}],
            [{"row": 0, "col": 0, "rowspan": 2, "colspan": 1}, {"row": 0, "col": 1, "rowspan": 1, "colspan": 2}],
        )
        self.assertEqual(m_acc, 0.5)

    # ------------------------------------------------------------------
    # 9. 架构专家特性开关接线 + 造价专家 HRB500 独立守恒回归测试
    # ------------------------------------------------------------------
    def test_feature_flags_wiring_ocr_vlm_and_job_cad_switches(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            scan_pdf = tmp_path / "scan_flag.pdf"
            doc = pymupdf.open()
            pg = doc.new_page(width=595, height=842)
            pg.draw_rect(pymupdf.Rect(50, 50, 300, 150), color=(0, 0, 0), width=1)
            doc.save(str(scan_pdf))
            doc.close()

            class _HealthySidecarBridge:
                def __init__(self):
                    self.calls = 0

                def list_servers(self):
                    return [
                        {"id": "rapid_onnx_ocr", "enabled": True, "circuit_state": "closed"},
                        {"id": "pp_structure_v3", "enabled": True, "circuit_state": "closed"},
                    ]

                def call_tool(self, qualified_name: str, arguments: dict):
                    self.calls += 1
                    return SimpleNamespace(ok=True, data={"available": True, "tables": [], "text_blocks": []})

            bridge = _HealthySidecarBridge()

            # 1) enable_rapid_onnx=False 时跳过 Tier 2 直接降级 WinRT
            with mock.patch("tizi.ocr_layout.available", return_value=True), mock.patch(
                "tizi.ocr_layout.ocr_pdf_pages", return_value={0: [{"text": "fallback", "x0": 10, "y0": 10, "x1": 60, "y1": 25}]}
            ):
                r_off = StructuredOcrRouter(
                    mcp_bridge=bridge,
                    rules_cfg={"integrations": {"enable_rapid_onnx": False, "enable_pp_structure_v3": False}},
                )
                res_off = r_off.parse_pdf_page(str(scan_pdf), page=1, prefer_vector=False)
                self.assertEqual(res_off.carrier_tier, "fallback_winrt")
                self.assertEqual(bridge.calls, 0)

                # 2) ocr.engine="winrt_only" 规范化为 winrt_ocr 并跳过 Tier 2/3
                r_winrt = StructuredOcrRouter(
                    mcp_bridge=bridge,
                    rules_cfg={"integrations": {"enable_rapid_onnx": True, "ocr": {"engine": "winrt_only"}}},
                )
                self.assertEqual(r_winrt.preferred_engine, "winrt_ocr")
                res_w = r_winrt.parse_pdf_page(str(scan_pdf), page=1, prefer_vector=False)
                self.assertEqual(res_w.carrier_tier, "fallback_winrt")
                self.assertEqual(bridge.calls, 0)

                # 3) enable_pp_structure_v3=False 时阻断 Tier 3
                r_no_t3 = StructuredOcrRouter(
                    mcp_bridge=bridge,
                    preferred_engine="pp_structure_v3",
                    rules_cfg={"integrations": {"enable_rapid_onnx": False, "enable_pp_structure_v3": False}},
                )
                res_no_t3 = r_no_t3.parse_pdf_page(str(scan_pdf), page=1, prefer_vector=False)
                self.assertEqual(res_no_t3.carrier_tier, "fallback_winrt")
                self.assertEqual(bridge.calls, 0)

            # 4) get_ocr_engines_status 反映开关关闭态
            st_winrt = get_ocr_engines_status(
                mcp_bridge=bridge,
                rules_cfg={"integrations": {"enable_rapid_onnx": False, "enable_pp_structure_v3": False, "ocr": {"engine": "winrt_only"}}},
            )
            self.assertEqual(st_winrt["active_engine"], "winrt_ocr")
            self.assertFalse(st_winrt["tiers"]["tier2_onnx"])
            self.assertFalse(st_winrt["tiers"]["tier3_sidecar"])

            # 5) reconcile_vlm_and_ocr 默认从 integrations.ocr.small_font_reconcile_px 读取阈值
            with mock.patch(
                "tizi.aux_rules.load_aux_rules",
                return_value={"integrations": {"ocr": {"small_font_reconcile_px": 22.0}}},
            ):
                rec_20 = reconcile_vlm_and_ocr({"concrete_m3": 12.40}, {"concrete_m3": 12.41}, cell_height_px=20.0)
                self.assertEqual(rec_20["concrete_m3"]["status"], "conflict")
                self.assertEqual(rec_20["concrete_m3"]["dual_source_evidence"]["min_safe_height_px"], 22.0)

            # 6) job.py supported_ext 受 enable_cad_dxf / cad.enabled / cad.allow_dwg_via_local_oda 控制
            data_dir = tmp_path / "cad_inputs"
            data_dir.mkdir()
            for fn in ("a.pdf", "b.dxf", "c.dwg"):
                (data_dir / fn).write_bytes(b"data")
            job = TiziJob(str(tmp_path / "job_ws"))
            job.folder = str(data_dir)

            with mock.patch(
                "tizi.aux_rules.load_aux_rules",
                return_value={"integrations": {"enable_cad_dxf": False, "cad": {"enabled": False, "allow_dwg_via_local_oda": False}}},
            ):
                names_off = {d["name"] for d in job._scan_onboarding_documents()}
                self.assertIn("a.pdf", names_off)
                self.assertNotIn("b.dxf", names_off)
                self.assertNotIn("c.dwg", names_off)

            with mock.patch(
                "tizi.aux_rules.load_aux_rules",
                return_value={"integrations": {"enable_cad_dxf": True, "cad": {"enabled": True, "allow_dwg_via_local_oda": False}}},
            ):
                names_dxf_only = {d["name"] for d in job._scan_onboarding_documents()}
                self.assertIn("b.dxf", names_dxf_only)
                self.assertNotIn("c.dwg", names_dxf_only)

    def test_foundation_hrb500_extracted_independently_and_conserved(self):
        # StructuredTableBlock 含 HRB400 + HRB500 + HPB300 不互相覆写且代数守恒
        blk = StructuredTableBlock(
            table_id="fdn_hrb500",
            page_index=0,
            bbox_pdf=[400, 40, 800, 260],
            rows=5,
            cols=4,
            engine="rapid_onnx_wired",
            cells=[
                StructuredTableCell(row=0, col=0, text="混凝土(m³)", bbox_pdf=[400, 40, 600, 70], engine="rapid_onnx_wired"),
                StructuredTableCell(row=0, col=2, text="钢材(kg)", bbox_pdf=[600, 40, 800, 70], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=0, text="基础本体 C30", bbox_pdf=[400, 70, 500, 110], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=1, text="16.50", bbox_pdf=[500, 70, 600, 110], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=2, text="HRB400", bbox_pdf=[600, 70, 700, 110], engine="rapid_onnx_wired"),
                StructuredTableCell(row=1, col=3, text="1000.0", bbox_pdf=[700, 70, 800, 110], engine="rapid_onnx_wired"),
                StructuredTableCell(row=2, col=2, text="HRB500", bbox_pdf=[600, 110, 700, 150], engine="rapid_onnx_wired"),
                StructuredTableCell(row=2, col=3, text="450.5", bbox_pdf=[700, 110, 800, 150], engine="rapid_onnx_wired"),
                StructuredTableCell(row=3, col=2, text="HPB300", bbox_pdf=[600, 150, 700, 190], engine="rapid_onnx_wired"),
                StructuredTableCell(row=3, col=3, text="180.0", bbox_pdf=[700, 150, 800, 190], engine="rapid_onnx_wired"),
                StructuredTableCell(row=4, col=0, text="合计", bbox_pdf=[400, 190, 500, 230], engine="rapid_onnx_wired"),
                StructuredTableCell(row=4, col=1, header_path=["混凝土(m³)"], text="16.50", bbox_pdf=[500, 190, 600, 230], engine="rapid_onnx_wired"),
                StructuredTableCell(row=4, col=3, header_path=["钢材(kg)"], text="1630.5", bbox_pdf=[700, 190, 800, 230], engine="rapid_onnx_wired"),
            ],
        )
        res = parse_foundation_table_block(blk, model_code="GZZ24168")
        self.assertEqual(res["hrb400_kg"], 1000.0)
        self.assertEqual(res["hrb500_kg"], 450.5)
        self.assertEqual(res["hpb300_kg"], 180.0)
        self.assertEqual(res["steel_total_kg"], 1630.5)
        self.assertTrue(res["steel_conserved"])
        self.assertIn("hrb500_kg", res["field_bboxes"])

        # 同时验证 parse_foundation_detail_pdfs 主循环：HRB400 + HRB500 共存时不覆写且四重守恒通过
        from tizi.extractors.foundation_detail import parse_foundation_detail_pdfs

        with tempfile.TemporaryDirectory() as td:
            pdf_p = Path(td) / "GZZ24168基础详图.pdf"
            doc = pymupdf.open()
            doc.new_page(width=842, height=595)
            doc.save(str(pdf_p))
            doc.close()

            mock_box = (400.0, 40.0, 800.0, 240.0)
            mock_lines = [
                {"text": "混凝土(m3)", "x0": 410, "y0": 45, "x1": 580, "y1": 60},
                {"text": "钢材(kg)", "x0": 650, "y0": 45, "x1": 780, "y1": 60},
                {"text": "基础 C30 16.50", "x0": 410, "y0": 80, "x1": 580, "y1": 95},
                {"text": "HRB400 1000.0", "x0": 650, "y0": 80, "x1": 780, "y1": 95},
                {"text": "HRB500 450.5", "x0": 650, "y0": 110, "x1": 780, "y1": 125},
                {"text": "HPB300 180.0", "x0": 650, "y0": 140, "x1": 780, "y1": 155},
                {"text": "合计 16.50", "x0": 410, "y0": 170, "x1": 580, "y1": 185},
                {"text": "1630.5", "x0": 690, "y0": 170, "x1": 780, "y1": 185},
            ]
            with mock.patch("tizi.extractors.foundation_detail.detect_adaptive_table_bbox", return_value=(mock_box, [65.0, 100.0, 130.0, 160.0, 195.0])), \
                 mock.patch("tizi.extractors.foundation_detail._extract_native_table_lines", return_value=(mock_lines, mock_box, True)), \
                 mock.patch("tizi.extractors.foundation_detail.extract_notes_box_text", return_value=("", None)):
                specs = parse_foundation_detail_pdfs([{"path": str(pdf_p), "name": pdf_p.name, "rel": pdf_p.name}])
            self.assertIn("GZZ24168", specs)
            sp = specs["GZZ24168"]
            self.assertEqual(sp["hrb400_kg"], 1000.0)
            self.assertEqual(sp["hrb500_kg"], 450.5)
            self.assertEqual(sp["hpb300_kg"], 180.0)
            self.assertTrue(sp["steel_verified"])
            self.assertTrue(sp["quad_verified"])


if __name__ == "__main__":
    unittest.main()
