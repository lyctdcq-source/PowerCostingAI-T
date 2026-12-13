# -*- coding: utf-8 -*-
"""v2 中栏重构后端单元测试：1行里程碑消息、elapsed_ms 冻结、signoff_note 端到端闭环。"""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import openpyxl

from tizi.api.chat_driver import (
    format_done_milestone,
    format_proposal_apply_milestone,
    format_signoff_milestone,
    format_start_milestone,
    handle_tizi_chat,
)
from tizi.api.routes import dispatch_harness_post
from tizi.harness.gateway import LlmGateway, VlmGateway
from tizi.harness.store import ProjectTiziStore, evaluate_export_gate
from tizi.harness.workspace import TiziWorkspace
from tizi.job import TiziJob
from tizi.provenance import make_prov


class V2MilestoneMessagesTests(unittest.TestCase):
    def test_start_and_done_milestones_are_single_line_without_volatile_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "drawings"
            folder.mkdir()
            ws = TiziWorkspace(Path(tmp) / "job")
            captured_on_complete = {}

            def _fake_run_graph(**kwargs):
                captured_on_complete["cb"] = kwargs.get("on_complete")
                return {"run_id": "graph-test-1"}

            job = SimpleNamespace(
                folder=str(folder),
                pipe=None,
                running=False,
                status="idle",
                workspace=ws,
                summary_state=Mock(return_value={
                    "status": "paused_hitl",
                    "workbook_summary": {
                        "segments": 4,
                        "towers": 214,
                        "core_sheets_ready": 4,
                        "sheets_ready": 9,
                        "sheets_total": 9,
                    },
                }),
                run_harness_graph=Mock(side_effect=_fake_run_graph),
                get_review_queue=Mock(return_value={
                    "review_queue": {"p0_count": 3, "p1_count": 2669, "p2_count": 160}
                }),
                model_gateway=Mock(return_value=VlmGateway(
                    llm_endpoint="https://api.deepseek.com",
                    llm_model="deepseek-flash",
                    llm_api_key="sk-test",
                    llm_label="DeepSeek-V4.1-Flash",
                    allow_env_fallback=False,
                )),
            )
            messages = []
            res = handle_tizi_chat(
                job,
                "开始提资",
                message_cb=lambda txt, role="assistant", **kw: messages.append({"text": txt, "role": role, **kw}),
                persist_cb=lambda: None,
                sync_state_cb=lambda s: None,
                require_model=True,
            )
            self.assertTrue(res["ok"])
            start_msg = messages[-1]["text"]
            self.assertNotIn("\n", start_msg)
            self.assertIn("已启动施工图提资分析", start_msg)
            self.assertIn("DeepSeek-V4.1-Flash", start_msg)

            # Trigger _on_done callback
            captured_on_complete["cb"](job.summary_state(), "")
            done_msg = messages[-1]["text"]
            self.assertNotIn("\n", done_msg)
            self.assertIn("4 个单项工程", done_msg)
            self.assertIn("214 基杆塔", done_msg)
            self.assertIn("4 张核心交付表就绪", done_msg)
            self.assertIn("9/9", done_msg)
            for forbidden in ("P0", "P1", "P2", "视觉补全", "2669"):
                self.assertNotIn(forbidden, done_msg)

    def test_done_milestone_handles_zero_segments_cleanly(self):
        msg = format_done_milestone({
            "workbook_summary": {
                "segments": 0,
                "towers": 12,
                "core_sheets_ready": 3,
                "sheets_ready": 5,
                "sheets_total": 9,
            }
        })
        self.assertNotIn("\n", msg)
        self.assertNotIn("0 个单项工程", msg)
        self.assertIn("12 基杆塔", msg)
        self.assertIn("3 张核心交付表就绪", msg)
        self.assertIn("5/9", msg)

    def test_proposal_apply_and_signoff_milestone_formatters(self):
        msg_prop = format_proposal_apply_milestone(
            8,
            rule_summary="补齐基础砼量",
            chk_delta=[{"code": "CHK-08", "before": "-6.32%", "after": "-0.4%"}],
        )
        self.assertNotIn("\n", msg_prop)
        self.assertIn("AI 已按规则写入 8 个单元格", msg_prop)
        self.assertIn("CHK-08: -6.32% → -0.4%", msg_prop)

        msg_sign = format_signoff_milestone(signoff_note="清册含螺栓/损耗，以明细表为准")
        self.assertNotIn("\n", msg_sign)
        self.assertIn("已签发正式提资单", msg_sign)
        self.assertIn("附说明：清册含螺栓/损耗，以明细表为准", msg_sign)

        msg_start = format_start_milestone("当前对话模型：Kimi-K3")
        self.assertEqual(msg_start, "已启动施工图提资分析（当前对话模型：Kimi-K3）。")

    def test_apply_pending_proposal_returns_quantified_chk_delta_and_milestone(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            job = TiziJob(Path(tmp) / "job")
            job.open_folder(str(proj))
            job.pipe.store.set_sheet("基础库", [{
                "out": {"基础型号": "WZ100", "基础类型": "掏挖基础", "基础.砼量(m³)": 10.0},
                "prov": {"基础.砼量(m³)": make_prov("extract", machine_value=10.0)},
            }])
            # Mock workbook_checks before & after recompute
            job.pipe.workbook_checks = [{
                "code": "CHK-08",
                "name": "基础本体混凝土跨表守恒",
                "actual": 936.8,
                "expect": 1000.0,
                "diff": -63.2,
                "rate": 0.0632,
                "tolerance": 0.05,
                "unit": "m³",
                "ok": False,
            }]

            def _fake_recompute(store=None):
                val = (store or job.pipe.store).get_sheet("基础库")["rows"][0]["out"]["基础.砼量(m³)"]
                if val == 16.0:
                    chks = [{
                        "code": "CHK-08",
                        "name": "基础本体混凝土跨表守恒",
                        "actual": 996.0,
                        "expect": 1000.0,
                        "diff": -4.0,
                        "rate": 0.004,
                        "tolerance": 0.05,
                        "unit": "m³",
                        "ok": True,
                    }]
                else:
                    chks = list(job.pipe.workbook_checks)
                if store is None:
                    job.pipe.workbook_checks = chks
                return chks

            job.pipe.recompute_workbook_checks = _fake_recompute

            gw = LlmGateway(text_mock_handler=lambda *a: {
                "op": "set_value",
                "rule_summary": "将基础库 WZ100 砼量改为 16.0",
                "overwrite_manual": False,
                "target": {"sheet": "基础库", "scope": "column", "columns": ["基础.砼量(m³)"], "row_indices": [0], "row_filter": {}},
                "set_spec": {"action": "edit", "value": 16.0},
            })
            plan_res = job.plan_chat_table_edit("把基础库第1行砼量改为16", gateway=gw)
            pid = plan_res["proposal"]["proposal_id"]

            handled, ap = dispatch_harness_post(job, "/api/tizi/proposal/apply", {
                "proposal_id": pid,
                "notify_chat": True,
            })
            self.assertTrue(handled)
            self.assertTrue(ap["ok"])
            self.assertEqual(ap["applied"], 1)
            self.assertEqual(len(ap["chk_delta"]), 1)
            self.assertEqual(ap["chk_delta"][0]["code"], "CHK-08")
            self.assertEqual(ap["chk_delta"][0]["before"], "-6.32%")
            self.assertEqual(ap["chk_delta"][0]["after"], "-0.4%")
            self.assertNotIn("\n", ap["chat_milestone"])
            self.assertIn("CHK-08: -6.32% → -0.4%", ap["chat_milestone"])


class ElapsedMsFreezeTests(unittest.TestCase):
    def test_elapsed_ms_freezes_on_done_and_ignores_post_hitl_idle_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            job = TiziJob(Path(tmp) / "job")
            job.open_folder(str(proj))

            # Simulate active run started 27.0s ago
            job._running = True
            job.status = "running"
            job._run_id = "graph-freeze-1"
            job._run_started_at = time.time() - 27.0
            job._run_elapsed_ms = 0
            job._run_frozen = False
            job._push_stream_event("run_start", {})
            job._push_stream_event("node_done", {"node": "n4_validate", "elapsed_ms": 1200})

            # Freeze on extraction completion (entering paused_hitl)
            job._running = False
            job.status = "paused_hitl"
            frozen_ms = job._freeze_run_elapsed()
            job._push_stream_event("run_done", {"elapsed_ms": frozen_ms})
            job._save()

            self.assertGreaterEqual(frozen_ms, 26500)
            self.assertLess(frozen_ms, 30000)

            # Simulate 6 minutes passing during human review, then resume emitting N8/N9 events
            job._run_started_at -= 360.0
            job._running = True
            job._push_stream_event("node_start", {"node": "n8_post_hitl"})
            job._push_stream_event("node_done", {"node": "n9_export", "elapsed_ms": 350})
            job._running = False
            job.status = "ready"
            job._save()

            trace = job.stream_trace_payload()
            self.assertTrue(trace["frozen"])
            self.assertEqual(trace["elapsed_ms"], frozen_ms)
            self.assertLess(trace["elapsed_ms"], 30000)

            # Reload from job.json preserves exact frozen elapsed_ms
            job2 = TiziJob(Path(tmp) / "job")
            self.assertEqual(job2.stream_trace_payload()["elapsed_ms"], frozen_ms)

            # Legacy inflated job.json self-heals to run_done.elapsed_ms on load
            raw = json.loads((Path(tmp) / "job" / "job.json").read_text(encoding="utf-8"))
            raw["stream_trace"]["elapsed_ms"] = 367900
            (Path(tmp) / "job" / "job.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            job3 = TiziJob(Path(tmp) / "job")
            self.assertEqual(job3.stream_trace_payload()["elapsed_ms"], frozen_ms)


class SignoffNoteRoundTripTests(unittest.TestCase):
    def test_waiver_gate_and_end_to_end_resume_persists_note_into_audit_excel(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            job_dir = Path(tmp) / "sessions" / "sess_signoff_01"
            job = TiziJob(job_dir)
            job.open_folder(str(proj))

            store = job.pipe.store
            store.set_sheet("基本信息", [{
                "out": {"单项工程名称": "测试线路", "电压等级": "110kV", "线路段名称": "主干段", "线路亘长（km）": 10.0},
                "prov": {"线路段名称": make_prov("extract", status="confirmed", machine_value="主干段")},
            }])
            store.set_sheet("杆塔明细表", [{
                "out": {"线路段名称": "主干段", "杆塔号": "N1", "杆塔型号": "1E2-ZM1", "基数": 1, "杆塔.全重(t)": 9.0},
                "prov": {
                    "杆塔号": make_prov("extract", status="confirmed", machine_value="N1"),
                    "杆塔.全重(t)": make_prov("extract", status="confirmed", machine_value=9.0),
                },
            }])
            blocking_chk = [{
                "code": "CHK-03",
                "name": "角钢塔耗钢总量",
                "actual": 9.0,
                "expect": 10.0,
                "diff": -1.0,
                "rate": 0.10,
                "tolerance": 0.02,
                "unit": "t",
                "ok": False,
                "kind": "normal",
                "required_for_export": True,
                "note": "清册含螺栓及损耗",
            }]
            job.pipe.workbook_checks = list(blocking_chk)

            # 1) Without signoff_note, blocking check rejects export
            gate_no_note = evaluate_export_gate(store, checks=blocking_chk, include_aux_sheets=False)
            self.assertFalse(gate_no_note.allowed)

            # 2) With signoff_note, waiver allows export for variance checks
            note = "清册含螺栓/损耗，以明细表为准"
            gate_with_note = evaluate_export_gate(store, checks=blocking_chk, include_aux_sheets=False, signoff_note=note)
            self.assertTrue(gate_with_note.allowed)

            # 3) P0 conflict is STILL blocked even with signoff_note
            store_p0 = ProjectTiziStore()
            store_p0.set_sheet("杆塔明细表", [{
                "out": {"线路段名称": "主干段", "杆塔号": "N1", "杆塔.全重(t)": 9.0},
                "prov": {"杆塔.全重(t)": make_prov("extract", status="conflict", machine_value=9.0)},
            }])
            self.assertFalse(evaluate_export_gate(store_p0, checks=blocking_chk, include_aux_sheets=False, signoff_note=note).allowed)

            # 4) Full LangGraph start -> paused_hitl -> POST /api/tizi/resume with signoff_note -> Excel audit sheet
            job.pipe.step0_discover = lambda folder: None
            job.pipe.step1_carrier = lambda folder: None
            job.pipe.step2_parse = lambda: None
            job.pipe.step3_mapping = lambda: None
            job.pipe.step4_rules = lambda: None
            job.pipe.step5_validate = lambda: None
            job.pipe.recompute_workbook_checks = lambda store=None: list(blocking_chk)

            run_res = job.run_harness_graph(hitl_required=True, async_run=False, gateway=VlmGateway(allow_env_fallback=False))
            self.assertEqual(run_res["graph"]["status"], "paused_hitl")

            # Resume WITHOUT signoff_note -> blocked back to paused_hitl
            handled_blk, res_blk = dispatch_harness_post(job, "/api/tizi/resume", {
                "decisions": [],
                "approve_export": True,
                "include_aux_sheets": False,
                "split_by_project": False,
                "signoff_note": "",
            })
            self.assertTrue(handled_blk)
            self.assertEqual(res_blk["graph"]["status"], "paused_hitl")
            self.assertEqual(job.status_payload()["signoff_note"], "")

            # Resume WITH signoff_note -> passes N8 -> exports in N9
            handled_ok, res_ok = dispatch_harness_post(job, "/api/tizi/resume", {
                "decisions": [],
                "approve_export": True,
                "include_aux_sheets": False,
                "split_by_project": False,
                "signoff_note": note,
            })
            self.assertTrue(handled_ok)
            self.assertEqual(res_ok["graph"]["status"], "ready")
            self.assertEqual(res_ok["signoff_note"], note)
            self.assertIn(note, res_ok["chat_milestone"])
            self.assertNotIn("\n", res_ok["chat_milestone"])
            self.assertEqual(job.status_payload()["signoff_note"], note)
            self.assertEqual(job.summary_state()["signoff_note"], note)

            # Persisted in 11_exports/formal.json & reloadable from job.json
            formal_meta = job.workspace.read_json("11_exports/formal.json")
            self.assertEqual(formal_meta["signoff_note"], note)
            reloaded = TiziJob(job_dir)
            self.assertEqual(reloaded.status_payload()["signoff_note"], note)

            # Verify tizi_audit.xlsx contains 复核说明/签发说明 with exact note, while tizi_standard.xlsx stays clean
            audit_path = job.safe_export_path("tizi_audit.xlsx")
            wb_audit = openpyxl.load_workbook(str(audit_path), data_only=True)
            try:
                ws_chk = wb_audit["双源校验报告"]
                chk_rows = [list(r) for r in ws_chk.iter_rows(values_only=True)]
                signoff_rows = [r for r in chk_rows if r and r[0] == "SIGNOFF"]
                self.assertEqual(len(signoff_rows), 1)
                self.assertEqual(signoff_rows[0][1], "复核说明/签发说明")
                self.assertEqual(signoff_rows[0][-1], note)

                ws_rev = wb_audit["人工修订记录"]
                rev_rows = [list(r) for r in ws_rev.iter_rows(values_only=True)]
                self.assertTrue(any(r and r[2] == "签发说明" and r[5] == note for r in rev_rows))
            finally:
                wb_audit.close()

            std_path = job.safe_export_path("tizi_standard.xlsx")
            wb_std = openpyxl.load_workbook(str(std_path), data_only=True)
            try:
                self.assertNotIn("双源校验报告", wb_std.sheetnames)
            finally:
                wb_std.close()

            # 5) Post-export cell edit invalidates prior exports & graph has interrupt=None;
            #    re-signing via POST /api/tizi/resume with new decisions + signoff_note must re-export cleanly!
            job.edit_cell(0, "杆塔.全重(t)", value=9.2, sheet="杆塔明细表")
            self.assertEqual(job.status_payload()["exports"], [])
            self.assertEqual(job.status_payload()["signoff_note"], "")

            # Put a pending P1 value to also verify direct decisions are applied during re-signoff
            job.pipe.store.get_sheet("杆塔明细表")["rows"][0]["prov"]["杆塔.全重(t)"]["status"] = "llm_pending"
            job.pipe.store.get_sheet("杆塔明细表")["rows"][0]["prov"]["杆塔.全重(t)"]["method"] = "llm_semantic"
            job.pipe.store.get_sheet("杆塔明细表")["rows"][0]["prov"]["杆塔.全重(t)"]["revisions"] = []

            # Re-sign without signoff_note -> blocked because blocking_chk still fails
            handled_re_blk, res_re_blk = dispatch_harness_post(job, "/api/tizi/resume", {
                "decisions": [{"sheet": "杆塔明细表", "row_idx": 0, "col_key": "杆塔.全重(t)", "action": "confirm"}],
                "approve_export": True,
                "include_aux_sheets": False,
                "split_by_project": False,
                "signoff_note": "",
            })
            self.assertTrue(handled_re_blk)
            self.assertEqual(res_re_blk["graph"]["status"], "paused_hitl")
            self.assertEqual(res_re_blk["exports"], [])

            # Re-sign WITH new signoff_note -> succeeds, exports fresh pair, writes new note into audit Excel
            note2 = "二次复核已核实塔重与附件口径差异"
            handled_re_ok, res_re_ok = dispatch_harness_post(job, "/api/tizi/resume", {
                "decisions": [],
                "approve_export": True,
                "include_aux_sheets": False,
                "split_by_project": False,
                "signoff_note": note2,
            })
            self.assertTrue(handled_re_ok)
            self.assertEqual(res_re_ok["graph"]["status"], "ready")
            self.assertEqual(res_re_ok["signoff_note"], note2)
            self.assertGreaterEqual(len(res_re_ok["exports"]), 2)
            self.assertIn(note2, res_re_ok["chat_milestone"])
            self.assertEqual(job.status_payload()["signoff_note"], note2)

            audit_path2 = job.safe_export_path("tizi_audit.xlsx")
            wb_audit2 = openpyxl.load_workbook(str(audit_path2), data_only=True)
            try:
                chk_rows2 = [list(r) for r in wb_audit2["双源校验报告"].iter_rows(values_only=True)]
                signoff_rows2 = [r for r in chk_rows2 if r and r[0] == "SIGNOFF"]
                self.assertEqual(len(signoff_rows2), 1)
                self.assertEqual(signoff_rows2[0][-1], note2)
            finally:
                wb_audit2.close()


if __name__ == "__main__":
    unittest.main()
