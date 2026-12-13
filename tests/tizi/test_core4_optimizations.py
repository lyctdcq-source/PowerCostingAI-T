# -*- coding: utf-8 -*-
"""Core-4 提取专项优化单元测试（P0 #1 冰区覆盖修复、P0 #3 塔重/钢管杆闭环、P0 #4 排水沟/挡土墙标准断面、P1 #6 基本信息去噪）。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from tizi import segments  # noqa: E402
from tizi.extractors import basic_info as basic_info_ext  # noqa: E402
from tizi.extractors import foundation as foundation_ext  # noqa: E402
from tizi.extractors import foundation_detail as foundation_detail_ext  # noqa: E402
from tizi.extractors import tower_overview as tower_overview_ext  # noqa: E402
from tizi.extractors.tower_v2 import detect_tower_kind  # noqa: E402
from tizi.grid_parser import GridCellExtractor  # noqa: E402
from tizi.relation.basic_relations import apply_basic_relations, parse_material_book_intro  # noqa: E402
from tizi.relation.tower_relations import apply_tower_overview_relation  # noqa: E402
from tizi.store import ProjectTiziStore  # noqa: E402

_DESENS_ROOT = _REPO.parent / "线路部分-测试资料_已脱敏"
_RAW_ROOT = Path(os.environ.get("TIZI_REAL_PDF_DIR") or _REPO.parent / "线路部分-测试资料")
_MANUAL_PDF = _DESENS_ROOT / "一、综合部分" / "施工图设计说明书2026.09.pdf"
_MAT_PDF = _DESENS_ROOT / "一、综合部分" / "第二册 线路设备材料清册.pdf"
_OV_PDF = _DESENS_ROOT / "一、综合部分" / "附图" / "05-全线杆塔型式一览图.pdf"
_POLE_DIR = _DESENS_ROOT / "三、结构部分" / "第三卷 杆塔结构图（钢管杆部分）"
_STRUCT_PDF = _RAW_ROOT / "三、结构部分" / "第一卷 杆塔及基础配置明细表" / "杆塔及基础配置明细表.pdf"
_NOTES_PDF = _RAW_ROOT / "三、结构部分" / "第一卷 杆塔及基础配置明细表" / "杆塔及基础配置明细表编制说明.pdf"


class TestP0IceZoneSeparation(unittest.TestCase):
    def test_steel_pole_ice_never_overwrites_angle_tower_module(self):
        """钢管杆覆冰条目存为 mod#POLE，绝不静默覆盖同名角钢塔模块，且逐塔解析按杆型分流。"""
        txt = (
            "本工程采用V3-2E1Y7模块（10mm冰区）、V3-2E1Y5模块（15mm冰区）、V3-2E1Y9模块（20mm冰区）。\n"
            "V3-2E1Y7系列钢管杆杆塔划分及使用条件（20mm冰区）\n"
        )
        m = segments.extract_module_ice_map_from_text(txt)
        self.assertEqual(m.get("2E1Y7"), 10.0)
        self.assertEqual(m.get("2E1Y7#POLE"), 20.0)
        self.assertEqual(m.get("2E1Y5"), 15.0)
        self.assertEqual(m.get("2E1Y9"), 20.0)

        reg = segments.LineSegmentRegistry(
            segments=[
                {"index": 1, "name": "段1·10mm冰区", "kv": "220kV", "circuit": "单回路", "ice_mm": 10.0, "project_id": "proj_1", "prefixes": ["A"], "declared_codes": ["A"]},
                {"index": 2, "name": "段1·15mm冰区", "kv": "220kV", "circuit": "单回路", "ice_mm": 15.0, "project_id": "proj_1", "prefixes": ["A"], "declared_codes": ["A"]},
                {"index": 3, "name": "段1·20mm冰区", "kv": "220kV", "circuit": "单回路", "ice_mm": 20.0, "project_id": "proj_1", "prefixes": ["A"], "declared_codes": ["A"]},
            ],
            module_ice_map=m,
        )
        # 角钢塔 V3-2E1Y7-J2 仍精准落 10mm 冰区
        r_ang = reg.resolve_tower_segment("A", tower_type="V3-2E1Y7-J2", tower_id="NA1")
        self.assertEqual(r_ang["segment_name"], "段1·10mm冰区")
        self.assertFalse(r_ang["ambiguous"])
        # 钢管杆 2E1Y7-GFJ1 / GFZ1 / GJD 优先查 2E1Y7#POLE -> 20mm 冰区
        for pole_t in ("2E1Y7-GFJ1", "2E1Y7-GFZ1", "2E1Y7-GJD"):
            r_p = reg.resolve_tower_segment("A", tower_type=pole_t, tower_id="NA114")
            self.assertEqual(r_p["segment_name"], "段1·20mm冰区", pole_t)
            self.assertFalse(r_p["ambiguous"])

    def test_wrapped_prose_explicit_ice_not_overwritten_by_caption_typo(self):
        """PDF 硬换行正文明确写「覆冰厚度10mm」时，不被后续无「冰」字的表题笔误（20mm）覆盖。"""
        txt = (
            "V3-2E1Y7 模块（10mm）、V3-2E1Y5 模块（15mm）、V3-2E1Y9（20mm）模块。\n"
            "V3-2E1Y7 系列钢管杆按海拔2000～3000m、基本风速27m/s（离\n"
            "地面10m）、覆冰厚度10mm、导线2×JL/LB20A-500/45。\n"
            "V3-2E1Y7 系列钢管杆杆塔划分及使用条件（20mm）\n"
        )
        m = segments.extract_module_ice_map_from_text(txt)
        self.assertEqual(m.get("2E1Y7"), 10.0)
        self.assertEqual(m.get("2E1Y7#POLE"), 10.0)

    @unittest.skipUnless(_MANUAL_PDF.is_file() and _MAT_PDF.is_file() and _STRUCT_PDF.is_file(), "实测工程PDF不存在")
    def test_real_longquanshan_routing_81_35_27_and_33_18(self):
        import pymupdf

        bres = basic_info_ext.parse_basic_info_pdf(str(_MANUAL_PDF), rel_path=_MANUAL_PDF.name)
        store = ProjectTiziStore()
        store.set_sheet("基本信息", bres["rows"], source_files=[_MANUAL_PDF.name], meta=bres["meta"])
        mat_intro = parse_material_book_intro(str(_MAT_PDF), rel_path=_MAT_PDF.name)
        apply_basic_relations(store, mat_intro=mat_intro)
        exp_basic = store.get_sheet("基本信息")["rows"]
        ice_map = segments.extract_module_ice_map_from_manual(str(_MANUAL_PDF))
        self.assertEqual(ice_map.get("2E1Y7"), 10.0)

        raw_towers = []
        with pymupdf.open(str(_STRUCT_PDF)) as doc:
            n_pages = len(doc)
        for p in range(n_pages):
            g = GridCellExtractor.extract_page(str(_STRUCT_PDF), p)
            for r in g["rows"]:
                if r.get("kind") != "row":
                    continue
                txts = r.get("texts") or []
                if not txts:
                    continue
                tid = txts[0].strip().upper()
                if not tid.startswith("N") or tid.startswith("AN"):
                    continue
                raw_towers.append({"out": {"杆塔号": tid, "杆塔型号": txts[1].strip()}})

        reg = segments.LineSegmentRegistry.from_basic_and_towers(exp_basic, raw_towers, module_ice_map=ice_map)
        p1_counts = {}
        p2_counts = {}
        ambigs = 0
        for rt in raw_towers:
            res = reg.resolve_tower_segment("", tower_type=rt["out"]["杆塔型号"], tower_id=rt["out"]["杆塔号"])
            if res["ambiguous"]:
                ambigs += 1
            if res["project_id"] == "proj_1":
                p1_counts[res["decoded_ice_mm"]] = p1_counts.get(res["decoded_ice_mm"], 0) + 1
            elif res["project_id"] == "proj_2":
                p2_counts[res["decoded_ice_mm"]] = p2_counts.get(res["decoded_ice_mm"], 0) + 1

        self.assertEqual(ambigs, 0)
        self.assertEqual((p1_counts.get(10.0), p1_counts.get(15.0), p1_counts.get(20.0)), (81, 35, 27))
        self.assertEqual((p2_counts.get(10.0), p2_counts.get(15.0)), (33, 18))


