# -*- coding: utf-8 -*-
"""AI 对话驱动按规则修改与定向重提取单元测试（表内规则 / 跨表补齐 / PDF 规则重提 / 护栏 / 整批撤销）。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tizi.api.chat_driver import handle_tizi_chat
from tizi.harness.gateway import LlmGateway
from tizi.harness.memory import EnterpriseMemory
from tizi.job import TiziJob
from tizi.provenance import make_prov
from tizi.store import cell_display_status


def _seed_sample_store(job: TiziJob):
    job.pipe.store.set_sheet("基本信息", [{
        "out": {
            "线路段名称": "线路段1（220kV主干段）",
            "电压等级": "220kV",
            "线路亘长（km）": 49.237,
            "汽车运距（km）": 15000,
        },
        "prov": {
            "汽车运距（km）": make_prov("extract", machine_value=15000),
        },
    }])
    job.pipe.store.set_sheet("杆塔明细表", [
        {
            "out": {"线路段名称": "线路段1", "杆塔号": "NA116", "杆塔型号": "2E1Y7-GFJ3", "杆塔.全重(t)": 23.74, "地脚螺栓（kg）": None},
            "prov": {
                "杆塔.全重(t)": make_prov("extract", machine_value=23.74),
                "地脚螺栓（kg）": make_prov("extract", status="pending", machine_value=None),
            },
        },
        {
            "out": {"线路段名称": "线路段1", "杆塔号": "NA117", "杆塔型号": "2E1Y7-GFJ3", "杆塔.全重(t)": None, "地脚螺栓（kg）": None},
            "prov": {
                "杆塔.全重(t)": make_prov("extract", status="pending", machine_value=None),
                "地脚螺栓（kg）": make_prov("extract", status="pending", machine_value=None),
            },
        },
        {
            "out": {"线路段名称": "线路段1", "杆塔号": "NA118", "杆塔型号": "2E1Y7-ZM2", "杆塔.全重(t)": 12.5, "地脚螺栓（kg）": None},
            "prov": {
                "杆塔.全重(t)": make_prov("manual", status="confirmed", conf=1.0, machine_value=11.0),
                "地脚螺栓（kg）": make_prov("extract", status="pending", machine_value=None),
            },
        },
    ])


class ChatTableEditTests(unittest.TestCase):
    def test_set_value_manual_protection_apply_and_batch_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            job = TiziJob(Path(tmp) / "job")
            job.open_folder(str(proj))
            _seed_sample_store(job)

            def _mock_text(ver, sys_p, usr_p):
                if ver == "llm_table_edit_plan_v1":
                    return {
                        "op": "set_value",
                        "rule_summary": "将杆塔明细表全部杆塔全重设为 15.0t（保留人工修订格）",
                        "overwrite_manual": False,
                        "target": {"sheet": "杆塔明细表", "scope": "column", "columns": ["杆塔.全重(t)"], "row_indices": [], "row_filter": {}},
                        "set_spec": {"action": "edit", "value": 15.0},
                    }
                return {}

            gw = LlmGateway(text_mock_handler=_mock_text)
            res = job.plan_chat_table_edit("把杆塔明细表全重设为15", gateway=gw)
            self.assertTrue(res["ok"])
            prop = res["proposal"]
            # NA118 是人工修订格，必须被跳过保护；NA116 与 NA117 进入提案
            self.assertEqual(prop["stats"]["skipped_manual"], 1)
            self.assertEqual(prop["stats"]["proposed_changes"], 2)
            # 确认前绝未改动原表
            rows = job.pipe.store.get_sheet("杆塔明细表")["rows"]
            self.assertEqual(rows[0]["out"]["杆塔.全重(t)"], 23.74)
            self.assertIsNone(rows[1]["out"]["杆塔.全重(t)"])

            # 确认写入 + 沉淀规则
            ap = job.apply_pending_proposal(proposal_id=prop["proposal_id"], promote_rule=True)
            self.assertTrue(ap["ok"])
            self.assertEqual(ap["applied"], 2)
            self.assertTrue(ap["promoted"])
            self.assertEqual(rows[0]["out"]["杆塔.全重(t)"], 15.0)
            self.assertEqual(rows[1]["out"]["杆塔.全重(t)"], 15.0)
            self.assertEqual(rows[2]["out"]["杆塔.全重(t)"], 12.5)  # 人工格未被覆盖
            self.assertEqual(rows[1]["prov"]["杆塔.全重(t)"]["method"], "ai_chat_rule")

            # 企业规则库已持久化
            mem = EnterpriseMemory(job.workspace.root.parent / "enterprise_memory")
            self.assertEqual(len(mem.load_extraction_rules("杆塔明细表")), 1)

            # 整批精确回滚
            rv = job.revert_ai_batch(batch_id=ap["batch_id"])
            self.assertTrue(rv["ok"])
            self.assertEqual(rv["reverted"], 2)
            self.assertEqual(rows[0]["out"]["杆塔.全重(t)"], 23.74)
            self.assertIsNone(rows[1]["out"]["杆塔.全重(t)"])

    def test_transform_column_and_cross_sheet_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            job = TiziJob(Path(tmp) / "job")
            job.open_folder(str(proj))
            _seed_sample_store(job)

            # 1) transform_column: 汽车运距 >100 按 m 除以 1000 转 km
            gw_tr = LlmGateway(text_mock_handler=lambda s, u, v: {
                "op": "transform_column",
                "rule_summary": "将基本信息中汽车运距 > 100 的数值除以 1000 换算为 km",
                "overwrite_manual": False,
                "target": {
                    "sheet": "基本信息", "scope": "column", "columns": ["汽车运距（km）"],
                    "row_filter": {"where": [{"col": "汽车运距（km）", "op": "gt", "val": 100}]},
                },
                "transform_spec": {"kind": "div", "factor": 1000, "decimals": 3},
            })
            r1 = job.plan_chat_table_edit("把汽车运距大于100的除以1000换算为公里", gateway=gw_tr)
            self.assertEqual(r1["proposal"]["items"][0]["new_value"], 15.0)
            job.apply_pending_proposal(proposal_id=r1["proposal"]["proposal_id"])
            self.assertEqual(job.pipe.store.get_sheet("基本信息")["rows"][0]["out"]["汽车运距（km）"], 15.0)

            # 2) cross_sheet_lookup: 同塔型缺全重自动补齐 NA117 = 23.74
            gw_lk = LlmGateway(text_mock_handler=lambda s, u, v: {
                "op": "cross_sheet_lookup",
                "rule_summary": "按相同杆塔型号补齐杆塔明细表缺失全重",
                "overwrite_manual": False,
                "target": {"sheet": "杆塔明细表", "scope": "column", "columns": ["杆塔.全重(t)"], "row_filter": {"only_empty": True}},
                "lookup_spec": {
                    "source_sheet": "杆塔明细表",
                    "join_key_target": "杆塔型号",
                    "join_key_source": "杆塔型号",
                    "value_col_source": "杆塔.全重(t)",
                },
            })
            r2 = job.plan_chat_table_edit("按同塔型补齐缺失的杆塔全重", gateway=gw_lk)
            self.assertEqual(len(r2["proposal"]["items"]), 1)
            self.assertEqual(r2["proposal"]["items"][0]["anchor"], "NA117")
            self.assertEqual(r2["proposal"]["items"][0]["new_value"], 23.74)

    def test_reextract_pdf_text_grounding_and_guardrail(self):
        import pymupdf

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            pdf_path = proj / "struct_bolts.pdf"
            doc = pymupdf.open()
            pg = doc.new_page()
            pg.insert_text((72, 100), "Tower NA117 model 2E1Y7-GFJ3 anchor bolt weight 420 kg")
            doc.save(str(pdf_path))
            doc.close()

            job = TiziJob(Path(tmp) / "job")
            job.open_folder(str(proj))
            _seed_sample_store(job)

            def _mock_text(ver, sys_p, usr_p):
                if ver == "llm_table_edit_plan_v1":
                    return {
                        "op": "reextract_pdf_text",
                        "rule_summary": "从 struct_bolts.pdf 按规则提取缺失的地脚螺栓（kg）",
                        "overwrite_manual": False,
                        "target": {"sheet": "杆塔明细表", "scope": "column", "columns": ["地脚螺栓（kg）"], "row_filter": {"only_empty": True}},
                        "extract_spec": {
                            "source_role": "any",
                            "source_files": ["struct_bolts.pdf"],
                            "keywords": ["anchor bolt", "NA117"],
                            "anchor_col": "杆塔号",
                            "user_rule": "提取每基塔的地脚螺栓重量(kg)",
                        },
                    }
                if ver == "llm_rule_reextract_v1":
                    return {
                        "extractions": [
                            {
                                "row_idx": 1,
                                "col_key": "地脚螺栓（kg）",
                                "value": 420,
                                "chunk_id": "F1_P1",
                                "raw_quote": "Tower NA117 model 2E1Y7-GFJ3 anchor bolt weight 420 kg",
                                "note": "原文直取 420 kg",
                                "self_conf": 0.95,
                            },
                            {
                                "row_idx": 2,
                                "col_key": "地脚螺栓（kg）",
                                "value": 999,
                                "chunk_id": "F1_P1",
                                "raw_quote": "Fabricated quote not in pdf",
                                "note": "编造测试",
                                "self_conf": 0.8,
                            },
                        ],
                    }
                return {}

            gw = LlmGateway(text_mock_handler=_mock_text)
            res = job.plan_chat_table_edit("请按 struct_bolts.pdf 重提地脚螺栓列", gateway=gw)
            self.assertTrue(res["ok"])
            items = res["proposal"]["items"]
            self.assertEqual(len(items), 2)
            # 第1条引文命中且坐标定位成功 -> 默认勾选
            self.assertTrue(items[0]["grounded"])
            self.assertTrue(items[0]["guardrail_ok"])
            self.assertTrue(items[0]["selected"])
            self.assertEqual(items[0]["evidence"]["page"], 1)
            self.assertIsNotNone(items[0]["evidence"]["bbox"])
            # 第2条引文伪造 -> 护栏拦截，默认不勾选
            self.assertFalse(items[1]["grounded"])
            self.assertFalse(items[1]["guardrail_ok"])
            self.assertFalse(items[1]["selected"])

            # 默认应用仅写入通过护栏的第 1 条
            ap = job.apply_pending_proposal(proposal_id=res["proposal"]["proposal_id"])
            self.assertEqual(ap["applied"], 1)
            row1 = job.pipe.store.get_sheet("杆塔明细表")["rows"][1]
            self.assertEqual(row1["out"]["地脚螺栓（kg）"], 420)
            self.assertEqual(cell_display_status(420, row1["prov"]["地脚螺栓（kg）"]), "drawing")

    def test_chat_driver_offline_edit_and_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            job = TiziJob(Path(tmp) / "job")
            job.open_folder(str(proj))
            _seed_sample_store(job)

            msgs = []
            # 通过 mock 强制关闭在线模型以测试离线兜底规划 + chat_driver 集成
            orig_plan = job.plan_chat_table_edit
            job.plan_chat_table_edit = lambda text, ui_context=None, gateway=None: orig_plan(
                text, ui_context=ui_context, gateway=LlmGateway(llm_mode="deterministic_only"),
            )

            out = handle_tizi_chat(
                job,
                "把当前格改为 25.5",
                message_cb=lambda m, *a, **kw: msgs.append(m),
                persist_cb=lambda: None,
                sync_state_cb=lambda s: None,
                ui_context={"active_sheet": "杆塔明细表", "selected_cell": {"sheet": "杆塔明细表", "row": 1, "column": "杆塔.全重(t)"}},
            )
            self.assertTrue(out["ok"])
            self.assertEqual(out["intent"], "table_edit_proposal")
            pid = out["proposal"]["proposal_id"]
            job.apply_pending_proposal(proposal_id=pid)
            self.assertEqual(job.pipe.store.get_sheet("杆塔明细表")["rows"][1]["out"]["杆塔.全重(t)"], 25.5)

            # 对话一键撤销
            out2 = handle_tizi_chat(
                job,
                "撤销刚才的修改",
                message_cb=lambda m, *a, **kw: msgs.append(m),
                persist_cb=lambda: None,
                sync_state_cb=lambda s: None,
            )
            self.assertTrue(out2["ok"])
            self.assertEqual(out2["intent"], "revert_ai_batch")
            self.assertIsNone(job.pipe.store.get_sheet("杆塔明细表")["rows"][1]["out"]["杆塔.全重(t)"])

    def test_audit_regressions_n4_bool_ok_revisions_protection_decimals0_and_intent_guard(self):
        from tizi.harness.store import is_human_protected
        from tizi.nodes.n4_validate import _is_check_passed, _record_aggregate_checks
        from tizi.tools.chat_table_edit import _apply_transform_value, _local_plan_fallback

        # BUG-1: workbook_checks uses boolean `ok` (not `status`)
        self.assertTrue(_is_check_passed({"code": "CHK-04", "ok": True}))
        self.assertFalse(_is_check_passed({"code": "CHK-08", "ok": False, "kind": "incomplete"}))
        self.assertTrue(_is_check_passed({"id": "CHK-08", "status": "ok"}))

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            job = TiziJob(Path(tmp) / "job")
            job.open_folder(str(proj))
            _seed_sample_store(job)

            # BUG-1 upgrade with real boolean `ok=True`
            job.pipe.store.set_sheet("基础库", [{
                "out": {"基础型号": "NB01", "基础.砼量(m³)": 14.2},
                "prov": {"基础.砼量(m³)": make_prov("llm_semantic", conf=0.75, status="llm_pending", machine_value=14.2)},
            }])
            self.assertEqual(_record_aggregate_checks(job.pipe.store, [{"code": "CHK-08", "ok": True, "participants": [{"sheet": "基础库", "row_idx": 0, "col_key": "基础.砼量(m³)"}]}]), 1)
            self.assertEqual(job.pipe.store.get_sheet("基础库")["rows"][0]["prov"]["基础.砼量(m³)"]["status"], "llm_pending")

            # BUG-4: decimals=0 must round to integer (not fall back to 3)
            ok_t, nv, _tr = _apply_transform_value(12.6, {}, "杆塔明细表", {"kind": "round", "decimals": 0})
            self.assertTrue(ok_t)
            self.assertEqual(nv, 13)
            self.assertIsInstance(nv, int)

            # BUG-4: offline @<sheet> pill prefix parsing
            plan_cell = _local_plan_fallback("@杆塔明细表 第2行（NA117）的「杆塔.全重(t)」单元格：改为 23.74", {}, job.pipe.store)
            self.assertEqual(plan_cell["op"], "set_value")
            self.assertEqual(plan_cell["target"]["row_indices"], [1])
            self.assertEqual(plan_cell["set_spec"]["value"], 23.74)

            plan_col = _local_plan_fallback("@杆塔明细表 的「地脚螺栓（kg）」列：空值改为 350", {}, job.pipe.store)
            self.assertEqual(plan_col["op"], "set_value")
            self.assertTrue(plan_col["target"]["row_filter"]["only_empty"])

            # BUG-2 & BUG-3: V2 revisions exposed in status_payload + ai_chat_rule protected from overwrite
            res = job.plan_chat_table_edit(
                "@杆塔明细表 第2行（NA117）的「杆塔.全重(t)」单元格：改为 23.74",
                gateway=LlmGateway(llm_mode="deterministic_only"),
            )
            ap = job.apply_pending_proposal(proposal_id=res["proposal"]["proposal_id"])
            st = job.status_payload()
            self.assertGreaterEqual(len(st["revisions"]), 1)
            self.assertEqual(st["revisions"][0]["sheet"], "杆塔明细表")
            self.assertEqual(st["revisions"][0]["batch_id"], ap["batch_id"])
            pv = job.pipe.store.get_sheet("杆塔明细表")["rows"][1]["prov"]["杆塔.全重(t)"]
            self.assertTrue(is_human_protected(pv))

            # BUG-5: scoped table command with "确认全部" must NOT hijack into resume_hitl
            msgs = []
            orig_plan = job.plan_chat_table_edit
            job.plan_chat_table_edit = lambda text, ui_context=None, gateway=None: orig_plan(
                text, ui_context=ui_context, gateway=LlmGateway(llm_mode="deterministic_only"),
            )
            out = handle_tizi_chat(
                job,
                "@杆塔明细表 的「杆塔.全重(t)」列：确认全部待复核",
                message_cb=lambda m, *a, **kw: msgs.append(m),
                persist_cb=lambda: None,
                sync_state_cb=lambda s: None,
            )
            self.assertNotEqual(out.get("intent"), "resume_hitl")
            self.assertNotEqual(out.get("intent"), "export")


if __name__ == "__main__":
    unittest.main()
