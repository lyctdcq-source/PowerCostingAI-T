"""在同一份已保存的校验结果上独立切换技能和 MCP 参考资料。只评估归因覆盖，不改写工程。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval.run_cell_diff_eval import _build_gateway_for_mode
from tizi.skills.loader import build_skill_context_for_prompt
from tizi.tools.llm_semantic import llm_diagnose_discrepancies


def evaluate(session, gateway, round_index):
    raw = (session / "job.json").read_bytes()
    job = json.loads(raw)
    domain = json.loads((session / "06_constraints" / f"domain_round_{round_index}.json").read_bytes())
    checks = [c for c in job["pipeline"]["workbook_checks"] if c.get("ok") is False
              and c.get("kind") != "skipped_manual_lib"]
    checks.sort(key=lambda c: not c.get("required_for_export"))
    codes = list(dict.fromkeys(c["code"] for c in checks))
    if not codes:
        raise ValueError("本次工程没有可比较的异常检查")
    scope = domain.get("scope") or {}
    selected = build_skill_context_for_prompt(
        " ".join(codes), chk_codes=codes, max_active_skills=4, max_body_chars=4800,
        region=scope.get("region", ""), design_stage=scope.get("design_stage", ""))
    rows = []
    for skills, mcp in ((False, False), (True, False), (False, True), (True, True)):
        context = {"skill_context": selected if skills else {}, "scope": scope}
        if mcp:
            context.update(domain_rule_citations=domain["citations"], weight_reviews=domain["weight_reviews"])
        start = gateway.total_text_tokens
        result = llm_diagnose_discrepancies(checks=checks, context=context, gateway=gateway)
        data = result.data or {}
        items = data.get("diagnoses", [])
        rows.append(dict(skills=skills, mcp=mcp, ok=result.ok, count=len(items),
                         tokens=gateway.total_text_tokens-start,
                         missing=sorted(set(codes)-{d["chk_code"] for d in items}),
                         cited=sum(bool(d["evidence_ids"]) for d in items),
                         cited_rule=sum(any(r.startswith("rule:") for r in d["evidence_ids"]) for d in items),
                         citations={d["chk_code"]: d["evidence_ids"] for d in items}))
    return dict(model=gateway.llm_model, source_sha256=sha256(raw).hexdigest(), round_index=round_index,
                checks=codes, skills=selected["matched_skill_ids"], calls=gateway.text_calls_used,
                successes=gateway.text_successes, results=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=Path, required=True, help="同一工程结束时的会话目录")
    parser.add_argument("--round", type=int, required=True, help="末轮 domain_round 文件编号")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    gateway, _, _ = _build_gateway_for_mode("online")
    if not gateway.text_configured:
        parser.error("未配置文本模型")
    report = evaluate(args.session, gateway, args.round)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    return int(any(not r["ok"] or r["missing"] or r["count"] != r["cited"] for r in report["results"]))


if __name__ == "__main__":
    raise SystemExit(main())
