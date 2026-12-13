"""扫描图纸只补证据，不把耗钢参考写成单基全重。"""

import json
from unittest.mock import Mock

import pytest

from tizi.extractors.tower_scan import parse_grid
from tizi.mcp import get_mcp_bridge
from tizi.relation.tower_relations import (
    COL_MODEL,
    COL_WEIGHT,
    apply_tower_overview_relation,
)


def grid(pole=False):
    rows = (
        [["呼高（m）", "27", "30"], ["塔重（kg）", "26044.7", "29738.2"]]
        if pole
        else [
            ["铁塔型号", "V32E1Y7J2"],
            ["呼称高 H（m）", "21-42m"],
            ["铁塔耗钢（t）", "10-19"],
        ]
    )
    return {
        "kind": "pole" if pole else "overview",
        "document": "a.pdf",
        "page": 2,
        "model": "2E1Y7-GFJ1",
        "rows": [
            [
                {"text": text, "bbox": [x * 10, y * 10, x * 10 + 9, y * 10 + 9]}
                for x, text in enumerate(row)
            ]
            for y, row in enumerate(rows)
        ],
    }


def models(pole=False):
    reply = get_mcp_bridge().call_tool(
        "mcp__powercosting_domain__tower_weight_lookup",
        {"target": {"mode": "drawing_grid"}, "rows": [grid(pole)]},
        offline_mode=True,
    )
    assert reply.ok
    (rec,) = reply.data["candidates"]
    rec.update(skill_id="power-tower-weight", discrete_weights=dict(rec.pop("points")))
    if pole:
        rec["by_height"] = {27: {}, 30: {}}
    return json.loads(json.dumps({rec["model"]: rec}))


@pytest.mark.parametrize(
    "bad", ["unit", "position", "low", "duplicate", "unknown", "shape"]
)
def test_invalid_grid(bad):
    block = grid(True)
    rows = block["rows"]
    if bad == "unit":
        rows[1][0]["text"] = "塔重(t)"
    elif bad == "position":
        rows[1][2]["bbox"][2] += 5
    elif bad == "low":
        rows[1][1]["text"] = "280.9"
    elif bad == "duplicate":
        rows[0][2]["text"] = "27"
    elif bad == "unknown":
        block["kind"] = "other"
    else:
        block["rows"] = 12
    assert not parse_grid(block)


def test_row_height_and_provenance():
    store = Mock()
    rows = [
        {
            "out": {"杆塔号": "N1", COL_MODEL: model},
            "call_height": h,
            "prov": {COL_WEIGHT: prov},
        }
        for model, h, prov in [
            ("2E1Y7-GFJ1", 30, {}),
            ("2E1Y7-GFJ1", 28, {}),
            ("2E1Y7-GFJ1", None, {}),
            ("V3-2E1Y7-J2", 27, {}),
            ("2E1Y7-J2", 27, {}),
            ("V3-2E1Y7-J2", 27, {"method": "manual"}),
            ("V3-2E1Y7-J2", 27, {"status": "confirmed"}),
            ("V3-2E1Y7-J2", 27, {"status": "conflict"}),
            ("V3-2E1Y7-J2", 27, {}),
        ]
    ]
    rows[-1]["out"][COL_WEIGHT] = 15
    store.get_sheet.return_value = {"rows": rows}
    overview, steel = {"models": models()}, models(True)
    for _ in range(2):
        report = apply_tower_overview_relation(store, overview, steel, {"N1": 27})
        assert report["weight_scan"] == {
            "discrete": 1,
            "blocked": 1,
            "no_height": 1,
            "range": 1,
            "missing": 1,
        }
    prov = [row["prov"][COL_WEIGHT] for row in rows]
    assert prov[0]["drawing_review"]["weight_t"] == 29.7382
    (ev,) = prov[0]["evidences"]
    assert ev["bbox"] == [20, 10, 29, 19]
    assert "29738.2" in ev["raw_text"]
    assert prov[3]["drawing_review"]["range_t"] == [10, 19]
    assert all("drawing_review" not in p for p in prov[5:])
    assert all(row["out"].get(COL_WEIGHT) is None for row in rows[:-1])
    assert rows[-1]["out"][COL_WEIGHT] == 15


