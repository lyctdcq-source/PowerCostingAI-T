"""扫描互证与分项溯源的离线回归样本。"""
from types import SimpleNamespace
from unittest.mock import Mock


from tizi.extractors import electrical_tower, foundation
from tizi.harness.store import ProjectTiziStore
from tizi.nodes.n6_visual_revisit import _can_fill, _convert_proposal_value, _visual_cell
from tizi.ocr_structured import VisualPageEvidence, _call_bridge_tool, html_and_bboxes_to_table_block
from tizi.provenance import normalize_evidences
from tizi.tools.vlm_reader import reconcile_vlm_and_ocr


WEIGHT = "杆塔.全重(t)"
CROP = {"pdf_bbox": [0, 0, 200, 100], "pixel_size": [400, 200]}


def _page(monkeypatch, tables=1, with_words=True):
    block = html_and_bboxes_to_table_block(
        "<tr><th>杆塔号</th><th>全重(t)</th><th>基数</th></tr>"
        "<tr><td>NA1</td><td>13.8</td><td>8</td></tr>",
        [None, None, None, [0, 20, 50, 60], [50, 20, 100, 60], [100, 20, 150, 60]],
    )
    page = SimpleNamespace(tables=[block] * tables, page_index=0, engine=block.engine, dpi=300,
                           text_blocks=[{"text": "13.8", "bbox_pdf": [53, 25, 85, 31]}] if with_words else [])
    router = Mock()
    router.parse_pdf_page.return_value = page
    monkeypatch.setattr("tizi.ocr_structured.StructuredOcrRouter", lambda: router)
    monkeypatch.setattr("tizi.ocr_structured.ocr_layout.available", lambda: False)
    reader = VisualPageEvidence("scan.pdf", 0)
    return reader, router


def _cell(reader, value, unit="t"):
    return _visual_cell(reader, {"杆塔号": "NA1"}, WEIGHT,
                        {"raw_value": value, "raw_unit": unit, "raw_quote": f"NA1 {value}{unit}"},
                        CROP, "scan.pdf", 0)


def test_same_column_complete_value_and_effective_height(monkeypatch):
    reader, _ = _page(monkeypatch)
    _, pv = _cell(reader, 13.9)
    assert pv["status"] == "conflict"
    assert [c["value"] for c in pv["conflict_candidates"]] == [13.9, 13.8]
    assert pv["dual_source_evidence"]["cell_height_px"] == 12
    assert pv["dual_source_evidence"]["ocr"]["bbox_pdf"] == [50, 20, 100, 60]
    assert normalize_evidences(pv)[1]["cell_ref"]["col"] == 1
    assert _cell(reader, 8)[1]["status"] == "conflict"
    assert _cell(reader, 13800, "kg")[1]["status"] == "vlm_verified"
    assert _cell(reader, 13.8, "m")[0] is None


def test_unknown_height_identifiers_and_threshold():
    assert reconcile_vlm_and_ocr({"v": 13.8}, {"v": 13.9})["v"]["status"] == "conflict"
    assert reconcile_vlm_and_ocr({"v": 13.8}, {"v": 13.9}, cell_height_px=18)["v"]["status"] == "vlm_verified"
    for k, a, b in (("塔号", "101", "102"), ("型号", "K1", "A1"), ("牌号", "HRB400", "HPB400")):
        assert reconcile_vlm_and_ocr({k: a}, {k: b}, cell_height_px=24)[k]["status"] == "conflict"


def test_ambiguous_and_unstructured_readings_are_reference_only(monkeypatch):
    reader, _ = _page(monkeypatch, tables=2)
    pv = _cell(reader, 13.8)[1]
    assert pv["status"] == "vlm_pending"
    assert len(pv["dual_source_evidence"]["ocr"]["candidates"]) == 2
    reader, router = _page(monkeypatch, tables=0)
    reader.lines = ["NA1 18 8"]
    for _ in range(2):
        pv = _cell(reader, 8)[1]
        assert pv["status"] == "vlm_pending"
        assert pv["dual_source_evidence"]["ocr"]["value"] is None
        assert pv["recrop_attempted"]
    assert router.parse_pdf_page.call_count == 2


def test_malformed_unit_manual_guard_and_zero():
    for raw, unit in (("20", None), ("20", "kg/m"), ("20kg", "t"), ("20-21", "t")):
        assert _convert_proposal_value(WEIGHT, raw, unit) == (None, None)
    assert _convert_proposal_value(WEIGHT, 0, "t")[0] == 0
    assert _convert_proposal_value("杆塔型号", "K12", "")[0] == "K12"
    assert not _can_fill({"out": {}, "prov": {WEIGHT: {"method": "manual"}}}, WEIGHT)


def test_gap_span_and_quality():
    boxes = [[0, 0, 10, 20], [10, 0, 30, 10], None, [20, 10, 30, 20]]
    block = html_and_bboxes_to_table_block(
        '<tr><td rowspan="2">K</td><td colspan="2">标题</td></tr><tr><td>5</td><td>5</td></tr>',
        boxes, cell_confidences=[.95, .93, .9, .42])
    assert block.cells[2].bbox_pdf is None and block.cells[2].confidence == 0
    assert block.cells[3].col == 2 and block.cells[3].bbox_pdf == boxes[3]
    assert block.cells[3].confidence == .42
    lines, measured = electrical_tower.structured_table_block_to_ocr_lines(block)
    assert (1, 1) not in measured and lines[2]["bbox_kind"] == "estimated"


def test_rollup_preserves_each_leg_and_field():
    store = ProjectTiziStore()
    fields = {"基础钢筋量（kg）.HRB400": 12, "基础钢筋量（kg）.HPB300": 12}
    store.set_sheet("基础库", [{"out": {"基础型号": "WK1", **fields}, "prov": {}}])
    store.set_sheet("基础明细表", [{"out": {f"基础型号.{leg}腿": "WK1" for leg in "ABCD"}, "prov": {}}])
    foundation.recalc_foundation_links(store)
    pv = store.get_sheet("基础明细表")["rows"][0]["prov"]["基础总钢筋(参考kg)"]
    assert pv["machine_value"] == 96 and pv["missing_source_count"] == 8
    assert {(e["cell_ref"]["leg"], e["source_field"]) for e in normalize_evidences(pv)} == {
        (leg, field) for leg in "ABCD" for field in fields
    }


def test_bridge_limits_access_to_rendered_file(tmp_path):
    image = tmp_path / "crop.png"
    image.touch()
    bridge = Mock()
    bridge.call_tool.return_value = {"ok": True}
    ok, _, _ = _call_bridge_tool(bridge, "local", "ocr", {"image_path": str(image)})
    assert ok and bridge.call_tool.call_args.kwargs["allowed_roots"] == [str(image)]
