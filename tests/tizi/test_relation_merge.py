"""关系取数并入主流程《基本信息》，以及运距语义的双向校验。"""
from types import SimpleNamespace
import unittest

from tizi.relation.catalog import HUMAN_HAUL, TOWER_FIELD, VEHICLE_HAUL
from tizi.relation.engine import _haul_evidence
from tizi.relation.merge import merge_haul_into_store, reconcile_towers


def _selected(value, role="线路设备材料清册"):
    return {"value": str(value), "role": role, "quote": f"人力运距 {value} km",
            "evidence": {"file": "a.pdf", "page": 3, "bbox": [1, 2, 3, 4], "id": "e1", "text": "x"}}


def _store(**legacy):
    rows = [{"out": dict(legacy), "prov": {}}]
    return SimpleNamespace(get_sheet=lambda name: {"rows": rows}), rows


def _result(**fields):
    return {"fields": fields}


class MergeTests(unittest.TestCase):
    def test_fills_empty_cell_as_pending_with_evidence(self):
        store, rows = _store()
        report = merge_haul_into_store(store, _result(**{
            HUMAN_HAUL: {"status": "candidate", "selected": _selected(0.85)}}))
        self.assertEqual(rows[0]["out"]["人力运距（km）"], 0.85)
        prov = rows[0]["prov"]["人力运距（km）"]
        self.assertEqual(prov["status"], "pending")
        self.assertEqual(prov["evidences"][0]["page"], 3)
        self.assertEqual(report[HUMAN_HAUL]["status"], "filled")

    def test_agreement_keeps_value_and_adds_second_evidence(self):
        store, rows = _store(**{"人力运距（km）": 0.85})
        report = merge_haul_into_store(store, _result(**{
            HUMAN_HAUL: {"status": "candidate", "selected": _selected(0.85)}}))
        self.assertEqual(report[HUMAN_HAUL]["status"], "agree")
        self.assertEqual(len(rows[0]["prov"]["人力运距（km）"]["evidences"]), 1)

    def test_disagreement_becomes_conflict_for_human_choice(self):
        store, rows = _store(**{"人力运距（km）": 1.2})
        report = merge_haul_into_store(store, _result(**{
            HUMAN_HAUL: {"status": "candidate", "selected": _selected(0.85)}}))
        prov = rows[0]["prov"]["人力运距（km）"]
        self.assertEqual(report[HUMAN_HAUL]["status"], "conflict")
        self.assertEqual(prov["status"], "conflict")
        self.assertEqual({c["value"] for c in prov["conflict_candidates"]}, {0.85, 1.2})

    def test_unverified_relation_never_touches_existing_value(self):
        store, rows = _store(**{"人力运距（km）": 1.2})
        report = merge_haul_into_store(store, _result(**{
            HUMAN_HAUL: {"status": "evidence_unverified", "candidates": []}}))
        self.assertEqual(rows[0]["out"]["人力运距（km）"], 1.2)
        self.assertEqual(report[HUMAN_HAUL]["changed"], 0)

    def test_empty_basic_sheet_reports_no_basic_rows(self):
        store = SimpleNamespace(get_sheet=lambda name: {"rows": []})
        report = merge_haul_into_store(store, _result(**{
            HUMAN_HAUL: {"status": "candidate", "selected": _selected(0.85)}}))
        self.assertEqual(report[HUMAN_HAUL]["status"], "no_basic_rows")
        self.assertEqual(report[HUMAN_HAUL]["changed"], 0)


class TowerReconcileTests(unittest.TestCase):
    @staticmethod
    def _hit(number, model):
        return {"tower_no": number, "model": model, "quote": f"{number} {model}", "segment": "第一段",
                "evidence": {"file": "t.pdf", "page": 1, "bbox": [0, 0, 1, 1], "id": "e"}}

    def test_reports_matches_conflicts_and_one_sided_towers(self):
        rows = [{"out": {"杆塔号": no, "杆塔型号": model}, "prov": {}}
                for no, model in (("N1", "JG1"), ("N2", "ZM1"), ("N4", "ZM2"))]
        store = SimpleNamespace(get_sheet=lambda name: {"rows": rows})
        result = _result(**{TOWER_FIELD: {"rows": [self._hit("N1", "JG1"), self._hit("n2", "ZM9"),
                                                   self._hit("N3", "ZM1")], "unresolved": [{}]}})
        report = reconcile_towers(store, result)
        self.assertEqual(report["matched"], 1)
        self.assertEqual(report["model_conflict"], ["n2"])
        self.assertEqual(report["only_relation"], ["N3"])
        self.assertEqual(report["only_main"], ["N4"])
        self.assertEqual(report["unresolved"], 1)
        self.assertEqual(rows[1]["prov"]["杆塔型号"]["status"], "conflict")
        self.assertEqual(rows[1]["out"]["杆塔型号"], "ZM1")  # 主流程取值不被静默覆盖
        self.assertEqual(rows[0]["prov"], {})

    def test_no_relation_rows_means_no_report(self):
        store = SimpleNamespace(get_sheet=lambda name: {"rows": []})
        self.assertIsNone(reconcile_towers(store, _result(**{TOWER_FIELD: {"status": "not_found"}})))


class HaulSemanticTests(unittest.TestCase):
    @staticmethod
    def _hit(quote):
        node = {"id": "r1", "text": quote, "page": 1}
        return {"quote": quote, "evidence": node}

    def _check(self, attribute, quote):
        anchor = {"id": "r1", "text": "Line A", "page": 1}
        return _haul_evidence(self._hit(quote), {}, {"r1": anchor}, attribute)

    def test_vehicle_haul_rejects_hand_carry_number(self):
        self.assertIsNone(self._check(VEHICLE_HAUL, "人力运距 850 m"))
        self.assertIsNotNone(self._check(VEHICLE_HAUL, "汽车运距 10 km"))

    def test_human_haul_still_rejects_vehicle_number(self):
        self.assertIsNone(self._check(HUMAN_HAUL, "汽车运距 10 km"))
        self.assertIsNotNone(self._check(HUMAN_HAUL, "人力运距 850 m"))


if __name__ == "__main__":
    unittest.main()
