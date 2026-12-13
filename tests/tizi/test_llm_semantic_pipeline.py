# -*- coding: utf-8 -*-
"""大模型深度融合（Text LLM + VLM 三层分级理解填表与防幻觉守卫）回归测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tizi.extractors import basic_info as basic_info_ext
from tizi.extractors import crossing as crossing_ext
from tizi.extractors import strings as strings_ext
from tizi.extractors import survey as survey_ext
from tizi.harness.confidence import calibrate_confidence
from tizi.harness.gateway import DesensitizeGateway, LlmGateway
from tizi.harness.grounding import (
    check_row_alignment,
    verify_physical_range,
    verify_quote_in_text,
)
from tizi.harness.registry import get_default_registry
from tizi.harness.store import ProjectTiziStore, evaluate_export_gate
from tizi.harness.workspace import TiziWorkspace
from tizi.nodes.n4_validate import _record_aggregate_checks
from tizi.provenance import make_prov
from tizi import tools as _tools  # noqa: F401


class LlmSemanticAndGroundingTests(unittest.TestCase):
    def test_all_7_new_llm_tools_registered(self):
        names = {t["name"] for t in get_default_registry().list_tools()}
        expected = {
            "llm_build_project_map",
            "llm_extract_basic_info",
            "llm_normalize_survey_soils",
            "llm_extract_crossings",
            "llm_classify_materials_and_strings",
            "llm_extract_irregular_page",
            "llm_diagnose_discrepancies",
        }
        self.assertTrue(expected.issubset(names), f"缺少已注册 LLM 工具：{expected - names}")

    def test_grounding_physical_range_and_row_alignment(self):
        src = "1）线路名称：220kV龙泉山至东郊双回线路\n新建线路全长18.595km，导线采用2×JL/G1A-300/40。"
        self.assertTrue(verify_quote_in_text("新建线路全长 18.595 km", src))
        self.assertFalse(verify_quote_in_text("新建线路全长 99.999 km", src))

        ok1, _ = verify_physical_range("基础.砼量(m³)", 15.6)
        ok2, _ = verify_physical_range("基础.砼量(m³)", 9999.0)
        self.assertTrue(ok1)
        self.assertFalse(ok2)

        al = check_row_alignment(["P1_R01", "P1_R02", "P1_R03"], ["P1_R01", "P1_R02", "P1_R99"])
        self.assertFalse(al["passed"])
        self.assertEqual(al["invented_row_ids"], ["P1_R99"])
        self.assertEqual(al["missing_row_ids"], ["P1_R03"])

    def test_llm_gateway_mask_and_deterministic_mode(self):
        seen_prompts = []

        def _mock(ver, sys_p, usr_p):
            seen_prompts.append((ver, usr_p))
            return {"echo": usr_p}

        gw = LlmGateway(
            desensitizer=DesensitizeGateway(project_names=["220kV秘密工程"]),
            text_mock_handler=_mock,
        )
        self.assertTrue(gw.text_configured)
        res, _ = gw.call_text_json(
            system_prompt="Return JSON.",
            user_prompt="核对 220kV秘密工程 的说明书",
            prompt_version="unit_test",
        )
        self.assertNotIn("秘密工程", seen_prompts[0][1])
        self.assertIn("PROJECT_1", seen_prompts[0][1])
        self.assertIn("220kV秘密工程", res["echo"])

        gw_off = LlmGateway(llm_mode="deterministic_only", text_mock_handler=_mock)
        self.assertFalse(gw_off.text_configured)

    def test_tier1_basic_info_and_survey_and_tier2_strings_with_mock_llm(self):
        reg = get_default_registry()

        def _mock_text(ver, sys_p, usr_p):
            if ver == "llm_basic_info_v1":
                return {
                    "project_name": "220kV演示线路工程",
                    "segments": [{
                        "segment_title": "220kV双回主干段",
                        "is_pi_tap": False,
                        "voltage_kv": "220kV",
                        "circuit": "双回路",
                        "length_val": 12.34,
                        "length_unit": "km",
                        "conductor": "2×JL/G1A-300/40",
                        "gw1": "OPGW-24B1-100",
                        "gw2": "JLB20A-100",
                        "human_dist_val": 0.4,
                        "human_dist_unit": "km",
                        "car_dist_val": 12,
                        "car_dist_unit": "km",
                        "ice_mm": 10,
                        "avg_altitude_m": 1500,
                        "terrain": {"丘陵（%）": 40, "一般山地（%）": 60},
                        "chunk_id": "P1",
                        "quotes": {
                            "head": "220kV双回主干段",
                            "length": "新建线路全长12.34km",
                            "conductor": "2×JL/G1A-300/40",
                            "gw": "OPGW-24B1-100",
                            "human_dist": "人力运距0.4km",
                            "car_dist": "汽车运距12km",
                            "terrain": "丘陵40%、一般山地60%",
                            "ice": "覆冰10mm",
                            "altitude": "海拔1500m",
                        },
                        "self_conf": 0.94,
                    }],
                }
            if ver == "llm_survey_soil_v1":
                return {
                    "mappings": [{
                        "raw": "褐黄色硬塑含砾粉质黏土夹风化岩块",
                        "std_soil": "坚土",
                        "land_kind": "林地",
                        "reasoning": "硬塑粉质黏土为主体",
                        "self_conf": 0.91,
                    }]
                }
            if ver == "llm_material_classify_v1":
                return {
                    "caliber_notes": ["设计用量不含施工损耗"],
                    "classifications": [{
                        "item_key": "electrical|异院名称悬垂绝缘子组件|CUSTOM-V2-240",
                        "target_sheet": "electrical",
                        "struct_row_no": None,
                        "string_role": "susp",
                        "string_type": "V型双联串",
                        "damper_kind": "",
                        "exclude_reason": "",
                        "self_conf": 0.93,
                    }],
                }
            if ver == "llm_irregular_page_v1":
                return {
                    "records": [
                        {"row_id": "P1_R02", "is_continuation": False, "fields": {"杆塔号": "T01", "杆塔型号": "2E2-ZM1", "呼称高": "30"}, "raw_quote": "T01 2E2-ZM1 30", "self_conf": 0.9},
                        {"row_id": "P1_R99_FAKE", "is_continuation": False, "fields": {"杆塔号": "T99"}, "raw_quote": "FAKE", "self_conf": 0.9},
                    ],
                    "skipped_row_ids": ["P1_R01"],
                }
            if ver == "llm_chk_diagnose_v1":
                return {
                    "overall_summary": "基础砼量偏差主要因 2 个非标基础型号未查到单腿参数。",
                    "diagnoses": [{
                        "chk_code": "CHK-08",
                        "category": "数据源缺失",
                        "root_cause": "ZB1080 缺失砼量",
                        "suggested_action": "在基础库补录 ZB1080 单腿砼量",
                        "priority": "high",
                    }],
                }
            return {}

        gw = LlmGateway(text_mock_handler=_mock_text)
        with tempfile.TemporaryDirectory() as tmp:
            ws = TiziWorkspace(tmp, session_id="s-llm")

            # 1) Tier 1 Basic Info
            fake_pages = [{
                "page": 0,
                "text": "220kV双回主干段，新建线路全长12.34km，导线型号2×JL/G1A-300/40，地线OPGW-24B1-100，人力运距0.4km，汽车运距12km，丘陵40%、一般山地60%，覆冰10mm，海拔1500m。",
                "words": [(50, 100, 180, 112, "新建线路全长12.34km")],
            }]
            r_bi = reg.invoke("llm_extract_basic_info", workspace=ws, pages=fake_pages, rel_path="manual.pdf", gateway=gw)
            self.assertTrue(r_bi.ok)
            self.assertEqual(r_bi.data["segments"][0]["length_km"], 12.34)
            self.assertTrue(r_bi.data["segments"][0]["grounded"]["length"])

            # 2) Tier 1 Survey Soil
            r_soil = reg.invoke(
                "llm_normalize_survey_soils", workspace=ws,
                descriptions=["褐黄色硬塑含砾粉质黏土夹风化岩块"], gateway=gw,
            )
            self.assertTrue(r_soil.ok)
            s_res = survey_ext.build_survey_sheet(
                survey_src={},
                tower_rows=[{"out": {"杆塔号": "N1"}}],
                rho_records={"N1": {"soil": "褐黄色硬塑含砾粉质黏土夹风化岩块", "page": 1}},
                llm_soil_fn=lambda descs: r_soil.data,
            )
            self.assertEqual(s_res["rows"][0]["out"]["基础土质.土质类型"], "坚土")
            self.assertEqual(s_res["rows"][0]["out"]["塔基位土地性质"], "林地")

            # 3) Tier 2 Material & Strings semantic classification
            r_mat = reg.invoke(
                "llm_classify_materials_and_strings", workspace=ws,
                unique_items=[{"item_key": "electrical|异院名称悬垂绝缘子组件|CUSTOM-V2-240", "section_hint": "electrical", "name": "异院名称悬垂绝缘子组件", "spec": "CUSTOM-V2-240", "unit": "串", "sub_part": "", "remark": ""}],
                gateway=gw,
            )
            self.assertTrue(r_mat.ok)
            str_res = strings_ext.build_strings_sheet(
                electrical_rows=[{"out": {"线路段名称": "段1", "材料名称": "异院名称悬垂绝缘子组件", "规格型号": "CUSTOM-V2-240", "单位": "串", "设计用量（不含损耗）": 24}, "prov": {}}],
                optical_rows=[],
                llm_classifications=r_mat.data["classifications"],
            )
            self.assertEqual(str_res["rows"][0]["out"]["导线悬垂串.类型"], "V型双联串")
            self.assertEqual(str_res["rows"][0]["out"]["导线悬垂串.串数"], 24)

            # 4) Tier 3 Irregular Page Extraction rejects invented row_id
            r_irr = reg.invoke(
                "llm_extract_irregular_page", workspace=ws,
                target_sheet="杆塔明细表", target_fields=["杆塔号", "杆塔型号", "呼称高"],
                page_no=1,
                page_rows=[
                    {"row_id": "P1_R01", "texts": ["塔号", "塔型", "呼高"]},
                    {"row_id": "P1_R02", "texts": ["T01", "2E2-ZM1", "30"]},
                ],
                gateway=gw,
            )
            self.assertTrue(r_irr.ok)
            self.assertEqual(len(r_irr.data["records"]), 1)
            self.assertEqual(r_irr.data["records"][0]["row_id"], "P1_R02")

            # 5) N4-D Discrepancy Diagnosis
            r_diag = reg.invoke(
                "llm_diagnose_discrepancies", workspace=ws,
                checks=[{"id": "CHK-08", "status": "warn", "detail": "砼量缺口 22%"}],
                context={"missing_foundation_models": ["ZB1080"]},
                gateway=gw,
            )
            self.assertTrue(r_diag.ok)
            self.assertEqual(r_diag.data["diagnoses"][0]["chk_code"], "CHK-08")

    def test_llm_confidence_gate_and_n4_corroboration_upgrade(self):
        c1, s1 = calibrate_confidence(source="llm_semantic", chk_corroborated=False, model_self_conf=0.98)
        self.assertLessEqual(c1, 0.78)
        self.assertEqual(s1, "llm_pending")

        store = ProjectTiziStore()
        store.set_sheet("基础库", [{
            "out": {"基础型号": "NB01", "基础.砼量(m³)": 14.2},
            "prov": {"基础.砼量(m³)": make_prov("llm_semantic", conf=c1, status="llm_pending", machine_value=14.2)},
        }])
        # 未印证 llm_pending 必须被导出门禁拦截为 P1
        gate = evaluate_export_gate(store)
        self.assertFalse(gate.allowed)
        self.assertEqual(len(gate.p1_unconfirmed), 1)

        # N4 记录 CHK-08 的汇总印证，人工审核状态保持待核
        up = _record_aggregate_checks(store, [{"code": "CHK-08", "ok": True, "participants": [{"sheet": "基础库", "row_idx": 0, "col_key": "基础.砼量(m³)"}]}])
        self.assertEqual(up, 1)
        pv = store.get_sheet("基础库")["rows"][0]["prov"]["基础.砼量(m³)"]
        self.assertEqual(pv["status"], "llm_pending")
        self.assertEqual(pv["aggregate_checks"], ["CHK-08"])

    def test_job_status_payload_exposes_semantic_map_and_latest_diagnosis(self):
        from tizi.job import TiziJob

        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / "job"
            f1 = Path(tmp) / "proj1"
            f2 = Path(tmp) / "proj2"
            f1.mkdir()
            f2.mkdir()
            job = TiziJob(job_dir)
            job.open_folder(str(f1))
            # 写入 N1-L、Tier 1/2 统计与多轮 N4-D 工件
            job.workspace.write_json("02_semantic/project_semantic_map.json", {
                "project_summary": "220kV 双回线路测试工程",
                "doc_roles": [{"rel": "manual.pdf", "role": "manual", "confidence": 0.95, "reason": "封面含总说明书"}],
                "segments_overview": ["段1 220kV"],
                "notes": ["含 π 接段"],
            })
            job.workspace.write_json("02_semantic/basic_info_llm.json", {
                "segments": [{"seg_name": "线路段1"}],
                "ungrounded_fields": 0,
            })
            job.workspace.write_json("02_semantic/material_classify_llm.json", {
                "input_count": 20, "classified_count": 20,
            })
            job.workspace.write_json("06_constraints/diagnosis_round_0.json", {
                "round_index": 0, "overall_summary": "第0轮诊断",
                "diagnoses": [{"chk_code": "CHK-08", "category": "缺源", "root_cause": "旧", "suggested_action": "补", "priority": "high"}],
            })
            job.workspace.write_json("06_constraints/diagnosis_round_1.json", {
                "round_index": 1, "overall_summary": "第1轮最新诊断",
                "diagnoses": [{"chk_code": "CHK-04", "category": "塔型缺重", "root_cause": "缺 NA117 单重", "suggested_action": "补录单重", "priority": "high"}],
            })

            st = job.status_payload()
            self.assertEqual(st["semantic_map"]["project_summary"], "220kV 双回线路测试工程")
            self.assertEqual(st["semantic_map"]["tier_stats"]["basic_info"]["segments"], 1)
            self.assertEqual(st["semantic_map"]["tier_stats"]["materials"]["classified"], 20)
            self.assertEqual(st["diagnosis"]["round_index"], 1)
            self.assertEqual(st["diagnosis"]["overall_summary"], "第1轮最新诊断")
            self.assertEqual(st["diagnosis"]["diagnoses"][0]["chk_code"], "CHK-04")

            # 切换工程目录时自动清理旧语义地图与诊断工件
            job.open_folder(str(f2))
            st2 = job.status_payload()
            self.assertIsNone(st2["semantic_map"])
            self.assertIsNone(st2["diagnosis"])


if __name__ == "__main__":
    unittest.main()
