"""每基地脚螺栓重（tower.anchor_bolt_kg）多输入关系计算与回填测试。"""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tizi.provenance import make_evidence, make_prov
from tizi.relation.anchor_bolt import (
    ANCHOR_BOLT_COL,
    TOWER_SHEET,
    apply_anchor_bolt_relation,
    compute_anchor_bolt_groups,
    extract_circuit_codes,
)


def _tower(no: str, seg: str, kind: str = "角钢塔", existing=None, manual=False):
    prov = {}
    if manual:
        prov[ANCHOR_BOLT_COL] = make_prov("manual", status="confirmed", machine_value=existing)
    elif existing is not None:
        prov[ANCHOR_BOLT_COL] = make_prov("extract", status="confirmed", machine_value=existing)
    return {
        "out": {"线路段名称": seg, "杆塔号": no, "杆塔型号": "JG-1", "杆塔类型": kind, ANCHOR_BOLT_COL: existing},
        "prov": prov,
    }


def _bolt_item(qty, unit="吨", *, title="220kV 线路工程（A 回）结构材料表", sub_part_raw="（二）基础部分", page=38, remark=""):
    return {
        "name": "地脚螺栓",
        "spec": "5.6级/8.8级",
        "qty": qty,
        "unit": unit,
        "section_title": title,
        "sub_part_raw": sub_part_raw,
        "segment": "A回",
        "remark": remark,
        "page": page,
        "bbox": [10.0, 20.0, 200.0, 40.0],
        "ev": make_evidence("材料清册", "materials.pdf", page=page, bbox=[10, 20, 200, 40], raw_text=f"地脚螺栓 {qty}{unit}"),
    }