class TestP0WeightsAndSteelPoles(unittest.TestCase):
    def test_pole_numeric_cleanup_and_bottom_anchor(self):
        self.assertEqual(tower_overview_ext._clean_pole_float("2443t2"), 24431.2)
        self.assertEqual(tower_overview_ext._clean_pole_float("26044，7"), 26044.7)
        self.assertEqual(tower_overview_ext._norm_call_h(240.0), 24.0)
        self.assertEqual(tower_overview_ext._norm_call_h(270.0), 27.0)
        self.assertEqual(tower_overview_ext._norm_call_h(300.0), 30.0)
        self.assertEqual(tower_overview_ext._norm_pole_root_mm(18000.0), 1800.0)
        self.assertEqual(tower_overview_ext._norm_pole_root_mm(15489.0), 1548.9)
        self.assertEqual(tower_overview_ext._norm_pole_wt_kg(284049.0), 28404.9)
        self.assertEqual(tower_overview_ext._range_or_slash("41.Ot", "T"), ((41.0, 41.0), [41.0]))

        # 爬梯长度 40400 在「总重合计」上方，必须被锚点过滤掉
        fake_lines = [
            {"x0": 1426.0, "y0": 419.0, "x1": 1460.0, "y1": 425.0, "text": "40400"},
            {"x0": 1335.0, "y0": 433.0, "x1": 1400.0, "y1": 440.0, "text": "总重合计："},
            {"x0": 1441.0, "y0": 438.0, "x1": 1480.0, "y1": 445.0, "text": "42895"},
        ]
        wts = tower_overview_ext._extract_pole_bottom_weights(fake_lines)
        self.assertEqual(wts, [(1441.0, 42895.0)])

    def test_controlled_linear_slope_extrapolation_marks_pending_never_confirmed(self):
        store = ProjectTiziStore()
        store.set_sheet(
            "杆塔明细表",
            [
                {"out": {"杆塔号": "NA47", "杆塔型号": "V3-2E1Y9-Z2", "杆塔类型": "角钢塔", "杆塔.全重(t)": None}, "prov": {}},
                {"out": {"杆塔号": "NB16", "杆塔型号": "V3-2E1Y7-Z3", "杆塔类型": "角钢塔", "杆塔.全重(t)": None}, "prov": {}},
                {"out": {"杆塔号": "NX1", "杆塔型号": "V3-2E1Y7-S1", "杆塔类型": "角钢塔", "杆塔.全重(t)": None}, "prov": {}},
            ],
        )
        overview = {
            "models": {
                "V3-2E1Y9-Z2": {"model": "V3-2E1Y9-Z2", "height_range_m": (18.0, 48.0), "weight_range_t": (11.8, 24.2), "discrete_weights": {}, "rel": "ov.pdf", "page": 1},
                "V3-2E1Y7-Z3": {"model": "V3-2E1Y7-Z3", "height_range_m": (24.0, 48.0), "weight_range_t": (10.6, 20.4), "discrete_weights": {}, "rel": "ov.pdf", "page": 1},
                # 单点无斜率，严禁外推
                "V3-2E1Y7-S1": {"model": "V3-2E1Y7-S1", "height_range_m": (24.0, 24.0), "weight_range_t": (15.0, 15.0), "discrete_weights": {}, "rel": "ov.pdf", "page": 1},
            }
        }
        rep = apply_tower_overview_relation(store, overview=overview, call_heights={"NA47": 51.0, "NB16": 54.0, "NX1": 30.0})
        rows = {r["out"]["杆塔号"]: r for r in store.get_sheet("杆塔明细表")["rows"]}
        self.assertEqual(rep["weight_extrapolated"], 2)
        self.assertEqual(rows["NA47"]["out"]["杆塔.全重(t)"], 25.44)
        self.assertEqual(rows["NA47"]["prov"]["杆塔.全重(t)"]["status"], "pending")
        self.assertIn("呼高斜率参考外推，请核对单塔图", rows["NA47"]["prov"]["杆塔.全重(t)"]["note"])
        self.assertEqual(rows["NB16"]["out"]["杆塔.全重(t)"], 22.85)
        self.assertEqual(rows["NB16"]["prov"]["杆塔.全重(t)"]["status"], "pending")
        self.assertIsNone(rows["NX1"]["out"]["杆塔.全重(t)"])
        self.assertEqual(rows["NX1"]["prov"]["杆塔.全重(t)"]["status"], "pending")

    @unittest.skipUnless(_OV_PDF.is_file() and _POLE_DIR.is_dir() and _STRUCT_PDF.is_file(), "实测图册不存在")
    def test_real_overview_and_steel_poles_recover_all_214_weights(self):
        import pymupdf

        ov_res = tower_overview_ext.parse_tower_overview_pdf(str(_OV_PDF), _OV_PDF.name)
        self.assertEqual(ov_res["models"]["V3-1B2Y7-J2"]["weight_range_t"], (13.3, 21.5))
        self.assertEqual(ov_res["models"]["V3-2E1Y5-J4"]["weight_range_t"], (15.3, 31.1))

        pole_items = [
            {"path": str(_POLE_DIR / fn), "rel": fn, "name": fn}
            for fn in sorted(os.listdir(str(_POLE_DIR)))
            if fn.lower().endswith(".pdf")
        ]
        pole_res = tower_overview_ext.parse_steel_pole_pdfs(pole_items)
        self.assertAlmostEqual(pole_res["2E1Y7-GFJ1"]["by_height"][27.0]["weight_t"], 26.045, places=2)
        self.assertAlmostEqual(pole_res["2E1Y7-GFJ1"]["by_height"][30.0]["weight_t"], 29.738, places=2)
        self.assertAlmostEqual(pole_res["2E1Y7-GFJ2"]["by_height"][24.0]["weight_t"], 29.827, places=2)
        self.assertAlmostEqual(pole_res["2E1Y7-GFJ2"]["by_height"][27.0]["weight_t"], 32.581, places=2)
        self.assertAlmostEqual(pole_res["2E1Y7-GFJ3"]["by_height"][27.0]["weight_t"], 42.895, places=2)
        self.assertAlmostEqual(pole_res["2E1Y7-GFZ1"]["by_height"][27.0]["weight_t"], 22.080, places=2)
        self.assertAlmostEqual(pole_res["2E1Y7-GFZ1"]["by_height"][30.0]["weight_t"], 24.431, places=2)
        self.assertAlmostEqual(pole_res["2E1Y7-GJD"]["by_height"][24.0]["weight_t"], 28.405, places=2)

        t_rows, chs = [], {}
        with pymupdf.open(str(_STRUCT_PDF)) as doc:
            n_pages = len(doc)
        for p in range(n_pages):
            g = GridCellExtractor.extract_page(str(_STRUCT_PDF), p)
            for r in g["rows"]:
                if r.get("kind") != "row":
                    continue
                txts = r.get("texts") or []
                if not txts:
                    continue
                tid = txts[0].strip().upper()
                if not tid.startswith("N") or tid.startswith("AN"):
                    continue
                tt = txts[1].strip()
                try:
                    chs[tid] = float(txts[2].strip())
                except ValueError:
                    pass
                t_rows.append({"out": {"杆塔号": tid, "杆塔型号": tt, "杆塔类型": detect_tower_kind(tt), "杆塔.全重(t)": None}, "prov": {}})

        st = ProjectTiziStore()
        st.set_sheet("杆塔明细表", t_rows)
        rep = apply_tower_overview_relation(st, ov_res, pole_res, chs)
        self.assertEqual(rep["pole_weight_updated"], 11)
        self.assertEqual(rep["weight_extrapolated"], 5)
        self.assertEqual([r["out"]["杆塔号"] for r in t_rows if r["out"]["杆塔.全重(t)"] is None], [])