def test_visual_weight_cannot_spread_between_heights():
    from tizi.nodes.n6_visual_revisit import _tower_weight_patch
    from tizi.skills.professional import review_project

    store = Mock()
    rows = [
        {
            "out": {COL_MODEL: "2E1Y7-GFJ1", COL_WEIGHT: weight},
            "call_height": h,
            "prov": {COL_WEIGHT: {}},
        }
        for h, weight in [(30, 26.0447), (27, 26.0447), (30, None), (27, None)]
    ]
    store.get_sheet.side_effect = lambda name: {
        "rows": rows if name == "杆塔明细表" else []
    }
    report = apply_tower_overview_relation(store, {}, models(True))
    assert report["weight_scan"] == {"mismatch": 1, "agree": 1, "discrete": 2}
    assert rows[0]["out"][COL_WEIGHT] == 26.0447
    audit = review_project(store, [], [], get_mcp_bridge())
    assert any(
        f.get("drawing_review", {}).get("status") == "mismatch"
        for f in audit["findings"]
    )
    prov = {"status": "vlm_verified", "conf": 0.99, "evidences": []}
    assert _tower_weight_patch(rows[2], 26.0447, prov, by_model=True)[0] is None
    patch, _ = _tower_weight_patch(rows[3], 26.0447, prov, by_model=True)
    assert patch["status"] == "vlm_pending" and patch["conf"] <= 0.78
    assert patch["evidences"][0]["bbox"] == [10, 10, 19, 19]
    assert prov["evidences"] == []
    assert _tower_weight_patch({}, 26.0447, prov, by_model=True)[0] is None
    assert _tower_weight_patch({}, 26.0447, prov, by_model=False)[0] is prov
    rows[3]["call_height"] = 30
    assert _tower_weight_patch(rows[3], 26.0447, prov, by_model=True)[0] is None


def test_single_height_requires_two_labels_and_total_unit():
    boxes = [
        [614, 106, 662, 126],
        [616, 132, 651, 149],
        [319, 1104, 368, 1129],
        [1270, 332, 1420, 354],
        [1500, 332, 1600, 354],
        [1420, 332, 1500, 354],
    ]
    texts = ["呼高(m)", "24.0", "24m", "总重合计：", "kg", "28404.9"]
    block = {
        "kind": "single_pole",
        "model": "2E1Y7-GJD",
        "document": "pole.pdf",
        "page": 2,
        "cells": [{"text": v, "bbox": b} for v, b in zip(texts, boxes)],
    }
    assert parse_grid(block)[0]["points"] == [(24, 28.4049)]
    for i, invalid in enumerate(["全高(m)", "?", "27m", "小计", "t", "280.9"]):
        block["cells"][i]["text"] = invalid
        assert parse_grid(block) == []
        block["cells"][i]["text"] = texts[i]
    block["cells"][-1]["bbox"] = [0, 1, 10, 11]
    assert parse_grid(block) == []


def test_visual_dispatch_rejects_wrong_height(monkeypatch):
    from tizi.nodes import n6_visual_revisit as node

    ctx = Mock()
    rows = [{"out": {COL_MODEL: "2E1Y7-GFJ1"}, "call_height": h} for h in (30, 27)]
    ctx.ensure_store.return_value.get_sheet.return_value = {"rows": rows}
    apply_tower_overview_relation(ctx.ensure_store(), {}, models(True))
    ctx.registry.invoke.side_effect = [
        Mock(
            ok=True,
            data={
                "proposals": [
                    {
                        "field_name": COL_WEIGHT,
                        "raw_quote": "26044.7 kg",
                        "raw_value": 26044.7,
                    },
                    {
                        "field_name": COL_WEIGHT,
                        "raw_quote": "29738.2 kg",
                        "raw_value": 29738.2,
                    },
                ]
            },
        ),
        Mock(ok=True, data={"applied_count": 2}),
    ]
    monkeypatch.setattr(node, "VisualPageEvidence", Mock())
    monkeypatch.setattr(
        node,
        "_visual_cell",
        lambda *a: (
            a[3]["raw_value"] / 1000,
            {
                "status": "vlm_verified",
                "conf": 0.92,
                "evidences": [],
                "dual_source_evidence": [],
                "diff_reason": "",
            },
        ),
    )
    result = node.make_n6_visual_revisit(ctx)(
        {"sheet": "杆塔明细表", "target_rows": [0, 1], "model_code": "2E1Y7-GFJ1"}
    )
    decisions = result["revisit_results"][0]["decisions"]
    assert [d["skipped"] for d in decisions] == [True, False, False]
    patch, second = ctx.registry.invoke.call_args.kwargs["patches"]
    assert patch["row_idx"] == 1 and patch["prov"]["status"] == "vlm_pending"
    assert second["row_idx"] == 0 and second["value"] == pytest.approx(29.7382)
