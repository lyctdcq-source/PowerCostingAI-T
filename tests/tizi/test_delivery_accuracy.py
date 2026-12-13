"""跨组件验收：真实 Store、离线载体、门禁与服务重启。"""
from copy import deepcopy

import pytest

from eval.run_ocr_table_eval import (
    build_smoke_datasets, evaluate_dataset_b, evaluate_dataset_c, check_strict_gate,
)
from tizi.job import TiziJob, TiziError
from tizi.mcp.bridge import McpBridgeManager

SHEET = "结构设备材料表"
PRICE = "合同单价含税（元）"
NET = "合同单价不含税（元）"


def _batch_job(tmp_path, n):
    src = tmp_path / "inputs"
    src.mkdir()
    job = TiziJob(tmp_path / "job")
    job.open_folder(str(src))
    store = job.pipe.store
    rows = [{"row_id": str(i), "out": {PRICE: None, "材料名称": f"材料{i}"}, "prov": {}} for i in range(n)]
    store.set_sheet(SHEET, rows)
    job.signoff_note = store.signoff_note = "旧签发"
    job.workspace.write_json("07_hitl/pending_proposal.json", {
        "status": "pending", "proposal_id": "p", "store_revision": store.revision,
        "items": [{"item_id": str(i), "sheet": SHEET, "row_idx": i, "col_key": PRICE, "old_value": None,
                   "new_value": 113+i, "row_identity": store.batch_identity(SHEET, i)} for i in range(n)],
    })
    return job, rows


@pytest.mark.parametrize("n", [1, 20, 21, 50])
def test_every_target_recomputed_on_apply_and_undo(tmp_path, n):
    job, rows = _batch_job(tmp_path, n)
    opts_file = "07_hitl/export_options.json"
    job.workspace.write_json(opts_file, {"signoff_note": "旧签发", "include_aux_sheets": True})
    result = job.apply_pending_proposal(proposal_id="p")
    assert job.workspace.read_json(opts_file) == {"include_aux_sheets": True}
    assert result["applied"] == n and not job.signoff_note and not job.pipe.store.signoff_note
    assert all(row["out"][NET] > 0 and row["prov"][NET]["status"] == "pending" for row in rows)
    assert job.revert_ai_batch(batch_id=result["batch_id"])["reverted"] == n
    assert all(row["out"][PRICE] is None and row["out"][NET] is None for row in rows)


def test_expired_reordered_and_human_edits_are_not_overwritten(tmp_path):
    job, rows = _batch_job(tmp_path, 2)
    rows.reverse()
    with pytest.raises(TiziError):
        job.apply_pending_proposal()
    rows = job.pipe.store.get_sheet(SHEET)["rows"]
    rows.reverse()
    job.apply_pending_proposal()
    rows[-1]["out"][PRICE] = 99
    with pytest.raises(TiziError):
        job.revert_ai_batch()
    assert [r["out"][PRICE] for r in job.pipe.store.get_sheet(SHEET)["rows"]] == [113, 99]


def test_failed_recalc_restores_snapshot_then_stale_proposal_rejected(tmp_path, monkeypatch):
    job, _ = _batch_job(tmp_path, 21)
    before = deepcopy(job.pipe.store.to_dict())
    def fail(*args, **kwargs):
        raise RuntimeError("recalc")
    monkeypatch.setattr(job.pipe, "recompute_workbook_checks", fail)
    with pytest.raises(RuntimeError, match="recalc"):
        job.apply_pending_proposal()
    assert before == job.pipe.store.to_dict()
    job.pipe.store.bump_revision()
    with pytest.raises(TiziError, match="变更"):
        job.apply_pending_proposal()


def test_mcp_toggle_survives_restart(tmp_path):
    path = tmp_path / "settings/mcp_servers.json"
    bridge = McpBridgeManager(config_path=path, register_atexit=False)
    assert bridge.toggle_server("powercosting_domain", False)["persisted"]
    reloaded = McpBridgeManager(config_path=path, register_atexit=False)
    assert not reloaded.list_tools("powercosting_domain")
    assert reloaded.toggle_server("powercosting_domain", True)["ok"]
    assert len(reloaded.list_tools("powercosting_domain")) == 13