class AnchorBoltRelationTests(unittest.TestCase):
    def test_extract_circuit_codes(self):
        self.assertEqual(extract_circuit_codes("变～变220kV 线路工程（A 回）结构材料表"), ("A",))
        self.assertEqual(extract_circuit_codes("变Ⅲ回220kV线路“π”接入变220kV线路工程（B、C 回）结构材料表"), ("B", "C"))
        self.assertEqual(extract_circuit_codes("110kV 线路工程（E、F回）结构材料表"), ("E", "F"))
        self.assertEqual(extract_circuit_codes("单回路结构材料表"), ())

    def test_multi_circuit_angle_and_pole_backfill_and_rounding_audit(self):
        towers = [
            _tower("NA1", "A回（220kV线路段）", "角钢塔"),
            _tower("NA2", "A回（220kV线路段）", "钢管杆"),
            _tower("NB1", "B回（220kV线路段）", "角钢塔"),
            _tower("NC1", "C回（220kV线路段）", "角钢塔"),
            _tower("NC2", "C回（220kV线路段）", "角钢塔"),
        ]
        items = [
            _bolt_item(8.0, "吨", title="220kV 线路工程（A 回）结构材料表", sub_part_raw="（二）基础部分（角钢塔部分）", page=38),
            # 模拟设计院备注列笔误写“角钢塔”，但原始小节标题明确为“钢管杆部分”
            _bolt_item(2.0, "吨", title="220kV 线路工程（A 回）结构材料表", sub_part_raw="（三）基础部分（钢管杆部分）", page=39, remark="角钢塔"),
            _bolt_item(100, "kg", title="220kV 线路工程（B、C 回）结构材料表", sub_part_raw="（二）基础部分", page=41),
        ]
        store = SimpleNamespace(get_sheet=lambda name: {"rows": towers} if name == TOWER_SHEET else {"rows": []})
        report = apply_anchor_bolt_relation(store, items)

        self.assertEqual(report["filled"], 5)
        self.assertEqual(report["pending"], 0)
        # Q09 分塔类均摊：A回角钢塔 8.0t ÷ 1 = 8000.00 kg；钢管杆 2.0t ÷ 1 = 2000.00 kg
        self.assertEqual(towers[0]["out"][ANCHOR_BOLT_COL], 8000.0)
        self.assertEqual(towers[1]["out"][ANCHOR_BOLT_COL], 2000.0)
        self.assertEqual(len(towers[0]["prov"][ANCHOR_BOLT_COL]["evidences"]), 1)
        self.assertEqual(towers[0]["prov"][ANCHOR_BOLT_COL]["status"], "confirmed")

        # B、C回：100 kg ÷ 3 = 33.33 kg（方案 3.4 节尾差示例：回算 99.99 kg，尾差 -0.01 kg）
        for idx in (2, 3, 4):
            self.assertEqual(towers[idx]["out"][ANCHOR_BOLT_COL], 33.33)
        bc_group = next(g for g in report["groups"] if g["scope_label"] == "B、C回")
        self.assertEqual(bc_group["recomputed_kg"], 99.99)
        self.assertEqual(bc_group["rounding_diff_kg"], -0.01)
        self.assertIn("-0.01 kg", bc_group["formula_trace"])

    def test_partial_angle_only_pauses_when_poles_exist(self):
        towers = [
            _tower("NA1", "A回（220kV线路段）", "角钢塔"),
            _tower("NA2", "A回（220kV线路段）", "钢管杆"),
        ]
        items = [
            _bolt_item(8.0, "吨", title="220kV 线路工程（A 回）结构材料表", sub_part_raw="（二）基础部分（角钢塔部分）"),
        ]
        store = SimpleNamespace(get_sheet=lambda name: {"rows": towers})
        report = apply_anchor_bolt_relation(store, items)

        self.assertEqual(report["filled"], 0)
        self.assertEqual(report["pending"], 2)
        self.assertIsNone(towers[0]["out"][ANCHOR_BOLT_COL])
        self.assertEqual(towers[0]["prov"][ANCHOR_BOLT_COL]["status"], "pending")
        self.assertIn("钢管杆", towers[0]["prov"][ANCHOR_BOLT_COL]["note"])

    def test_duplicate_tower_number_pauses_calculation(self):
        towers = [
            _tower("NA1", "A回（220kV线路段）"),
            _tower("NA1", "A回（220kV线路段）"),
        ]
        items = [_bolt_item(1.0, "吨")]
        store = SimpleNamespace(get_sheet=lambda name: {"rows": towers})
        report = apply_anchor_bolt_relation(store, items)

        self.assertEqual(report["filled"], 0)
        self.assertEqual(report["pending"], 2)
        self.assertIsNone(towers[0]["out"][ANCHOR_BOLT_COL])
        self.assertEqual(report["groups"][0]["status"], "pending_duplicate_tower")

    def test_unsupported_unit_and_overlapping_circuits_are_skipped(self):
        towers = [_tower("NA1", "A回"), _tower("NB1", "B回")]
        calc = compute_anchor_bolt_groups(
            [
                _bolt_item(10, "套", title="220kV（A 回）结构材料表"),
                _bolt_item(1.0, "吨", title="220kV（A 回）结构材料表"),
                _bolt_item(2.0, "吨", title="220kV（A、B 回）结构材料表"),
            ],
            towers,
        )
        reasons = {s["reason"] for s in calc["skipped"]}
        self.assertIn("unsupported_unit", reasons)
        self.assertIn("scope_overlap", reasons)
        self.assertEqual(calc["groups"], [])

    def test_single_line_without_circuit_code_computes_full_line(self):
        towers = [_tower("N1", "主干段"), _tower("N2", "主干段")]
        items = [_bolt_item(1.2, "t", title="110kV某线路结构材料表", sub_part_raw="（二）基础部分")]
        store = SimpleNamespace(get_sheet=lambda name: {"rows": towers})
        report = apply_anchor_bolt_relation(store, items)
        self.assertEqual(report["filled"], 2)
        self.assertEqual(towers[0]["out"][ANCHOR_BOLT_COL], 600.0)

    def test_preserves_manual_edit_and_marks_conflict_on_existing_mismatch(self):
        towers = [
            _tower("NA1", "A回", existing=777.0, manual=True),
            _tower("NA2", "A回", existing=500.0, manual=False),
        ]
        items = [_bolt_item(1.2, "吨")]
        store = SimpleNamespace(get_sheet=lambda name: {"rows": towers})
        report = apply_anchor_bolt_relation(store, items)

        self.assertEqual(report["preserved_manual"], 1)
        self.assertEqual(report["conflicts"], 1)
        self.assertEqual(towers[0]["out"][ANCHOR_BOLT_COL], 777.0)
        self.assertEqual(towers[1]["out"][ANCHOR_BOLT_COL], 600.0)
        self.assertEqual(towers[1]["prov"][ANCHOR_BOLT_COL]["status"], "conflict")
        self.assertEqual({c["value"] for c in towers[1]["prov"][ANCHOR_BOLT_COL]["conflict_candidates"]}, {600.0, 500.0})


if __name__ == "__main__":
    unittest.main()
