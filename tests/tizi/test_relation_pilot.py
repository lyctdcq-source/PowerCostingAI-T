"""回归验证人工关系、PDF 语义查找、证据校验和母版草稿。"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pymupdf
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.datavalidation import DataValidation

from tizi.api import relation_routes
from tizi.harness.gateway import VlmGateway
from tizi.harness.workspace import TiziWorkspace
from tizi.relation import catalog
from tizi.relation.meeting_20261203 import BUILTIN_MAPPINGS
from tizi.relation.repository import DESIGN, ELECTRICAL, MATERIAL, RelationRepository, RevisionConflict


class Handler:
    def user(self):
        return {"username": "造价员"}

    def respond(self, body, code=200, **kwargs):
        self.body, self.code, self.headers = body, code, kwargs


class RelationPilotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.folder = root / "sources"
        self.folder.mkdir()
        self.workspace = TiziWorkspace(root / "workspace")
        self.job = SimpleNamespace(folder=str(self.folder), workspace=self.workspace, vision_config_fn=None,
                                   list_drawings=lambda: {"files": []},
                                   run_harness_graph=Mock(return_value={}), summary_state=lambda: {})
        self.handler = Handler()
        self.template = root / catalog.TEMPLATE_NAME
        self._make_template()
        digest = hashlib.sha256(self.template.read_bytes()).hexdigest()
        for change in (patch.dict("os.environ", {"TIZI_FIXED_TEMPLATE_PATH": str(self.template)}),
                       patch.object(catalog, "TEMPLATE_SHA256", digest)):
            change.start()
            self.addCleanup(change.stop)
        self.repo = RelationRepository(self.workspace)

    def _make_template(self):
        wb = Workbook()
        basic = wb.active
        basic.title = "基本信息"
        basic["D2"] = "线路段"
        basic["J2"] = "运距"
        basic["J3"] = "人力运距"
        basic["D4"] = "示例段一"
        basic["D5"] = "示例段二"
        basic["J4"] = 7
        basic.merge_cells("J4:J15")
        basic.merge_cells("K4:K15")
        tower = wb.create_sheet("杆塔明细表")
        tower["A4"] = "示例段一"
        tower["D4"] = 15
        tower["T4"] = "=D4*2"
        dv = DataValidation(type="list", formula1="基本信息!$D$4:$D$15")
        tower.add_data_validation(dv)
        dv.add("A4:A1048576")
        wb.create_sheet("隐藏表").sheet_state = "hidden"
        wb.save(self.template)
        wb.close()

    def _pdf(self, filename, *page_lines):
        with pymupdf.open() as pdf:
            for lines in page_lines:
                page = pdf.new_page()
                for number, line in enumerate(lines):
                    page.insert_text((40, 40 + number * 16), line)
            pdf.save(self.folder / filename)

    @staticmethod
    def _source(file, role, *, page=1, last=None, segment=""):
        return {"file": file, "role": role, "segment": segment, "first_page": page,
                "last_page": last or page, "confirmed_scope": True}

    def _post(self, action, body):
        relation_routes.post_relation(self.handler, self.job, relation_routes.PREFIX + action, body)
        return self.handler.body

    def _preview(self, sources, model, **kwargs):
        revision = self.repo.state()["draft"]["revision"]
        request = {"revision": revision, "line": "Line A", "segments": ["第一段"], "sources": sources, **kwargs}
        gateway = VlmGateway(text_mock_handler=lambda _version, _system, prompt: model(json.loads(prompt)))
        with patch.object(relation_routes, "relation_gateway", return_value=gateway):
            return self._post("preview", request)

    def test_manual_relation_drives_lookup_and_fixed_template_export(self):
        state = self.repo.state()
        rules = state["draft"]["relations"]
        rules.append({"attribute": "basic.human_haul_km", "role": "运输专题", "priority": 1,
                      "intent": "Interpret hand-carry distance from the transfer point", "basis": "试点确认"})
        saved = self._post("draft", {"revision": 1, "relations": rules})
        self.assertEqual(saved["draft"]["revision"], 2)
        self.assertEqual(saved["draft"]["edited_by"], "造价员")
        self.assertEqual(self._post("publish", {"revision": 2})["release"]["published_by"], "造价员")
        self._pdf("transport.pdf", ["Line A", "Road vehicle: 10 km", "Manual transfer: 850 m"], ["Other line: 1.2 km"])
        self._pdf("towers.pdf", ["NA01  JG-21", "NA02  ZM-12", "NA02  ZM-12"])

        def model(query):
            responses = []
            for row in query["evidence"]:
                self.assertNotIn("Other line", row["text"])
                if query["role"] == "运输专题":
                    self.assertIn("hand-carry", query["intent"])
                    if "Manual transfer" in row["text"]:
                        responses.append({"evidence_id": row["id"], "quote": row["text"], "raw_value": "850", "unit": "m"})
                elif row["text"].startswith("NA"):
                    tower_no, model_name = row["text"].split()
                    responses.append({"evidence_id": row["id"], "quote": row["text"],
                                      "tower_no": tower_no, "model": model_name})
            return {"candidates": responses}

        result = self._preview([self._source("transport.pdf", "运输专题"),
                                self._source("towers.pdf", ELECTRICAL, segment="第一段")],
                               model, origin="release")
        self.assertEqual(self.handler.code, 200, result)
        self.assertEqual(result["fields"]["basic.human_haul_km"]["selected"]["value"], "0.85")
        self.assertEqual(result["fields"]["basic.vehicle_haul_km"]["status"], "not_found")
        self.assertEqual(len(result["fields"]["tower.identity"]["rows"]), 2)
        relation_routes.get_relation(self.handler, self.job, relation_routes.PREFIX + "download",
                                     {"run_id": [result["run_id"]]})
        workbook = load_workbook(BytesIO(self.handler.body))
        try:
            self.assertEqual(workbook.sheetnames, ["基本信息", "杆塔明细表", "隐藏表"])
            self.assertEqual(workbook["隐藏表"].sheet_state, "hidden")
            basic, tower = workbook["基本信息"], workbook["杆塔明细表"]
            self.assertEqual(basic["J4"].value, 0.85)
            self.assertIn("J4:J15", {str(item) for item in basic.merged_cells.ranges})
            self.assertEqual(basic["D4"].value, tower["A4"].value)
            self.assertEqual([tower["B4"].value, tower["B5"].value], ["NA01", "NA02"])
            self.assertEqual(tower["D5"].value, 1)
            self.assertEqual(tower["T4"].value, "=D4*2")
            self.assertIsNone(basic["D5"].value)
            self.assertEqual(tower.data_validations.dataValidation[0].formula1, "基本信息!$D$4:$D$15")
        finally:
            workbook.close()

    def test_forged_or_mismatched_evidence_is_rejected(self):
        self._pdf("catalog.pdf", ["Line A", "Hand haul: 850 m", "Road vehicle 10 km"])
        for alterations in ({"evidence_id": "not-in-scope"}, {"raw_value": "851"}, {"unit": "km"},
                            {"raw_value": "50", "quote": "50 m"},
                            {"raw_value": "10", "unit": "km", "quote": "Road vehicle 10 km"}):
            with self.subTest(alterations=alterations):
                def model(query):
                    row = query["evidence"][2 if alterations.get("quote") == "Road vehicle 10 km" else 1]
                    return {"candidates": [{"evidence_id": row["id"], "quote": row["text"],
                                            "raw_value": "850", "unit": "m", **alterations}]}
                field = self._preview([self._source("catalog.pdf", MATERIAL)], model)["fields"]["basic.human_haul_km"]
                self.assertEqual(field["status"], "evidence_unverified")
                self.assertFalse(field["candidates"])

    def test_fallback_requires_confirmed_missing_and_readable_primary_scope(self):
        self._pdf("design.pdf", ["Line A", "Hand haul: 0 km"])
        self._pdf("blank.pdf", [])
        body = [self._source("design.pdf", DESIGN)]
        missing = [["basic.human_haul_km", MATERIAL]]

        def model(query):
            row = query["evidence"][-1]
            return {"candidates": [{"evidence_id": row["id"], "quote": row["text"],
                                    "raw_value": "0", "unit": "km"}]} if "人力" in query["field"] else {"candidates": []}

        def field(result):
            return result["fields"]["basic.human_haul_km"]

        self.assertEqual(field(self._preview(body, model))["status"], "primary_unverified")
        self.assertEqual(field(self._preview(body, model, confirmed_missing=missing))["selected"]["value"], "0")
        result = self._preview(body + [self._source("blank.pdf", MATERIAL)], model, confirmed_missing=missing)
        self.assertEqual(field(result)["status"], "primary_unverified")
        self.assertEqual(field(result)["errors"][0]["reason"], "empty_text")

    def test_table_header_unit_must_align_with_the_value_column(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((50, 20), "Line A")
            page.insert_text((50, 40), "Manual haul (m)")
            page.insert_text((220, 40), "Vehicle haul (km)")
            page.insert_text((55, 65), "850")
            page.insert_text((230, 65), "12")
            pdf.save(self.folder / "distances.pdf")

        def model(query):
            header, values = query["evidence"][-2:]
            human = "人力" in query["field"]
            value = "850" if human else "12"
            return {"candidates": [{"evidence_id": values["id"], "quote": value, "raw_value": value,
                                    "unit": "m", "unit_evidence_id": header["id"], "unit_quote": "Manual haul (m)"}]}

        result = self._preview([self._source("distances.pdf", MATERIAL)], model)
        self.assertEqual(result["fields"]["basic.human_haul_km"]["selected"]["value"], "0.85")
        self.assertEqual(result["fields"]["basic.vehicle_haul_km"]["status"], "evidence_unverified")

    def test_cross_segment_tower_is_held_for_review(self):
        self._pdf("towers.pdf", ["NA01 JG-21"], ["NA01 JG-21"])
        sources = [self._source("towers.pdf", ELECTRICAL, page=index, segment=segment)
                   for index, segment in enumerate(["第一段", "第二段"], 1)]

        def model(query):
            row = query["evidence"][0]
            return {"candidates": [{"evidence_id": row["id"], "quote": row["text"],
                                    "tower_no": "NA01", "model": "JG-21"}]}

        field = self._preview(sources, model, segments=["第一段", "第二段"])["fields"][catalog.TOWER_FIELD]
        self.assertEqual(field["status"], "review")
        self.assertEqual(field["rows"], [])
        self.assertEqual({row["reason"] for row in field["unresolved"]}, {"cross_segment_identity"})

    def test_evidence_url_cannot_silently_switch_to_a_changed_source(self):
        self._pdf("catalog.pdf", ["Line A", "Hand haul: 850 m"])

        def model(query):
            row = query["evidence"][-1]
            return {"candidates": [{"evidence_id": row["id"], "quote": row["text"],
                                    "raw_value": "850", "unit": "m"}]} if "人力" in query["field"] else {"candidates": []}

        result = self._preview([self._source("catalog.pdf", MATERIAL)], model)
        evidence_id = result["fields"]["basic.human_haul_km"]["selected"]["evidence"]["id"]
        self.job.safe_drawing_path = lambda name: self.folder / name
        self.job.render_drawing_page = lambda *args, **kwargs: (b"source image", [10, 10])
        route = relation_routes.PREFIX + "evidence"
        query = {"run_id": [result["run_id"]], "evidence_id": [evidence_id]}
        relation_routes.get_relation(self.handler, self.job, route, query)
        self.assertEqual(self.handler.headers["content_type"], "image/png")
        (self.folder / "catalog.pdf").write_bytes(b"new revision")
        relation_routes.get_relation(self.handler, self.job, route, query)
        self.assertEqual(self.handler.code, 409)

    def test_duplicate_or_stale_revisions_are_rejected(self):
        rules = self.repo.state()["draft"]["relations"]
        with self.assertRaisesRegex(ValueError, "唯一"):
            self.repo.save(rules + [rules[0]], 1, "测试")
        self.repo.publish(1, "测试")
        self.repo.save(rules[:-1], 1, "测试")
        self.assertEqual(len(self.repo.state()["release"]["relations"]), len(rules))
        with self.assertRaises(RevisionConflict):
            self.repo.publish(1, "测试")
        self._post("draft", {"revision": 1, "relations": rules})
        self.assertEqual(self.handler.code, 409)

    def test_template_and_scope_guards(self):
        with patch.object(catalog, "TEMPLATE_SHA256", "wrong"):
            self._post("publish", {"revision": 1})
            self.assertEqual(self.handler.code, 400)
            self.assertIn("SHA-256", self.handler.body["error"])
        reply = self._preview([self._source("../unregistered.pdf", MATERIAL)], lambda _: self.fail("不得调用模型"))
        self.assertEqual(self.handler.code, 400)
        self.assertIn("已打开目录", reply["error"])
        reply = self._preview([], lambda _: self.fail("不得调用模型"), segments=[str(i) for i in range(13)])
        self.assertIn("最多容纳 12", reply["error"])

    def test_builtin_mappings_cover_meeting_sections(self):
        relation_routes.get_relation(self.handler, self.job, relation_routes.PREFIX + "config", {})
        mappings = self.handler.body["builtin_mappings"]
        self.assertEqual(mappings, BUILTIN_MAPPINGS)
        self.assertEqual(len({row["attribute"] for row in mappings}), len(mappings))
        by_key = {row["attribute"]: row for row in mappings}
        self.assertEqual([source["role"] for source in by_key[catalog.HUMAN_HAUL]["sources"]], [MATERIAL, DESIGN])
        self.assertEqual(by_key["tower.ground_length_m"]["dependencies"], ["tower.ground_model"])
        self.assertEqual(by_key["tower.monitor.component_type"]["mode"], "template_default")
        self.assertEqual(by_key["tower.monitor.component_qty"]["status"], "confirmed")
        self.assertEqual(by_key["tower.monitor.component_qty"]["mode"], "aggregate")
        self.assertEqual(by_key["foundation.detail"]["status"], "confirmed")
        self.assertEqual(by_key["basic.line_type"]["target"], "Z:AB")
        self.assertEqual(by_key["basic.source_pool"]["source_policy"], "unranked")
        self.assertEqual(by_key["tower.anchor_bolt_kg"]["source_policy"], "joint_inputs")

    def test_side_by_side_line_labels_do_not_grant_scope(self):
        self._pdf("ambiguous.pdf", ["Line A:                Line B:", "Hand haul: 850 m"])

        def model(query):
            if "人力" in query["field"]:
                self.assertNotIn("850", " ".join(row["text"] for row in query["evidence"]))
            return {"candidates": []}

        result = self._preview([self._source("ambiguous.pdf", MATERIAL)], model)
        field = result["fields"][catalog.HUMAN_HAUL]
        self.assertEqual(field["status"], "evidence_unverified")
        self.assertEqual(field["errors"][0]["reason"], "line_scope_unverified")

    def test_normal_chat_runs_published_j4_relation_with_saved_scope(self):
        from tizi.api.chat_driver import handle_tizi_chat
        from tizi.relation import workflow

        self._pdf("catalog.pdf", ["Line A:", "Manual haul: 850 m", "Foot passage: 650 m",
                                 "Line B:", "Manual haul: 9 km"])
        source = self._source("catalog.pdf", MATERIAL)
        revision = self.repo.state()["draft"]["revision"]
        self.repo.publish(revision, "造价员")
        self._post("scope", {"line": "Line A", "sources": [source]})
        self.assertEqual(self.handler.code, 200, self.handler.body)

        def model(version, system, prompt):
            query = json.loads(prompt)
            self.assertTrue(all("Line B" not in row["text"] and "9 km" not in row["text"]
                                for row in query["evidence"]))
            special = "Foot passage" in query["intent"]
            label, raw = ("Foot passage", "650") if special else ("Manual haul", "850")
            row = next(row for row in query["evidence"] if label in row["text"])
            return {"candidates": [{"evidence_id": row["id"], "quote": row["text"], "raw_value": raw, "unit": "m"}]}

        def start():
            gateway = VlmGateway(text_mock_handler=model)
            with patch.object(workflow, "relation_gateway", return_value=gateway):
                response = handle_tizi_chat(
                    self.job, "开始提资", message_cb=lambda *args, **kwargs: None, persist_cb=lambda: None,
                    sync_state_cb=lambda summary: None,
                )
            # 开始提资必须照常启动九表流程，关系取数不得替代它。
            self.assertEqual(response["intent"], "start_harness", response)
            self.job.run_harness_graph.assert_called()
            return workflow.latest_j4(self.job, workflow.active_scope(self.job))

        initial = start()
        initial_value = initial["fields"][catalog.HUMAN_HAUL]["selected"]
        self.assertEqual(initial_value["value"], "0.85")
        self.assertEqual(initial_value["line_evidence"]["quote"], "Line A:")
        self.assertEqual(initial["scope_confirmed_by"], "造价员")
        rules = self.repo.state()["draft"]["relations"]
        for rule in rules:
            if rule["attribute"] == catalog.HUMAN_HAUL and rule["role"] == MATERIAL:
                rule.update(intent="本工程按 Foot passage 取人力运距", evidence_labels=["Foot passage"])
        self.repo.save(rules, revision, "造价员")
        self.assertEqual(start()["relation_revision"], revision)
        self.repo.publish(revision + 1, "造价员")
        updated = start()
        self.assertEqual(updated["relation_revision"], revision + 1)
        self.assertEqual(set(updated["fields"]) & set(catalog.HAUL_CELLS), set(updated["fields"]) - {catalog.TOWER_FIELD})
        self.assertEqual(updated["fields"][catalog.HUMAN_HAUL]["selected"]["value"], "0.65")
        path = self.workspace.resolve_safe(f"11_exports/relations/{updated['run_id']}.xlsx")
        workbook = load_workbook(path, read_only=True)
        try:
            self.assertEqual(workbook["基本信息"]["J4"].value, 0.65)
        finally:
            workbook.close()
        # 主流程完成后，关系结果并入《基本信息》，与原抽取值冲突时标冲突交人工裁决。
        rows = [{"out": {"人力运距（km）": 1.2}, "prov": {}}]
        self.job.pipe = SimpleNamespace(store=SimpleNamespace(get_sheet=lambda name: {"rows": rows},
                                                              sheet_summaries=lambda: []),
                                        recompute_workbook_checks=lambda: None)
        self.job.summary_state = lambda: {}
        self.job.get_review_queue = lambda: {}
        self.job.run_harness_graph.reset_mock()
        messages = []
        gateway = VlmGateway(text_mock_handler=model)
        with patch.object(workflow, "relation_gateway", return_value=gateway):
            handle_tizi_chat(self.job, "开始提资", message_cb=lambda text, *args, **kwargs: messages.append(text),
                             persist_cb=lambda: None, sync_state_cb=lambda summary: None)
        self.job.run_harness_graph.call_args.kwargs["on_complete"]({}, "")
        self.assertEqual(rows[0]["out"]["人力运距（km）"], 0.65)
        self.assertEqual(rows[0]["prov"]["人力运距（km）"]["status"], "conflict")
        self.assertTrue(any("复核《基本信息》运距" in text for text in messages))

    def test_auto_scope_finds_files_and_pages_by_role_without_manual_pages(self):
        from tizi.relation import workflow

        self._pdf("综合部分-线路设备材料清册.pdf", ["封面"], ["Line A:", "Manual haul: 850 m"], ["无关内容"])
        self._pdf("其他.pdf", ["Line A:", "Manual haul: 1 km"])
        self.repo.publish(self.repo.state()["draft"]["revision"], "造价员")
        self._post("scope", {"line": "Line A", "auto_sources": True})
        self.assertEqual(self.handler.code, 200, self.handler.body)
        scope = self.handler.body["j4_scope"]
        self.assertTrue(scope["auto"])
        sources = [(item["file"], item["role"], item["first_page"], item["last_page"]) for item in scope["sources"]]
        self.assertEqual(sources, [("综合部分-线路设备材料清册.pdf", MATERIAL, 2, 2)])
        self.assertTrue(any(DESIGN in note for note in scope["auto_notes"]))

        def model(version, system, prompt):
            query = json.loads(prompt)
            row = next(row for row in query["evidence"] if "Manual haul" in row["text"])
            return {"candidates": [{"evidence_id": row["id"], "quote": row["text"], "raw_value": "850", "unit": "m"}]}

        with patch.object(workflow, "relation_gateway", return_value=VlmGateway(text_mock_handler=model)):
            result = workflow.start_j4(self.job, workflow.active_scope(self.job))
        self.assertEqual(result["fields"][catalog.HUMAN_HAUL]["selected"]["value"], "0.85")

    def test_real_fixed_template_structure_round_trip_when_available(self):
        import os
        real = Path(os.environ.get("TIZI_LINE_TEMPLATE") or
                    Path(__file__).resolve().parents[3] / catalog.TEMPLATE_NAME)
        if not real.is_file():
            self.skipTest("缺少正式固定母版")
        from tizi.relation.engine import _draft_workbook
        with patch.dict("os.environ", {"TIZI_FIXED_TEMPLATE_PATH": str(real)}), patch.object(
            catalog, "TEMPLATE_SHA256", "e997c9b23fb315040eebfa455d4a6de4e7d44938b61798760c936708f029bddf",
        ):
            source = catalog.open_template()
            draft = load_workbook(BytesIO(_draft_workbook({"segments": ["试点段"], "fields": {}})))
        try:
            self.assertEqual(source.sheetnames, draft.sheetnames)
            for original, generated in zip(source, draft):
                self.assertEqual(original.sheet_state, generated.sheet_state)
                self.assertEqual(original.merged_cells.ranges, generated.merged_cells.ranges)
                source_rules = [(str(rule.sqref), rule.formula1, rule.formula2)
                                for rule in original.data_validations.dataValidation]
                draft_rules = [(str(rule.sqref), rule.formula1, rule.formula2)
                               for rule in generated.data_validations.dataValidation]
                self.assertEqual(source_rules, draft_rules)
            self.assertEqual(draft["基本信息"]["D4"].value, "试点段")
            self.assertIsNone(draft["基本信息"]["J4"].value)
            self.assertIsNone(draft["基本信息"]["A4"].value)
            self.assertIsNone(draft["基本信息"]["M4"].value)
            self.assertIsNone(draft["杆塔明细表"]["D4"].value)
            self.assertIsNone(draft["串型汇总表"]["D4"].value)
            self.assertIsNone(draft["基础明细表"]["B4"].value)
            self.assertEqual(source["结构设备材料表"]["B4"].value, draft["结构设备材料表"]["B4"].value)
        finally:
            source.close()
            draft.close()