def test_cad_only_reordered_header_through_mapping(tmp_path):
    src = tmp_path / "inputs"
    src.mkdir()
    tokens = ["0", "SECTION", "2", "ENTITIES"]
    for x1, y1, x2, y2 in [(0,y,200,y) for y in [0,20,40]] + [(x,0,x,40) for x in [0,100,200]]:
        tokens += ["0","LINE","8","T","10",str(x1),"20",str(y1),"11",str(x2),"21",str(y2)]
    for val,x,y in [("塔型",10,28),("塔号",110,28),("K1",10,8),("NA1",110,8)]:
        tokens += ["0","TEXT","8","T","10",str(x),"20",str(y),"40","3.5","1",val]
    (src / "杆塔明细表.dxf").write_text("\n".join(tokens+["0","ENDSEC","0","EOF"]), encoding="utf8")
    job = TiziJob(tmp_path / "job")
    job.open_folder(str(src))
    pipe = job.pipe
    job.run_steps(steps="extract", async_run=False)
    assert not job.error, job.error
    assert job.status == "paused_hitl"
    row = pipe.rows[0]
    assert row["out"]["杆塔号"] == "NA1" and row["out"]["杆塔型号"] == "K1"
    assert row["prov"]["杆塔号"]["cad_source"]["preview_bbox"]
    assert row["prov"]["杆塔号"]["status"] == "pending"
    saved = pipe.store.get_sheet("杆塔明细表")["rows"][0]
    assert saved["out"]["杆塔号"] == "NA1"
    pv = saved["prov"]["杆塔号"]
    assert pv["status"] == "pending" and pv["cad_source"]["preview_bbox"]
    assert pv["evidences"][0]["page"] is None and pv["evidences"][0]["bbox"] is None
    assert pv["evidences"][0]["cell_ref"]["column"] == 1


def test_gate_fails_missing_boxes_false_consensus_empty_sets():
    b,c = build_smoke_datasets()
    b[0]["pred_bboxes"][2] = None
    c[-1]["gt_fields"]["hrb400_kg"] = 0
    report = {"dataset_b": evaluate_dataset_b(b), "dataset_c": evaluate_dataset_c(c)}
    assert report["dataset_b"]["bbox"]["missing"] == 1
    assert report["dataset_c"]["false_consensus"] == 1
    assert not check_strict_gate(report)[0]
    assert not check_strict_gate({})[0]
    assert evaluate_dataset_c([])["intercept_rate"] is None


def test_worker_rejects_broken_model_manifest(tmp_path):
    from sidecar.ocr_cad_worker import verify_models
    from build_sidecar_ocr_cad import write_models_manifest
    p = tmp_path / "example.onnx"
    p.write_bytes(b"one")
    write_models_manifest(tmp_path)
    assert verify_models(tmp_path)["status"] == "verified"
    p.write_bytes(b"two")
    assert verify_models(tmp_path)["status"] == "invalid"


def test_land_area_does_not_merge_same_tower_in_two_projects(tmp_path):
    from tizi.relation.survey_relations import recalc_survey_land_area
    job, _ = _batch_job(tmp_path, 1)
    store = job.pipe.store
    def row(pid, **values):
        return {"row_id": pid, "project_id": pid, "out": {"杆塔号": "NA1", **values}, "prov": {}}
    store.set_sheet("基本信息", [
        row("YN", 省份和地区="云南", 设计阶段="施工图预算", 电压等级="220kV"),
        row("GZ", 省份和地区="贵州", 设计阶段="施工图预算", 电压等级="110kV"),
    ])
    store.set_sheet("杆塔明细表", [row("YN"), row("GZ")])
    data = [row(pid, **{"青苗.种类": "稻谷", "青苗.占地类型": "临时"}) for pid in ("YN", "GZ")]
    store.set_sheet("勘测信息一览表", data)
    recalc_survey_land_area(store)
    assert data[0]["out"]["青苗.占地面积（亩）"] == 2.56
    assert data[1]["out"].get("青苗.占地面积（亩）") is None
    check = next(c for c in job.pipe.recompute_workbook_checks() if c["code"] == "CHK-16")
    assert check["n"] == 2 and check["coverage"]["not_applicable"] == 1
    assert check["coverage"]["verified"] == 1


