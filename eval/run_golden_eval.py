# -*- coding: utf-8 -*-
"""离线多设计院 Golden Dataset 自动评测脚本（v2：9 表全覆盖 + 业务复合主键对齐，防行号漂移失真）。

用法：
  python eval/run_golden_eval.py --folder <施工图目录> [--golden <人工收口真值JSON>] [--out <报告JSON>]
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "vendor") not in sys.path:
    sys.path.insert(0, str(ROOT / "vendor"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tizi.job import TiziJob  # noqa: E402
from tizi.store import SHEET_SCHEMAS  # noqa: E402


def _norm_pk_part(v: Any) -> str:
    return str(v or "").strip().upper()


def row_primary_key(sheet_name: str, row_out: dict[str, Any], fallback_idx: int = 0) -> str:
    """提取各工作表业务复合主键（替代脆弱的行下标 idx 比对）。"""
    if sheet_name == "基本信息":
        return _norm_pk_part(row_out.get("线路段名称")) or f"IDX_{fallback_idx}"
    if sheet_name in ("杆塔明细表", "基础明细表"):
        return _norm_pk_part(row_out.get("杆塔号")) or f"IDX_{fallback_idx}"
    if sheet_name == "基础库":
        return _norm_pk_part(row_out.get("基础型号")) or f"IDX_{fallback_idx}"
    if sheet_name == "勘测信息一览表":
        tid = _norm_pk_part(row_out.get("杆塔号"))
        soil = _norm_pk_part(row_out.get("基础土质.土质类型"))
        return f"{tid}|{soil}" if tid else f"IDX_{fallback_idx}"
    if sheet_name == "结构设备材料表":
        return f"{_norm_pk_part(row_out.get('材料名称'))}|{_norm_pk_part(row_out.get('规格'))}"
    if sheet_name in ("电气设备材料表", "光缆设备材料表"):
        return (
            f"{_norm_pk_part(row_out.get('线路段名称'))}|"
            f"{_norm_pk_part(row_out.get('材料名称'))}|"
            f"{_norm_pk_part(row_out.get('规格型号'))}"
        )
    if sheet_name == "串型汇总表":
        return (
            f"{_norm_pk_part(row_out.get('线路段名称'))}|"
            f"{_norm_pk_part(row_out.get('导线悬垂串.型号') or row_out.get('导线耐张串.型号') or fallback_idx)}"
        )
    return f"IDX_{fallback_idx}"


def compute_metrics(job: TiziJob, golden: dict | None = None, elapsed_s: float = 0.0) -> dict:
    store = job.pipe.store
    summaries = store.sheet_summaries()
    total_core = sum(s["rows"] * s["core_cols"] for s in summaries)
    total_filled = sum(s["filled"] for s in summaries)
    overall_completeness = round(total_filled / total_core * 100, 2) if total_core else 0.0

    chks = list(job.pipe.workbook_checks or [])
    chks_ok = sum(1 for c in chks if c.get("ok"))
    chk_map = {c.get("code"): c for c in chks}

    fdn_lib = (store.get_sheet("基础库") or {}).get("rows") or []
    fdn_filled = sum(1 for r in fdn_lib if (r.get("out") or {}).get("基础.砼量(m³)") not in (None, ""))

    report: dict[str, Any] = {
        "eval_schema_version": "golden-pk-v2",
        "elapsed_s": round(elapsed_s, 3),
        "overall_core_completeness_pct": overall_completeness,
        "checks_passed": f"{chks_ok}/{len(chks)}",
        "chk04_ok": bool(chk_map["CHK-04"].get("ok")) if "CHK-04" in chk_map else None,
        "chk08_ok": bool(chk_map["CHK-08"].get("ok")) if "CHK-08" in chk_map else None,
        "chk10_ok": bool(chk_map["CHK-10"].get("ok")) if "CHK-10" in chk_map else None,
        "chk11_ok": bool(chk_map["CHK-11"].get("ok")) if "CHK-11" in chk_map else None,
        "foundation_models_filled": f"{fdn_filled}/{len(fdn_lib)}",
        "sheets": {
            s["name"]: {
                "rows": s["rows"],
                "coverage": s["coverage"],
                "pending": s["pending"],
                "conflict": s["conflict"],
            }
            for s in summaries
        },
        "trace": job.workspace.read_jsonl("10_traces/trace.jsonl")[-5:],
    }

    if golden and isinstance(golden.get("sheets"), dict):
        tp = fp = fn = 0
        per_sheet_f1: dict[str, float] = {}
        for sname, g_rows in golden["sheets"].items():
            if sname not in SHEET_SCHEMAS:
                continue
            pred_rows = (store.get_sheet(sname) or {}).get("rows") or []
            # 构建预测表主键索引（支持同名多行按出现次序桶匹配）
            pred_buckets: dict[str, list[dict[str, Any]]] = {}
            for p_idx, pr_obj in enumerate(pred_rows):
                p_out = pr_obj.get("out") or {}
                pk = row_primary_key(sname, p_out, fallback_idx=p_idx)
                pred_buckets.setdefault(pk, []).append(p_out)

            s_tp = s_fp = s_fn = 0
            used_cursor: dict[str, int] = {}
            for g_idx, gr in enumerate(g_rows):
                gpk = row_primary_key(sname, gr, fallback_idx=g_idx)
                bucket = pred_buckets.get(gpk) or []
                cur_pos = used_cursor.get(gpk, 0)
                if cur_pos < len(bucket):
                    pr = bucket[cur_pos]
                    used_cursor[gpk] = cur_pos + 1
                elif sname == "勘测信息一览表":
                    # 勘测表允许仅按塔号首行回退比对
                    tid_only = _norm_pk_part(gr.get("杆塔号"))
                    pr = next(
                        ((x.get("out") or {}) for x in pred_rows if _norm_pk_part((x.get("out") or {}).get("杆塔号")) == tid_only),
                        {},
                    )
                else:
                    pr = {}

                for k, gv in gr.items():
                    pv = pr.get(k)
                    if gv in (None, "") and pv in (None, ""):
                        continue
                    if isinstance(gv, (int, float)) and isinstance(pv, (int, float)):
                        # 允许 1.5% 工程相对容差（兼顾长短腿折减与四舍五入）
                        ok = abs(float(pv) - float(gv)) <= max(1e-2, abs(float(gv)) * 0.015)
                    else:
                        ok = str(pv or "").strip() == str(gv or "").strip()
                    if ok:
                        s_tp += 1
                    else:
                        if pv not in (None, ""):
                            s_fp += 1
                        if gv not in (None, ""):
                            s_fn += 1
            tp += s_tp
            fp += s_fp
            fn += s_fn
            s_prec = s_tp / max(1, s_tp + s_fp)
            s_rec = s_tp / max(1, s_tp + s_fn)
            per_sheet_f1[sname] = round(2 * s_prec * s_rec / max(1e-9, s_prec + s_rec), 4)

        prec = tp / max(1, tp + fp)
        rec = tp / max(1, tp + fn)
        f1 = 2 * prec * rec / max(1e-9, prec + rec)
        report["golden_micro_f1"] = round(f1, 4)
        report["golden_per_sheet_f1"] = per_sheet_f1

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="PowerCostingAI Tizi Agent Golden Evaluator v2")
    parser.add_argument("--folder", required=True, help="施工图目录路径")
    parser.add_argument("--golden", default="", help="可选人工真值 JSON 路径")
    parser.add_argument("--out", default="", help="评测结果 JSON 输出路径")
    args = parser.parse_args()

    golden = json.loads(Path(args.golden).read_text(encoding="utf-8")) if args.golden else None
    with tempfile.TemporaryDirectory(prefix="tizi_eval_") as tmp:
        job = TiziJob(Path(tmp) / "session")
        job.open_folder(args.folder)
        t0 = time.perf_counter()
        job.run_harness_graph(hitl_required=False, async_run=False)
        elapsed = time.perf_counter() - t0
        report = compute_metrics(job, golden=golden, elapsed_s=elapsed)

    txt = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(txt, encoding="utf-8")
    print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
