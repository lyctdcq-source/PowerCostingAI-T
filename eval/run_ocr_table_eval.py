# -*- coding: utf-8 -*-
"""OCR 表格结构还原、单元格坐标精度与 <18px 双源交叉印证量化评测 CLI。

覆盖设计方案 §7.1 / §7.2 核心指标：
- KPI-05: 复杂合并表结构还原度 `TEDS-Struct` & `MergeAcc`；
- KPI-06: 单元格级 `bbox_pdf` 空间定位精度 `Mean IoU` & `P95 pt` 误差；
- KPI-07: 工程符号（Φ/钢筋/SHX）准确率与红章压盖恢复率；
- KPI-08: `<18px` 小字号 VLM + OCR 双源分歧拦截率与 `SER == 0.00%`。

用法：
  D:\\Programs\\Python\\Python311\\python.exe eval/run_ocr_table_eval.py --smoke --strict-gate
  D:\\Programs\\Python\\Python311\\python.exe eval/run_ocr_table_eval.py --dataset-b eval/datasets/bench_b.json --dataset-c eval/datasets/bench_c.json --out report.json
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import pymupdf  # noqa: F401
except ImportError:  # PyMuPDF < 1.24 兼容（避免导入 tizi 时缺 pymupdf 别名）
    try:
        import fitz as _fitz  # type: ignore[import-not-found]
        sys.modules.setdefault("pymupdf", _fitz)
    except ImportError:
        pass

from tizi.tools.vlm_reader import reconcile_vlm_and_ocr


class _StructTokenParser(HTMLParser):
    """将 HTML 表格抽取为结构化树节点序列（含 tr / td(rowspan,colspan)）。"""

    def __init__(self, include_text: bool = False) -> None:
        super().__init__()
        self.include_text = include_text
        self.tokens: list[str] = []
        self._in_cell = False
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in ("table", "thead", "tbody", "tr"):
            self.tokens.append(f"<{t}>")
        elif t in ("td", "th"):
            amap = {k.lower(): (v or "") for k, v in attrs}
            rs = amap.get("rowspan", "1")
            cs = amap.get("colspan", "1")
            self.tokens.append(f"<td rs={rs} cs={cs}>")
            self._in_cell = True
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_cell and self.include_text:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th"):
            if self.include_text:
                txt = "".join(self._buf).strip()
                if txt:
                    self.tokens.append(f"TXT:{txt}")
            self.tokens.append("</td>")
            self._in_cell = False
            self._buf = []
        elif t in ("table", "thead", "tbody", "tr"):
            self.tokens.append(f"</{t}>")


def _edit_distance(a: list[str], b: list[str]) -> int:
    m, n = len(a), len(b)
    if m == 0:
        return n
    if n == 0:
        return m
    prev = list(range(n + 1))
    for i in range(1, m + 1):
        curr = [i] + [0] * n
        ai = a[i - 1]
        for j in range(1, n + 1):
            cost = 0 if ai == b[j - 1] else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[n]


def compute_sequence_score(pred_html: str, gt_html: str, *, include_text: bool = False) -> float:
    """旧版序列编辑分数，仅供历史对照。"""
    p1 = _StructTokenParser(include_text=include_text)
    p1.feed(pred_html or "")
    p1.close()
    p2 = _StructTokenParser(include_text=include_text)
    p2.feed(gt_html or "")
    p2.close()
    denom = max(len(p1.tokens), len(p2.tokens))
    if denom == 0:
        return 1.0
    dist = _edit_distance(p1.tokens, p2.tokens)
    return round(max(0.0, 1.0 - dist / denom), 4)


def _table_tree(html, include_text):
    """按后序编号记录节点标签、最左后代及关键根，合并格跨度属于标签。"""
    parser = _StructTokenParser(include_text=include_text)
    parser.feed(html or "")
    parser.close()
    labels, left, stack = [""], [0], []
    for token in parser.tokens:
        if token.startswith("</"):
            if not stack:
                raise ValueError("表格 HTML 闭合标记不匹配")
            label, first = stack.pop()
            if label[1:].split()[0].rstrip(">") != token[2:-1]:
                raise ValueError("表格 HTML 嵌套标记不匹配")
            labels.append(label)
            left.append(first)
        elif token.startswith("<"):
            stack.append((token, len(labels)))
        else:
            left.append(len(labels))
            labels.append(token)
    if stack:
        raise ValueError("表格 HTML 存在未闭合节点")
    roots = sorted({left[i]: i for i in range(1, len(left))}.values())
    return labels, left, roots


def compute_teds_struct(pred_html: str, gt_html: str, *, include_text: bool = False) -> float:
    """有序树编辑距离（Zhang–Shasha），插入、删除、改标签各计 1。"""
    try:
        a, la, ka = _table_tree(pred_html, include_text)
        b, lb, kb = _table_tree(gt_html, include_text)
    except ValueError:
        return 0.0
    n, m = len(a)-1, len(b)-1
    if not n or not m or la[n] != 1 or lb[m] != 1:
        return 0.0
    if a == b and la == lb:
        return 1.0
    tree = [[0]*(m+1) for _ in range(n+1)]
    for i in ka:
        for j in kb:
            x0, y0 = la[i]-1, lb[j]-1
            forest = [[0]*(j-y0+1) for _ in range(i-x0+1)]
            forest[0] = list(range(j-y0+1))
            for x in range(x0+1, i+1):
                u = x-x0
                forest[u][0] = u
                for y in range(y0+1, j+1):
                    v = y-y0
                    edit = 1 + min(forest[u-1][v], forest[u][v-1])
                    if la[x] == la[i] and lb[y] == lb[j]:
                        cost = forest[u-1][v-1] + int(a[x] != b[y])
                        tree[x][y] = min(edit, cost)
                    else:
                        cost = forest[la[x]-1-x0][lb[y]-1-y0] + tree[x][y]
                    forest[u][v] = min(edit, cost)
    return round(max(0.0, 1 - tree[n][m]/max(n,m)), 4)


def compute_merge_acc(pred_cells: list[dict[str, Any]], gt_cells: list[dict[str, Any]]) -> float:
    """计算合并单元格 `(row, col, rowspan, colspan)` 精确匹配准确率 MergeAcc ∈ [0, 1]。"""
    def _extract_spans(cells: list[dict[str, Any]], only_merged: bool) -> set[tuple[int, int, int, int]]:
        out = set()
        for c in cells or []:
            rs = int(c.get("rowspan", 1) or 1)
            cs = int(c.get("colspan", 1) or 1)
            if only_merged and rs <= 1 and cs <= 1:
                continue
            out.add((int(c["row"]), int(c["col"]), rs, cs))
        return out

    gt_merged = _extract_spans(gt_cells, only_merged=True)
    if gt_merged:
        pred_merged = _extract_spans(pred_cells, only_merged=True)
        hits = len(pred_merged & gt_merged)
        return round(hits / len(gt_merged | pred_merged), 4)

    gt_all = _extract_spans(gt_cells, only_merged=False)
    if not gt_all:
        return 1.0
    pred_all = _extract_spans(pred_cells, only_merged=False)
    return round(len(pred_all & gt_all) / len(pred_all | gt_all), 4)


def bbox_iou(a: list[float], b: list[float]) -> float:
    ix0 = max(float(a[0]), float(b[0]))
    iy0 = max(float(a[1]), float(b[1]))
    ix1 = min(float(a[2]), float(b[2]))
    iy1 = min(float(a[3]), float(b[3]))
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    if inter <= 0.0:
        return 0.0
    area_a = max(1e-6, (float(a[2]) - float(a[0])) * (float(a[3]) - float(a[1])))
    area_b = max(1e-6, (float(b[2]) - float(b[0])) * (float(b[3]) - float(b[1])))
    return inter / max(1e-6, area_a + area_b - inter)


def _percentile(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(math.ceil(q * len(s))) - 1))
    return float(s[idx])


def compute_bbox_metrics(
    pred_bboxes: list[list[float]],
    gt_bboxes: list[list[float]],
) -> dict[str, float]:
    """计算配对单元格框的 Mean IoU、中位 pt 偏差与 P95 pt 偏差。"""
    n = min(len(pred_bboxes), len(gt_bboxes))
    if n == 0:
        return {"count": 0, "mean_iou": 0.0, "median_pt_err": 0.0, "p95_pt_err": 0.0, "max_pt_err": 0.0}
    ious: list[float] = []
    pt_errs: list[float] = []
    for pb, gb in zip(pred_bboxes[:n], gt_bboxes[:n]):
        ious.append(bbox_iou(pb, gb))
        edge_err = max(abs(float(pb[i]) - float(gb[i])) for i in range(4))
        pt_errs.append(edge_err)
    return {
        "count": n,
        "mean_iou": round(sum(ious) / len(ious), 4),
        "median_pt_err": round(_percentile(pt_errs, 0.50), 3),
        "p95_pt_err": round(_percentile(pt_errs, 0.95), 3),
        "max_pt_err": round(max(pt_errs), 3),
    }


def evaluate_dataset_b(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """评测基准集 B（复杂合并表 TEDS-Struct / MergeAcc / bbox IoU & P95 pt / 工程符号与红章恢复）。"""
    teds_scores: list[float] = []
    merge_scores: list[float] = []
    all_pred_boxes: list[list[float]] = []
    all_gt_boxes: list[list[float]] = []
    missing_boxes = extra_boxes = incomplete_samples = 0
    sequence_scores = []
    sym_hit = sym_total = 0
    stamp_hit = stamp_total = 0

    for item in samples or []:
        if "pred_html" in item and "gt_html" in item:
            sequence_scores.append(compute_sequence_score(item["pred_html"], item["gt_html"]))
            teds_scores.append(compute_teds_struct(item["pred_html"], item["gt_html"]))
        if "pred_cells" in item and "gt_cells" in item:
            merge_scores.append(compute_merge_acc(item["pred_cells"], item["gt_cells"]))
        # 按样本边界及行列主键对齐，绝不让上一页的漏框抵消下一页的多框。
        def keyed_boxes(prefix):
            cells = item.get(prefix + "_cells") or []
            boxes = item.get(prefix + "_bboxes") or []
            result = {}
            for i, cell in enumerate(cells):
                key = (cell["row"], cell["col"])
                if key in result:
                    raise ValueError(f"表格格位重复：{key}")
                result[key] = boxes[i] if i < len(boxes) else None
            return result
        pred, gold = keyed_boxes("pred"), keyed_boxes("gt")
        incomplete_samples += int(not gold or not item.get("gt_html") or not item.get("pred_html"))
        missing_boxes += sum(not pred.get(k) or not v for k,v in gold.items())
        extra_boxes += len(pred.keys() - gold.keys()) + max(0, len(item.get("pred_bboxes") or [])-len(pred))
        for k, box in gold.items():
            if box and pred.get(k):
                all_pred_boxes.append(pred[k])
                all_gt_boxes.append(box)
        for s_pair in item.get("engineering_symbols") or []:
            sym_total += 1
            if str(s_pair.get("pred", "")).strip() == str(s_pair.get("gt", "")).strip():
                sym_hit += 1
        for st_pair in item.get("stamp_fields") or []:
            stamp_total += 1
            if str(st_pair.get("pred", "")).strip() == str(st_pair.get("gt", "")).strip():
                stamp_hit += 1

    bbox_stats = compute_bbox_metrics(all_pred_boxes, all_gt_boxes)
    bbox_stats.update(missing=missing_boxes, extra=extra_boxes)
    return {
        "sample_count": len(samples or []),
        "incomplete_samples": incomplete_samples,
        "sequence_score": sum(sequence_scores)/len(sequence_scores) if sequence_scores else None,
        "teds_struct": round(sum(teds_scores) / len(teds_scores), 4) if teds_scores else 0.0,
        "merge_acc": round(sum(merge_scores) / len(merge_scores), 4) if merge_scores else 0.0,
        "bbox": bbox_stats,
        "eng_sym_acc": round(sym_hit / sym_total, 4) if sym_total else None,
        "stamp_recovery": round(stamp_hit / stamp_total, 4) if stamp_total else None,
    }


def _same_reading(key, a, b):
    if isinstance(a, dict):
        a = a.get("value")
    if isinstance(b, dict):
        b = b.get("value")
    if not re.search(r"型号|牌号|标号|塔号|规格|编号|钢号|model|grade|tower_no|_id$", key, re.I):
        try:
            return math.isclose(float(a), float(b), rel_tol=0, abs_tol=1e-6)
        except (TypeError, ValueError):
            pass
    return str(a).strip().upper() == str(b).strip().upper()


def evaluate_dataset_c(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """评测基准集 C（<18px 小字号 VLM+OCR 双源交叉印证拦截率与 SER=0.00%）。"""
    total_divergent = 0
    intercepted = 0
    silent_errors = 0
    total_cases = false_consensus = missing_truth = missing_prediction = 0
    auto_count = 0

    for item in samples or []:
        vlm_fields = item.get("vlm_fields") or {}
        ocr_fields = item.get("ocr_fields") or {}
        gt_fields = item.get("gt_fields") or {}
        height_px = item.get("cell_height_px", 15.0)
        reconciled = reconcile_vlm_and_ocr(
            vlm_fields,
            ocr_fields,
            cell_height_px=height_px,
            min_safe_height_px=18.0,
        )
        missing_prediction += len(set(gt_fields) - set(reconciled))
        for k, rec in reconciled.items():
            total_cases += 1
            v_val = vlm_fields.get(k)
            o_val = ocr_fields.get(k)
            gt_val = gt_fields.get(k)
            h = height_px.get(k) if isinstance(height_px, dict) else height_px
            small = h is None or not math.isfinite(float(h)) or float(h) < 18
            is_divergent = small and rec.get("ocr_value") not in (None, "") and not _same_reading(k, v_val, o_val)
            if is_divergent:
                total_divergent += 1
                if rec.get("status") == "conflict":
                    intercepted += 1
            if gt_val is None:
                missing_truth += 1
                continue
            wrong = not _same_reading(k, rec.get("value"), gt_val)
            if rec.get("status") == "vlm_verified" and wrong:
                false_consensus += 1
            if rec.get("status") == "confirmed":
                auto_count += 1
                silent_errors += int(wrong)

    intercept_rate = round(intercepted / total_divergent, 4) if total_divergent else None
    ser = round(silent_errors / auto_count, 4) if auto_count else None
    return {
        "case_count": total_cases,
        "sample_count": len(samples or []),
        "false_consensus": false_consensus,
        "missing_truth": missing_truth,
        "missing_prediction": missing_prediction,
        "auto_count": auto_count,
        "divergent_count": total_divergent,
        "intercepted_count": intercepted,
        "intercept_rate": intercept_rate,
        "silent_errors": silent_errors,
        "ser": ser,
    }


def build_smoke_datasets() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """内置脱敏合成冒烟评测样本（基准集 B + 基准集 C），用于 CI 与快速验收。"""
    html_gt = (
        "<table><tbody>"
        '<tr><td rowspan="2">基础型号</td><td colspan="2">混凝土(m³)</td><td colspan="2">钢筋(kg)</td></tr>'
        "<tr><td>本体C25</td><td>垫层C15</td><td>HRB400</td><td>HPB300</td></tr>"
        "<tr><td>WK1490(8.5)</td><td>12.40</td><td>0.00</td><td>1185.50</td><td>215.20</td></tr>"
        "</tbody></table>"
    )
    cells_gt = [
        {"row": 0, "col": 0, "rowspan": 2, "colspan": 1},
        {"row": 0, "col": 1, "rowspan": 1, "colspan": 2},
        {"row": 0, "col": 3, "rowspan": 1, "colspan": 2},
        {"row": 1, "col": 1, "rowspan": 1, "colspan": 1},
        {"row": 1, "col": 2, "rowspan": 1, "colspan": 1},
        {"row": 1, "col": 3, "rowspan": 1, "colspan": 1},
        {"row": 1, "col": 4, "rowspan": 1, "colspan": 1},
    ]
    gt_boxes = [
        [40.0, 60.0, 120.0, 100.0],
        [120.0, 60.0, 260.0, 80.0],
        [260.0, 60.0, 400.0, 80.0],
        [120.0, 80.0, 190.0, 100.0],
        [190.0, 80.0, 260.0, 100.0],
        [260.0, 80.0, 330.0, 100.0],
        [330.0, 80.0, 400.0, 100.0],
    ]
    pred_boxes = [
        [40.8, 60.4, 119.5, 99.6],
        [120.5, 59.7, 260.9, 80.5],
        [259.6, 60.2, 400.8, 80.4],
        [120.4, 80.3, 189.7, 100.6],
        [190.5, 79.8, 260.7, 100.4],
        [260.5, 79.8, 330.7, 100.4],
        [330.6, 79.9, 400.3, 100.2],
    ]
    bench_b = [
        {
            "id": "smoke_b_01",
            "pred_html": html_gt,
            "gt_html": html_gt,
            "pred_cells": [dict(cell) for cell in cells_gt],
            "gt_cells": cells_gt,
            "pred_bboxes": pred_boxes,
            "gt_bboxes": gt_boxes,
            "engineering_symbols": [
                {"pred": "Φ18@200", "gt": "Φ18@200"},
                {"pred": "HRB400", "gt": "HRB400"},
                {"pred": "HPB300", "gt": "HPB300"},
            ],
            "stamp_fields": [
                {"pred": "12.40", "gt": "12.40"},
                {"pred": "1185.50", "gt": "1185.50"},
            ],
        }
    ]
    bench_c = [
        {
            "id": "smoke_c_01_range_misread",
            "cell_height_px": 15.0,
            "vlm_fields": {"tower_weight": "13.0-25.7t", "concrete_m3": 18.0},
            "ocr_fields": {"tower_weight": "13.9-28.7t", "concrete_m3": 18.8},
            "gt_fields": {"tower_weight": "13.9-28.7t", "concrete_m3": 18.8},
        },
        {
            "id": "smoke_c_02_matched",
            "cell_height_px": 16.0,
            "vlm_fields": {"hrb400_kg": 1185.5},
            "ocr_fields": {"hrb400_kg": 1185.5},
            "gt_fields": {"hrb400_kg": 1185.5},
        },
    ]
    return bench_b, bench_c


def check_strict_gate(report: dict[str, Any]) -> tuple[bool, list[str]]:
    """对照设计方案 §7.1 KPI-05/06/08 红线门槛做严格门禁检查。"""
    failures: list[str] = []
    rb = report.get("dataset_b") or {}
    rc = report.get("dataset_c") or {}

    if not rb.get("sample_count") or not rc.get("case_count"):
        failures.append("缺少 B 或 C 有效样本")
    bb = rb.get("bbox") or {}
    if not bb.get("count") or bb.get("missing") or bb.get("extra") or rb.get("incomplete_samples"):
        failures.append("表结构或单元格定位框不完整")
    for key, threshold in (("eng_sym_acc", 0.96), ("stamp_recovery", 0.90)):
        if (rb.get(key) or 0) < threshold:
            failures.append(f"{key} 缺测或不达标")
    if rc.get("false_consensus") or rc.get("missing_truth") or rc.get("missing_prediction"):
        failures.append("出现双源同错、真值缺失或漏提")
    if report.get("mode") == "release":
        if rb.get("sample_count", 0) < 30 or bb.get("count", 0) < 500 or rc.get("sample_count", 0) < 15:
            failures.append("发布验收至少需要 30 页 B、500 个框、15 组 C")
        if not report.get("model_version") or not report.get("sample_manifest_valid"):
            failures.append("缺少模型版本、唯一样本 ID 或真实样本清单")
    if rb.get("sample_count", 0) > 0:
        if float(rb.get("teds_struct", 0.0)) < 0.92:
            failures.append(f"TEDS-Struct={rb.get('teds_struct')} < 0.92")
        if float(rb.get("merge_acc", 0.0)) < 0.92:
            failures.append(f"MergeAcc={rb.get('merge_acc')} < 0.92")
        bb = rb.get("bbox") or {}
        if bb.get("count", 0) > 0:
            if float(bb.get("mean_iou", 0.0)) < 0.85:
                failures.append(f"Mean IoU={bb.get('mean_iou')} < 0.85")
            if float(bb.get("p95_pt_err", 99.0)) > 3.0:
                failures.append(f"P95 pt err={bb.get('p95_pt_err')} > 3.0pt")
    if rc.get("case_count", 0) > 0:
        if float(rc.get("intercept_rate") or 0.0) < 1.0:
            failures.append(f"<18px intercept_rate={rc.get('intercept_rate')} < 1.0")
        if int(rc.get("silent_errors", 0)) > 0:
            failures.append(f"SER violation: silent_errors={rc.get('silent_errors')} > 0")
    return len(failures) == 0, failures


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PowerCostingAI OCR 表格结构与 <18px 交叉印证评测 CLI")
    parser.add_argument("--dataset-b", default="", help="基准集 B JSON 路径（合并表/bbox/红章/SHX）")
    parser.add_argument("--dataset-c", default="", help="基准集 C JSON 路径（<18px VLM+OCR 对抗集）")
    parser.add_argument("--smoke", action="store_true", help="使用内置脱敏合成基准集运行冒烟评测")
    parser.add_argument("--out", default="", help="评测结果 JSON 输出路径")
    parser.add_argument("--strict-gate", action="store_true", help="开启 KPI-05/06/08 严格门禁（未过返回非 0）")
    parser.add_argument("--model-version", default="", help="发布评测的实际引擎和模型版本")
    args = parser.parse_args(argv)
    if args.strict_gate and not args.smoke and not (args.dataset_b and args.dataset_c):
        parser.error("发布门禁必须同时指定 --dataset-b 和 --dataset-c，合成测试请显式使用 --smoke")

    if args.smoke or (not args.dataset_b and not args.dataset_c):
        bench_b, bench_c = build_smoke_datasets()
    else:
        bench_b = json.loads(Path(args.dataset_b).read_text(encoding="utf-8")) if args.dataset_b else []
        bench_c = json.loads(Path(args.dataset_c).read_text(encoding="utf-8")) if args.dataset_c else []

    sample_ids = [item.get("id") for item in bench_b + bench_c]
    report: dict[str, Any] = {
        "mode": "smoke" if args.smoke or not (args.dataset_b or args.dataset_c) else "release",
        "model_version": args.model_version,
        "sample_manifest_valid": bool(sample_ids) and all(sample_ids) and len(set(sample_ids)) == len(sample_ids)
            and not any(str(k).startswith("smoke_") for k in sample_ids),
        "dataset_b": evaluate_dataset_b(bench_b),
        "dataset_c": evaluate_dataset_c(bench_c),
    }
    passed, failures = check_strict_gate(report)
    report["gate_passed"] = passed
    report["gate_failures"] = failures

    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(rendered, encoding="utf-8")
    print(rendered)

    if args.strict_gate and not passed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