def test_small_font_metric_does_not_penalize_standard_font_or_numeric_format():
    def sample(height, x, y):
        return dict(cell_height_px=height, vlm_fields={"weight": x},
                    ocr_fields={"weight": y}, gt_fields={"weight": x})
    result = evaluate_dataset_c([sample(17, 13, 13.0), sample(17, 13.9, 13.8),
                                 sample(18, 13.9, 13.8), sample(19, 13.9, 13.8)])
    assert result["divergent_count"] == result["intercepted_count"] == 1
    assert result["false_consensus"] == 0

def test_policy_is_selected_by_truth_even_when_predicted_rows_missing():
    from eval.run_cell_diff_eval import evaluate_cell_diff
    from tizi.store import ProjectTiziStore
    store = ProjectTiziStore()
    report = evaluate_cell_diff(store, {"project": "龙泉山", "sheets": {}})
    assert report["policy_assertions"]["activated"]
    assert report["silent_omission_count"] >= 3
    assert report["SER_pct"] is None
    other = evaluate_cell_diff(store, {"project": "另一线路", "sheets": {}})
    assert not other["policy_assertions"]["activated"]
    assert other["HVER_pct"] is None

def test_foundation_progress_and_rollup_do_not_claim_missing_variants():
    from tizi.extractors.foundation import recalc_foundation_links
    from tizi.pipeline import _foundation_progress
    from tizi.store import ProjectTiziStore
    store = ProjectTiziStore()
    col = "基础总砼量(参考m³)"
    steel = "基础总钢筋(参考kg)"
    rows = [{"out": {f"基础型号.{leg}腿": "X(8.5)" for leg in "ABCD"}, "prov": {}}]
    store.set_sheet("基础明细表", rows)
    store.set_sheet("基础库", [{"out": {"基础型号": "X(9.0)", "基础.砼量(m³)": 3}, "prov": {}}])
    recalc_foundation_links(store)
    assert rows[0]["out"][col] is None
    level, msg = _foundation_progress(rows, 1)
    assert level == "warn" and "缺参 1 基" in msg
    rows[0]["out"][col] = 0
    rows[0]["prov"][col] = {"method": "manual", "status": "confirmed"}
    recalc_foundation_links(store)
    assert rows[0]["out"][col] == 0
    store.set_sheet("基础库", [])
    recalc_foundation_links(store)
    assert rows[0]["out"][col] == 0
    rows[0]["out"][steel] = 0
    assert "其中待核 1 基" in _foundation_progress(rows, 1)[1]

def test_summary_below_bar_schedule_requires_unique_measured_values():
    from tizi.extractors.foundation_detail import _find_material_summary, parse_foundation_table_block
    from tizi.schemas.structured_doc import StructuredTableBlock, StructuredTableCell
    rows = [
        ["钢筋表", "钢材(kg)"], ["数量", "35.00"], ["重量", "40.00"],
        ["混凝土(m³)"], ["基础", "C25", "", "7.15", "HRB400", "", "610.01"],
        ["垫层", "胶合.27", "HPB300", "91.21"], ["合计", "10.42", "701.22"],
    ]
    cells = [StructuredTableCell(row=i, col=j, text=value)
             for i, row in enumerate(rows) for j, value in enumerate(row)]
    table = StructuredTableBlock(table_id="tbl", cells=cells, rows=len(rows), cols=7)
    blocks = [dict(text=c.text, bbox_pdf=[10*c.col, 10*c.row, 10*c.col+9, 10*c.row+8])
              for c in cells if c.text]
    blocks.append(dict(text="钢材(kg)", bbox_pdf=[50, 30, 68, 38]))
    candidate = _find_material_summary(table, blocks)
    assert candidate
    result = parse_foundation_table_block(candidate)
    assert result["concrete_m3"] == 7.15 and result["steel_conserved"]
    assert result["cushion_unreadable"] and result["cushion_concrete_m3"] is None
    assert result["field_sources"]["concrete_m3"]["bbox"] == [30,40,39,48]
    blocks.append(dict(text="7.15", bbox_pdf=[33, 51, 39, 56]))
    assert _find_material_summary(table, blocks) is None