class TestP0AuxCrossSectionVolumes(unittest.TestCase):
    def test_retaining_wall_segments_and_weighted_unit_volumes(self):
        segs_na3 = foundation_ext.parse_retaining_wall_segments(
            "A腿开小平台，高度2米，方量5方；B、C腿下方修建挡土墙，高度3米，长12米；D腿下方修建挡土墙，高度5米，长8米。"
        )
        self.assertEqual(segs_na3, [{"height_m": 3.0, "length_m": 12.0}, {"height_m": 5.0, "length_m": 8.0}])

        aux_mock = {
            "drainage_ditch": {
                "default": {"excav_m3_per_m": 0.325, "body_m3_per_m": 0.077, "top_m": 0.8, "bot_m": 0.5, "depth_m": 0.5, "lining_m": 0.05, "file": "排水沟施工图(1-3).pdf", "rel": "排水沟施工图(1-3).pdf", "page": 1},
            },
            "retaining_wall": {
                "by_height": {
                    1.5: {"height_m": 1.5, "excav_m3_per_m": 0.78, "body_m3_per_m": 1.95, "file": "挡土墙施工图(1-4).pdf", "rel": "挡土墙施工图(1-4).pdf", "page": 1},
                    3.0: {"height_m": 3.0, "excav_m3_per_m": 1.33, "body_m3_per_m": 4.8, "file": "挡土墙施工图(1-4).pdf", "rel": "挡土墙施工图(1-4).pdf", "page": 1},
                    5.0: {"height_m": 5.0, "excav_m3_per_m": 2.175, "body_m3_per_m": 11.2, "file": "挡土墙施工图(1-4).pdf", "rel": "挡土墙施工图(1-4).pdf", "page": 1},
                }
            },
        }
        t_rows = [
            {
                "page": 1, "bbox": [0, 0, 100, 20],
                "cells": {"fdn_a": "WK1280", "fdn_b": "WK1280", "fdn_c": "WK1280", "fdn_d": "WK1280",
                          "remark": "B、C腿下方修建挡土墙，高度3米，长12米；D腿下方修建挡土墙，高度5米，长8米。"},
                "out": {"线路段名称": "段1", "杆塔号": "NA3", "杆塔类型": "角钢塔", "基数": 1},
            },
            {
                "page": 1, "bbox": [0, 20, 100, 40],
                "cells": {"fdn_a": "WK1280", "fdn_b": "WK1280", "fdn_c": "WK1280", "fdn_d": "WK1280",
                          "remark": "D腿下方修建挡土墙，高1.5米，长度8米；并在塔位上方修建排水沟，长度30米。"},
                "out": {"线路段名称": "段1", "杆塔号": "NA99", "杆塔类型": "角钢塔", "基数": 1},
            },
        ]
        layout = {"columns": [{"key": "fdn_a"}, {"key": "fdn_b"}, {"key": "fdn_c"}, {"key": "fdn_d"}, {"key": "remark", "label": "备注"}]}
        fres = foundation_ext.build_foundation_sheets(
            tower_v2_rows=t_rows, layout=layout, struct_rel="struct.pdf", aux_section_volumes=aux_mock,
        )
        by_tid = {r["out"]["杆塔号"]: r for r in fres["detail_rows"]}
        # NA3 加权：(12*1.33 + 8*2.175)/20 = 1.668；(12*4.8 + 8*11.2)/20 = 7.36
        self.assertEqual(by_tid["NA3"]["out"]["挡土墙.挖土方量(m³/m)"], 1.668)
        self.assertEqual(by_tid["NA3"]["out"]["挡土墙.本体方量(m³/m)"], 7.36)
        self.assertEqual(by_tid["NA3"]["prov"]["挡土墙.挖土方量(m³/m)"]["status"], "pending")
        self.assertEqual(by_tid["NA3"]["prov"]["挡土墙.本体方量(m³/m)"]["status"], "pending")
        self.assertIn("挡土墙施工图", by_tid["NA3"]["prov"]["挡土墙.本体方量(m³/m)"]["note"])
        self.assertIn("H=3m", by_tid["NA3"]["prov"]["挡土墙.本体方量(m³/m)"]["note"])
        # NA99 同时填排水沟 AC:AD 与挡土墙 AI:AJ，全部 pending
        self.assertEqual(by_tid["NA99"]["out"]["排水沟.挖土方量(m³/m)"], 0.325)
        self.assertEqual(by_tid["NA99"]["out"]["排水沟.本体方量(m³/m)"], 0.077)
        self.assertEqual(by_tid["NA99"]["prov"]["排水沟.挖土方量(m³/m)"]["status"], "pending")
        self.assertEqual(by_tid["NA99"]["prov"]["排水沟.本体方量(m³/m)"]["status"], "pending")
        self.assertEqual(by_tid["NA99"]["out"]["挡土墙.挖土方量(m³/m)"], 0.78)
        self.assertEqual(by_tid["NA99"]["out"]["挡土墙.本体方量(m³/m)"], 1.95)

    @unittest.skipUnless(_STRUCT_PDF.is_file(), "实测结构PDF不存在")
    def test_real_workspace_aux_section_auto_discovery_and_parsing(self):
        aux = foundation_detail_ext.parse_aux_section_unit_volumes(struct_pdf_path=str(_STRUCT_PDF))
        wall_h = aux["retaining_wall"]["by_height"]
        for exp_h, exp_exc, exp_body in (
            (1.5, 0.78, 1.95),
            (2.0, 1.12, 3.02),
            (3.0, 1.33, 4.8),
            (4.0, 1.725, 7.4),
            (5.0, 2.175, 11.2),
        ):
            self.assertIn(exp_h, wall_h)
            self.assertAlmostEqual(wall_h[exp_h]["excav_m3_per_m"], exp_exc, places=2)
            self.assertAlmostEqual(wall_h[exp_h]["body_m3_per_m"], exp_body, places=2)
        ditch = aux["drainage_ditch"]["default"]
        self.assertIsNotNone(ditch)
        self.assertAlmostEqual(ditch["excav_m3_per_m"], 0.325, places=3)
        self.assertAlmostEqual(ditch["body_m3_per_m"], 0.077, places=3)


