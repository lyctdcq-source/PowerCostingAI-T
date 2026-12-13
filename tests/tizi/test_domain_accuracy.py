"""离线领域工具与实算校验一致性回归。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from tizi.api.chat_driver import _try_answer_with_domain_mcp_and_skills as query
from tizi.mcp.domain_server import DomainMcpServer
from tizi.skills.loader import build_skill_context_for_prompt, project_scope, review_weight_rows
from tizi.tools.llm_semantic import llm_diagnose_discrepancies


@pytest.mark.parametrize("question,expected", [
    ("不含税 100 元/t 按 13% 转含税", "113.0 元/t"),
    ("含税 113 元/t 按 13% 转不含税", "100.0 元/t"),
    ("除税 100 元/t 按 13% 转含税 元/kg", "0.113 元/kg"),
    ("除税 100 元/t 转含税", "缺少有效税率"),
])
def test_price_direction(question, expected):
    result = query(question)
    assert expected in result["answer"]
    assert result["used_skills"] == []
    assert len(result["trace"]) == 1


@pytest.mark.parametrize("text,key", [
    ("导线定额基价", "keyword"), ("查定额 导线", "keyword"), ("导线损耗率", "material_type"),
])
def test_material_preserved(text, key):
    assert query(text)["trace"][0]["args"][key] == "导线"


def test_quota_candidates_and_zero_loss(monkeypatch):
    srv = DomainMcpServer()
    rules = {
        "base_prices": {year: {"materials": [["A", "导线", "t", price, "材料"]]}
                        for year, price in [("2018", 10), ("2025", 12)]},
        "loss_rates": {"2018": {"架空线路": {"items": [{"category": "导线", "range": [0, 0]}]}}},
    }
    monkeypatch.setattr(srv, "_get_effective_quota_rules", lambda: rules)
    result = srv.call_tool("quota_lookup_base_price", {"code": "A"})
    assert [item["price"] for item in result["items"]] == [10, 12]
    assert result["requires_confirmation"]
    assert not srv.call_tool("quota_lookup_base_price", {"code": "A", "library_id": "missing"})["found"]
    assert not srv.call_tool("quota_lookup_loss_rate", {})["found"]
    assert not srv.call_tool("quota_lookup_loss_rate", {"material_type": "铁塔"})["found"]
    assert srv.call_tool("quota_lookup_loss_rate", {"material_type": "导线"})["items"][0]["range_pct"] == [0, 0]


def test_weight_nested_and_units():
    srv = DomainMcpServer()
    def calc(**args):
        return srv.call_tool("kg_calc_unit_weight", args)
    item = dict(name="铜母线", spec="TMY-50×5", quantity=1, unit="km")
    km = calc(item_a=item, qty=77, unit="件")
    m = calc(**dict(item, quantity=100, unit="m"))
    assert km["calculated_total_kg"][0] == pytest.approx(10 * m["calculated_total_kg"][0])
    assert calc(**dict(item, unit=""))["calculated_total_kg"] is None
    assert calc(qty=1, unit="t")["calculated_total_kg"] == [1000, 1000]
    assert calc(qty=1, unit="kg")["calculated_total_t"] == [0.001, 0.001]
    piece = dict(name="电缆支架", spec="E-3-500 50X5支架=1m 50X5格架=0.5m", qty=2)
    assert calc(**piece, unit="件")["calculated_total_kg"]
    assert not calc(**piece, unit="未知")["calculated_total_kg"]


@pytest.mark.parametrize("code,blocking", [("CHK-06", True), ("CHK-14", False), ("CHK-16", False)])
def test_runtime_not_static(code, blocking):
    result = query(f"解释{code}")
    assert "尚无该项运行记录" in result["answer"]
    assert "阻断导出" not in result["answer"]
    check = {"code": code, "ok": False, "required_for_export": blocking, "actual": 23, "diff": 7}
    text = query(code, {"workbook_checks": [check]})["answer"]
    assert ("阻断导出" in text) is blocking
    assert "观测值 23" in text


def test_skill_scope_and_budget():
    for code in ["CHK-10", "CHK-11"]:
        ctx = build_skill_context_for_prompt(code, max_active_skills=1)
        assert ctx["matched_skill_ids"] == ["foundation-detail-reconcile"]
        assert "WK1490(8.5)" in ctx["prompt_block"]
        assert ctx["matched_skills"][0]["body_sha256"]
    ctx = build_skill_context_for_prompt("CHK-12 永久占地", region="广东", design_stage="施工图")
    assert "yunnan-land-acquisition-2021" not in ctx["prompt_block"]
    small = build_skill_context_for_prompt("CHK-06", max_body_chars=40)
    assert len(small["prompt_block"]) <= 40
    rows = [{"out": {"省份和地区": province}} for province in ("云南", "广东")]
    assert project_scope(SimpleNamespace(get_sheet=lambda name: {"rows": rows}))["region"] == "混合"


def test_readonly_weight_review():
    row = {"out": {"材料名称": "铜母线", "规格型号": "TMY-50×5", "设计用量（不含损耗）": 100,
                   "单位": "m", "单重（kg）": 12}, "unit_wt_check": {"checked": True, "ok": False}}
    before = deepcopy(row)
    store = SimpleNamespace(get_sheet=lambda name: {"rows": [row] if name.startswith("电气") else []})
    reviews = review_weight_rows(store)
    assert reviews[0]["status"] == "reference"
    assert not reviews[0]["in_range"]
    assert reviews[0]["provenance"]["knowledge_refs"]
    assert row == before
    row["out"]["规格型号"] = None
    assert not review_weight_rows(store)[0]["called"]


def test_diagnosis_unknown_code_and_evidence_rejected():
    def ask(**kwargs):
        records = [{"chk_code": "CHK-06", "evidence_ids": ["rule:CHK-06"]},
                   {"chk_code": "CHK-06", "evidence_ids": ["forged"]},
                   {"chk_code": "CHK-99"}, {"chk_code": "CHK-06", "suggested_action": "可正式导出"}]
        return {"diagnoses": records, "overall_summary": "CHK-99 可导出"}, {"total_tokens": 10}
    result = llm_diagnose_discrepancies(
        checks=[{"code": "CHK-06", "ok": False}],
        context={"domain_rule_citations": [{"code": "CHK-06", "evidence_id": "rule:CHK-06"}]},
        gateway=SimpleNamespace(text_configured=True, call_text_json=ask),
    )
    assert len(result.data["diagnoses"]) == 1
    assert not result.data["overall_summary"]


@pytest.mark.parametrize("coverage,expected", [
    (None, "尚无完整逐行核验统计"),
    ({"verified": 1, "abnormal": 0, "missing": 0, "not_applicable": 0}, "尚无完整逐行核验统计"),
    ({"verified": 1, "abnormal": 0, "missing": 1, "not_applicable": 0}, "缺参 1 行"),
])
def test_survey_counts_only_from_runtime(tmp_path, coverage, expected):
    from tizi.harness.workspace import TiziWorkspace
    from tizi.nodes import NodeContext
    from tizi.nodes.n4_validate import make_n4_validate
    from tizi.store import ProjectTiziStore

    store = ProjectTiziStore()
    store.get_sheet("基本信息")["rows"].append({"out": {"省份和地区": "云南", "设计阶段": "施工图预算"}})
    store.get_sheet("勘测信息一览表")["rows"].extend([{"out": {}}, {"out": {}}])
    events = []
    pipe = SimpleNamespace(step5_validate=lambda: None,
                           workbook_checks=[dict(code="CHK-16", ok=True, coverage=coverage)])
    ctx = NodeContext(workspace=TiziWorkspace(str(tmp_path), session_id="scope"),
                      folder=str(tmp_path), pipeline=pipe, store=store,
                      emit_cb=lambda kind, obj: events.append(obj))
    make_n4_validate(ctx)({})
    assert any(expected in event.get("summary", "") for event in events if event.get("target") == "CHK-16")
    assert all("已核验" not in event["summary"] for event in events if event.get("target") == "aux_rules_get")

def test_model_citations_must_belong_to_this_batch_and_skip_unavailable_tools():
    def ask(**kwargs):
        prompt = kwargs["user_prompt"]
        assert "check:CHK-06" in prompt and "missing:row" not in prompt
        return {"diagnoses": [
            {"chk_code": "CHK-06", "evidence_ids": ["missing:row"]},
            {"chk_code": "CHK-06", "evidence_ids": ["check:CHK-06"]},
            {"chk_code": "CHK-06", "evidence_ids": []},
        ]}, {}
    response = llm_diagnose_discrepancies(
        checks=[dict(code="CHK-06", ok=False)],
        context={"weight_reviews": [dict(code="CHK-06", evidence_id="missing:row", status="skipped")]},
        gateway=SimpleNamespace(text_configured=True, call_text_json=ask))
    assert response.ok and len(response.data["diagnoses"]) == 1
    assert response.data["uncited_count"] == 0
    assert response.data["diagnoses"][0]["evidence_ids"] == ["check:CHK-06"]
