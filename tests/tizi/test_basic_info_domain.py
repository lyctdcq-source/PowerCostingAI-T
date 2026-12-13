# -*- coding: utf-8 -*-
"""《基本信息》电力行业领域抽取与多源关系单元测试。

覆盖：
1. LLM 路径 `segment_title` 映射至真实 4 个单项工程名称，绝不被全工程总称覆盖；
2. `sub_project_idx` / `project_id` 支持多冰区（10/15/20mm）与 `单双回混架`（2×L1+L2）展开并保持线路段名称全簿唯一；
3. 按单项工程独立构建 3 行地形块（架线/运输/杆塔，精确 7 个模板列）并保留隐含/原文平地（%）与兼容旧 `meta["terrain_blocks"]`；
4. 汽车运距单位疑似笔误（15m → 0.015km < human_km）物理合理性守卫：`15.0` 置顶、`require_explicit_choice=True` 与明确中文警示。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tizi.extractors import basic_info as basic_info_ext
from tizi.harness.gateway import LlmGateway
from tizi.prompts import load_prompt
from tizi.provenance import make_evidence
from tizi.relation.basic_relations import apply_basic_relations
from tizi.store import ProjectTiziStore
from tizi.tools.llm_semantic import llm_extract_basic_info


_REAL_4_PROJECTS = [
    "庄乔变～龙泉山变220kV线路",
    "宁州变～雄关变III回220kV线路“π”接入龙泉山变220kV线路",
    "红早线“π”接入龙泉山变110kV线路",
    "雄大线“π”接入龙泉山变110kV线路",
]
_UMBRELLA_NAME = "220kV龙泉山输变电工程线路部分"


def _make_4_project_mat_intro() -> dict:
    ev = make_evidence("清册", "mat.pdf", page=3)
    return {
        "rel": "mat.pdf",
        "project_name": _UMBRELLA_NAME,
        "province": "云南 ",
        "sub_projects": list(_REAL_4_PROJECTS),
        "total_length": {"value": 76.232, "source": "mat.pdf P3", "page": 3},
        "haul_human_km": None,
        "haul_car_km": None,
        "circuit_rows": [
            {
                "code": "A",
                "line_name": _REAL_4_PROJECTS[0],
                "kv": "220kV",
                "raw_circuit": "单回",
                "circuit": "单回路",
                "circuit_note": "",
                "length_km": 49.237,
                "mix_lengths": None,
                "conductor": "JL/LB20A-500/45",
                "bundle": "二分裂",
                "gw1": "OPGW-48B1-120",
                "gw2": "JLB20A-120",
                "ice_mm": 10.0,
                "ice_lengths": {10.0: 30.0, 15.0: 12.237, 20.0: 7.0},
                "ev": ev,
            },
            {
                "code": "B",
                "line_name": "宁州变～雄关变III回220kV线路“π”接入龙泉山变220kV线路雄关变侧",
                "kv": "220kV",
                "raw_circuit": "单回",
                "circuit": "单回路",
                "circuit_note": "",
                "length_km": 9.311,
                "mix_lengths": None,
                "conductor": "JL/LB20A-500/45",
                "bundle": "二分裂",
                "gw1": "OPGW-48B1-120",
                "gw2": "JLB20A-120",
                "ice_mm": 10.0,
                "ice_lengths": {10.0: 6.311, 15.0: 3.0},
                "ev": ev,
            },
            {
                "code": "C",
                "line_name": "宁州变～雄关变III回220kV线路“π”接入龙泉山变220kV线路宁州变侧",
                "kv": "220kV",
                "raw_circuit": "单回",
                "circuit": "单回路",
                "circuit_note": "",
                "length_km": 9.284,
                "mix_lengths": None,
                "conductor": "JL/LB20A-500/45",
                "bundle": "二分裂",
                "gw1": "OPGW-48B1-120",
                "gw2": "JLB20A-120",
                "ice_mm": 10.0,
                "ice_lengths": {10.0: 6.284, 15.0: 3.0},
                "ev": ev,
            },
            {
                "code": "D",
                "line_name": _REAL_4_PROJECTS[2],
                "kv": "110kV",
                "raw_circuit": "单双回混架",
                "circuit": None,
                "circuit_note": "单双回混架",
                "length_km": 5.2,
                "mix_lengths": (3.4, 1.8),
                "conductor": "JL/LB20A-240/30",
                "bundle": None,
                "gw1": "OPGW-48B1-80",
                "gw2": "JLB20A-80",
                "ice_mm": 10.0,
                "ice_lengths": {10.0: 5.2},
                "ev": ev,
            },
            {
                "code": "E",
                "line_name": "雄大线“π”接入龙泉山变110kV线路早街变侧",
                "kv": "110kV",
                "raw_circuit": "双回",
                "circuit": "同时架设双回路",
                "circuit_note": "",
                "length_km": 1.6,
                "mix_lengths": None,
                "conductor": "JL/LB20A-240/30",
                "bundle": None,
                "gw1": "OPGW-48B1-80",
                "gw2": "JLB20A-80",
                "ice_mm": 10.0,
                "ice_lengths": {10.0: 1.6},
                "ev": ev,
            },
            {
                "code": "F",
                "line_name": "雄大线“π”接入龙泉山变110kV线路红塔山变侧",
                "kv": "110kV",
                "raw_circuit": "双回",
                "circuit": "同时架设双回路",
                "circuit_note": "",
                "length_km": 1.6,
                "mix_lengths": None,
                "conductor": "JL/LB20A-240/30",
                "bundle": None,
                "gw1": "OPGW-48B1-80",
                "gw2": "JLB20A-80",
                "ice_mm": 10.0,
                "ice_lengths": {10.0: 1.6},
                "ev": ev,
            },
        ],
    }


class TestBasicInfoDomain(unittest.TestCase):
    def test_prompt_supports_mixed_circuit_and_single_project_title(self):
        sys_p, _ = load_prompt("llm_basic_info_v1")
        self.assertIn("单双回混架", sys_p)
        self.assertIn("segment_title", sys_p)

    def test_llm_segment_title_maps_4_real_projects_and_expands_ice_and_mixed_circuit(self):
        """(a)+(b) LLM segment_title 映射 4 个真实单项工程，不被总称覆盖，且支持多冰区与单双回混架展开。"""
        fake_doc = {
            "pages": [
                {"page": 0, "text": "本工程位于云南省玉溪市，为220kV龙泉山输变电工程线路部分。", "words": []},
            ]
        }

        def _fake_llm(_pages, _rel):
            return {
                "project_name": _UMBRELLA_NAME,
                "segments": [
                    {
                        "seg_name": "线路段1（220kV主干段）",
                        "segment_title": _REAL_4_PROJECTS[0],
                        "kv": "220kV",
                        "circuit": "单回路",
                        "conductor": "2×JL/LB20A-500/45",
                        "gw1": "OPGW-48B1-120",
                        "gw2": "JLB20A-120",
                        "length_km": 49.237,
                        "human_km": 0.6,
                        "car_km": 18.0,
                        "terrain": {"平地（%）": 10.0, "丘陵（%）": 30.0, "一般山地（%）": 40.0, "高山大岭（%）": 20.0},
                        "ice_mm": 10.0,
                        "avg_alt": 1850.0,
                    },
                    {
                        "seg_name": "线路段2（220kVπ接段）",
                        "segment_title": _REAL_4_PROJECTS[1],
                        "kv": "220kV",
                        "circuit": "单回路",
                        "conductor": "2×JL/LB20A-500/45",
                        "gw1": "OPGW-48B1-120",
                        "gw2": "JLB20A-120",
                        "length_km": 18.595,
                        "human_km": 0.5,
                        "car_km": 12.0,
                        "terrain": {"平地（%）": 25.0, "丘陵（%）": 25.0, "一般山地（%）": 50.0},
                        "ice_mm": 10.0,
                        "avg_alt": 1720.0,
                    },
                    {
                        "seg_name": "线路段3（110kVπ接段）",
                        "segment_title": _REAL_4_PROJECTS[2],
                        "kv": "110kV",
                        "circuit": None,
                        "raw_circuit": "单双回混架",
                        "conductor": "JL/LB20A-240/30",
                        "gw1": "OPGW-48B1-80",
                        "gw2": "JLB20A-80",
                        "length_km": 5.2,
                        "human_km": 0.4,
                        "car_km": 8.0,
                        "terrain": {"平地（%）": 40.0, "丘陵（%）": 60.0},
                        "ice_mm": 10.0,
                        "avg_alt": 1650.0,
                    },
                    {
                        "seg_name": "线路段4（110kV双回π接段）",
                        "segment_title": _REAL_4_PROJECTS[3],
                        "kv": "110kV",
                        "circuit": "同时架设双回路",
                        "conductor": "JL/LB20A-240/30",
                        "gw1": "OPGW-48B1-80",
                        "gw2": "JLB20A-80",
                        "length_km": 3.2,
                        "human_km": 0.3,
                        "car_km": 10.0,
                        "terrain": {"一般山地（%）": 100.0},
                        "ice_mm": 10.0,
                        "avg_alt": 1600.0,
                    },
                ],
            }

        with mock.patch("tizi.extractors.basic_info.cache.get_doc_features", return_value=fake_doc):
            res = basic_info_ext.parse_basic_info_pdf("manual.pdf", rel_path="manual.pdf", llm_extract_fn=_fake_llm)

        rows = res["rows"]
        self.assertEqual(len(rows), 4)
        self.assertEqual([r["out"]["单项工程名称"] for r in rows], _REAL_4_PROJECTS)
        self.assertEqual([r["sub_project_idx"] for r in rows], [1, 2, 3, 4])
        self.assertEqual([r["project_id"] for r in rows], ["proj_1", "proj_2", "proj_3", "proj_4"])
        # 红早线单双回混架在未拆分前不应被强行写死为双回路
        self.assertIsNone(rows[2]["out"]["回路类型"])
        self.assertIn("混架", rows[2]["prov"]["回路类型"]["note"])

        # 存入 store 并跑 apply_basic_relations，验证多冰区（10/15/20mm）+ 混架（双回段/单回段）完整展开
        store = ProjectTiziStore()
        store.set_sheet("基本信息", rows, source_files=["manual.pdf"], meta=res["meta"])
        rep = apply_basic_relations(store, mat_intro=_make_4_project_mat_intro())

        # 4 个单项工程展开为：3（proj_1 10/15/20mm）+ 2（proj_2 10/15mm）+ 2（proj_3 双回/单回）+ 1（proj_4）= 8 行
        expanded_rows = store.get_sheet("基本信息")["rows"]
        self.assertEqual(len(expanded_rows), 8)
        self.assertEqual(rep["ice_or_mix_expanded"], 4)

        # 绝不出现全工程总称覆盖单项工程名称
        for er in expanded_rows:
            self.assertNotEqual(er["out"]["单项工程名称"], _UMBRELLA_NAME)
            self.assertIn(er["out"]["单项工程名称"], _REAL_4_PROJECTS)

        # proj_1 3 行共享 project_id="proj_1" 与 sub_project_idx=1 且覆盖 10/15/20mm
        p1_rows = [r for r in expanded_rows if r["project_id"] == "proj_1"]
        self.assertEqual(len(p1_rows), 3)
        self.assertEqual([r["out"]["冰区（mm）"] for r in p1_rows], [10.0, 15.0, 20.0])
        self.assertTrue(all(r["out"]["单项工程名称"] == _REAL_4_PROJECTS[0] for r in p1_rows))
        self.assertTrue(all(r["sub_project_idx"] == 1 for r in p1_rows))

        # proj_3 红早线展开为双回段 + 单回段，共享 project_id="proj_3"
        p3_rows = [r for r in expanded_rows if r["project_id"] == "proj_3"]
        self.assertEqual(len(p3_rows), 2)
        self.assertEqual([r["out"]["回路类型"] for r in p3_rows], ["同时架设双回路", "单回路"])
        self.assertEqual([r["out"]["线路亘长（km）"] for r in p3_rows], [3.4, 1.8])
        self.assertTrue(all(r["out"]["单项工程名称"] == _REAL_4_PROJECTS[2] for r in p3_rows))

        # 全工作簿线路段名称必须完全唯一（下游外键不冲突）
        seg_names = [r["out"]["线路段名称"] for r in expanded_rows]
        self.assertEqual(len(seg_names), len(set(seg_names)))

    def test_placeholder_and_legacy_umbrella_names_filled_from_subprojects_never_umbrella(self):
        """占位工程名与旧快照误填的全工程总称应由 matched_g['base_line'] / sub_projects[idx] 补全，绝不回填 umbrella。"""
        store = ProjectTiziStore()
        store.set_sheet(
            "基本信息",
            [
                {
                    "row_id": "B1",
                    "out": {
                        "单项工程名称": "输电线路工程（待核对工程全称）",
                        "电压等级": "220kV",
                        "线路段名称": "线路段1（220kV主干段）",
                        "回路类型": "单回路",
                        "线路亘长（km）": 49.237,
                    },
                    "prov": {},
                },
                {
                    "row_id": "B2",
                    "out": {
                        "单项工程名称": _UMBRELLA_NAME,
                        "电压等级": "110kV",
                        "线路段名称": "线路段2（110kVπ接段）",
                        "回路类型": None,
                        "线路亘长（km）": 5.2,
                    },
                    "prov": {},
                },
            ],
            meta={},
        )
        apply_basic_relations(store, mat_intro=_make_4_project_mat_intro())
        rows = store.get_sheet("基本信息")["rows"]
        # 220kV (3 ice zones) + 110kV mixed (2 rows) = 5 rows
        self.assertEqual(len(rows), 5)
        for r in rows:
            self.assertNotEqual(r["out"]["单项工程名称"], _UMBRELLA_NAME)
            self.assertFalse(r["out"]["单项工程名称"].startswith("输电线路工程（待核对"))
        p1 = [r for r in rows if r["out"]["电压等级"] == "220kV"]
        p2 = [r for r in rows if r["out"]["电压等级"] == "110kV"]
        self.assertTrue(all(r["out"]["单项工程名称"] == _REAL_4_PROJECTS[0] for r in p1))
        self.assertTrue(all(r["out"]["单项工程名称"] == _REAL_4_PROJECTS[2] for r in p2))

    def test_per_project_terrain_blocks_and_implicit_flatland_preserved(self):
        """(c) 每个单项工程拥有独立 3 行地形块（精确 7 模板列）与 flat_pct / 平地注记，且保留旧 meta['terrain_blocks'] 兼容。"""
        manual_p0 = (
            "本工程位于云南省玉溪市。\n"
            "1）线路名称：庄乔变～龙泉山变220kV线路\n"
            "3）电压等级：220kV\n"
            "4）回路数：单回路\n"
            "5）线路长度：新建线路长49.237km\n"
            "11）导线型号：2×JL/LB20A-500/45\n"
            "12）地线型号：一根OPGW-48B1-120，另一根JLB20A-120\n"
            "15）地形系数：平地20%、丘陵30%、一般山地50%\n"
            "16）运距：人力运距0.5km，汽车运距18km\n"
            "\n"
            "1）线路名称：雄大线“π”接入龙泉山变110kV线路\n"
            "3）电压等级：110kV\n"
            "4）回路数：双回路\n"
            "5）线路长度：新建线路长3.2km\n"
            "11）导线型号：JL/LB20A-240/30\n"
            "12）地线型号：一根OPGW-48B1-80，另一根JLB20A-80\n"
            "15）地形系数：架线地形 丘陵10%、高山大岭90%；运输地形 丘陵20%、高山大岭80%；杆塔地形 高山大岭100%\n"
            "16）运距：人力运距0.3km，汽车运距10km\n"
        )
        fake_doc = {"pages": [{"page": 0, "text": manual_p0, "words": []}]}
        with mock.patch("tizi.extractors.basic_info.cache.get_doc_features", return_value=fake_doc):
            res = basic_info_ext.parse_basic_info_pdf("manual.pdf", rel_path="manual.pdf")

        meta = res["meta"]
        self.assertIn("projects", meta)
        self.assertIn("terrain_blocks", meta)  # 向下兼容旧调用方
        p1 = meta["projects"]["proj_1"]
        p2 = meta["projects"]["proj_2"]

        # proj_1 地形独立，仅含 7 模板列（平地 20% 存 flat_pct 与 prov 注记，不污染 7 列字典）
        self.assertEqual(p1["project_name"], "庄乔变～龙泉山变220kV线路")
        self.assertEqual(p1["terrain_blocks"]["架线地形"], {"丘陵（%）": 30.0, "一般山地（%）": 50.0})
        self.assertNotIn("平地（%）", p1["terrain_blocks"]["架线地形"])
        self.assertEqual(p1["flat_pct"], 20.0)
        self.assertIn("平地", res["rows"][0]["prov"]["丘陵（%）"]["note"])

        # proj_2 独立 3 行地形块不被 proj_1 加权平均覆盖
        self.assertEqual(p2["project_name"], "雄大线“π”接入龙泉山变110kV线路")
        self.assertEqual(p2["terrain_blocks"]["架线地形"], {"丘陵（%）": 10.0, "高山大岭（%）": 90.0})
        self.assertEqual(p2["terrain_blocks"]["运输地形"], {"丘陵（%）": 20.0, "高山大岭（%）": 80.0})
        self.assertEqual(p2["terrain_blocks"]["杆塔地形"], {"高山大岭（%）": 100.0})
        self.assertEqual(p2["flat_pct"], 0.0)

    def test_haul_distance_unit_typo_physical_sanity_guard_regex_and_llm(self):
        """(d) 15m → 0.015km < human_km 触发物理守卫：status='conflict'、15.0 置顶、require_explicit_choice=True。"""
        # 1) 确定性正则路径
        manual_txt = (
            "1）线路名称：庄乔变～龙泉山变220kV线路\n"
            "3）电压等级：220kV\n"
            "4）回路数：单回路\n"
            "5）线路长度：新建线路长18.5km\n"
            "11）导线型号：2×JL/LB20A-500/45\n"
            "12）地线型号：OPGW-48B1-120、JLB20A-120\n"
            "16）运距：小运距离0.5km，工地运距15m\n"
        )
        fake_doc = {"pages": [{"page": 0, "text": manual_txt, "words": []}]}
        with mock.patch("tizi.extractors.basic_info.cache.get_doc_features", return_value=fake_doc):
            res_re = basic_info_ext.parse_basic_info_pdf("manual.pdf", rel_path="manual.pdf")

        row_re = res_re["rows"][0]
        self.assertEqual(row_re["out"]["人力运距（km）"], 0.5)
        self.assertEqual(row_re["out"]["汽车运距（km）"], 0.015)
        p_car_re = row_re["prov"]["汽车运距（km）"]
        self.assertEqual(p_car_re["status"], "conflict")
        self.assertTrue(p_car_re.get("require_explicit_choice"))
        self.assertIn("疑似单位笔误", p_car_re["note"])
        self.assertIn("低于人力运距", p_car_re["note"])
        self.assertEqual(p_car_re["conflict_candidates"][0]["value"], 15.0)
        self.assertEqual(p_car_re["conflict_candidates"][1]["value"], 0.015)

        # 2) LLM 端到端路径（llm_extract_basic_info -> parse_basic_info_pdf）
        fake_pages = [
            {
                "page": 0,
                "text": (
                    "1）线路名称：红早线“π”接入龙泉山变110kV线路；电压等级：110kV；回路数：单双回混架；"
                    "新建线路长5.2km；导线型号JL/LB20A-240/30；地线OPGW-48B1-80；"
                    "人力运距0.4km，工地运距15m；丘陵40%、平地60%；覆冰10mm；海拔1650m。"
                ),
                "words": [(10, 20, 120, 32, "工地运距15m")],
            }
        ]

        def _mock_text(_ver, _sys_p, _usr_p):
            return {
                "project_name": _UMBRELLA_NAME,
                "segments": [
                    {
                        "segment_title": _REAL_4_PROJECTS[2],
                        "is_pi_tap": True,
                        "voltage_kv": "110kV",
                        "circuit": "单双回混架",
                        "length_val": 5.2,
                        "length_unit": "km",
                        "conductor": "JL/LB20A-240/30",
                        "gw1": "OPGW-48B1-80",
                        "gw2": None,
                        "human_dist_val": 0.4,
                        "human_dist_unit": "km",
                        "car_dist_val": 15,
                        "car_dist_unit": "m",
                        "ice_mm": 10,
                        "avg_altitude_m": 1650,
                        "terrain": {"丘陵（%）": 40, "平地（%）": 60},
                        "chunk_id": "P1",
                        "quotes": {
                            "head": "红早线“π”接入龙泉山变110kV线路；电压等级：110kV；回路数：单双回混架",
                            "length": "新建线路长5.2km",
                            "conductor": "导线型号JL/LB20A-240/30",
                            "gw": "地线OPGW-48B1-80",
                            "human_dist": "人力运距0.4km",
                            "car_dist": "工地运距15m",
                            "terrain": "丘陵40%、平地60%",
                            "ice": "覆冰10mm",
                            "altitude": "海拔1650m",
                        },
                        "self_conf": 0.91,
                    }
                ],
            }

        gw = LlmGateway(text_mock_handler=_mock_text)
        llm_res = llm_extract_basic_info(pages=fake_pages, rel_path="manual.pdf", gateway=gw)
        self.assertTrue(llm_res.ok)
        seg0 = llm_res.data["segments"][0]
        self.assertEqual(seg0["segment_title"], _REAL_4_PROJECTS[2])
        self.assertEqual(seg0["sub_project_idx"], 1)
        self.assertEqual(seg0["project_id"], "proj_1")
        self.assertIsNone(seg0["circuit"])
        self.assertEqual(seg0["raw_circuit"], "单双回混架")
        self.assertEqual(seg0["car_conflict"][0]["value"], 15.0)
        self.assertTrue(seg0["car_require_explicit"])

        with mock.patch("tizi.extractors.basic_info.cache.get_doc_features", return_value={"pages": fake_pages}):
            res_llm = basic_info_ext.parse_basic_info_pdf(
                "manual.pdf",
                rel_path="manual.pdf",
                llm_extract_fn=lambda _p, _r: llm_res.data,
            )

        row_llm = res_llm["rows"][0]
        self.assertEqual(row_llm["out"]["单项工程名称"], _REAL_4_PROJECTS[2])
        self.assertEqual(row_llm["out"]["汽车运距（km）"], 0.015)
        p_car_llm = row_llm["prov"]["汽车运距（km）"]
        self.assertEqual(p_car_llm["status"], "conflict")
        self.assertTrue(p_car_llm.get("require_explicit_choice"))
        self.assertIn("疑似单位笔误", p_car_llm["note"])
        self.assertEqual(p_car_llm["conflict_candidates"][0]["value"], 15.0)
        self.assertEqual(p_car_llm["conflict_candidates"][1]["value"], 0.015)
        self.assertEqual(res_llm["meta"]["projects"]["proj_1"]["flat_pct"], 60.0)
        self.assertEqual(res_llm["meta"]["projects"]["proj_1"]["terrain_blocks"]["架线地形"], {"丘陵（%）": 40.0})


if __name__ == "__main__":
    unittest.main()
