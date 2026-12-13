"""Regression coverage for reviewed exports, quantities and source changes."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl

from tizi.extractors.foundation import recalc_foundation_links
from tizi.harness.store import evaluate_export_gate
from tizi.job import TiziError, TiziJob
from tizi.nodes.n4_validate import _record_aggregate_checks
from tizi.provenance import make_evidence, make_prov
from tizi.store import ProjectTiziStore
from tizi.tools.excel_export import DRAFT_FILE, FORMAL_FILES, tizi_excel_export


WEIGHT = "杆塔.全重(t)"
CONC = "基础.砼量(m³)"
TOTAL = "基础总砼量(参考m³)"
GROUND = "接地装置.常规接地镀锌接地材料重量（t）"


def tower(tower_id, value=3.0, file="结构图.pdf"):
    return {
        "out": {"杆塔号": tower_id, "线路段名称": "段一", "杆塔类型": "钢管杆", WEIGHT: value},
        "prov": {WEIGHT: make_prov("vlm_visual_read", status="vlm_pending",
                                  machine_value=value, evidences=[make_evidence("图纸", file, page=1)])},
    }


class DeliveryQualityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "source").mkdir()
        self.job = TiziJob(root / "job")
        self.job.open_folder(str(root / "source"))
        self.job.pipe.checks = [{"ok": True}]
        self.store = self.job.pipe.store
        self.store.set_sheet("杆塔明细表", [tower("A01")])

    def test_only_approved_snapshot_can_publish_formal_files(self):
        with self.assertRaises(TiziError):
            self.job.export_files(mode="formal", approve=True)
        with self.assertRaises(TiziError):
            self.job.safe_export_path(FORMAL_FILES[0])

        self.job.status = "paused_hitl"
        draft = self.job.resume_hitl(allow_draft_skip=True)
        self.assertTrue(draft["draft"])
        self.assertEqual(self.job.status, "paused_hitl")
        with self.assertRaises(TiziError):
            self.job.safe_export_path(FORMAL_FILES[0])
        wb = openpyxl.load_workbook(self.job.safe_export_path(DRAFT_FILE))
        try:
            self.assertEqual(wb.active.title, "草稿说明")
            self.assertIn("待复核", wb.active["A1"].value)
        finally:
            wb.close()

        self.store.edit_cell("杆塔明细表", 0, WEIGHT, action="confirm")
        self.job.status = "ready"
        self.job.export_files(mode="formal", approve=True)
        std_path = self.job.safe_export_path(FORMAL_FILES[0])
        audit_path = self.job.safe_export_path(FORMAL_FILES[1])
        self.assertEqual(std_path.parent, audit_path.parent)
        for path, expected_sheets in ((std_path, 13), (audit_path, 16)):
            wb = openpyxl.load_workbook(path)
            try:
                self.assertEqual(len(wb.sheetnames), expected_sheets)
            finally:
                wb.close()
        self.store.edit_cell("杆塔明细表", 0, WEIGHT, value=4)
        with self.assertRaises(TiziError):
            self.job.safe_export_path(FORMAL_FILES[0])
        self.assertTrue(std_path.is_file())

    def test_partial_export_is_not_published(self):
        self.store.edit_cell("杆塔明细表", 0, WEIGHT, action="confirm")
        with patch("tizi.tools.excel_export.template_writer.export_workbook_pair", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                tizi_excel_export(workspace=self.job.workspace, store=self.store, checks=[], approved=True)
        self.assertIsNone(self.job.workspace.read_json("11_exports/formal.json"))

    def test_approval_follows_entity_and_original_evidence(self):
        self.store.edit_cell("杆塔明细表", 0, WEIGHT, action="confirm")
        self.store.set_sheet("杆塔明细表", [tower("A00"), tower("A01")])
        gate = evaluate_export_gate(self.store, human_decisions=[
            {"sheet": "杆塔明细表", "row_idx": 0, "col_key": WEIGHT, "action": "confirm"},
        ])
        self.assertEqual([x.entity_id for x in gate.p1_unconfirmed], ["A00"])
        self.store.set_sheet("杆塔明细表", [tower("A01", file="新图.pdf")])
        self.assertEqual(evaluate_export_gate(self.store).p1_unconfirmed[0].entity_id, "A01")

    def test_reverting_model_confirmation_restores_review_requirement(self):
        self.store.edit_cell("杆塔明细表", 0, WEIGHT, action="confirm")
        self.assertTrue(evaluate_export_gate(self.store).allowed)
        self.store.revert_cell("杆塔明细表", 0, WEIGHT)
        self.assertFalse(evaluate_export_gate(self.store).allowed)

    def test_concrete_partial_complete_and_removed(self):
        self.store.set_sheet("杆塔明细表", [{"out": {"杆塔号": "A01", "杆塔类型": "角钢塔"}}])
        legs = {f"基础型号.{leg}腿": leg for leg in "ABCD"}
        self.store.set_sheet("基础明细表", [{"out": {"杆塔号": "A01", **legs}}])
        lib = [{"out": {"基础型号": leg, CONC: 10}} for leg in "ABCD"]
        for records, quantity, pending, expected_allowed, expected_kind in (
            (lib[:3], None, ["D"], False, "incomplete"),
            (lib, 40, [], True, "missing_baseline"),
            ([], None, list("ABCD"), True, "skipped_manual_lib"),
        ):
            with self.subTest(records=len(records)):
                self.store.set_sheet("基础库", records)
                recalc_foundation_links(self.store)
                row = self.store.get_sheet("基础明细表")["rows"][0]
                self.assertEqual(row["out"][TOTAL], quantity)
                self.assertEqual(row["prov"][TOTAL]["missing_legs"], pending)
                checks = self.job.pipe.recompute_workbook_checks()
                check = next(c for c in checks if c["code"] == "CHK-08")
                self.assertEqual(check["coverage"], 0 if pending else 1)
                self.assertEqual(check["kind"], expected_kind)
                self.assertEqual(evaluate_export_gate(self.store, checks=checks).allowed, expected_allowed)

        self.store.set_sheet("杆塔明细表", [{"out": {"杆塔号": "A01", "杆塔类型": "钢管杆"}}])
        self.store.set_sheet("基础明细表", [{"out": {"杆塔号": "A01", "基础型号.C腿": "C"}}])
        self.store.set_sheet("基础库", lib)
        recalc_foundation_links(self.store)
        self.assertEqual(self.store.get_sheet("基础明细表")["rows"][0]["out"][TOTAL], 10)

    def test_source_required_for_totals(self):
        self.store.set_sheet("基本信息", [{"out": {"线路亘长（km）": 5}}],
                             meta={"sum_length_km": 5})
        row = self.store.get_sheet("杆塔明细表")["rows"][0]
        row["out"][GROUND] = 10
        checks = {x["code"]: x for x in self.job.pipe.recompute_workbook_checks()}
        for code in ("CHK-02", "CHK-05"):
            self.assertIsNone(checks[code]["expect"])
            self.assertFalse(checks[code]["ok"])
            self.assertEqual(checks[code]["kind"], "missing_baseline")

        self.job.pipe.rule_cfg["crosschecks"].append({
            "name": "接地装置镀锌材料总重", "expect": 12, "source": "材料清册第 3 页",
        })
        checks = {x["code"]: x for x in self.job.pipe.recompute_workbook_checks()}
        self.assertEqual(checks["CHK-05"]["diff"], -2)
        self.assertFalse(checks["CHK-05"]["ok"])
        self.assertEqual(checks["CHK-05"]["baseline_source"], "材料清册第 3 页")

    def test_aggregate_corroboration_is_limited_to_inputs(self):
        other = "杆塔.全高（m）"
        row = self.store.get_sheet("杆塔明细表")["rows"][0]
        row["prov"][other] = make_prov("vlm_visual_read", status="vlm_pending", machine_value=4)
        checks = [{"code": "CHK-04", "ok": True, "participants": [
            {"sheet": "杆塔明细表", "row_idx": 0, "col_key": WEIGHT},
        ]}]
        self.assertEqual(_record_aggregate_checks(self.store, checks), 1)
        self.assertEqual(row["prov"][WEIGHT]["aggregate_checks"], ["CHK-04"])
        self.assertEqual(row["prov"][WEIGHT]["status"], "vlm_pending")
        self.assertNotIn("aggregate_checks", row["prov"][other])
