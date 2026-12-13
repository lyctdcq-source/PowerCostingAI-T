"""离线验收：事件裁剪、轮次/版本恢复、单步重跑、故障隔离及真实前端订阅。"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tizi.job import TiziJob


def start(job, run_id="run-01", steps=("discover", "validate"), full=True):
    job._run_id = run_id
    job.stream_events = []
    job.status = "running"
    job._steps_plan = [{"id": s, "title": s} for s in steps]
    job._push_stream_event("run_start", {"steps_plan": job._steps_plan, "is_full": full})


def test_persist_after_eviction_and_resubmit(tmp_path):
    job = TiziJob(tmp_path / "job")
    job.open_folder(str(tmp_path))
    start(job)
    push = job._push_stream_event
    push("stage_done", {"stage": "discover", "summary": "已选 3 份"})
    push("sheet_ready", {"sheet": "基础库", "rows": 0})
    push("sheet_ready", {"sheet": "基础库", "rows": 2})
    for i in range(2):
        push("node_start", {"node": "n4_validate"})
        push("check_result", {"stage": "validate", "code": "CHK-02", "actual": i})
        push("node_done", {"node": "n4_validate", "elapsed_ms": 50, "summary": str(i)})
    for i in range(345):
        push("activity", {"stage": "parse", "target": str(i), "args": {"page": i, "token": "secret!"},
                          "prompt": "private!", "source": r"C:\Users\alice\a.pdf"})
        push("ticker", {"stage": "parse", "text": str(i)})
    intr = {"p0_count": 2, "p1_count": 3, "p2_count": 1}
    push("hitl_interrupt", intr)
    job.status = "paused_hitl"
    push("run_done", {"harness_status": "paused_hitl", "interrupt": intr})
    job._save()
    trace = TiziJob(job.job_dir).stream_trace_payload()
    assert len(trace["events"]) <= 180
    assert trace["status"] == "paused_hitl"
    progress = trace["stage_progress"]
    assert trace["last_seq"] == progress["covered_seq"]
    assert progress["data_version"]
    events = progress["events"]
    assert len([e for e in events if e["kind"] == "activity"]) == 345
    assert [e["round"] for e in events if e["kind"] == "check_result"] == [1, 2]
    assert [e["rows"] for e in events if e["kind"] == "sheet_ready"] == [2]
    assert events[1]["summary"] == "已选 3 份"
    assert events[-1]["interrupt"]["p0_count"] == 2
    serialized = json.dumps(trace)
    assert all(x not in serialized for x in ["alice", "secret!", "private!"])
    start(job, "run-02", ("carrier",), False)
    hist = job.stream_trace_payload()["stage_progress"]["history"]
    assert hist["validate"]["stale"]
    assert hist["discover"]["summary"] == "已选 3 份"


def test_recover_last_completed_stage_after_interruption(tmp_path):
    job = TiziJob(tmp_path / "job")
    job.open_folder(str(tmp_path))
    start(job)
    job._push_stream_event("stage_done", {"stage": "discover", "summary": "找到 2 张图"})
    reopened = TiziJob(job.job_dir)
    trace = reopened.stream_trace_payload()
    assert trace["status"] == "error"
    assert trace["stage_progress"]["events"][-1]["summary"] == "找到 2 张图"
    assert not trace["running"]


def test_snapshot_failure_keeps_ring_and_load(tmp_path, monkeypatch):
    job = TiziJob(tmp_path / "job")
    job.open_folder(str(tmp_path))
    def fail(*args):
        raise OSError("read-only")
    monkeypatch.setattr(job.workspace, "write_json", fail)
    start(job)
    job.status = "ready"
    job._push_stream_event("run_done", {})
    job._save()
    assert TiziJob(job.job_dir).stream_trace_payload()["events"][-1]["kind"] == "run_done"


@pytest.mark.skipif(not shutil.which("node"), reason="需要本地 Node.js")
def test_stream_frontend():
    subprocess.run(["node", str(Path(__file__).with_name("test_stream_card.js"))], check=True)


def test_nine_sheet_scope_and_long_queue(tmp_path):
    from tizi.store import ProjectTiziStore, SHEET_ORDER, SHEET_SCHEMAS
    from tizi.nodes.n7_hitl_gate import review_items
    from tizi.harness.store import evaluate_export_gate
    from eval.foundation_review import nine_sheet_review, export_review

    store = ProjectTiziStore()
    assert set(SHEET_ORDER) == {"基本信息", "杆塔明细表", "串型汇总表", "基础明细表", "基础库",
                                "勘测信息一览表", "结构设备材料表", "电气设备材料表", "光缆设备材料表"}
    for sheet in SHEET_ORDER:
        key = next(c["key"] for c in SHEET_SCHEMAS[sheet]["columns"] if not c.get("virtual"))
        count = 501 if sheet == "电气设备材料表" else 1
        store.set_sheet(sheet, [{"row_id": str(i), "out": {key: None},
                                 "prov": {key: {"status": "pending"}}} for i in range(count)])
    gate = evaluate_export_gate(store, checks=[])
    queue = review_items(store, gate)
    assert {item["sheet"] for item in queue} == set(SHEET_ORDER)
    assert len({i["item_id"] for i in queue}) == len(queue) == 509
    summary = nine_sheet_review(store, [])
    assert sum(summary["priorities"].values()) == len(queue)
    assert export_review(store, tmp_path)["towers"] == 1


def test_foundation_csv_keeps_untrusted_text_inert():
    from eval.foundation_review import _safe
    assert _safe(" =1+1").startswith("'")
    assert _safe(-1.2) == -1.2