class TestP1BasicInfoDenoising(unittest.TestCase):
    def test_base_period_auto_extract_and_wind_lt_30_empty(self):
        fake_doc = {
            "pages": [
                {"page": 0, "text": "施工图设计总说明书\n2026 年09 月\n昆明\n本工程位于云南省玉溪市。", "words": []},
                {
                    "page": 1,
                    "text": (
                        "1）线路名称：庄乔变～龙泉山变220kV线路\n"
                        "3）电压等级：220kV\n"
                        "4）回路数：单回路\n"
                        "5）线路长度：新建线路长49.237km\n"
                        "10）气象条件：基本风速27m/s，覆冰10mm\n"
                        "11）导线型号：2×JL/LB20A-500/45\n"
                        "12）地线型号：OPGW-48B1-120、JLB20A-120\n"
                        "\n"
                        "1）线路名称：强风区测试220kV线路\n"
                        "3）电压等级：220kV\n"
                        "4）回路数：单回路\n"
                        "5）线路长度：新建线路长10.0km\n"
                        "10）气象条件：基本风速33m/s，覆冰10mm\n"
                        "11）导线型号：2×JL/LB20A-500/45\n"
                        "12）地线型号：OPGW-48B1-120、JLB20A-120\n"
                    ),
                    "words": [],
                },
            ]
        }
        with mock.patch("tizi.extractors.basic_info.cache.get_doc_features", return_value=fake_doc):
            res = basic_info_ext.parse_basic_info_pdf("施工图设计说明书2026.09.pdf", rel_path="施工图设计说明书2026.09.pdf")

        r0, r1 = res["rows"][0], res["rows"][1]
        # 编制基准期自动提取且标 pending
        self.assertEqual(r0["out"]["编制基准期"], "2026年09月")
        self.assertEqual(r0["prov"]["编制基准期"]["status"], "pending")
        self.assertEqual(res["meta"]["projects"]["proj_1"]["base_period"], "2026年09月")
        # 风速 27m/s < 30m/s -> 留空 None 且 status="empty"，带规范说明（零假 pending）
        self.assertIsNone(r0["out"]["设计风速≥30m/s"])
        self.assertEqual(r0["prov"]["设计风速≥30m/s"]["status"], "empty")
        self.assertEqual(r0["prov"]["设计风速≥30m/s"]["note"], "设计风速 27m/s < 30m/s，按母版规范留空")
        # 风速 33m/s >= 30m/s -> 正常写入 33 且 status="pending"
        self.assertEqual(r1["out"]["设计风速≥30m/s"], 33)
        self.assertEqual(r1["prov"]["设计风速≥30m/s"]["status"], "pending")

    def test_base_period_fallback_from_filename(self):
        fake_doc = {"pages": [{"page": 0, "text": "无日期封面", "words": []}]}
        val, src, ev = basic_info_ext.detect_base_period(fake_doc, path="施工图设计说明书2026.09.pdf", rel="施工图设计说明书2026.09.pdf")
        self.assertEqual(val, "2026年09月")
        self.assertEqual(src, "文件名")
        self.assertIsNotNone(ev)


if __name__ == "__main__":
    unittest.main()
