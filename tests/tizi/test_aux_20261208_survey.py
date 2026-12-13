# -*- coding: utf-8 -*-
"""20261208 《勘测信息一览表》云南 2021 占地引擎、单格多行土层、旱地红线与 <50ms DAG 增量重算单元测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import openpyxl

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from tizi.discover import detect_aux_sources  # noqa: E402
from tizi.extractors.survey import (  # noqa: E402
    SOIL_DICT_RULES,
    VALID_SOIL_OPTIONS,
    build_survey_sheet,
    extract_attachments_and_land,
    map_standard_soil_detail,
    parse_manual_soil_ratios,
    parse_multiline_soil_layers,
    parse_survey_docx,
)
from tizi.provenance import make_prov  # noqa: E402
from tizi.relation import survey_relations as sr_mod  # noqa: E402
from tizi.relation.survey_relations import (  # noqa: E402
    apply_survey_relations,
    calc_yn2021_permanent_area_mu,
    get_yn2021_temp_area_mu,
    is_feasibility_or_prelim_stage,
    load_aux_rules,
    recalc_survey_land_area,
    resolve_admin_hierarchy,
    resolve_tower_pillar_width,
    sync_forest_temp_to_v,
)
from tizi.store import ProjectTiziStore  # noqa: E402
from tizi.template_writer import export_single_workbook  # noqa: E402


def _make_minimal_docx(path: Path, table_rows: list[list[list[str]]]) -> None:
    """用纯标准库构造含单格多段落 `<w:p>` 的 .docx 表格夹具。"""
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    tr_xml = []
    for row in table_rows:
        tc_xml = []
        for cell_paras in row:
            p_xml = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in cell_paras)
            tc_xml.append(f"<w:tc>{p_xml}</w:tc>")
        tr_xml.append(f"<w:tr>{''.join(tc_xml)}</w:tr>")
    doc_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{ns}"><w:body><w:tbl>{"".join(tr_xml)}</w:tbl></w:body></w:document>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))


class TestAux20261208Survey(unittest.TestCase):
    def test_discover_prioritizes_construction_stage_survey_report(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p_prelim = root / "初设阶段" / "岩土工程勘测报告_初设版.pdf"
            p_const = root / "施工图阶段" / "施设_岩土工程勘测报告.docx"
            p_prelim.parent.mkdir(parents=True, exist_ok=True)
            p_const.parent.mkdir(parents=True, exist_ok=True)
            p_prelim.write_bytes(b"%PDF-1.4\n")
            _make_minimal_docx(p_const, [[["塔号"], ["岩土分层"]]])

            files = [
                {"name": p_prelim.name, "rel": "初设阶段/岩土工程勘测报告_初设版.pdf", "path": str(p_prelim), "pages": 10},
                {"name": p_const.name, "rel": "施工图阶段/施设_岩土工程勘测报告.docx", "path": str(p_const), "pages": 1},
            ]
            aux = detect_aux_sources(files, root=str(root))
            self.assertIn("survey", aux)
            self.assertEqual(aux["survey"]["name"], p_const.name)
            self.assertEqual(len(aux.get("survey_candidates") or []), 2)

    def test_soil_10_class_dict_groundwater_and_no_blast_overrides(self):
        targets = {t for _, t in SOIL_DICT_RULES}
        self.assertEqual(targets, set(VALID_SOIL_OPTIONS))
        self.assertIn("水坑", targets)

        # 地下水位高于坑底：一般土 -> 水坑，淤泥/粘土 -> 泥水坑，粉细砂 -> 流砂坑，均标 pending
        s1, h1, p1, n1 = map_standard_soil_detail("卵石", groundwater_depth_m=0.8, layer_top_m=0.5, layer_bot_m=2.0)
        self.assertTrue(h1)
        self.assertEqual(s1, "水坑")
        self.assertTrue(p1)
        self.assertIn("地下水位", n1)

        s2, _, p2, _ = map_standard_soil_detail("粉质粘土", groundwater_depth_m=0.5, layer_top_m=0.5, layer_bot_m=2.5)
        self.assertEqual(s2, "泥水坑")
        self.assertTrue(p2)

        s3, _, p3, _ = map_standard_soil_detail("饱和粉砂", groundwater_depth_m=0.5, layer_top_m=0.5, layer_bot_m=2.5)
        self.assertEqual(s3, "流砂坑")
        self.assertTrue(p3)

        # 禁爆区靠近民房：岩石(爆破) -> 岩石(人凿) + pending
        s4, _, p4, n4 = map_standard_soil_detail("中风化灰岩", remark="塔位距民房20m，不宜爆破")
        self.assertEqual(s4, "岩石(人凿)")
        self.assertTrue(p4)
        self.assertIn("禁爆", n4)

    def test_docx_multiline_soil_layers_terrain_attachments_and_dryland_redline(self):
        with tempfile.TemporaryDirectory() as td:
            docx_p = Path(td) / "施设岩土工程勘测报告.docx"
            _make_minimal_docx(docx_p, [
                [["塔号"], ["地层岩性及分层"], ["地形地貌"], ["地下水位"], ["备注"]],
                [
                    ["NA1"],
                    ["0~0.5m 耕土", "0.5~1.5m 粉土", "1.5m以下 卵石"],
                    ["旱地，种有玉米、烤烟"],
                    ["未见"],
                    [""],
                ],
                [
                    ["NA2"],
                    ["0~1.0m 粉质粘土", "1.0~4.0m 中风化灰岩"],
                    ["山地松林，见核桃树与云南松"],
                    ["0.6m"],
                    ["邻近民房禁爆"],
                ],
                [
                    ["NA3"],
                    ["0~2.0m 神秘未知地层X"],
                    ["水田，水稻"],
                    ["未见"],
                    [""],
                ],
            ])

            def fake_llm_soil(raws):
                return {
                    "mappings": {
                        "神秘未知地层X": {
                            "std_soil": "坚土",
                            "land_kind": None,
                            "reasoning": "AI判定为致密硬塑黏性土",
                            "self_conf": 0.9,
                        }
                    }
                }

            sres = build_survey_sheet(
                survey_src={"path": str(docx_p), "rel": "施设岩土工程勘测报告.docx"},
                tower_rows=[
                    {"project_id": "P1", "out": {"杆塔号": "NA1"}},
                    {"project_id": "P1", "out": {"杆塔号": "NA2"}},
                    {"project_id": "P1", "out": {"杆塔号": "NA3"}},
                ],
                rho_records={},
                design_stage="施工图预算",
                llm_soil_fn=fake_llm_soil,
            )
            self.assertEqual(sres["meta"]["mode"], "survey_docx")
            self.assertEqual(sres["meta"]["llm_normalized"], 1)

            na1_rows = [r for r in sres["rows"] if r["tower_id"] == "NA1"]
            self.assertGreaterEqual(len(na1_rows), 3)
            self.assertEqual([r["out"]["基础土质.土质类型"] for r in na1_rows[:3]], ["普通土", "普通土", "松砂石"])
            self.assertEqual([r["out"]["基础土质.分层深(m)"] for r in na1_rows[:3]], [0.5, 1.0, 1.5])
            # 开放末层 (1.5m以下) 必须标 pending
            self.assertEqual(na1_rows[2]["prov"]["基础土质.分层深(m)"]["status"], "pending")
            # 施设阶段 C 列比例严格为空
            for r in na1_rows:
                self.assertIsNone(r["out"]["基础土质.比例（%）"])
            # 旱地红线：严禁归入其他农用地，留空 None + pending + 原文：旱地
            self.assertIsNone(na1_rows[0]["out"]["塔基位土地性质"])
            self.assertEqual(na1_rows[0]["prov"]["塔基位土地性质"]["status"], "pending")
            self.assertIn("原文：旱地", na1_rows[0]["prov"]["塔基位土地性质"]["note"])
            # 青苗命中玉米、烤烟
            crops = [r["out"]["青苗.种类"] for r in na1_rows if r["out"]["青苗.种类"]]
            self.assertIn("玉米", crops)
            self.assertIn("烤烟", crops)
            # V..AG 默认留空
            self.assertIsNone(na1_rows[0]["out"]["挖土方式"])
            self.assertIsNone(na1_rows[0]["out"]["接地土质类型"])
            self.assertIsNone(na1_rows[0]["out"]["临时占地林地面积"])

            # NA2: 地下水位 0.6m 改判粉质粘土为泥水坑，民房禁爆改判中风化灰岩为岩石(人凿)
            na2_rows = [r for r in sres["rows"] if r["tower_id"] == "NA2"]
            self.assertEqual(na2_rows[0]["out"]["基础土质.土质类型"], "泥水坑")
            self.assertEqual(na2_rows[0]["prov"]["基础土质.土质类型"]["status"], "pending")
            self.assertEqual(na2_rows[1]["out"]["基础土质.土质类型"], "岩石(人凿)")
            self.assertEqual(na2_rows[1]["prov"]["基础土质.土质类型"]["status"], "pending")
            self.assertEqual(na2_rows[0]["out"]["塔基位土地性质"], "林地")
            self.assertEqual(na2_rows[0]["out"]["林地类型"], "乔木林地")
            self.assertEqual(na2_rows[0]["out"]["挂果类林木.种类"], "核桃")
            self.assertEqual(na2_rows[0]["out"]["挂果类林木.类型"], "盛挂果")
            self.assertEqual(na2_rows[0]["prov"]["挂果类林木.类型"]["status"], "pending")
            self.assertEqual(na2_rows[0]["out"]["非挂果类林木.种类"], "云南松")
            self.assertEqual(na2_rows[0]["out"]["非挂果类林木.类型"], "中胸径")

            # NA3: LLM 兜底必须标 llm_pending
            na3_rows = [r for r in sres["rows"] if r["tower_id"] == "NA3"]
            self.assertEqual(na3_rows[0]["out"]["基础土质.土质类型"], "坚土")
            self.assertEqual(na3_rows[0]["prov"]["基础土质.土质类型"]["status"], "llm_pending")
            self.assertEqual(na3_rows[0]["out"]["塔基位土地性质"], "耕地-水浇地")

    def test_feasibility_prelim_manual_soil_ratios_stage_exclusivity(self):
        manual_txt = (
            "1.5 主要技术经济指标\n"
            "沿线地形比例：丘陵30%、一般山地70%。\n"
            "2.3 工程地质概况\n"
            "全线基础土质比例：普通土 40%、坚土 35%、松砂石 15%、岩石(爆破) 10%。\n"
        )
        m_res = parse_manual_soil_ratios(manual_txt, rel_path="初设说明书.pdf")
        self.assertTrue(m_res["sum_ok"])
        self.assertAlmostEqual(m_res["sum_pct"], 100.0, places=2)

        sres = build_survey_sheet(
            survey_src=None,
            tower_rows=[{"project_id": "P1", "out": {"杆塔号": "NA1"}}, {"project_id": "P1", "out": {"杆塔号": "NA2"}}],
            rho_records={},
            design_stage="初步设计概算",
            manual_text=manual_txt,
        )
        self.assertEqual(sres["meta"]["mode"], "manual_ratio")
        na1 = [r for r in sres["rows"] if r["tower_id"] == "NA1"]
        self.assertEqual(len(na1), 4)
        self.assertAlmostEqual(sum(r["out"]["基础土质.比例（%）"] for r in na1), 100.0, places=2)
        for r in na1:
            self.assertIsNone(r["out"]["基础土质.分层深(m)"])

    def test_yn2021_land_area_formulas_caps_no_silent_fallback_admin_and_sync_v(self):
        # 1) 表2.1 临时指标四档电压核对
        self.assertEqual(get_yn2021_temp_area_mu("35kV"), 0.92)
        self.assertEqual(get_yn2021_temp_area_mu("110kV"), 1.40)
        self.assertEqual(get_yn2021_temp_area_mu("220kV"), 2.56)
        self.assertEqual(get_yn2021_temp_area_mu("500kV"), 3.13)

        # 2) 表7.1 永久占地精确公式验证：(6.0 + 1.2 + 2.0)^2 / 666.67 = 84.64 / 666.67 = 0.1270 亩
        area_mu, trace = calc_yn2021_permanent_area_mu(6.0, 1.2)
        self.assertAlmostEqual(area_mu, round((9.2 * 9.2) / 666.67, 4), places=4)
        self.assertIn("666.67", trace)

        # 3) 行政区划向上补全（经过地名 晋城街道 -> 昆明市 / 晋宁区 / 晋城街道）
        adm = resolve_admin_hierarchy("晋城街道东门村")
        self.assertEqual(adm["city"], "昆明市")
        self.assertEqual(adm["county"], "晋宁区")
        self.assertEqual(adm["town"], "晋城街道")
        self.assertEqual(adm["village"], "东门村")

        # 4) 构造多塔 Store 验证：施工图缺主柱宽禁降级表1.1 + 单基多附着物封顶守恒 + 同步林木临时至V列 + 4行导出合并
        store = ProjectTiziStore()
        store.set_sheet("基本信息", [{
            "row_id": "B1",
            "project_id": "P1",
            "out": {
                "单项工程名称": "220kV庄龙主干线",
                "电压等级": "220kV",
                "设计阶段": "施工图预算",
                "线路段名称": "A回",
                "回路类型": "单回路",
                "线路亘长（km）": 10.0,
            },
            "prov": {},
        }])
        store.set_sheet("杆塔明细表", [
            {"row_id": "T1", "project_id": "P1", "out": {"线路段名称": "A回", "杆塔号": "NA1", "基础正面根开（m）": 6.0, "杆塔型号": "2E1-Z1", "杆塔类型": "角钢塔"}, "prov": {}},
            {"row_id": "T2", "project_id": "P1", "out": {"线路段名称": "A回", "杆塔号": "NA2", "基础正面根开（m）": None, "杆塔型号": "2E1-J1", "杆塔类型": "角钢塔"}, "prov": {}},
        ])
        store.set_sheet("基础明细表", [
            {"row_id": "F1", "project_id": "P1", "out": {"线路段名称": "A回", "杆塔号": "NA1", "基础型号.A腿": "WK1280", "基础型号.B腿": "WK1280", "基础型号.C腿": "WK1280", "基础型号.D腿": "WK1280"}, "prov": {}},
            {"row_id": "F2", "project_id": "P1", "out": {"线路段名称": "A回", "杆塔号": "NA2", "基础型号.A腿": "WK1280", "基础型号.B腿": "WK1280", "基础型号.C腿": "WK1280", "基础型号.D腿": "WK1280"}, "prov": {}},
        ])
        store.set_sheet("基础库", [
            {"row_id": "WK1280", "base_model": "WK1280", "out": {"基础型号": "WK1280", "灌注桩.桩直径(m)": 1.2, "灌注桩.桩长(m)": 8.0}, "prov": {}},
        ])
        # NA1 兼有青苗+挂果+非挂果（共3项临时、2项永久）；NA2 缺正面根开
        store.set_sheet("勘测信息一览表", [
            {
                "row_id": "NA1#1", "project_id": "P1", "tower_id": "NA1", "layer_idx": 1,
                "out": {
                    "杆塔号": "NA1", "基础土质.土质类型": "普通土", "基础土质.分层深(m)": 1.0,
                    "青苗.种类": "玉米", "青苗.占地类型": "临时",
                    "挂果类林木.种类": "核桃", "挂果类林木.类型": "盛挂果", "挂果类林木.占地类型": "临时",
                    "非挂果类林木.种类": "云南松", "非挂果类林木.类型": "中胸径", "非挂果类林木.占地类型": "临时",
                    "塔基位土地性质": "林地", "林地类型": "乔木林地",
                },
                "prov": {},
            },
            {
                "row_id": "NA1#2", "project_id": "P1", "tower_id": "NA1", "layer_idx": 2,
                "out": {
                    "杆塔号": "NA1", "基础土质.土质类型": "松砂石", "基础土质.分层深(m)": 3.0,
                    "青苗.种类": "玉米", "青苗.占地类型": "永久",
                    "非挂果类林木.种类": "云南松", "非挂果类林木.类型": "中胸径", "非挂果类林木.占地类型": "永久",
                },
                "prov": {},
            },
            {
                "row_id": "NA2#1", "project_id": "P1", "tower_id": "NA2", "layer_idx": 1,
                "out": {
                    "杆塔号": "NA2", "基础土质.土质类型": "坚土", "基础土质.分层深(m)": 2.0,
                    "青苗.种类": "水稻", "青苗.占地类型": "永久",
                    "塔基位土地性质": "耕地-水浇地",
                },
                "prov": {},
            },
        ])

        rel_res = apply_survey_relations(
            store,
            elec_tower_data={"towers": {"NA1": {"location_name": "晋城街道", "rel": "elec.pdf", "page": 1}}},
            manual_info={"city": "昆明市", "county": "晋宁区"},
        )
        self.assertTrue(rel_res["ok"])
        srows = store.get_sheet("勘测信息一览表")["rows"]

        # NA1 临时封顶守恒：3项之和 <= 2.56 亩
        na1_temp_sum = (
            srows[0]["out"]["青苗.占地面积（亩）"]
            + srows[0]["out"]["挂果类林木.占地面积（亩）"]
            + srows[0]["out"]["非挂果类林木.占地面积（亩）"]
        )
        self.assertLessEqual(round(na1_temp_sum, 4), 2.56)
        self.assertAlmostEqual(na1_temp_sum, 2.56, places=3)

        # NA1 永久封顶守恒：2项之和 <= 0.1270 亩，且 status="pending"
        na1_perm_sum = (
            srows[1]["out"]["青苗.占地面积（亩）"]
            + srows[1]["out"]["非挂果类林木.占地面积（亩）"]
        )
        self.assertLessEqual(round(na1_perm_sum, 4), 0.1270)
        self.assertAlmostEqual(na1_perm_sum, 0.1270, places=3)
        self.assertEqual(srows[1]["prov"]["青苗.占地面积（亩）"]["status"], "pending")

        # NA2 施工图缺正面根开：严禁降级套用表1.1（必须为 None + pending）
        self.assertIsNone(srows[2]["out"]["青苗.占地面积（亩）"])
        self.assertEqual(srows[2]["prov"]["青苗.占地面积（亩）"]["status"], "pending")
        self.assertIn("表1.1", srows[2]["prov"]["青苗.占地面积（亩）"]["note"])

        # R~U 行政区划融合生效
        self.assertEqual(srows[0]["out"]["地点.州（市）"], "昆明市")
        self.assertEqual(srows[0]["out"]["地点.县（市、区）"], "晋宁区")
        self.assertEqual(srows[0]["out"]["地点.镇（街道）"], "晋城街道")

        # 默认 V 列保持留空；显式调用 sync_forest_temp_to_v 后同步林木临时占地至 V 列
        self.assertIsNone(srows[0]["out"].get("临时占地林地面积"))
        sync_res = sync_forest_temp_to_v(store)
        self.assertEqual(sync_res["updated_rows"], 1)
        expected_forest_v = round(
            srows[0]["out"]["挂果类林木.占地面积（亩）"] + srows[0]["out"]["非挂果类林木.占地面积（亩）"], 4
        )
        self.assertAlmostEqual(srows[0]["out"]["临时占地林地面积"], expected_forest_v, places=4)

        # 验证导出 4 行纵向合并结构完整性
        with tempfile.TemporaryDirectory() as td:
            out_xlsx = export_single_workbook(store, [], td, audit_mode=False)
            wb = openpyxl.load_workbook(out_xlsx, data_only=False)
            try:
                ws = wb["勘测信息一览表"]
                merges = {str(rng) for rng in ws.merged_cells.ranges}
                self.assertIn("A4:A7", merges)
                self.assertIn("P4:P7", merges)
                self.assertIn("A8:A11", merges)
            finally:
                wb.close()

    def test_dag_recalc_performance_under_50ms_and_human_protected(self):
        store = ProjectTiziStore()
        store.set_sheet("基本信息", [{
            "row_id": "B1", "project_id": "P1",
            "out": {"电压等级": "220kV", "设计阶段": "施工图预算", "线路段名称": "A回", "回路类型": "单回路"},
            "prov": {},
        }])
        t_rows, f_rows, s_rows = [], [], []
        for i in range(1, 221):
            tid = f"NA{i}"
            t_rows.append({"row_id": f"T{i}", "project_id": "P1", "out": {"线路段名称": "A回", "杆塔号": tid, "基础正面根开（m）": 6.5}, "prov": {}})
            f_rows.append({"row_id": f"F{i}", "project_id": "P1", "out": {"线路段名称": "A回", "杆塔号": tid, "基础型号.A腿": "L3232", "基础型号.B腿": "L3232", "基础型号.C腿": "L3232", "基础型号.D腿": "L3232"}, "prov": {}})
            s_rows.append({
                "row_id": f"{tid}#1", "project_id": "P1", "tower_id": tid, "layer_idx": 1,
                "out": {
                    "杆塔号": tid, "基础土质.土质类型": "普通土", "基础土质.分层深(m)": 1.5,
                    "青苗.种类": "玉米", "青苗.占地类型": "永久",
                    "非挂果类林木.种类": "云南松", "非挂果类林木.占地类型": "临时",
                },
                "prov": {},
            })
        # 将 NA1 永久占地设为人工精修保护值 0.3333
        s_rows[0]["out"]["青苗.占地面积（亩）"] = 0.3333
        s_rows[0]["prov"]["青苗.占地面积（亩）"] = make_prov("manual", conf=1.0, status="confirmed", machine_value=0.3333)

        store.set_sheet("杆塔明细表", t_rows)
        store.set_sheet("基础明细表", f_rows)
        store.set_sheet("基础库", [{
            "row_id": "L3232", "base_model": "L3232",
            "out": {"基础型号": "L3232", "重力式.底板宽(m)": 3.2, "重力式.立柱宽(m)": 0.8},
            "prov": {},
        }])
        store.set_sheet("勘测信息一览表", s_rows)

        res = recalc_survey_land_area(store)
        self.assertTrue(res["ok"])
        self.assertLess(res["elapsed_ms"], 50.0, f"220-tower DAG took {res['elapsed_ms']}ms >= 50ms!")
        self.assertEqual(res["skipped_human"], 1)
        # NA1 人工修订值 100% 保留
        self.assertEqual(s_rows[0]["out"]["青苗.占地面积（亩）"], 0.3333)
        # NA2 按默认 重力式.立柱宽(m)=0.8 计算：(6.5+0.8+2.0)^2 / 666.67 = 86.49 / 666.67 = 0.1297 亩
        self.assertAlmostEqual(s_rows[1]["out"]["青苗.占地面积（亩）"], round((9.3 * 9.3) / 666.67, 4), places=4)

        # 切换配置为重力式底板宽后重算
        cfg_slab = load_aux_rules(overrides={"survey": {"gravity_pillar_width_col": "重力式.底板宽(m)"}})
        res2 = recalc_survey_land_area(store, rules_cfg=cfg_slab)
        self.assertLess(res2["elapsed_ms"], 50.0)
        self.assertAlmostEqual(s_rows[1]["out"]["青苗.占地面积（亩）"], round((11.7 * 11.7) / 666.67, 4), places=4)
        self.assertEqual(s_rows[0]["out"]["青苗.占地面积（亩）"], 0.3333)

    def test_survey_foundation_depth_closure_and_groundwater_pit_judgement(self):
        """#3a 联查四腿基础最大埋深/桩长：闭合开放末层并写明 formula_trace + 精确地下水位坑底判定。"""
        with tempfile.TemporaryDirectory() as td:
            docx_p = Path(td) / "施设岩土勘测报告_埋深联动.docx"
            _make_minimal_docx(docx_p, [
                [["塔号"], ["地层岩性及分层"], ["地形地貌"], ["地下水位"], ["备注"]],
                [
                    ["NA1"],
                    ["0~0.5m 耕土", "0.5~1.5m 粉土", "1.5m以下 卵石"],
                    ["山地"],
                    ["5.0m"],
                    [""],
                ],
                [
                    ["NA2"],
                    ["0~1.0m 粉质粘土", "1.0m以下 卵石"],
                    ["山地"],
                    ["5.0m"],
                    [""],
                ],
                [
                    ["NA3"],
                    ["0~0.8m 耕土", "0.8m以下 粘土"],
                    ["山地"],
                    ["2.0m"],
                    [""],
                ],
            ])

            fdn_rows = [
                {"row_id": "F1", "out": {"杆塔号": "NA1", "基础型号.A腿": "WK1490(8.5)", "基础型号.B腿": "WK1490(8.5)", "基础型号.C腿": "WK1490(7.5)", "基础型号.D腿": "WK1490(7.5)"}},
                {"row_id": "F2", "out": {"杆塔号": "NA2", "基础型号.A腿": "L3232", "基础型号.B腿": "L3232", "基础型号.C腿": "L3232", "基础型号.D腿": "L3232"}},
                {"row_id": "F3", "out": {"杆塔号": "NA3", "基础型号.A腿": "TW1260", "基础型号.B腿": "TW1260", "基础型号.C腿": "TW1260", "基础型号.D腿": "TW1260"}},
            ]
            fdn_lib_rows = [
                {"row_id": "WK1490(8.5)", "base_model": "WK1490", "out": {"基础型号": "WK1490(8.5)", "灌注桩.桩长(m)": 8.5}},
                {"row_id": "L3232", "base_model": "L3232", "out": {"基础型号": "L3232", "重力式.基础深度(m)": 3.2}},
                {"row_id": "TW1260", "base_model": "TW1260", "out": {"基础型号": "TW1260", "原状土.基础埋深(m)": 6.0}},
            ]

            sres = build_survey_sheet(
                survey_src={"path": str(docx_p), "rel": docx_p.name},
                tower_rows=[
                    {"project_id": "P1", "out": {"杆塔号": "NA1"}},
                    {"project_id": "P1", "out": {"杆塔号": "NA2"}},
                    {"project_id": "P1", "out": {"杆塔号": "NA3"}},
                ],
                rho_records={},
                design_stage="施工图预算",
                foundation_rows=fdn_rows,
                foundation_lib_rows=fdn_lib_rows,
            )
            self.assertEqual(sres["meta"]["fdn_depth_linked_towers"], 3)

            # NA1：桩长 8.5m，开放末层 1.5m以下 → 8.5 - 1.5 = 7.0m；地下水位 5.0m < 8.5m → 触发水坑 + pending
            na1 = [r for r in sres["rows"] if r["tower_id"] == "NA1"]
            self.assertEqual(na1[2]["out"]["基础土质.分层深(m)"], 7.0)
            self.assertEqual(na1[2]["prov"]["基础土质.分层深(m)"]["status"], "pending")
            trace1 = na1[2]["prov"]["基础土质.分层深(m)"].get("formula_trace") or ""
            self.assertIn("8.5", trace1)
            self.assertIn("1.5", trace1)
            self.assertEqual(na1[2]["out"]["基础土质.土质类型"], "水坑")
            self.assertEqual(na1[2]["prov"]["基础土质.土质类型"]["status"], "pending")
            self.assertIn("地下水位", na1[2]["prov"]["基础土质.土质类型"]["note"])

            # NA2：重力式埋深 3.2m，开放末层 1.0m以下 → 3.2 - 1.0 = 2.2m；地下水位 5.0m > 3.2m → 不误判水坑
            na2 = [r for r in sres["rows"] if r["tower_id"] == "NA2"]
            self.assertEqual(na2[1]["out"]["基础土质.分层深(m)"], 2.2)
            self.assertIn("3.2", na2[1]["prov"]["基础土质.分层深(m)"].get("formula_trace") or "")
            self.assertEqual(na2[1]["out"]["基础土质.土质类型"], "松砂石")

            # NA3：原状土埋深 6.0m，开放末层 0.8m以下 → 5.2m；地下水位 2.0m < 6.0m → 粘土触发泥水坑 + pending
            na3 = [r for r in sres["rows"] if r["tower_id"] == "NA3"]
            self.assertEqual(na3[1]["out"]["基础土质.分层深(m)"], 5.2)
            self.assertEqual(na3[1]["out"]["基础土质.土质类型"], "泥水坑")
            self.assertEqual(na3[1]["prov"]["基础土质.土质类型"]["status"], "pending")

    def test_survey_over_4_rows_truncation_explicit_pending_warning_and_meta(self):
        """#8a 单塔土层与青苗超出 4 行块时禁止静默丢弃：写入 pending 告警并记录 meta.truncated_towers。"""
        with tempfile.TemporaryDirectory() as td:
            docx_p = Path(td) / "施设岩土勘测报告_超4行截断.docx"
            _make_minimal_docx(docx_p, [
                [["塔号"], ["地层岩性及分层"], ["地形地貌"], ["地下水位"], ["备注"]],
                [
                    ["NA1"],
                    [
                        "0~0.5m 耕土",
                        "0.5~1.0m 粉土",
                        "1.0~2.0m 粘土",
                        "2.0~3.0m 卵石",
                        "3.0~4.0m 强风化砂岩",
                        "4.0~6.0m 中风化灰岩",
                    ],
                    ["旱地，种有玉米、烤烟、小麦"],
                    ["未见"],
                    [""],
                ],
            ])
            sres = build_survey_sheet(
                survey_src={"path": str(docx_p), "rel": docx_p.name},
                tower_rows=[{"project_id": "P1", "out": {"杆塔号": "NA1"}}],
                rho_records={},
                design_stage="施工图预算",
            )
            na1 = [r for r in sres["rows"] if r["tower_id"] == "NA1"]
            self.assertEqual(len(na1), 4)
            # meta 记录 truncated_towers
            trunc = sres["meta"].get("truncated_towers") or []
            self.assertEqual(len(trunc), 1)
            self.assertEqual(trunc[0]["tower_id"], "NA1")
            self.assertEqual(trunc[0]["dropped_total"], 4)
            self.assertEqual(trunc[0]["channels"]["土层"]["dropped"], 2)
            self.assertEqual(trunc[0]["channels"]["青苗"]["dropped"], 2)
            # 保留末行（第 4 行）挂 pending 告警，首行挂 truncation_warning
            self.assertEqual(na1[3]["prov"]["基础土质.土质类型"]["status"], "pending")
            self.assertIn("超出4行块", na1[3]["prov"]["基础土质.土质类型"]["note"])
            self.assertEqual(na1[3]["prov"]["青苗.种类"]["status"], "pending")
            self.assertIn("超出4行块", na1[3]["prov"]["青苗.种类"]["note"])
            self.assertIn("超出4行块", na1[0].get("truncation_warning") or "")

    def test_duplicate_town_disambiguation_context_vs_pending(self):
        """#8b 云南同名乡镇（如海口镇）上下文消歧；无上下文严禁 confirmed，必须标 pending 并提示重名歧义。"""
        # 1) 算子级：无上下文 -> ambiguous=True, city=None, county=None
        adm_amb = resolve_admin_hierarchy("海口镇")
        self.assertTrue(adm_amb["ambiguous"])
        self.assertIsNone(adm_amb["city"])
        self.assertIsNone(adm_amb["county"])
        self.assertEqual(adm_amb["town"], "海口镇")
        self.assertGreaterEqual(len(adm_amb["ambiguous_candidates"]), 2)

        # 有昆明市上下文 -> 昆明市 / 西山区 / 海口镇
        adm_km = resolve_admin_hierarchy("海口镇", context_city="昆明市")
        self.assertFalse(adm_km["ambiguous"])
        self.assertEqual(adm_km["city"], "昆明市")
        self.assertEqual(adm_km["county"], "西山区")
        self.assertEqual(adm_km["town"], "海口镇")

        # 有澄江市上下文 -> 玉溪市 / 澄江市 / 海口镇
        adm_yx = resolve_admin_hierarchy("海口镇", context_county="澄江市")
        self.assertFalse(adm_yx["ambiguous"])
        self.assertEqual(adm_yx["city"], "玉溪市")
        self.assertEqual(adm_yx["county"], "澄江市")
        self.assertEqual(adm_yx["town"], "海口镇")

        # 2) apply_survey_relations 端到端：无上下文 -> 严格 pending，严禁 confirmed
        store_amb = ProjectTiziStore()
        store_amb.set_sheet("基本信息", [{"row_id": "B1", "project_id": "P1", "out": {"电压等级": "220kV", "设计阶段": "施工图预算"}, "prov": {}}])
        store_amb.set_sheet("勘测信息一览表", [{
            "row_id": "NA1#1", "project_id": "P1", "tower_id": "NA1", "layer_idx": 1,
            "out": {"杆塔号": "NA1", "基础土质.土质类型": "普通土"}, "prov": {},
        }])
        apply_survey_relations(
            store_amb,
            elec_tower_data={"towers": {"NA1": {"location_name": "海口镇", "rel": "elec.pdf", "page": 1}}},
            manual_info={},
        )
        r_amb = store_amb.get_sheet("勘测信息一览表")["rows"][0]
        self.assertIsNone(r_amb["out"]["地点.州（市）"])
        self.assertIsNone(r_amb["out"]["地点.县（市、区）"])
        self.assertEqual(r_amb["out"]["地点.镇（街道）"], "海口镇")
        self.assertEqual(r_amb["prov"]["地点.州（市）"]["status"], "pending")
        self.assertEqual(r_amb["prov"]["地点.县（市、区）"]["status"], "pending")
        self.assertEqual(r_amb["prov"]["地点.镇（街道）"]["status"], "pending")
        self.assertIn("重名", r_amb["prov"]["地点.镇（街道）"]["note"])

        # 3) apply_survey_relations 端到端：相邻塔右所镇锁定玉溪市/澄江市 -> 海口镇自动消歧为玉溪市/澄江市且 confirmed
        store_ctx = ProjectTiziStore()
        store_ctx.set_sheet("基本信息", [{"row_id": "B1", "project_id": "P1", "out": {"电压等级": "220kV", "设计阶段": "施工图预算"}, "prov": {}}])
        store_ctx.set_sheet("勘测信息一览表", [
            {"row_id": "NA1#1", "project_id": "P1", "tower_id": "NA1", "layer_idx": 1, "out": {"杆塔号": "NA1", "基础土质.土质类型": "普通土"}, "prov": {}},
            {"row_id": "NA2#1", "project_id": "P1", "tower_id": "NA2", "layer_idx": 1, "out": {"杆塔号": "NA2", "基础土质.土质类型": "普通土"}, "prov": {}},
        ])
        apply_survey_relations(
            store_ctx,
            elec_tower_data={"towers": {
                "NA1": {"location_name": "右所镇", "rel": "elec.pdf", "page": 1},
                "NA2": {"location_name": "海口镇", "rel": "elec.pdf", "page": 1},
            }},
            manual_info={},
        )
        rows_ctx = store_ctx.get_sheet("勘测信息一览表")["rows"]
        self.assertEqual(rows_ctx[1]["out"]["地点.州（市）"], "玉溪市")
        self.assertEqual(rows_ctx[1]["out"]["地点.县（市、区）"], "澄江市")
        self.assertEqual(rows_ctx[1]["out"]["地点.镇（街道）"], "海口镇")
        self.assertEqual(rows_ctx[1]["prov"]["地点.州（市）"]["status"], "confirmed")

    def test_public_survey_relation_exports_target_towers_recalc_and_dead_code_cleanup(self):
        """#4a 公开算子契约 + #3c target_towers 局部重算/清空保护 + Step1 死代码清理验证。"""
        # 1) Step 1 死代码清理确认
        self.assertFalse(hasattr(sr_mod, "_DEFAULT_RULES_PATH"))
        self.assertFalse(hasattr(sr_mod, "_BUILTIN_FALLBACK_RULES"))

        # 2) is_feasibility_or_prelim_stage 公开函数
        self.assertTrue(is_feasibility_or_prelim_stage("可行性研究估算"))
        self.assertTrue(is_feasibility_or_prelim_stage("初步设计概算"))
        self.assertFalse(is_feasibility_or_prelim_stage("施工图预算"))

        # 3) resolve_tower_pillar_width 公开函数（支持 list[dict] 入参与 rules_cfg 切换）
        fdn_rows = [{"row_id": "F1", "out": {"杆塔号": "NA1", "基础型号.A腿": "L3232", "基础型号.B腿": "L3232", "基础型号.C腿": "L3232", "基础型号.D腿": "L3232"}}]
        lib_rows = [{"row_id": "L3232", "base_model": "L3232", "out": {"基础型号": "L3232", "重力式.立柱宽(m)": 0.85, "重力式.底板宽(m)": 3.2}}]
        pw1, src1 = resolve_tower_pillar_width("NA1", fdn_rows, lib_rows)
        self.assertEqual(pw1, 0.85)
        self.assertIn("重力式.立柱宽(m)", src1)

        cfg_slab = load_aux_rules(overrides={"survey": {"gravity_pillar_width_col": "重力式.底板宽(m)"}})
        pw2, src2 = resolve_tower_pillar_width("NA1", fdn_rows, lib_rows, rules_cfg=cfg_slab)
        self.assertEqual(pw2, 3.2)
        self.assertIn("重力式.底板宽(m)", src2)

        # 4) recalc_survey_land_area(store, target_towers=[...]) 局部编辑青苗/临时↔永久/清空，严守 is_human_protected
        store = ProjectTiziStore()
        store.set_sheet("基本信息", [{"row_id": "B1", "project_id": "P1", "out": {"电压等级": "220kV", "设计阶段": "施工图预算"}, "prov": {}}])
        store.set_sheet("杆塔明细表", [
            {"row_id": "T1", "project_id": "P1", "out": {"杆塔号": "NA1", "基础正面根开（m）": 6.0}, "prov": {}},
            {"row_id": "T2", "project_id": "P1", "out": {"杆塔号": "NA2", "基础正面根开（m）": 6.0}, "prov": {}},
        ])
        store.set_sheet("基础明细表", [
            {"row_id": "F1", "project_id": "P1", "out": {"杆塔号": "NA1", "基础型号.A腿": "L3232", "基础型号.B腿": "L3232", "基础型号.C腿": "L3232", "基础型号.D腿": "L3232"}, "prov": {}},
            {"row_id": "F2", "project_id": "P1", "out": {"杆塔号": "NA2", "基础型号.A腿": "L3232", "基础型号.B腿": "L3232", "基础型号.C腿": "L3232", "基础型号.D腿": "L3232"}, "prov": {}},
        ])
        store.set_sheet("基础库", lib_rows)
        store.set_sheet("勘测信息一览表", [
            {
                "row_id": "NA1#1", "project_id": "P1", "tower_id": "NA1", "layer_idx": 1,
                "out": {
                    "杆塔号": "NA1", "青苗.种类": "玉米", "青苗.占地类型": "临时", "青苗.占地面积（亩）": 2.56,
                    "非挂果类林木.种类": "云南松", "非挂果类林木.占地类型": "临时", "非挂果类林木.占地面积（亩）": 0.9999,
                },
                "prov": {
                    "青苗.占地面积（亩）": make_prov("derive", conf=0.9, status="pending", machine_value=2.56),
                    "非挂果类林木.占地面积（亩）": make_prov("manual", conf=1.0, status="confirmed", machine_value=0.9999),
                },
            },
            {
                "row_id": "NA2#1", "project_id": "P1", "tower_id": "NA2", "layer_idx": 1,
                "out": {"杆塔号": "NA2", "青苗.种类": "玉米", "青苗.占地类型": "临时", "青苗.占地面积（亩）": 1.2345},
                "prov": {},
            },
        ])

        srows = store.get_sheet("勘测信息一览表")["rows"]
        # 用户将 NA1 青苗改为「永久」，仅重算 target_towers=["NA1"]
        srows[0]["out"]["青苗.占地类型"] = "永久"
        r1 = recalc_survey_land_area(store, target_towers=["NA1"])
        self.assertTrue(r1["ok"])
        exp_perm, _ = calc_yn2021_permanent_area_mu(6.0, 0.85)
        self.assertAlmostEqual(srows[0]["out"]["青苗.占地面积（亩）"], exp_perm, places=4)
        # NA1 人工保护字段与未指定的 NA2 均纹丝不动
        self.assertEqual(srows[0]["out"]["非挂果类林木.占地面积（亩）"], 0.9999)
        self.assertEqual(srows[1]["out"]["青苗.占地面积（亩）"], 1.2345)

        # 用户清空 NA1 青苗种类 -> 机算面积应自动清空为 None，人工保护林木面积仍保持 0.9999
        srows[0]["out"]["青苗.种类"] = None
        srows[0]["out"]["非挂果类林木.种类"] = None
        recalc_survey_land_area(store, target_towers=["NA1"])
        self.assertIsNone(srows[0]["out"]["青苗.占地面积（亩）"])
        self.assertEqual(srows[0]["out"]["非挂果类林木.占地面积（亩）"], 0.9999)

    def test_p1_8_no_blast_override_admin_enrichment_and_p1_10_basic_info(self):
        from unittest.mock import patch
        from tizi.extractors import basic_info as basic_info_ext
        from tizi.tools.llm_semantic import llm_normalize_survey_soils

        # 1) P1-8：配置表表注「禁止放炮」覆写岩石(爆破) → 岩石(人凿) (pending) + 已知乡镇与工程上下文反推省/市/县
        tower_rows = [
            {"project_id": "proj_1", "out": {"杆塔号": "NA1"}},
            {"project_id": "proj_1", "out": {"杆塔号": "NA46"}},
            {"project_id": "proj_2", "out": {"杆塔号": "NB1"}},
            {"project_id": "proj_2", "out": {"杆塔号": "NB2"}},
        ]
        rho_records = {
            "NA1": {"soil": "中风化灰岩", "page": 1},
            "NA46": {"soil": "基岩出露", "page": 1},
            "NB1": {"soil": "强风化泥岩", "page": 2},
            "NB2": {"soil": "石灰岩", "page": 2},
        }
        elec_tower_data = {
            "towers": {
                "NA1": {"tower_no": "NA1", "location_name": "晋城街道", "page": 1, "rel": "e.pdf"},
                "NA46": {"tower_no": "NA46", "location_name": "江城镇", "page": 2, "rel": "e.pdf"},
                "NB2": {"tower_no": "NB2", "location_name": "宁海街道", "page": 3, "rel": "e.pdf"},
            }
        }
        sres = build_survey_sheet(
            survey_src=None,
            tower_rows=tower_rows,
            rho_records=rho_records,
            elec_tower_data=elec_tower_data,
            config_notes_text="注：5、本工程线路沿线村庄、交叉跨越较多，基础施工如遇岩石，禁止放炮。",
        )
        self.assertTrue(sres["meta"]["no_blast_active"])
        self.assertEqual(sres["meta"]["no_blast_overridden_rows"], 3)
        by_t = {r["tower_id"]: r for r in sres["rows"]}
        for tid in ("NA1", "NA46", "NB2"):
            self.assertEqual(by_t[tid]["out"]["基础土质.土质类型"], "岩石(人凿)")
            self.assertEqual(by_t[tid]["prov"]["基础土质.土质类型"]["status"], "pending")
            self.assertIn("禁止放炮", by_t[tid]["prov"]["基础土质.土质类型"]["note"])
        self.assertEqual(by_t["NB1"]["out"]["基础土质.土质类型"], "松砂石")

        # 省市县反推：江城镇/宁海街道 -> 玉溪市江川区，且同工程 NB1 双向继承 玉溪市江川区
        self.assertEqual(by_t["NA1"]["out"]["地点.州（市）"], "昆明市")
        self.assertEqual(by_t["NA1"]["out"]["地点.县（市、区）"], "晋宁区")
        self.assertEqual(by_t["NA46"]["out"]["地点.州（市）"], "玉溪市")
        self.assertEqual(by_t["NA46"]["out"]["地点.县（市、区）"], "江川区")
        self.assertEqual(by_t["NB2"]["out"]["地点.州（市）"], "玉溪市")
        self.assertEqual(by_t["NB2"]["out"]["地点.县（市、区）"], "江川区")
        self.assertEqual(by_t["NB1"]["out"]["地点.州（市）"], "玉溪市")
        self.assertEqual(by_t["NB1"]["out"]["地点.县（市、区）"], "江川区")

        # 2) llm_normalize_survey_soils 禁爆后置护栏
        class _FakeTextGw:
            text_configured = True

            def call_text_json(self, **kwargs):
                return (
                    {"mappings": [{"raw": "中风化灰岩", "std_soil": "岩石(爆破)", "land_kind": None, "reasoning": "硬岩", "self_conf": 0.9}]},
                    {"total_tokens": 100},
                )

        lres = llm_normalize_survey_soils(
            descriptions=["中风化灰岩"],
            gateway=_FakeTextGw(),
            no_blast_constraint="配置表注5：禁止放炮",
        )
        self.assertTrue(lres.ok)
        self.assertEqual(lres.data["mappings"]["中风化灰岩"]["std_soil"], "岩石(人凿)")

        # 3) P1-10a & P2-6a：基本信息主力地线按长度占比、海拔中值、塔基数基准与省份去尾空格
        fake_manual_doc = {
            "pages": [
                {
                    "page": 0,
                    "text": (
                        "本工程位于云南省玉溪市江川区。\n"
                        "1）线路名称：庄乔变～龙泉山变220kV线路\n"
                        "3）电压等级：220kV\n"
                        "4）回路数：单回路\n"
                        "5）线路长度：新建线路长49.237km\n"
                        "8）沿线海拔：1700-2272米\n"
                        "11）导线型号：2×JL/LB20A-500/45\n"
                        "12）地线型号：庄乔变出线4.409km，一根地线采用OPGW-48B1-150光缆，另一根地线采用JLB40A-150铝包钢绞线。"
                        "其余区段，一根地线采用OPGW-48B1-120光缆，另一根地线采用JLB20A-120铝包钢绞线。\n"
                        "18）全线新建杆塔143基。\n"
                        "1）线路名称：雄大线π接入110kV线路\n"
                        "3）电压等级：110kV\n"
                        "4）回路数：双回路\n"
                        "5）线路长度：新建线路长2.0km\n"
                        "8）沿线海拔：1816～1923米\n"
                        "11）导线型号：JL/LB20A-240/30\n"
                        "12）地线型号：采用两根48芯OPGW-80光缆。\n"
                        "18）全线新建杆塔7基。\n"
                    ),
                    "words": [],
                }
            ]
        }
        with patch.object(basic_info_ext.cache, "get_doc_features", return_value=fake_manual_doc):
            bres = basic_info_ext.parse_basic_info_pdf("dummy_manual.pdf", rel_path="manual.pdf")
        self.assertEqual(bres["meta"]["total_towers"], 150)
        self.assertEqual(bres["meta"]["per_project_towers"], {"proj_1": 143, "proj_2": 7})
        r0, r1 = bres["rows"][0]["out"], bres["rows"][1]["out"]
        self.assertEqual(r0["地线1型号"], "OPGW-48B1-120")
        self.assertEqual(r0["地线2型号"], "JLB20A-120")
        self.assertEqual(r0["平均海拔高程（m）"], 1986)
        self.assertEqual(r0["省份和地区"], "云南")
        self.assertEqual(r1["平均海拔高程（m）"], 1870)


if __name__ == "__main__":
    unittest.main()
