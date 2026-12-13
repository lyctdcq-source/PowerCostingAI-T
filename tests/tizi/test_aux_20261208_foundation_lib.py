# -*- coding: utf-8 -*-
"""20261208 《基础库》括号桩长变体、WK/WZ 归灌注桩、其他钢材归并、两级类型/VLM mm→m 与成孔工艺默认单元测试。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from tizi.discover import detect_aux_sources  # noqa: E402
from tizi.extractors.foundation import (  # noqa: E402
    _infer_code_dims,
    build_foundation_lib_conditional_defaults,
    build_foundation_sheets,
    recalc_foundation_links,
)
from tizi.extractors.foundation_detail import (  # noqa: E402
    _infer_dimensions_from_code,
    convert_dim_mm_to_m,
    extract_vlm_shape_and_dims,
    merge_other_steel_into_rebar,
    parse_foundation_detail_pdfs,
    parse_notes_semantics,
)
from tizi.relation.survey_relations import load_aux_rules  # noqa: E402
from tizi.schemas.base import ErrorCode, ToolResult  # noqa: E402
from tizi.store import ProjectTiziStore  # noqa: E402


_LAYOUT = {
    "columns": [
        {"key": "fdn_a", "label": "基础型号A"},
        {"key": "fdn_b", "label": "基础型号B"},
        {"key": "fdn_c", "label": "基础型号C"},
        {"key": "fdn_d", "label": "基础型号D"},
        {"key": "remark", "label": "备注"},
    ],
}


def _tower(tid: str, legs: tuple[str, str, str, str], *, t_kind: str = "角钢塔", pid: str = "P1") -> dict:
    return {
        "project_id": pid,
        "page": 1,
        "bbox": [10.0, 20.0, 400.0, 35.0],
        "cells": {
            "fdn_a": legs[0],
            "fdn_b": legs[1],
            "fdn_c": legs[2],
            "fdn_d": legs[3],
            "remark": "",
        },
        "out": {
            "单项工程名称": "220kV测试工程",
            "线路段名称": "A回",
            "杆塔号": tid,
            "杆塔类型": t_kind,
            "基数": 1,
        },
        "prov": {},
    }


class TestAux20261208FoundationLib(unittest.TestCase):
    def test_discover_recognizes_foundation_detail_subdirectories(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sub_dir = root / "三、结构部分" / "第二卷 基础施工图"
            sub_dir.mkdir(parents=True, exist_ok=True)
            f1 = sub_dir / "WK1490(8.5)基础施工图.pdf"
            f2 = sub_dir / "L3232基础结构图.pdf"
            f_excl = sub_dir / "混凝土护壁图.pdf"
            for f in (f1, f2, f_excl):
                f.write_bytes(b"%PDF-1.4\n")

            aux = detect_aux_sources([], root=str(root))
            det_names = {d["name"] for d in (aux.get("fdn_details") or [])}
            self.assertIn(f1.name, det_names)
            self.assertIn(f2.name, det_names)
            self.assertNotIn(f_excl.name, det_names)

    def test_wk_wz_dimensions_go_to_pile_cols_not_orig_soil_and_three_way_exclusive(self):
        for fn in (_infer_code_dims, _infer_dimensions_from_code):
            # WZ1050 -> 灌注桩 M~O，绝不写入原状土 F~H
            d_wz = fn("WZ1050")
            self.assertEqual(d_wz["pile_d"], 1.0)
            self.assertEqual(d_wz["pile_l"], 5.0)
            self.assertEqual(d_wz["pile_branch"], "否")
            self.assertIsNone(d_wz["orig_d"])
            self.assertIsNone(d_wz["orig_h"])
            self.assertIsNone(d_wz["grav_l"])

            # 括号桩长变体 WZ1060(5.5) -> pile_l = 5.5m
            d_wz_v = fn("WZ1060(5.5)")
            self.assertEqual(d_wz_v["pile_d"], 1.0)
            self.assertEqual(d_wz_v["pile_l"], 5.5)
            self.assertEqual(d_wz_v["pile_branch"], "否")
            self.assertIsNone(d_wz_v["orig_h"])

            # WK1490(8.5) -> 灌注桩 M~O
            d_wk_v = fn("WK1490(8.5)")
            self.assertEqual(d_wk_v["pile_d"], 1.4)
            self.assertEqual(d_wk_v["pile_l"], 8.5)
            self.assertIsNone(d_wk_v["orig_d"])

            # TW1280 -> 原状土 F~H
            d_tw = fn("TW1280")
            self.assertEqual(d_tw["orig_d"], 1.2)
            self.assertEqual(d_tw["orig_h"], 8.0)
            self.assertIsNone(d_tw["pile_d"])
            self.assertIsNone(d_tw["grav_l"])

            # L3232 -> 重力式 I~L
            d_l = fn("L3232")
            self.assertEqual(d_l["grav_l"], 3.2)
            self.assertEqual(d_l["grav_w"], 3.2)
            self.assertEqual(d_l["grav_d"], 3.2)
            self.assertIsNone(d_l["pile_d"])
            self.assertIsNone(d_l["orig_d"])

    def test_other_steel_merge_default_hpb300_and_configurable_hrb400(self):
        m_hpb = merge_other_steel_into_rebar(600.0, 80.0, 25.5, target="HPB300")
        self.assertEqual(m_hpb["hrb400_kg"], 600.0)
        self.assertEqual(m_hpb["hpb300_kg"], 105.5)
        self.assertIn("80", m_hpb["formula_trace"])
        self.assertIn("25.5", m_hpb["formula_trace"])

        m_hrb = merge_other_steel_into_rebar(600.0, 80.0, 25.5, target="HRB400")
        self.assertEqual(m_hrb["hrb400_kg"], 625.5)
        self.assertEqual(m_hrb["hpb300_kg"], 80.0)
        self.assertIn("HRB400", m_hrb["formula_trace"])

    def test_two_level_type_notes_and_vlm_mm_to_m_conversion(self):
        # 1) 说明文字语义解析
        n_dug = parse_notes_semantics("说明：1. 本基础采用人工挖孔灌注桩，基础混凝土强度等级采用C25。")
        self.assertEqual(n_dug["fdn_type"], "挖孔桩基础")
        self.assertFalse(n_dug["fdn_type_pending"])
        self.assertTrue(n_dug["is_manual_dug_pile"])
        self.assertEqual(n_dug["concrete_grade"], "C25")

        n_drilled = parse_notes_semantics("说明：1. 机械钻孔灌注桩，混凝土采用C30灌，超灌高度500mm。")
        self.assertIsNone(n_drilled["fdn_type"])
        self.assertTrue(n_drilled["fdn_type_pending"])
        self.assertTrue(n_drilled["is_drilled_pile"])
        self.assertEqual(n_drilled["concrete_grade"], "C30灌")
        self.assertEqual(n_drilled["overpour_m"], 0.5)

        n_grav = parse_notes_semantics("说明：直柱大板式基础，立柱宽度为800mm，基础混凝土C25。")
        self.assertEqual(n_grav["fdn_type"], "大板式")
        self.assertEqual(n_grav["grav_col_w_m"], 0.8)

        # 2) mm → m 换算
        v1, tr1 = convert_dim_mm_to_m("600mm")
        self.assertEqual(v1, 0.6)
        self.assertIn("0.001", tr1)
        v2, _ = convert_dim_mm_to_m(3200, "mm")
        self.assertEqual(v2, 3.2)

        # 3) VLM 形状与重力式立柱宽提取（Mock vlm_visual_read）
        class _FakeGw:
            configured = True

        fake_tr = ToolResult(
            ok=True,
            code=ErrorCode.OK,
            data={
                "proposals": [
                    {"field": "基础类型", "value": "阶梯式", "unit": "", "model_self_conf": 0.9},
                    {"field": "重力式.立柱宽(m)", "value": 750, "unit": "mm", "model_self_conf": 0.92},
                    {"field": "重力式.底板宽(m)", "value": 3400, "unit": "mm", "model_self_conf": 0.92},
                ]
            },
            summary="ok",
        )
        with patch("tizi.tools.vlm_reader.vlm_visual_read", return_value=fake_tr):
            vres = extract_vlm_shape_and_dims("fake.pdf", "L3432", gateway=_FakeGw())
        self.assertTrue(vres["vlm_used"])
        self.assertEqual(vres["fdn_type"], "阶梯式")
        self.assertEqual(vres["fdn_type_source"], "vlm")
        self.assertEqual(vres["dims"]["grav_col_w"], 0.75)
        self.assertEqual(vres["dims"]["grav_w"], 3.4)

    def test_p_to_au_conditional_defaults_manual_dug_vs_drilled_vs_gravity(self):
        # 人工挖孔桩：S 凿桩头 = 0，R 无说明默认 0 (pending)，预制桩 X..AE 留空
        v_dug, p_dug = build_foundation_lib_conditional_defaults("WK1490(8.5)", "挖孔桩基础")
        self.assertEqual(v_dug["灌注桩基础.凿桩头总量(个)"], 0)
        self.assertEqual(v_dug["灌注桩基础.加灌长度(m)"], 0)
        self.assertEqual(p_dug["灌注桩基础.加灌长度(m)"]["status"], "pending")
        self.assertIsNone(v_dug["预制桩基础.桩设计全长(m)"])
        self.assertEqual(v_dug["商品砼"], "否")
        self.assertEqual(v_dug["护板重量（kg）"], 0)

        # 机械钻孔灌注桩：R = 0.5m, S = 1个
        v_drl, _ = build_foundation_lib_conditional_defaults("GZZ24140", None)
        self.assertEqual(v_drl["灌注桩基础.加灌长度(m)"], 0.5)
        self.assertEqual(v_drl["灌注桩基础.凿桩头总量(个)"], 1)
        self.assertEqual(v_drl["混凝土标号"], "C30")

        # 重力式基础：R/S 均留空 None
        v_grav, _ = build_foundation_lib_conditional_defaults("L3232", "大板式")
        self.assertIsNone(v_grav["灌注桩基础.加灌长度(m)"])
        self.assertIsNone(v_grav["灌注桩基础.凿桩头总量(个)"])

    def test_bracketed_variants_dual_mode_other_steel_and_exact_then_base_recalc(self):
        t_rows = [
            _tower("NA1", ("WK1490(8.5)", "WK1490(8.5)", "WZ1060(5.5)", "WZ1060(5.5)")),
            _tower("NA2", ("WK1490(8.0)", "WK1490(8.0)", "GZZ24140", "GZZ24140")),
        ]
        detail_specs = {
            "WK1490(8.5)": {
                "model": "WK1490(8.5)",
                "fdn_type": "挖孔桩基础",
                "fdn_type_pending": False,
                "fdn_type_source": "notes",
                "concrete_m3": 14.0,
                "hrb400_kg": 700.0,
                "hpb300_kg": 90.0,
                "other_steel_kg": 20.0,
                "concrete_grade": "C25",
                "quad_verified": True,
                "rel": "WK1490(8.5)基础施工图.pdf",
                "page": 1,
                "bbox": [0, 0, 100, 100],
            },
            "WK1490": {
                "model": "WK1490",
                "fdn_type": "挖孔桩基础",
                "fdn_type_pending": False,
                "concrete_m3": 15.0,
                "hrb400_kg": 750.0,
                "hpb300_kg": 100.0,
                "other_steel_kg": 0.0,
                "concrete_grade": "C25",
                "quad_verified": True,
                "rel": "WK1490基础施工图.pdf",
                "page": 1,
                "bbox": [0, 0, 100, 100],
            },
            "GZZ24140": {
                "model": "GZZ24140",
                "fdn_type": None,
                "fdn_type_pending": True,
                "is_drilled_pile": True,
                "concrete_m3": 20.0,
                "hrb400_kg": 1200.0,
                "hpb300_kg": 150.0,
                "other_steel_kg": 30.0,
                "concrete_grade": "C30",
                "quad_verified": True,
                "rel": "GZZ24140基础施工图.pdf",
                "page": 1,
                "bbox": [0, 0, 100, 100],
            },
        }

        # 模式 1：无详图空表免提（skip_foundation_library=True），available_models 保留括号变体
        fres_skip = build_foundation_sheets(
            tower_v2_rows=t_rows, layout=_LAYOUT, struct_rel="struct.pdf", skip_foundation_library=True,
        )
        self.assertEqual(fres_skip["lib_rows"], [])
        self.assertEqual(fres_skip["meta"]["mode"], "manual_template_only")
        self.assertIn("WK1490(8.5)", fres_skip["meta"]["available_models"])
        self.assertIn("WZ1060(5.5)", fres_skip["meta"]["available_models"])

        # 模式 2：启用基础库详图提取（skip_foundation_library=False）
        fres = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout=_LAYOUT,
            struct_rel="struct.pdf",
            fdn_detail_specs=detail_specs,
            skip_foundation_library=False,
        )
        self.assertEqual(fres["meta"]["mode"], "auto_extracted")
        # 明细表与基础库均保留括号变体
        self.assertEqual(fres["detail_rows"][0]["out"]["基础型号.A腿"], "WK1490(8.5)")
        self.assertEqual(fres["detail_rows"][0]["out"]["基础型号.C腿"], "WZ1060(5.5)")
        lib_by_id = {r["row_id"]: r for r in fres["lib_rows"]}
        self.assertIn("WK1490(8.5)", lib_by_id)
        self.assertIn("WZ1060(5.5)", lib_by_id)
        self.assertIn("WK1490(8.0)", lib_by_id)
        self.assertEqual(lib_by_id["WK1490(8.5)"]["base_model"], "WK1490")

        # WK1490(8.5)：其他钢材 20kg 归并至 HPB300 (90 + 20 = 110kg) + formula_trace + S=0
        r_wk85 = lib_by_id["WK1490(8.5)"]
        self.assertEqual(r_wk85["out"]["基础钢筋量（kg）.HPB300"], 110.0)
        self.assertIn("20", r_wk85["prov"]["基础钢筋量（kg）.HPB300"]["formula_trace"])
        self.assertEqual(r_wk85["out"]["灌注桩.桩直径(m)"], 1.4)
        self.assertEqual(r_wk85["out"]["灌注桩.桩长(m)"], 8.5)
        self.assertIsNone(r_wk85["out"]["原状土.基础直径(m)"])
        self.assertEqual(r_wk85["out"]["灌注桩基础.凿桩头总量(个)"], 0)

        # WK1490(8.0)：括号变体仅命中母图 WK1490，砼量标 pending 提醒按变体详图/插值核填
        r_wk80 = lib_by_id["WK1490(8.0)"]
        self.assertEqual(r_wk80["prov"]["基础.砼量(m³)"]["status"], "pending")
        self.assertEqual(r_wk80["out"]["灌注桩.桩长(m)"], 8.0)

        # GZZ24140：机械钻孔桩 R=0.5m, S=1个，其他钢材 30kg 并入 HPB300 (150+30=180kg)
        r_gzz = lib_by_id["GZZ24140"]
        self.assertEqual(r_gzz["out"]["灌注桩基础.加灌长度(m)"], 0.5)
        self.assertEqual(r_gzz["out"]["灌注桩基础.凿桩头总量(个)"], 1)
        self.assertEqual(r_gzz["out"]["基础钢筋量（kg）.HPB300"], 180.0)

        # 配置切换为 HRB400 时，其他钢材归并至 HRB400
        cfg_hrb = load_aux_rules(overrides={"foundation": {"other_steel_merge_target": "HRB400"}})
        fres_hrb = build_foundation_sheets(
            tower_v2_rows=t_rows, layout=_LAYOUT, struct_rel="struct.pdf",
            fdn_detail_specs=detail_specs, skip_foundation_library=False, rules_cfg=cfg_hrb,
        )
        lib_hrb = {r["row_id"]: r for r in fres_hrb["lib_rows"]}
        self.assertEqual(lib_hrb["WK1490(8.5)"]["out"]["基础钢筋量（kg）.HRB400"], 720.0)
        self.assertEqual(lib_hrb["WK1490(8.5)"]["out"]["基础钢筋量（kg）.HPB300"], 90.0)

        # recalc_foundation_links：精确变体优先 + base_model 回退
        store = ProjectTiziStore()
        store.set_sheet("杆塔明细表", t_rows)
        store.set_sheet("基础明细表", [
            {
                "row_id": "NA1",
                "out": {
                    "线路段名称": "A回", "杆塔号": "NA1",
                    "基础型号.A腿": "WK1490(8.5)", "基础型号.B腿": "WK1490(8.5)",
                    "基础型号.C腿": "WK1490(7.5)", "基础型号.D腿": "WK1490(7.5)",
                },
                "prov": {},
            }
        ])
        store.set_sheet("基础库", [
            {"row_id": "WK1490(8.5)", "base_model": "WK1490", "out": {"基础型号": "WK1490(8.5)", "基础.砼量(m³)": 14.0, "基础钢筋量（kg）.HRB400": 700.0, "基础钢筋量（kg）.HPB300": 110.0}, "prov": {}},
            {"row_id": "WK1490", "base_model": "WK1490", "out": {"基础型号": "WK1490", "基础.砼量(m³)": 15.0, "基础钢筋量（kg）.HRB400": 750.0, "基础钢筋量（kg）.HPB300": 100.0}, "prov": {}},
        ])
        recalc_foundation_links(store)
        row_det = store.get_sheet("基础明细表")["rows"][0]
        # A/B 精确命中 WK1490(8.5)=14.0*2=28.0；C/D WK1490(7.5) 回退母型 WK1490=15.0*2=30.0 -> 合计 58.0m³
        self.assertEqual(row_det["out"]["基础总砼量(参考m³)"], 58.0)
        # 钢筋：810*2 + 850*2 = 3320.0kg
        self.assertEqual(row_det["out"]["基础总钢筋(参考kg)"], 3320.0)

    def test_multipage_booklet_and_native_vector_text_tier1_without_ocr(self):
        """#2 多页合订本 PDF 逐页型号识别 + 原生矢量文字层 Tier 1 直提（无 OCR 引擎仍正常解析并四重守恒）。"""
        import pymupdf

        with tempfile.TemporaryDirectory() as td:
            booklet_p = Path(td) / "第二卷_基础施工图合订本.pdf"
            single_p = Path(td) / "WZ1060(5.5)基础施工图.pdf"

            # 1) 构造 3 页合订本 PDF（文件名不含型号）
            doc = pymupdf.open()
            # 第 1 页：WK1490(8.5) 人工挖孔桩（含其他钢材 20kg + 右侧说明）
            pg1 = doc.new_page(width=842, height=595)
            pg1.insert_text((530, 60), "混凝土(m3)", fontname="china-s", fontsize=9)
            pg1.insert_text((695, 60), "钢材(kg)", fontname="china-s", fontsize=9)
            pg1.insert_text((530, 80), "基础C25", fontname="china-s", fontsize=9)
            pg1.insert_text((605, 80), "14.0", fontname="china-s", fontsize=9)
            pg1.insert_text((690, 80), "HRB400", fontname="china-s", fontsize=9)
            pg1.insert_text((770, 80), "700.0", fontname="china-s", fontsize=9)
            pg1.insert_text((690, 98), "HPB300", fontname="china-s", fontsize=9)
            pg1.insert_text((770, 98), "90.0", fontname="china-s", fontsize=9)
            pg1.insert_text((690, 116), "其他钢材", fontname="china-s", fontsize=9)
            pg1.insert_text((770, 116), "20.0", fontname="china-s", fontsize=9)
            pg1.insert_text((530, 134), "合计", fontname="china-s", fontsize=9)
            pg1.insert_text((605, 134), "14.0", fontname="china-s", fontsize=9)
            pg1.insert_text((770, 134), "810.0", fontname="china-s", fontsize=9)
            pg1.insert_text((530, 320), "说明：1.本基础采用人工挖孔灌注桩，基础混凝土采用C25。", fontname="china-s", fontsize=9)
            pg1.insert_text((620, 545), "图名：WK1490(8.5)基础施工图", fontname="china-s", fontsize=10)

            # 第 2 页：L3232 重力式大板基础（含 C15 垫层 + 立柱宽 800mm）
            pg2 = doc.new_page(width=842, height=595)
            pg2.insert_text((530, 60), "混凝土(m3)", fontname="china-s", fontsize=9)
            pg2.insert_text((695, 60), "钢材(kg)", fontname="china-s", fontsize=9)
            pg2.insert_text((530, 80), "基础C25", fontname="china-s", fontsize=9)
            pg2.insert_text((605, 80), "12.5", fontname="china-s", fontsize=9)
            pg2.insert_text((690, 80), "HRB400", fontname="china-s", fontsize=9)
            pg2.insert_text((770, 80), "620.0", fontname="china-s", fontsize=9)
            pg2.insert_text((530, 98), "C15垫层", fontname="china-s", fontsize=9)
            pg2.insert_text((605, 98), "1.5", fontname="china-s", fontsize=9)
            pg2.insert_text((690, 98), "HPB300", fontname="china-s", fontsize=9)
            pg2.insert_text((770, 98), "80.0", fontname="china-s", fontsize=9)
            pg2.insert_text((530, 116), "合计", fontname="china-s", fontsize=9)
            pg2.insert_text((605, 116), "14.0", fontname="china-s", fontsize=9)
            pg2.insert_text((770, 116), "700.0", fontname="china-s", fontsize=9)
            pg2.insert_text((530, 320), "说明：1.直柱大板式基础，立柱宽度为800mm，基础混凝土采用C25。", fontname="china-s", fontsize=9)
            pg2.insert_text((620, 545), "图名：L3232基础结构图", fontname="china-s", fontsize=10)

            # 第 3 页：目录页（无型号，应自动跳过）
            pg3 = doc.new_page(width=842, height=595)
            pg3.insert_text((200, 100), "图纸目录：本册共含基础施工图2张", fontname="china-s", fontsize=12)
            doc.save(str(booklet_p))
            doc.close()

            # 2) 构造单页独立原生文字 PDF（文件名含型号，向后兼容路径）
            doc_s = pymupdf.open()
            pgs = doc_s.new_page(width=842, height=595)
            pgs.insert_text((530, 60), "混凝土(m3)", fontname="china-s", fontsize=9)
            pgs.insert_text((695, 60), "钢材(kg)", fontname="china-s", fontsize=9)
            pgs.insert_text((530, 80), "基础C25", fontname="china-s", fontsize=9)
            pgs.insert_text((605, 80), "9.0", fontname="china-s", fontsize=9)
            pgs.insert_text((690, 80), "HRB400", fontname="china-s", fontsize=9)
            pgs.insert_text((770, 80), "420.0", fontname="china-s", fontsize=9)
            pgs.insert_text((690, 98), "HPB300", fontname="china-s", fontsize=9)
            pgs.insert_text((770, 98), "60.0", fontname="china-s", fontsize=9)
            pgs.insert_text((530, 116), "合计", fontname="china-s", fontsize=9)
            pgs.insert_text((605, 116), "9.0", fontname="china-s", fontsize=9)
            pgs.insert_text((770, 116), "480.0", fontname="china-s", fontsize=9)
            pgs.insert_text((530, 320), "说明：人工挖孔灌注桩基础，基础混凝土C25。", fontname="china-s", fontsize=9)
            doc_s.save(str(single_p))
            doc_s.close()

            # 模拟无离线 OCR 引擎环境：原生矢量文字层直提仍应 100% 成功
            with patch("tizi.extractors.foundation_detail.ocr_layout.available", return_value=False):
                specs = parse_foundation_detail_pdfs(
                    [
                        {"path": str(booklet_p), "name": booklet_p.name, "rel": booklet_p.name},
                        {"path": str(single_p), "name": single_p.name, "rel": single_p.name},
                    ],
                    cache_dir=td,
                )

            self.assertIn("WK1490(8.5)", specs)
            self.assertIn("L3232", specs)
            self.assertIn("WZ1060(5.5)", specs)

            s_wk = specs["WK1490(8.5)"]
            self.assertEqual(s_wk["page"], 1)
            self.assertEqual(s_wk["text_source"], "native_vector")
            self.assertEqual(s_wk["concrete_m3"], 14.0)
            self.assertEqual(s_wk["hrb400_kg"], 700.0)
            self.assertEqual(s_wk["hpb300_kg"], 110.0)
            self.assertEqual(s_wk["other_steel_kg"], 20.0)
            self.assertEqual(s_wk["fdn_type"], "挖孔桩基础")
            self.assertEqual(s_wk["pile_d"], 1.4)
            self.assertEqual(s_wk["pile_l"], 8.5)
            self.assertTrue(s_wk["quad_verified"])

            s_l = specs["L3232"]
            self.assertEqual(s_l["page"], 2)
            self.assertEqual(s_l["text_source"], "native_vector")
            self.assertEqual(s_l["concrete_m3"], 12.5)
            self.assertEqual(s_l["cushion_concrete_m3"], 1.5)
            self.assertEqual(s_l["hrb400_kg"], 620.0)
            self.assertEqual(s_l["hpb300_kg"], 80.0)
            self.assertEqual(s_l["fdn_type"], "大板式")
            self.assertEqual(s_l["grav_col_w"], 0.8)
            self.assertTrue(s_l["quad_verified"])

            s_wz = specs["WZ1060(5.5)"]
            self.assertEqual(s_wz["page"], 1)
            self.assertEqual(s_wz["text_source"], "native_vector")
            self.assertEqual(s_wz["concrete_m3"], 9.0)
            self.assertEqual(s_wz["pile_l"], 5.5)
            self.assertTrue(s_wz["quad_verified"])

    def test_preserve_bracketed_variants_explicit_true_with_skip_foundation_library(self):
        """#1a 显式传 preserve_bracketed_variants=True（即使 skip_foundation_library=True）时四腿型号 100% 保留括号变体。"""
        t_rows = [
            _tower("NA1", ("WK1490(8.5)", "WK1490（8.5）", "WZ1060(5.5)", "WZ1060（5.5）")),
        ]
        fres = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout=_LAYOUT,
            struct_rel="struct.pdf",
            skip_foundation_library=True,
            preserve_bracketed_variants=True,
        )
        self.assertEqual(fres["lib_rows"], [])
        self.assertEqual(fres["meta"]["mode"], "manual_template_only")
        out = fres["detail_rows"][0]["out"]
        self.assertEqual(out["基础型号.A腿"], "WK1490(8.5)")
        self.assertEqual(out["基础型号.B腿"], "WK1490(8.5)")
        self.assertEqual(out["基础型号.C腿"], "WZ1060(5.5)")
        self.assertEqual(out["基础型号.D腿"], "WZ1060(5.5)")

        # 默认参数向后兼容（skip_foundation_library=True 且未显式开启 preserve_bracketed_variants）
        fres_default = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout=_LAYOUT,
            struct_rel="struct.pdf",
            skip_foundation_library=True,
        )
        self.assertEqual(fres_default["lib_rows"], [])
        self.assertIn("WK1490(8.5)", fres_default["meta"]["available_models"])
        self.assertIn("WZ1060(5.5)", fres_default["meta"]["available_models"])

    def test_p0_3b_list_input_missing_placeholder_pending_type_and_evidences_and_discover_p1_p2(self):
        import pymupdf
        from tizi.extractors.foundation import build_foundation_library_rows

        # 1) P0-3b：兼容 list[str] 传入、缺详图型号占位行、未推断基础类型标 pending、补挂详图溯源证据
        detail_specs = {
            "WK1490(8.5)": {
                "model": "WK1490(8.5)",
                "fdn_type": "挖孔桩基础",
                "fdn_type_pending": False,
                "fdn_type_source": "notes",
                "concrete_m3": 14.0,
                "hrb400_kg": 700.0,
                "hpb300_kg": 100.0,
                "concrete_grade": "C25",
                "quad_verified": True,
                "rel": "基础施工图/WK1490.pdf",
                "page": 2,
                "bbox": [10.0, 20.0, 200.0, 120.0],
            },
            "GZZ24140": {
                "model": "GZZ24140",
                "fdn_type": None,
                "fdn_type_pending": True,
                "is_drilled_pile": True,
                "concrete_m3": 22.0,
                "hrb400_kg": 1300.0,
                "hpb300_kg": 180.0,
                "concrete_grade": "C30",
                "quad_verified": True,
                "rel": "基础施工图/GZZ24140.pdf",
                "page": 1,
                "bbox": [12.0, 18.0, 220.0, 150.0],
            },
        }
        rows, meta = build_foundation_library_rows(
            unique_models=["WK1490(8.5)", "WK1055(5.0)", "GZZ24140", "L3232"],
            detail_specs=detail_specs,
        )
        self.assertEqual(meta["unique_models"], 4)
        self.assertIn("WK1055(5.0)", meta["missing_detail_models"])
        by_id = {r["row_id"]: r for r in rows}

        # WK1055(5.0) 缺详图仍产出带 pending 的占位行
        r_miss = by_id["WK1055(5.0)"]
        self.assertIsNone(r_miss["out"]["基础.砼量(m³)"])
        self.assertEqual(r_miss["prov"]["基础.砼量(m³)"]["status"], "pending")
        self.assertEqual(r_miss["out"]["灌注桩.桩长(m)"], 5.0)

        # GZZ24140 与 L3232 未推断出基础类型显式标 pending
        self.assertIsNone(by_id["GZZ24140"]["out"]["基础类型"])
        self.assertEqual(by_id["GZZ24140"]["prov"]["基础类型"]["status"], "pending")
        self.assertIsNone(by_id["L3232"]["out"]["基础类型"])
        self.assertEqual(by_id["L3232"]["prov"]["基础类型"]["status"], "pending")

        # 命中 detail_specs 的单元格均挂接详图 evidence（cells_with_ev > 0）
        r_hit = by_id["WK1490(8.5)"]
        for col_k in ("基础型号", "基础类型", "基础.砼量(m³)", "基础钢筋量（kg）.HRB400", "灌注桩.桩长(m)"):
            evs_c = (r_hit["prov"].get(col_k) or {}).get("evidences") or []
            self.assertGreater(len(evs_c), 0, f"{col_k} 应挂接详图 evidence")
            self.assertEqual(evs_c[0]["file"], "基础施工图/WK1490.pdf")
            self.assertEqual(evs_c[0]["page"], 2)

        # 2) P1-4 & P2-2：discover 识别 string_assembly 且过滤 1 页封面/目录 PDF
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            elec_dir = root / "二、电气部分" / "绝缘子串及金具组装图"
            fdn_dir = root / "三、结构部分" / "第二卷 基础施工图PDF"
            elec_dir.mkdir(parents=True, exist_ok=True)
            fdn_dir.mkdir(parents=True, exist_ok=True)

            asm_p = elec_dir / "绝缘子串及金具组装图.pdf"
            doc_asm = pymupdf.open()
            doc_asm.new_page()
            doc_asm.save(str(asm_p))
            doc_asm.close()

            cover_p = fdn_dir / "第二卷 基础施工图.pdf"
            doc_cov = pymupdf.open()
            pg_cov = doc_cov.new_page()
            pg_cov.insert_text((72, 72), "220kV Project\nTOC", fontsize=12)
            doc_cov.save(str(cover_p))
            doc_cov.close()

            real_fdn_p = fdn_dir / "WK1490基础施工图.pdf"
            doc_rf = pymupdf.open()
            pg_rf = doc_rf.new_page()
            pg_rf.insert_text((72, 72), "WK1490 HRB400 700kg", fontsize=12)
            doc_rf.save(str(real_fdn_p))
            doc_rf.close()

            files = [
                {"name": asm_p.name, "rel": "二、电气部分/绝缘子串及金具组装图/绝缘子串及金具组装图.pdf", "path": str(asm_p), "pages": 1},
                {"name": cover_p.name, "rel": "三、结构部分/第二卷 基础施工图PDF/第二卷 基础施工图.pdf", "path": str(cover_p), "pages": 1},
                {"name": real_fdn_p.name, "rel": "三、结构部分/第二卷 基础施工图PDF/WK1490基础施工图.pdf", "path": str(real_fdn_p), "pages": 1},
            ]
            aux = detect_aux_sources(files, root=str(root))
            self.assertIn("string_assembly", aux)
            self.assertEqual(aux["string_assembly"]["name"], "绝缘子串及金具组装图.pdf")
            det_names = {d["name"] for d in (aux.get("fdn_details") or [])}
            self.assertIn("WK1490基础施工图.pdf", det_names)
            self.assertNotIn("第二卷 基础施工图.pdf", det_names)


if __name__ == "__main__":
    unittest.main()
