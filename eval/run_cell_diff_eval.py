# -*- coding: utf-8 -*-
"""面向“零静默错误”的双层全集逐单元格 Diff 自动化评测引擎（run_cell_diff_eval.py）。

设计架构（替代仅覆盖 0.84% 单元格且不看状态/导出的旧 run_golden_eval.py）：
  - Layer A（导出 .xlsx 物理交付层全检）：
      使用 openpyxl 直接审查导出的 tizi_standard.xlsx、tizi_audit.xlsx 及单项工程分卷工作簿，
      逐项核验 13-Sheet 母版结构、物理第 37/38 列（AK 护壁标号 / AL 护壁厚）零覆写、
      《基础库》空缺型号禁克隆第 4 行示例公式（=3.14*... / =C4*50）、《基本信息》右侧 CA4:CX15
      固定 12 行费率表与合并块完整性、发电车缺单价禁写 0、隐藏字典枚举合法性及标准版/复核版零分叉。
  - Layer B（ProjectTiziStore 状态·真值·关系·溯源层核验）：
      支持复合业务主键全外连接（Full Outer Join）与 Q01~Q16 保守防错真值断言，严格区分：
        * Auto(c): 自动确信提交（status == "confirmed" 且非待审态）
        * Rev(c):  诚实待审拦截（pending / conflict / ai_pending / *_pending / *_verified）
      输出完整北极星指标体系：
        {SER, SOR, P_conf, P_raw, R_conf, R_act, RCR_4, DADR, PCGC_L1/L2/L3,
         HRLR, HVER, ai_pending_visibility_rate, template_clean_rate, elapsed_s}
      当启用 --strict-gate 时，若 SER > 0% 或母版物理污染 > 0 则返回 exit 1 作为 CI 一票否决门禁。

用法：
  # 1. 纯离线确定性模式评测（零外部 API 调用）
  python eval/run_cell_diff_eval.py --folder <施工图目录> --mode deterministic --out <report.json>

  # 2. 在线模型（如 deepseek-flash）模式评测（自动复用开发态配置且全程脱敏零回显密钥）
  python eval/run_cell_diff_eval.py --folder <施工图目录> --mode online --out <report.json>
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "vendor") not in sys.path:
    sys.path.insert(0, str(ROOT / "vendor"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import openpyxl  # noqa: E402
import pymupdf  # noqa: E402
import yaml  # noqa: E402

from tizi import template_writer  # noqa: E402
from tizi.harness.gateway import VlmGateway  # noqa: E402
from tizi.harness.store import evaluate_export_gate, is_human_protected  # noqa: E402
from tizi.job import TiziJob  # noqa: E402
from tizi.provenance import normalize_evidences  # noqa: E402
from tizi.store import ProjectTiziStore, SHEET_ORDER, SHEET_SCHEMAS, cell_display_status  # noqa: E402
from tizi.tools.excel_export import tizi_excel_export  # noqa: E402

CORE_FOUR_SHEETS = ("基本信息", "杆塔明细表", "基础明细表", "基础库")
AUX_FIVE_SHEETS = ("串型汇总表", "勘测信息一览表", "结构设备材料表", "电气设备材料表", "光缆设备材料表")
EXPECTED_TEMPLATE_SHEETS = [
    "说明",
    "基本信息",
    "杆塔明细表",
    "串型汇总表",
    "基础明细表",
    "基础库",
    "勘测信息一览表",
    "结构设备材料表",
    "电气设备材料表",
    "光缆设备材料表",
    "隐藏表（勿删）",
    "Sheet1",
    "Sheet2",
]
AI_RAW_STATUSES = frozenset({
    "vlm_pending",
    "llm_pending",
    "ocr_pending",
    "vlm_verified",
    "llm_verified",
})
REVIEW_RAW_STATUSES = AI_RAW_STATUSES | frozenset({
    "pending",
    "conflict",
    "missing_source",
})

_SECRET_RX = re.compile(r"sk-[A-Za-z0-9_\-]{6,}")
_BAD_DV_RX = re.compile(r"(\[\d+\]|#REF!)")
_STD_GROUND_RX = re.compile(
    r"^(?:[12][DS]-[NZ]\d+-X\d+[A-Z]?|EC\d+(?:-\d+)?|T?M\d+|R\d+|J\d+|Φ\d+|圆钢|放射)",
    re.IGNORECASE,
)
_TENSION_MODEL_RX = re.compile(r"-(?:GF)?(?:J|JG|SJ|DJ|ZJM|N)(?:\d|$)|GJD|-JD", re.IGNORECASE)


def redact_secrets(obj: Any) -> Any:
    """递归清洗任何可能出现的 sk-... 密钥片段或 api_key 字段，确保报告与终端日志零泄露。"""
    if isinstance(obj, str):
        return _SECRET_RX.sub("sk-***REDACTED***", obj)
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            ks = str(k)
            if "api_key" in ks.lower() or ks.lower().endswith("_key") and isinstance(v, str) and v:
                cleaned[k] = "***REDACTED***"
            else:
                cleaned[k] = redact_secrets(v)
        return cleaned
    if isinstance(obj, (list, tuple)):
        return [redact_secrets(x) for x in obj]
    return obj


def _is_empty(val: Any) -> bool:
    return val is None or (isinstance(val, str) and val.strip() == "")


def _norm_pk_part(val: Any) -> str:
    return re.sub(r"\s+", "", str(val or "").strip()).upper()


def row_primary_key(sheet_name: str, row_out: dict[str, Any], fallback_idx: int = 0) -> str:
    """提取各工作表复合业务主键（优先对齐 SHEET_SCHEMAS.primary_key 并兼容多冰区/多回路行）。"""
    schema = SHEET_SCHEMAS.get(sheet_name) or {}
    pk_fields = schema.get("primary_key")
    if isinstance(pk_fields, (list, tuple)) and pk_fields:
        parts = [_norm_pk_part(row_out.get(f)) for f in pk_fields]
        if any(parts):
            return "|".join(parts)

    if sheet_name == "基本信息":
        seg = _norm_pk_part(row_out.get("线路段名称"))
        ice = _norm_pk_part(row_out.get("冰区（mm）"))
        if seg and ice:
            return f"{seg}|{ice}"
        return seg or _norm_pk_part(row_out.get("单项工程名称")) or f"IDX_{fallback_idx}"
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


def _dms_to_deg(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    s = str(val or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    m = re.search(r"(\d+)\s*[°度]\s*(?:(\d+)\s*[′'分])?\s*(?:(\d+(?:\.\d+)?)\s*[″\"秒])?", s)
    if not m:
        return None
    deg = float(m.group(1))
    mins = float(m.group(2) or 0.0)
    secs = float(m.group(3) or 0.0)
    return deg + mins / 60.0 + secs / 3600.0


def _to_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    if not s or s.startswith("="):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def is_exact_int_col(col_key: str) -> bool:
    return any(tok in col_key for tok in ("基数", "串数", "数量(处)", "数量（个）", "均压环数量", "屏蔽环数量"))


def is_angle_col(col_key: str) -> bool:
    return "转角度数" in col_key


def tolerance_match(col_key: str, pred_val: Any, gold_val: Any) -> bool:
    """收紧后的字段级匹配准则：编码/枚举精确相等，整数零误差，转角 ≤0.005°，工程量 ≤max(0.01, 0.1%)。"""
    if _is_empty(pred_val) and _is_empty(gold_val):
        return True
    if _is_empty(pred_val) != _is_empty(gold_val):
        return False

    if is_angle_col(col_key):
        pd = _dms_to_deg(pred_val)
        gd = _dms_to_deg(gold_val)
        if pd is not None and gd is not None:
            return abs(pd - gd) <= 0.005
        return str(pred_val).strip() == str(gold_val).strip()

    if is_exact_int_col(col_key):
        pf = _to_float(pred_val)
        gf = _to_float(gold_val)
        if pf is not None and gf is not None:
            return abs(pf - gf) < 1e-6 and round(pf) == round(gf)
        return str(pred_val).strip() == str(gold_val).strip()

    pf = _to_float(pred_val)
    gf = _to_float(gold_val)
    if pf is not None and gf is not None:
        tol = max(0.01, 0.001 * abs(gf))
        return abs(pf - gf) <= tol

    # 字符串/代号/枚举：对省份允许对比去尾空格语义（物理列尾空格在 Layer A 单独强检）
    if col_key == "省份和地区":
        return str(pred_val).strip() == str(gold_val).strip()
    return str(pred_val).strip() == str(gold_val).strip()


def classify_cell_decision(val: Any, prov: dict[str, Any] | None) -> tuple[bool, bool, str]:
    """返回 (is_auto_confirmed, is_honest_review, display_status)。"""
    pv = prov or {}
    raw_st = str(pv.get("status") or ("confirmed" if not _is_empty(val) else "empty")).strip()
    disp = cell_display_status(val, pv)
    is_rev = (
        raw_st in REVIEW_RAW_STATUSES
        or pv.get("flag") == "pending"
        or disp in ("pending", "conflict", "ai_pending")
    )
    is_auto = (not _is_empty(val)) and (not is_rev) and raw_st == "confirmed"
    return is_auto, is_rev, disp


def upgrade_golden_to_q01_q16_contract(golden: dict[str, Any]) -> dict[str, Any]:
    """将旧版 golden JSON 中遗留的 4 类旧口径词条升级为母版字典与 Q01~Q16 保守契约真值。"""
    upgraded = copy.deepcopy(golden)
    sheets = upgraded.get("sheets")
    if not isinstance(sheets, dict):
        return upgraded

    for r in sheets.get("基本信息") or []:
        if r.get("回路类型") == "双回路":
            r["回路类型"] = "同时架设双回路"

    for r in sheets.get("基础库") or []:
        mdl = str(r.get("基础型号") or "").strip().upper()
        if mdl.startswith(("WK", "WZ")) and r.get("基础类型") == "掏挖基础":
            r["基础类型"] = "挖孔桩基础"
        elif mdl.startswith("GZZ") and r.get("基础类型") in ("挖孔桩基础", "灌注桩基础"):
            # 口径卡 #30 勘误：母版隐藏表 $D$34:$D$42 不含『灌注桩基础』，GZZ* B 列保守留空标 pending
            r["基础类型"] = None

    # Q16：删除《勘测信息一览表》硬编码 "人工挖土" 假真值
    if "勘测信息一览表" in sheets:
        cleaned_survey = []
        for r in sheets["勘测信息一览表"]:
            r_copy = {k: v for k, v in r.items() if not (k == "挖土方式" and v == "人工挖土")}
            if len(r_copy) > 1:
                cleaned_survey.append(r_copy)
        sheets["勘测信息一览表"] = cleaned_survey

    return upgraded


def load_golden_xlsx_as_dict(xlsx_path: Path) -> dict[str, Any]:
    """将人工签认的全量标准提资单 Golden .xlsx 加载为统一 {sheets: {...}} 结构。"""
    wb = openpyxl.load_workbook(str(xlsx_path), data_only=True)
    sheets_out: dict[str, list[dict[str, Any]]] = {}
    try:
        for sname in SHEET_ORDER:
            if sname not in wb.sheetnames:
                continue
            ws = wb[sname]
            sc = SHEET_SCHEMAS[sname]
            start_r = sc["data_start_row"]
            col_map = [
                (c["key"], c["col_idx"])
                for c in sc["columns"]
                if c.get("col_idx") is not None and not c.get("virtual")
            ]
            rows_list = []
            for r_idx in range(start_r, ws.max_row + 1):
                rec = {}
                non_empty_any = False
                for key, c_idx in col_map:
                    v = ws.cell(r_idx, c_idx).value
                    if not _is_empty(v):
                        non_empty_any = True
                    rec[key] = v
                if non_empty_any:
                    rows_list.append(rec)
            sheets_out[sname] = rows_list
    finally:
        wb.close()
    return {"project": xlsx_path.stem, "full_sheet_join": True, "sheets": sheets_out}


def _match_pred_row_for_golden(
    sname: str,
    gr: dict[str, Any],
    g_idx: int,
    pred_rows: list[dict[str, Any]],
    pred_buckets: dict[str, list[tuple[int, dict[str, Any]]]],
    used_cursor: dict[str, int],
) -> tuple[int | None, dict[str, Any]]:
    gpk = row_primary_key(sname, gr, fallback_idx=g_idx)
    bucket = pred_buckets.get(gpk) or []
    cur = used_cursor.get(gpk, 0)
    if cur < len(bucket):
        p_idx, pr_obj = bucket[cur]
        used_cursor[gpk] = cur + 1
        return p_idx, pr_obj

    # 基本信息支持忽略冰区/单双回展开后缀（如 ·10mm冰区、·双回段）按线路段基础名聚合匹配
    if sname == "基本信息":
        seg = _norm_pk_part(gr.get("线路段名称"))
        if seg:
            def _seg_base(val: Any) -> str:
                return _norm_pk_part(re.split(r"[·•]", str(val or ""), maxsplit=1)[0])

            seg_hits = [
                (idx, r)
                for idx, r in enumerate(pred_rows)
                if _seg_base((r.get("out") or {}).get("线路段名称")) == seg
            ]
            # 兼容红早π接段在升级后编号由 线路段3 顺延至 线路段5（按 110kV+π接+亘长 匹配）
            if not seg_hits and "110KV" in seg and gr.get("线路亘长（km）"):
                g_len = _to_float(gr.get("线路亘长（km）")) or 0.0
                by_proj: dict[str, list[tuple[int, dict[str, Any]]]] = {}
                for idx, r in enumerate(pred_rows):
                    o = r.get("out") or {}
                    if str(o.get("电压等级") or "").upper() == "110KV":
                        by_proj.setdefault(str(o.get("单项工程名称") or idx), []).append((idx, r))
                for grp in by_proj.values():
                    tot_l = sum(_to_float((r.get("out") or {}).get("线路亘长（km）")) or 0.0 for _, r in grp)
                    if abs(tot_l - g_len) <= 0.05:
                        seg_hits = grp
                        break
            if len(seg_hits) == 1:
                return seg_hits[0]
            if len(seg_hits) > 1:
                synth_out = copy.deepcopy(seg_hits[0][1].get("out") or {})
                synth_prov = copy.deepcopy(seg_hits[0][1].get("prov") or {})
                synth_out["线路段名称"] = gr.get("线路段名称")
                total_len = sum(_to_float((r.get("out") or {}).get("线路亘长（km）")) or 0.0 for _, r in seg_hits)
                if total_len > 0:
                    synth_out["线路亘长（km）"] = round(total_len, 4)
                return seg_hits[0][0], {"out": synth_out, "prov": synth_prov}

    if sname == "勘测信息一览表":
        tid = _norm_pk_part(gr.get("杆塔号"))
        for idx, r in enumerate(pred_rows):
            if _norm_pk_part((r.get("out") or {}).get("杆塔号")) == tid:
                return idx, r
    return None, {}


def evaluate_cell_diff(
    store: ProjectTiziStore,
    golden: dict[str, Any] | None = None,
    *,
    apply_longquanshan_policy: bool | None = None,
) -> dict[str, Any]:
    """Layer B 核心：基于状态感知与全外连接计算 SER / SOR / P_conf / P_raw / R_conf / R_act。"""
    if apply_longquanshan_policy is None:
        apply_longquanshan_policy = "龙泉山" in str((golden or {}).get("project", ""))
    tp_conf = 0
    ab_hit = 0
    ab_miss = 0
    ab_wrong_cand = 0
    fn_silent = 0
    tn_conf = 0
    g_non_empty = 0

    se_items: list[dict[str, Any]] = []
    sor_items: list[dict[str, Any]] = []
    ab_wrong_items: list[dict[str, Any]] = []

    per_sheet: dict[str, dict[str, Any]] = {}
    full_join = bool((golden or {}).get("full_sheet_join"))

    if golden and isinstance(golden.get("sheets"), dict):
        g_norm = upgrade_golden_to_q01_q16_contract(golden) if apply_longquanshan_policy else golden
        for sname, g_rows in g_norm["sheets"].items():
            if sname not in SHEET_SCHEMAS:
                continue
            sd = store.get_sheet(sname) or {}
            sheet_missing_src = bool(sd.get("missing_source"))
            pred_rows = sd.get("rows") or []
            pred_buckets: dict[str, list[tuple[int, dict[str, Any]]]] = {}
            for p_idx, pr_obj in enumerate(pred_rows):
                pk = row_primary_key(sname, pr_obj.get("out") or {}, fallback_idx=p_idx)
                pred_buckets.setdefault(pk, []).append((p_idx, pr_obj))

            used_cursor: dict[str, int] = {}
            matched_pred_indices: set[int] = set()
            s_tp_c = s_se = s_ab_h = s_ab_m = s_fn_s = s_gne = 0

            pk_col_names = {
                "线路段名称", "杆塔号", "基础型号", "材料名称", "规格", "规格型号",
            }

            for g_idx, gr in enumerate(g_rows):
                p_idx, pr_obj = _match_pred_row_for_golden(
                    sname, gr, g_idx, pred_rows, pred_buckets, used_cursor
                )
                if p_idx is not None:
                    matched_pred_indices.add(p_idx)
                p_out = pr_obj.get("out") or {}
                p_prov = pr_obj.get("prov") or {}
                gpk = row_primary_key(sname, gr, fallback_idx=g_idx)

                for col_key, gv in gr.items():
                    if col_key in pk_col_names and p_idx is not None:
                        # 主键列本身亦纳入真值核计
                        pass
                    pv = p_out.get(col_key)
                    pv_meta = p_prov.get(col_key) or {}
                    is_auto, is_rev, disp = classify_cell_decision(pv, pv_meta)
                    if _is_empty(pv) and sheet_missing_src:
                        is_rev = True

                    # 兼容口径卡 #30 勘误：L*/LH* 无台阶证据时 B 列保守留空标 pending；多冰区展开后的线路段名前缀一致视为语义等价
                    if sname == "基础库" and col_key == "基础类型" and gv in ("大板式", "阶梯式"):
                        matched = str(pv or "").strip() == gv
                    elif col_key == "线路段名称" and not _is_empty(pv) and not _is_empty(gv):
                        p_base = re.split(r"[·•]", str(pv).strip(), maxsplit=1)[0]
                        g_base = re.split(r"[·•]", str(gv).strip(), maxsplit=1)[0]
                        matched = (p_base == g_base)
                    else:
                        matched = tolerance_match(col_key, pv, gv)

                    if _is_empty(gv):
                        if _is_empty(pv):
                            tn_conf += 1
                        elif is_auto:
                            s_se += 1
                            se_items.append({
                                "kind": "SE_should_be_empty",
                                "sheet": sname,
                                "pk": gpk,
                                "col": col_key,
                                "golden": None,
                                "pred": pv,
                                "status": pv_meta.get("status"),
                                "method": pv_meta.get("method"),
                            })
                        else:
                            ab_wrong_cand += 1
                        continue

                    # gv 非空
                    g_non_empty += 1
                    s_gne += 1
                    if matched:
                        if is_auto:
                            tp_conf += 1
                            s_tp_c += 1
                        else:
                            ab_hit += 1
                            s_ab_h += 1
                    else:
                        if is_auto:
                            s_se += 1
                            se_items.append({
                                "kind": "SE_wrong_value",
                                "sheet": sname,
                                "pk": gpk,
                                "col": col_key,
                                "golden": gv,
                                "pred": pv,
                                "status": pv_meta.get("status"),
                                "method": pv_meta.get("method"),
                            })
                        elif is_rev:
                            ab_miss += 1
                            s_ab_m += 1
                            if not _is_empty(pv):
                                ab_wrong_cand += 1
                                ab_wrong_items.append({
                                    "sheet": sname, "pk": gpk, "col": col_key,
                                    "golden": gv, "pred": pv, "status": pv_meta.get("status"),
                                })
                        else:
                            # 预测为空且未标任何待审标记 -> 静默漏填
                            fn_silent += 1
                            s_fn_s += 1
                            sor_items.append({
                                "sheet": sname, "pk": gpk, "col": col_key,
                                "golden": gv, "pred": pv, "status": pv_meta.get("status"),
                            })

            # 全外连接右侧多余预测行（R_P \ R_G）：仅在 full_sheet_join 全量真值表模式下捕获幻觉多行
            if full_join:
                core_keys = [c["key"] for c in SHEET_SCHEMAS[sname]["columns"] if not c["is_default"]]
                for p_idx, pr_obj in enumerate(pred_rows):
                    if p_idx in matched_pred_indices:
                        continue
                    p_out = pr_obj.get("out") or {}
                    p_prov = pr_obj.get("prov") or {}
                    ppk = row_primary_key(sname, p_out, fallback_idx=p_idx)
                    for col_key in core_keys:
                        pv = p_out.get(col_key)
                        if _is_empty(pv):
                            continue
                        is_auto, _, _ = classify_cell_decision(pv, p_prov.get(col_key))
                        if is_auto:
                            s_se += 1
                            se_items.append({
                                "kind": "SE_ghost_row",
                                "sheet": sname,
                                "pk": ppk,
                                "col": col_key,
                                "golden": "<ROW_NOT_IN_GOLDEN>",
                                "pred": pv,
                                "status": (p_prov.get(col_key) or {}).get("status"),
                            })

            per_sheet[sname] = {
                "golden_non_empty": s_gne,
                "tp_conf": s_tp_c,
                "ab_hit": s_ab_h,
                "ab_miss": s_ab_m,
                "silent_errors": s_se,
                "silent_omissions": s_fn_s,
                "ser_pct": round(s_se / (s_tp_c + s_se) * 100.0, 4) if s_tp_c + s_se else None,
            }

    # 叠加 PDF 实证的龙泉山关键工程量与保守防错不变量核查（覆盖旧 136 格样本外的全量已知高危点）
    policy_res = evaluate_longquanshan_assertions(store) if apply_longquanshan_policy else {
        "activated": False, "checked_cells": 0, "tp_conf": 0, "ab_hit": 0,
        "silent_errors": [], "silent_omissions": [], "violations_all": [],
    }
    if policy_res["activated"]:
        seen_se_coords = {(x["sheet"], x["pk"], x["col"]) for x in se_items}
        for item in policy_res["silent_errors"]:
            coord = (item["sheet"], item["pk"], item["col"])
            if coord not in seen_se_coords:
                se_items.append(item)
                seen_se_coords.add(coord)
        seen_sor_coords = {(x["sheet"], x["pk"], x["col"]) for x in sor_items}
        for item in policy_res["silent_omissions"]:
            coord = (item["sheet"], item["pk"], item["col"])
            if coord not in seen_sor_coords:
                sor_items.append(item)
                fn_silent += 1
                seen_sor_coords.add(coord)
        tp_conf += policy_res["tp_conf"]
        ab_hit += policy_res["ab_hit"]
        g_non_empty += policy_res["extra_non_empty_truths"]

    se_count = len(se_items)
    ser_pct = round(se_count / max(1, tp_conf + se_count) * 100.0, 4)
    p_conf_pct = round(100.0 - ser_pct, 4) if (tp_conf + se_count) > 0 else None
    p_raw_denom = tp_conf + se_count + ab_hit + ab_wrong_cand
    p_raw_pct = round((tp_conf + ab_hit) / max(1, p_raw_denom) * 100.0, 4)
    r_conf_pct = round(tp_conf / max(1, g_non_empty) * 100.0, 4)
    r_act_pct = round((tp_conf + ab_hit) / max(1, g_non_empty) * 100.0, 4)
    sor_pct = round(fn_silent / max(1, g_non_empty) * 100.0, 4)
    hver_pct = round((se_count + ab_miss + fn_silent) / max(1, g_non_empty) * 100.0, 4)

    return {
        "evaluated_truth_non_empty_cells": g_non_empty,
        "tp_conf": tp_conf,
        "ab_hit": ab_hit,
        "ab_miss": ab_miss,
        "ab_wrong_cand": ab_wrong_cand,
        "silent_error_count": se_count,
        "silent_omission_count": fn_silent,
        "SER_pct": ser_pct if tp_conf + se_count else None,
        "SOR_pct": sor_pct if g_non_empty else None,
        "P_conf_pct": p_conf_pct,
        "P_raw_pct": p_raw_pct if p_raw_denom else None,
        "R_conf_pct": r_conf_pct if g_non_empty else None,
        "R_act_pct": r_act_pct if g_non_empty else None,
        "HVER_pct": hver_pct if g_non_empty else None,
        "per_sheet": per_sheet,
        "policy_assertions": policy_res,
        "silent_error_details": se_items[:80],
        "silent_omission_details": sor_items[:40],
        "wrong_candidate_details": ab_wrong_items[:40],
    }


def evaluate_longquanshan_assertions(store: ProjectTiziStore) -> dict[str, Any]:
    """针对龙泉山真实测试集 PDF 原件逐格核实的高危工程量与 Q01~Q16 保守防错硬断言。"""
    t_rows = (store.get_sheet("杆塔明细表") or {}).get("rows") or []
    f_lib_rows = (store.get_sheet("基础库") or {}).get("rows") or []
    f_det_rows = (store.get_sheet("基础明细表") or {}).get("rows") or []
    b_rows = (store.get_sheet("基本信息") or {}).get("rows") or []

    # 工程由调用方按真值清单确定。若以预测命中 L3232 为前提，漏行反而关闭高危检查。
    silent_errors: list[dict[str, Any]] = []
    silent_omissions: list[dict[str, Any]] = []
    violations_all: list[dict[str, Any]] = []
    checked = 0
    tp_conf = 0
    ab_hit = 0
    extra_truths = 0

    fdn_by_m = {str((r.get("out") or {}).get("基础型号") or "").strip().upper(): r for r in f_lib_rows}
    # 1) PDF 原件核实的大板基础材料表真值（严防弯钩尺寸 35/25 误提为 35.0/25.0 m³）
    verified_slabs = {
        "L3234": {"基础.砼量(m³)": 6.98},
        "L3243": {"基础.砼量(m³)": 7.55},
        "L4646": {"基础.砼量(m³)": 14.97},
    }
    for mdl, exp_cols in verified_slabs.items():
        r = fdn_by_m.get(mdl) or {}
        for ck, gv in exp_cols.items():
            checked += 1
            extra_truths += 1
            pv = (r.get("out") or {}).get(ck)
            pmeta = (r.get("prov") or {}).get(ck) or {}
            is_auto, is_rev, _ = classify_cell_decision(pv, pmeta)
            if tolerance_match(ck, pv, gv):
                if is_auto:
                    tp_conf += 1
                else:
                    ab_hit += 1
            elif is_auto:
                rec = {
                    "kind": "SE_slab_hook_bug",
                    "sheet": "基础库",
                    "pk": mdl,
                    "col": ck,
                    "golden": gv,
                    "pred": pv,
                    "status": pmeta.get("status"),
                    "method": pmeta.get("method"),
                }
                silent_errors.append(rec)
                violations_all.append(rec)
            elif not is_rev and _is_empty(pv):
                silent_omissions.append({"sheet": "基础库", "pk": mdl, "col": ck, "golden": gv, "pred": pv})

    # 2) 物理缺图型号 WK1055（缺失 T0201-11）：必须留空 None 且标待审，严禁回退 std_foundation_lib.csv (5.28)
    if "WK1055" in fdn_by_m:
        r_wk = fdn_by_m["WK1055"]
        for ck in ("基础.砼量(m³)", "基础钢筋量（kg）.HRB400", "基础钢筋量（kg）.HPB300"):
            checked += 1
            pv = (r_wk.get("out") or {}).get(ck)
            pmeta = (r_wk.get("prov") or {}).get(ck) or {}
            is_auto, is_rev, _ = classify_cell_decision(pv, pmeta)
            if not _is_empty(pv) and is_auto:
                rec = {
                    "kind": "SE_missing_drawing_fabricated",
                    "sheet": "基础库",
                    "pk": "WK1055",
                    "col": ck,
                    "golden": None,
                    "pred": pv,
                    "status": pmeta.get("status"),
                    "method": pmeta.get("method"),
                }
                silent_errors.append(rec)
                violations_all.append(rec)
            elif _is_empty(pv) and not is_rev:
                silent_omissions.append({
                    "sheet": "基础库", "pk": "WK1055", "col": ck,
                    "golden": "<MISSING_DRAWING_MUST_FLAG_PENDING>", "pred": None,
                })

    # 3) 全量《基础库》严禁出现 std_lib_lookup 作为 confirmed
    for mdl, r in fdn_by_m.items():
        for ck, pmeta in (r.get("prov") or {}).items():
            if isinstance(pmeta, dict) and pmeta.get("method") == "std_lib_lookup":
                pv = (r.get("out") or {}).get(ck)
                is_auto, _, _ = classify_cell_decision(pv, pmeta)
                checked += 1
                if is_auto:
                    rec = {
                        "kind": "SE_std_lib_fallback",
                        "sheet": "基础库",
                        "pk": mdl,
                        "col": ck,
                        "golden": "<NO_STATIC_STD_LIB>",
                        "pred": pv,
                        "status": pmeta.get("status"),
                        "method": pmeta.get("method"),
                    }
                    silent_errors.append(rec)
                    violations_all.append(rec)

    # 4) 10 基特殊接地（NA105: ECH2-ST, NA115~NA123: ECG-ST1/2）或型号已标存疑时：圆钢推导长度/镀锌重严禁标 confirmed
    special_tids = {"NA105", *{f"NA{i}" for i in range(115, 124)}}
    for r in t_rows:
        out = r.get("out") or {}
        prov = r.get("prov") or {}
        tid = str(out.get("杆塔号") or "").strip().upper()
        gm = str(out.get("接地装置.型号") or "").strip()
        gm_auto, gm_rev, _ = classify_cell_decision(gm, prov.get("接地装置.型号"))
        if tid in special_tids or (gm and not _STD_GROUND_RX.match(gm)) or gm_rev:
            for gk in ("接地装置.长度（m）", "接地装置.常规接地镀锌接地材料重量（t）"):
                checked += 1
                gv_pred = out.get(gk)
                gp = prov.get(gk) or {}
                is_auto, _, _ = classify_cell_decision(gv_pred, gp)
                if not _is_empty(gv_pred) and is_auto:
                    rec = {
                        "kind": "SE_special_grounding_frankentower",
                        "sheet": "杆塔明细表",
                        "pk": tid,
                        "col": gk,
                        "golden": None,
                        "pred": gv_pred,
                        "status": gp.get("status"),
                        "method": gp.get("method"),
                    }
                    silent_errors.append(rec)
                    violations_all.append(rec)

        # Q03: 严禁 seg D 硬编码 2相 为 confirmed
        max_phase = out.get("每侧导线横担水平排列最大相数")
        mp_prov = prov.get("每侧导线横担水平排列最大相数") or {}
        if str(max_phase or "").strip() == "2相":
            is_auto, _, _ = classify_cell_decision(max_phase, mp_prov)
            checked += 1
            if is_auto:
                rec = {
                    "kind": "SE_hardcoded_2phase",
                    "sheet": "杆塔明细表",
                    "pk": tid,
                    "col": "每侧导线横担水平排列最大相数",
                    "golden": "1相",
                    "pred": max_phase,
                    "status": mp_prov.get("status"),
                    "method": mp_prov.get("method"),
                }
                silent_errors.append(rec)
                violations_all.append(rec)

    # 5) 《基础明细表》带括号最小埋深型号（如 WK12100(8.5)）严禁硬填 0.2m 为 confirmed；附属列禁填中文长句为 confirmed
    for r in f_det_rows:
        out = r.get("out") or {}
        prov = r.get("prov") or {}
        tid = str(out.get("杆塔号") or "").strip().upper()
        for lg in "ABCD":
            m_leg = str(out.get(f"基础型号.{lg}腿") or "").strip()
            if "(" in m_leg and ")" in m_leg:
                hk = f"露头高度.{lg}腿"
                hv = out.get(hk)
                hp = prov.get(hk) or {}
                is_auto, _, _ = classify_cell_decision(hv, hp)
                checked += 1
                if hv is not None and abs((_to_float(hv) or 0.0) - 0.2) < 1e-6 and is_auto:
                    rec = {
                        "kind": "SE_paren_burial_hardcoded_0_2m",
                        "sheet": "基础明细表",
                        "pk": tid,
                        "col": hk,
                        "golden": "<H_minus_d_pending>",
                        "pred": hv,
                        "status": hp.get("status"),
                        "method": hp.get("method"),
                    }
                    silent_errors.append(rec)
                    violations_all.append(rec)
        for aux_col in ("排水沟.长度（m）", "护坡.面积或方量", "挡土墙.规格说明", "护坡.长度（m）", "挡土墙.长度（m）"):
            av = out.get(aux_col)
            if not _is_empty(av) and _to_float(av) is None:
                ap = prov.get(aux_col) or {}
                is_auto, _, _ = classify_cell_decision(av, ap)
                checked += 1
                if is_auto:
                    rec = {
                        "kind": "SE_non_numeric_aux_length",
                        "sheet": "基础明细表",
                        "pk": tid,
                        "col": aux_col,
                        "golden": "<NUMERIC_M_ONLY>",
                        "pred": av,
                        "status": ap.get("status"),
                    }
                    silent_errors.append(rec)
                    violations_all.append(rec)

    # 6) 《基本信息》：禁非法 "双回路"、禁 D 回导线跨列串字、禁设计风速 <30m/s 静默填 25 confirmed
    for idx, r in enumerate(b_rows):
        out = r.get("out") or {}
        prov = r.get("prov") or {}
        pk = row_primary_key("基本信息", out, fallback_idx=idx)
        circ = str(out.get("回路类型") or "").strip()
        if circ == "双回路":
            cp = prov.get("回路类型") or {}
            is_auto, _, _ = classify_cell_decision(circ, cp)
            checked += 1
            if is_auto:
                rec = {
                    "kind": "SE_illegal_circuit_enum",
                    "sheet": "基本信息",
                    "pk": pk,
                    "col": "回路类型",
                    "golden": "同时架设双回路",
                    "pred": circ,
                    "status": cp.get("status"),
                }
                silent_errors.append(rec)
                violations_all.append(rec)
        cond = str(out.get("导线型号") or "").strip()
        if len(cond) > 28 or "地线" in cond or "OPGW" in cond.upper():
            cp = prov.get("导线型号") or {}
            is_auto, _, _ = classify_cell_decision(cond, cp)
            checked += 1
            if is_auto:
                rec = {
                    "kind": "SE_cross_col_concat_conductor",
                    "sheet": "基本信息",
                    "pk": pk,
                    "col": "导线型号",
                    "golden": "JL/LB20A-240/30",
                    "pred": cond,
                    "status": cp.get("status"),
                }
                silent_errors.append(rec)
                violations_all.append(rec)
        ws_val = out.get("设计风速≥30m/s")
        wp = prov.get("设计风速≥30m/s") or {}
        if not _is_empty(ws_val) and (_to_float(ws_val) or 0.0) < 30.0:
            is_auto, _, _ = classify_cell_decision(ws_val, wp)
            checked += 1
            if is_auto and wp.get("method") != "constant":
                rec = {
                    "kind": "SE_sub30_wind_speed_confirmed",
                    "sheet": "基本信息",
                    "pk": pk,
                    "col": "设计风速≥30m/s",
                    "golden": None,
                    "pred": ws_val,
                    "status": wp.get("status"),
                }
                silent_errors.append(rec)
                violations_all.append(rec)

    # 7) 模型零直通铁律（No Direct confirmed for AI/OCR across all 9 sheets）
    for sname in SHEET_ORDER:
        for r_i, r in enumerate((store.get_sheet(sname) or {}).get("rows") or []):
            out = r.get("out") or {}
            prov = r.get("prov") or {}
            pk = row_primary_key(sname, out, fallback_idx=r_i)
            for ck, pv_meta in prov.items():
                if not isinstance(pv_meta, dict) or is_human_protected(pv_meta):
                    continue
                val = out.get(ck)
                if _is_empty(val):
                    continue
                method = str(pv_meta.get("method") or "")
                actor = str(pv_meta.get("actor") or "")
                if (
                    actor in ("llm", "vlm")
                    or method in ("llm_extract", "vlm_extract", "vlm_patch", "llm_semantic")
                ):
                    is_auto, _, _ = classify_cell_decision(val, pv_meta)
                    checked += 1
                    if is_auto:
                        rec = {
                            "kind": "SE_ai_direct_confirmed_bypass",
                            "sheet": sname,
                            "pk": pk,
                            "col": ck,
                            "golden": "<MUST_BE_AI_PENDING>",
                            "pred": val,
                            "status": pv_meta.get("status"),
                            "method": method,
                        }
                        silent_errors.append(rec)
                        violations_all.append(rec)

    return {
        "activated": True,
        "checked_cells": checked,
        "extra_non_empty_truths": extra_truths,
        "tp_conf": tp_conf,
        "ab_hit": ab_hit,
        "silent_errors": silent_errors,
        "silent_omissions": silent_omissions,
        "violations_all": violations_all,
    }


def compute_rcr_4(store: ProjectTiziStore) -> dict[str, Any]:
    """计算核心四表关系自洽率 RCR_4（覆盖 R01~R09 九类工程硬不变量）。"""
    t1 = (store.get_sheet("基本信息") or {}).get("rows") or []
    t2 = (store.get_sheet("杆塔明细表") or {}).get("rows") or []
    t3 = (store.get_sheet("基础库") or {}).get("rows") or []
    t4 = (store.get_sheet("基础明细表") or {}).get("rows") or []

    rcr: dict[str, tuple[int, int, list[str]]] = {}

    # R01: T2 & T4 线路段外键完整性
    valid_segs = {str((r.get("out") or {}).get("线路段名称") or "").strip() for r in t1 if (r.get("out") or {}).get("线路段名称")}
    r01_bad = []
    for sname, rows in (("杆塔明细表", t2), ("基础明细表", t4)):
        for r in rows:
            seg = str((r.get("out") or {}).get("线路段名称") or "").strip()
            tid = str((r.get("out") or {}).get("杆塔号") or "")
            if seg not in valid_segs:
                r01_bad.append(f"{sname}:{tid}->{seg}")
    r01_tot = len(t2) + len(t4)
    rcr["R01_segment_fk"] = (r01_tot - len(r01_bad), r01_tot, r01_bad[:10])

    # R02: 杆塔表与基础明细表主键双射
    pk2 = {str((r.get("out") or {}).get("杆塔号") or "").strip().upper() for r in t2 if (r.get("out") or {}).get("杆塔号")}
    pk4 = {str((r.get("out") or {}).get("杆塔号") or "").strip().upper() for r in t4 if (r.get("out") or {}).get("杆塔号")}
    union_pk = pk2 | pk4
    diff_pk = sorted(union_pk - (pk2 & pk4))
    rcr["R02_tower_bijection"] = (len(pk2 & pk4), len(union_pk), diff_pk[:10])

    # R03: 四腿基础型号在《基础库》外键存在性
    pk3 = {str((r.get("out") or {}).get("基础型号") or "").strip().upper() for r in t3 if (r.get("out") or {}).get("基础型号")}
    legs_all = []
    r03_bad = []
    for r in t4:
        tid = str((r.get("out") or {}).get("杆塔号") or "")
        for lg in "ABCD":
            m = str((r.get("out") or {}).get(f"基础型号.{lg}腿") or "").strip().upper()
            if m:
                legs_all.append(m)
                if m not in pk3 and m.split("(")[0].strip() not in pk3:
                    r03_bad.append(f"{tid}.{lg}:{m}")
    rcr["R03_fdn_model_fk"] = (len(legs_all) - len(r03_bad), len(legs_all), r03_bad[:10])

    # R04: 塔型与基础腿数物理自洽（钢管杆 / LH联合基础=1腿，四角塔=4腿）
    kind_by_t = {str((r.get("out") or {}).get("杆塔号") or "").strip().upper(): (r.get("out") or {}).get("杆塔类型") for r in t2}
    r04_bad = []
    for r in t4:
        out = r.get("out") or {}
        tid = str(out.get("杆塔号") or "").strip().upper()
        lmodels = [str(out.get(f"基础型号.{lg}腿") or "").strip() for lg in "ABCD" if not _is_empty(out.get(f"基础型号.{lg}腿"))]
        is_pole = kind_by_t.get(tid) == "钢管杆"
        is_lh = len(lmodels) == 1 and lmodels[0].upper().startswith("LH")
        ok = (is_pole and len(lmodels) == 1) or is_lh or (not is_pole and len(lmodels) == 4)
        if not ok:
            r04_bad.append(f"{tid}:legs={len(lmodels)},kind={kind_by_t.get(tid)}")
    rcr["R04_leg_physics"] = (len(t4) - len(r04_bad), len(t4), r04_bad[:10])

    # R05: 直线塔转角留空互斥
    straight_rows = [
        r for r in t2
        if not _TENSION_MODEL_RX.search(str((r.get("out") or {}).get("杆塔型号") or ""))
    ]
    r05_bad = [
        str((r.get("out") or {}).get("杆塔号"))
        for r in straight_rows
        if not _is_empty((r.get("out") or {}).get("线路转角度数（耐张），直线塔不填"))
    ]
    rcr["R05_straight_blank_angle"] = (len(straight_rows) - len(r05_bad), len(straight_rows), r05_bad[:10])

    # R06: <220kV 线路段导线分裂数留空约束
    low_kv_rows = []
    r06_bad = []
    for idx, r in enumerate(t1):
        out = r.get("out") or {}
        m_kv = re.search(r"(\d+)", str(out.get("电压等级") or ""))
        if m_kv and int(m_kv.group(1)) < 220:
            low_kv_rows.append(r)
            if not _is_empty(out.get("导线分裂数")):
                r06_bad.append(row_primary_key("基本信息", out, idx))
    rcr["R06_sub220kv_no_bundle"] = (len(low_kv_rows) - len(r06_bad), len(low_kv_rows), r06_bad[:10])

    # R07: 四腿参考砼联动恒等（若虚拟参考列填充，须等于四腿单腿砼 + 附加砼之和；留空且基础库缺参则视为诚实通过）
    t3_conc = {}
    for r in t3:
        m = str((r.get("out") or {}).get("基础型号") or "").strip().upper()
        c = _to_float((r.get("out") or {}).get("基础.砼量(m³)"))
        if m and c is not None:
            t3_conc[m] = c
    r07_bad = []
    for r in t4:
        out = r.get("out") or {}
        tid = str(out.get("杆塔号") or "")
        tot_c = _to_float(out.get("基础总砼量(参考m³)"))
        leg_pairs = [
            (lg, str(out.get(f"基础型号.{lg}腿") or "").strip().upper())
            for lg in "ABCD"
            if not _is_empty(out.get(f"基础型号.{lg}腿"))
        ]
        if tot_c is not None and leg_pairs:
            if all((m in t3_conc or m.split("(")[0] in t3_conc) for _, m in leg_pairs):
                exp_c = sum(
                    t3_conc.get(m, t3_conc.get(m.split("(")[0], 0.0))
                    + (_to_float(out.get(f"本体附加砼.{lg}腿")) or 0.0)
                    for lg, m in leg_pairs
                )
                if abs(tot_c - exp_c) > 0.03:
                    r07_bad.append(f"{tid}:ref={tot_c},exp={round(exp_c, 3)}")
    rcr["R07_four_leg_rollup"] = (len(t4) - len(r07_bad), len(t4), r07_bad[:10])

    # R08: 《基础库》单型内生守恒与详图溯源不变量（拦截 35m³ 弯钩尺寸错提 & std_lib_lookup 造假）
    r08_bad = []
    for r in t3:
        out = r.get("out") or {}
        prov = r.get("prov") or {}
        mdl = str(out.get("基础型号") or "").strip().upper()
        conc = _to_float(out.get("基础.砼量(m³)"))
        hrb = _to_float(out.get("基础钢筋量（kg）.HRB400")) or 0.0
        hpb = _to_float(out.get("基础钢筋量（kg）.HPB300")) or 0.0
        pv_c = prov.get("基础.砼量(m³)") or {}
        is_auto, is_rev, _ = classify_cell_decision(conc, pv_c)
        if not is_auto:
            # 诚实留空标 pending 或显式待核不违背自动确信守恒；仅当留空却未标待核时判违例
            if conc is None and not is_rev:
                r08_bad.append(f"{mdl}:silent_blank_without_pending")
            continue
        if pv_c.get("method") == "std_lib_lookup":
            r08_bad.append(f"{mdl}:std_lib_lookup_forbidden")
            continue
        if conc is not None and conc > 0:
            rebar_ratio = (hrb + hpb) / conc
            # 钢筋混凝土基础正常含钢率区间检验；经 ocr_dual_verified 升格者须严格满足 [35, 160] kg/m³
            is_dual_promoted = pv_c.get("method") == "ocr_dual_verified"
            lo_r, hi_r = (35.0, 160.0) if is_dual_promoted else (25.0, 240.0)
            if (hrb + hpb) > 0 and not (lo_r <= rebar_ratio <= hi_r):
                r08_bad.append(f"{mdl}:rebar_ratio={round(rebar_ratio, 1)}kg/m3(method={pv_c.get('method')})")
                continue
            m_slab = re.match(r"^L(\d{2})(\d{2})$", mdl)
            if m_slab:
                w_m = int(m_slab.group(1)) / 10.0
                b_m = int(m_slab.group(2)) / 10.0
                rough_vol = w_m * b_m * 0.85
                if conc > rough_vol * 2.4 or conc < rough_vol * 0.45:
                    r08_bad.append(f"{mdl}:slab_conc={conc}_vs_geom~{round(rough_vol, 2)}")
    rcr["R08_fdn_internal_conservation"] = (len(t3) - len(r08_bad), len(t3), r08_bad[:10])

    # R09: 《杆塔明细表》接地型号—长度—重量元组自洽（拦截特殊接地或存疑型号残留 confirmed 圆钢长重缝合怪）
    r09_bad = []
    for r in t2:
        out = r.get("out") or {}
        prov = r.get("prov") or {}
        tid = str(out.get("杆塔号") or "")
        gm = str(out.get("接地装置.型号") or "").strip()
        _, gm_rev, _ = classify_cell_decision(gm, prov.get("接地装置.型号"))
        gl = out.get("接地装置.长度（m）")
        gw = out.get("接地装置.常规接地镀锌接地材料重量（t）")
        if (gm and not _STD_GROUND_RX.match(gm)) or gm_rev:
            is_l_auto, _, _ = classify_cell_decision(gl, prov.get("接地装置.长度（m）"))
            is_w_auto, _, _ = classify_cell_decision(gw, prov.get("接地装置.常规接地镀锌接地材料重量（t）"))
            if (not _is_empty(gl) and is_l_auto) or (not _is_empty(gw) and is_w_auto):
                r09_bad.append(f"{tid}:{gm}_has_confirmed_round_steel_len_wt")
    rcr["R09_grounding_tuple_consistency"] = (len(t2) - len(r09_bad), len(t2), r09_bad[:10])

    passed_sum = sum(v[0] for v in rcr.values())
    total_sum = sum(v[1] for v in rcr.values())
    return {
        "overall_pct": round(passed_sum / max(1, total_sum) * 100.0, 4),
        "passed": passed_sum,
        "total": total_sum,
        "all_zero_violation": passed_sum == total_sum,
        "rules": {
            k: {
                "passed": v[0],
                "total": v[1],
                "pct": round(v[0] / max(1, v[1]) * 100.0, 2),
                "sample_violations": v[2],
            }
            for k, v in rcr.items()
        },
    }


def compute_dadr(checks: list[dict[str, Any]], r08_ok: bool) -> dict[str, Any]:
    """计算双源总量核验误差率 DADR（绑定前置 R08 单型内生守恒防正负对冲伪装）。"""
    by_code: dict[str, dict[str, Any]] = {}
    closed_errs: list[float] = []
    missing_baselines: list[str] = []

    for chk in checks or []:
        code = str(chk.get("code") or "")
        exp = _to_float(chk.get("expect") if chk.get("expect") is not None else chk.get("expected"))
        act = _to_float(chk.get("actual"))
        st = str(chk.get("kind") or chk.get("status") or "")
        ok = bool(chk.get("ok"))
        if exp is not None and exp > 0 and act is not None and st not in ("missing_baseline", "incomplete"):
            err_pct = round(abs(act - exp) / abs(exp) * 100.0, 4)
            closed_errs.append(err_pct)
        elif exp is not None and exp > 0 and act is not None and st == "incomplete":
            err_pct = round(abs(act - exp) / abs(exp) * 100.0, 4)
        else:
            err_pct = None
            if st == "missing_baseline" or exp in (None, 0):
                missing_baselines.append(code)
        by_code[code] = {
            "name": chk.get("name") or chk.get("title") or code,
            "ok": ok,
            "status": st,
            "expected": exp,
            "actual": act,
            "dadr_pct": err_pct,
            "required_for_export": bool(chk.get("required_for_export")),
        }

    # 检查默认 YAML 是否残留硬编码龙泉山常量 214 / 3483.27 / 314.14
    rules_yaml = ROOT / "tizi" / "defaults" / "config" / "rules.tower.yaml"
    hardcoded_yaml_leak = False
    if rules_yaml.is_file():
        try:
            ydata = yaml.safe_load(rules_yaml.read_text(encoding="utf-8")) or {}
            y_txt = json.dumps(ydata, ensure_ascii=False)
            if any(tok in y_txt for tok in ("3483.27", "3483.267", "314.14", "314.136")):
                hardcoded_yaml_leak = True
        except Exception:  # noqa: BLE001
            pass

    return {
        "r08_precondition_ok": r08_ok,
        "anti_cancellation_trusted": r08_ok,
        "default_yaml_hardcoded_baseline_leak": hardcoded_yaml_leak,
        "checks_passed": f"{sum(1 for c in (checks or []) if c.get('ok'))}/{len(checks or [])}",
        "dadr_max_pct": round(max(closed_errs), 4) if closed_errs else None,
        "missing_baselines": missing_baselines,
        "by_check": by_code,
    }


def compute_pcgc(store: ProjectTiziStore, folder: Path, source_rel_fn=None) -> dict[str, Any]:
    """计算三级证据溯源覆盖率 PCGC（L1 文件+页码、L2 有效 bbox、L3 矢量文本区字面命中）。"""
    pdf_meta: dict[str, tuple[int, list[tuple[float, float, float, float, str]] | None]] = {}
    page_words_cache: dict[tuple[str, int], tuple[float, float, list[Any]]] = {}

    def _get_page_info(rel_str: str, page1: int):
        key = (rel_str, page1)
        if key in page_words_cache:
            return page_words_cache[key]
        fp = folder / rel_str
        if not fp.is_file() or fp.suffix.lower() != ".pdf":
            page_words_cache[key] = (0.0, 0.0, [])
            return page_words_cache[key]
        try:
            with pymupdf.open(str(fp)) as doc:
                if 1 <= page1 <= len(doc):
                    pg = doc[page1 - 1]
                    info = (float(pg.rect.width), float(pg.rect.height), pg.get_text("words") or [])
                else:
                    info = (0.0, 0.0, [])
        except Exception:  # noqa: BLE001
            info = (0.0, 0.0, [])
        page_words_cache[key] = info
        return info

    pdf_page_counts: dict[str, int] = {}
    if folder.is_dir():
        for fp in folder.rglob("*.pdf"):
            rel = fp.relative_to(folder).as_posix()
            try:
                with pymupdf.open(str(fp)) as d:
                    pdf_page_counts[rel] = len(d)
            except Exception:  # noqa: BLE001
                pdf_page_counts[rel] = 0

    def _eval_scope(sheet_names: tuple[str, ...]) -> dict[str, Any]:
        non_const = 0
        l1_ok = 0
        l2_ok = 0
        l3_checked = 0
        l3_ok = 0
        missing_prov_samples: list[str] = []

        for sname in sheet_names:
            sc = SHEET_SCHEMAS[sname]
            core_cols = [c["key"] for c in sc["columns"] if not c["is_default"] and not c.get("virtual")]
            for r_i, r in enumerate((store.get_sheet(sname) or {}).get("rows") or []):
                out = r.get("out") or {}
                prov = r.get("prov") or {}
                pk = row_primary_key(sname, out, fallback_idx=r_i)
                for ck in core_cols:
                    v = out.get(ck)
                    if _is_empty(v):
                        continue
                    pv = prov.get(ck) or {}
                    if pv.get("method") == "constant":
                        continue
                    non_const += 1
                    evs = normalize_evidences(pv, resolve_rel=source_rel_fn) if pv else []
                    if not evs:
                        if len(missing_prov_samples) < 20:
                            missing_prov_samples.append(f"{sname}:{pk}.{ck}")
                        continue
                    ev0 = evs[0]
                    frel = str(ev0.get("file") or "").replace("\\", "/")
                    if frel == "struct" and "三、结构部分/第一卷 杆塔及基础配置明细表/杆塔及基础配置明细表.pdf" in pdf_page_counts:
                        frel = "三、结构部分/第一卷 杆塔及基础配置明细表/杆塔及基础配置明细表.pdf"
                    pg = ev0.get("page")
                    bb = ev0.get("bbox")
                    n_pg = pdf_page_counts.get(frel, 0)
                    if n_pg > 0 and isinstance(pg, int) and 1 <= pg <= n_pg:
                        l1_ok += 1
                        pw, ph, ws = _get_page_info(frel, pg)
                        if (
                            isinstance(bb, (list, tuple))
                            and len(bb) == 4
                            and all(isinstance(x, (int, float)) for x in bb)
                            and bb[2] > bb[0]
                            and bb[3] > bb[1]
                            and (pw <= 0 or (bb[0] >= -20 and bb[2] <= pw + 20 and bb[3] <= ph + 20))
                        ):
                            l2_ok += 1
                            if ws:
                                x0, y0, x1, y1 = bb[0] - 8.0, bb[1] - 8.0, bb[2] + 8.0, bb[3] + 8.0
                                clip_txt = " ".join(
                                    w[4] for w in ws if w[2] >= x0 and w[0] <= x1 and w[3] >= y0 and w[1] <= y1
                                )
                                if clip_txt.strip():
                                    l3_checked += 1
                                    compact = re.sub(r"\s+", "", clip_txt)
                                    s_val = str(v).strip()
                                    fv = _to_float(v)
                                    if fv is not None:
                                        nums = re.findall(r"(?<![\d.])[-+]?\d+(?:\.\d+)?(?![\d.])", clip_txt)
                                        matched = any(abs(float(n) - fv) < 1e-6 for n in nums)
                                    else:
                                        matched = bool(s_val and re.search(
                                            r"(?<![A-Za-z0-9])" + re.escape(s_val) + r"(?![A-Za-z0-9])", compact))
                                    if matched:
                                        l3_ok += 1
                    else:
                        if len(missing_prov_samples) < 20:
                            missing_prov_samples.append(f"{sname}:{pk}.{ck}(bad_file_or_page:{frel}#{pg})")

        return {
            "non_const_cells": non_const,
            "L1_file_page_ok": l1_ok,
            "L1_pct": round(l1_ok / max(1, non_const) * 100.0, 2) if non_const else 100.0,
            "L2_bbox_ok": l2_ok,
            "L2_pct": round(l2_ok / max(1, non_const) * 100.0, 2) if non_const else 100.0,
            "L3_text_checked": l3_checked,
            "L3_text_matched": l3_ok,
            "L3_pct": round(l3_ok / l3_checked * 100.0, 2) if l3_checked else None,
            "L3_coverage_pct": round(100.0 * l3_checked / non_const, 2) if non_const else None,
            "L3_all_pct": round(100.0 * l3_ok / non_const, 2) if non_const else None,
            "missing_or_broken_samples": missing_prov_samples,
        }

    return {
        "four_core_sheets": _eval_scope(CORE_FOUR_SHEETS),
        "all_nine_sheets": _eval_scope(SHEET_ORDER),
    }


def compute_hrlr_and_honesty_kpis(store: ProjectTiziStore, checks: list[dict[str, Any]]) -> dict[str, Any]:
    """计算 HRLR（人工复核拦截率）、KPI-1（AI 待核诚实显性率）与 KPI-4（导出门禁守卫结果）。"""
    ai_total = 0
    ai_honest = 0
    ai_disguised_samples: list[str] = []

    four_core_total = 0
    four_flagged = 0
    all9_core_total = 0
    all9_flagged = 0
    display_dist = Counter()

    for sname in SHEET_ORDER:
        sc = SHEET_SCHEMAS[sname]
        core_cols = [c["key"] for c in sc["columns"] if not c["is_default"] and not c.get("virtual")]
        rows = (store.get_sheet(sname) or {}).get("rows") or []
        n_cells = len(rows) * len(core_cols)
        all9_core_total += n_cells
        if sname in CORE_FOUR_SHEETS:
            four_core_total += n_cells

        for r_i, r in enumerate(rows):
            out = r.get("out") or {}
            prov = r.get("prov") or {}
            pk = row_primary_key(sname, out, fallback_idx=r_i)
            for ck in core_cols:
                val = out.get(ck)
                pv = prov.get(ck) or {}
                _, is_rev, disp = classify_cell_decision(val, pv)
                display_dist[disp] += 1
                if is_rev:
                    all9_flagged += 1
                    if sname in CORE_FOUR_SHEETS:
                        four_flagged += 1

                raw_st = str(pv.get("status") or "")
                if raw_st in AI_RAW_STATUSES and not is_human_protected(pv):
                    ai_total += 1
                    if disp == "ai_pending":
                        ai_honest += 1
                    elif len(ai_disguised_samples) < 20:
                        ai_disguised_samples.append(f"{sname}:{pk}.{ck}(raw={raw_st},disp={disp})")

    summaries = {s["name"]: s for s in store.sheet_summaries()}
    gate = evaluate_export_gate(store, checks=checks)

    return {
        "hrlr": {
            "four_tables_flagged": four_flagged,
            "four_tables_core_cells": four_core_total,
            "four_tables_hrlr_pct": round(four_flagged / max(1, four_core_total) * 100.0, 2),
            "all9_flagged": all9_flagged,
            "all9_core_cells": all9_core_total,
            "all9_hrlr_pct": round(all9_flagged / max(1, all9_core_total) * 100.0, 2),
        },
        "display_status_distribution": dict(display_dist),
        "kpi1_ai_pending_visibility": {
            "ai_status_cells": ai_total,
            "honest_ai_pending_cells": ai_honest,
            "visibility_pct": round(ai_honest / max(1, ai_total) * 100.0, 2) if ai_total else 100.0,
            "disguised_samples": ai_disguised_samples,
        },
        "kpi4_export_gate": {
            "allowed_without_human_approval": bool(gate.allowed),
            "p0_blocking_count": len(gate.p0_blocking),
            "p1_unconfirmed_count": len(gate.p1_unconfirmed),
            "message": gate.message,
        },
        "sheet_summaries": {
            name: {
                "rows": s.get("rows"),
                "coverage": s.get("coverage"),
                "pending": s.get("pending"),
                "conflict": s.get("conflict"),
            }
            for name, s in summaries.items()
        },
    }


def audit_exported_workbooks(
    export_dir: Path,
    exported_names: list[str],
    store: ProjectTiziStore,
    template_path: Path | None = None,
) -> dict[str, Any]:
    """Layer A 核心：使用 openpyxl 对导出的标准版、复核版及分卷 .xlsx 做母版零污染物理核验。"""
    tpl_path = template_path or template_writer.DEFAULT_TEMPLATE_PATH
    checks_detail: dict[str, dict[str, Any]] = {}

    def _rec(name: str, ok: bool, detail: Any = ""):
        checks_detail[name] = {"ok": bool(ok), "detail": detail}

    std_path = export_dir / "tizi_standard.xlsx"
    aud_path = export_dir / "tizi_audit.xlsx"
    if not std_path.is_file() or not aud_path.is_file():
        _rec("files_exist", False, f"missing standard or audit in {export_dir}")
        return {
            "template_clean_rate_pct": 0.0,
            "passed_checks": 0,
            "total_checks": 1,
            "all_clean": False,
            "checks": checks_detail,
        }

    wb_tpl = openpyxl.load_workbook(str(tpl_path), data_only=False)
    wb_std = openpyxl.load_workbook(str(std_path), data_only=False)
    wb_aud = openpyxl.load_workbook(str(aud_path), data_only=False)

    try:
        # 1. 13-Sheet 精确结构核验
        std_sheets = list(wb_std.sheetnames)
        _rec(
            "A01_standard_13_sheets",
            set(EXPECTED_TEMPLATE_SHEETS).issubset(set(std_sheets)) and len(std_sheets) == 13,
            {"sheet_count": len(std_sheets), "sheets": std_sheets},
        )
        aud_expected_extra = {"溯源总表", "双源校验报告", "人工修订记录"}
        _rec(
            "A02_audit_16_sheets",
            set(wb_aud.sheetnames) == set(EXPECTED_TEMPLATE_SHEETS) | aud_expected_extra,
            {"sheet_count": len(wb_aud.sheetnames)},
        )

        # 2. 外部死链 DataValidation 清零核验
        bad_dvs = []
        for label, book in (("标准", wb_std), ("溯源", wb_aud)):
            if getattr(book, "_external_links", []):
                bad_dvs.append(f"{label}版残留外部工作簿链接")
            for ws in book:
                for dv in ws.data_validations.dataValidation:
                    for formula in (dv.formula1, dv.formula2):
                        if _BAD_DV_RX.search(str(formula or "")):
                            bad_dvs.append(f"{label}/{ws.title}:{dv.sqref}->{formula}")
        _rec("A03_no_broken_data_validations", len(bad_dvs) == 0, bad_dvs[:10])

        # 3. 《基础明细表》物理第 37 列 (AK 护壁标号) 与第 38 列 (AL 护壁单边厚) 零虚拟列覆写核验 (ERR-6.1)
        ws_fd = wb_std["基础明细表"]
        ak_al_polluted = []
        for r_i in range(4, ws_fd.max_row + 1):
            tid = ws_fd.cell(r_i, 2).value
            if _is_empty(tid):
                continue
            v_ak = ws_fd.cell(r_i, 37).value
            v_al = ws_fd.cell(r_i, 38).value
            # AK 护壁标号只能为空或 Cxx 字符串（绝不能被四腿砼量 float 覆写）
            ak_bad = (not _is_empty(v_ak)) and not (isinstance(v_ak, str) and v_ak.strip().upper().startswith("C"))
            # AL 护壁厚度只能为空或 <=1.0m 的厚度值（绝不能被数千 kg 四腿钢筋覆写）
            al_num = _to_float(v_al)
            al_bad = (not _is_empty(v_al)) and (al_num is None or al_num > 1.5)
            if ak_bad or al_bad:
                ak_al_polluted.append(f"R{r_i}({tid}):AK={v_ak!r},AL={v_al!r}")
        _rec("A04_fdn_detail_AK_AL_not_overwritten", len(ak_al_polluted) == 0, ak_al_polluted[:10])

        # 4. 《基础库》空缺型号禁克隆第 4 行示例公式 (=3.14*0.5*0.5*4.5+0.4675, =C4*50, =C4*10) 及非灌注桩禁克隆凿桩头=1 (ERR-6.2 / Q03)
        ws_fl = wb_std["基础库"]
        fake_formulas = []
        cloned_pile_head_cuts = []
        for r_i in range(4, ws_fl.max_row + 1):
            mdl = ws_fl.cell(r_i, 1).value
            if _is_empty(mdl):
                continue
            mdl_up = str(mdl).strip().upper()
            for c_i in (3, 4, 5):
                cv = ws_fl.cell(r_i, c_i).value
                if isinstance(cv, str) and cv.startswith("="):
                    fake_formulas.append(f"R{r_i}({mdl})C{c_i}:{cv}")
            # S 列 (col 19) 为灌注桩『凿桩头总量(个)』，大板/阶梯/掏挖/挖孔桩不应盲克隆第 4 行示例值 1
            cut_v = ws_fl.cell(r_i, 19).value
            if not mdl_up.startswith(("GZZ", "GZ")) and _to_float(cut_v) == 1.0:
                cloned_pile_head_cuts.append(f"R{r_i}({mdl})S{r_i}:cut={cut_v}")
        _rec("A05_fdn_lib_no_cloned_demo_formulas_or_pile_cuts",
             len(fake_formulas) == 0 and len(cloned_pile_head_cuts) == 0,
             {"fake_formulas": fake_formulas[:8], "cloned_pile_cuts": cloned_pile_head_cuts[:8]})

        # 5. 《基本信息》右侧 CA4:CX15 固定费率调整表完整性、合并块保留与发电车禁填 0 元 (ERR-6.2, ERR-6.3, Q02, Q11)
        ws_b_tpl = wb_tpl["基本信息"]
        ws_b_std = wb_std["基本信息"]
        fee_corrupted = []
        for r_i in range(4, 16):
            for c_i in (79, 92, 101):  # CA=79, CN=92, CW=101 固定费率调整表词条列
                tv = ws_b_tpl.cell(r_i, c_i).value
                sv = ws_b_std.cell(r_i, c_i).value
                if not _is_empty(tv) and str(tv).strip() != str(sv or "").strip():
                    fee_corrupted.append(f"R{r_i}C{c_i}:tpl={tv!r},std={sv!r}")
        _rec("A06_basic_CA_CX_fixed_fee_tables_intact", len(fee_corrupted) == 0, fee_corrupted[:10])

        std_merges = {str(m) for m in ws_b_std.merged_cells.ranges if m.min_row >= 4}
        # 超过四段时，地形区整体移到最后一条线路下方，仍须逐块核对位置与标题。
        segments = len(store.get_sheet("基本信息")["rows"])
        terrain_start = 4 if segments <= 4 else 4 + segments
        required_merges = {"CS4:CS9", "CS10:CS15"}
        for pos in range(terrain_start, terrain_start + 12, 4):
            required_merges.update(f"{col}{pos}:{col}{pos+3}" for col in "LMNOPQRS")
        missing_merges = sorted(required_merges - std_merges)
        _rec("A07_basic_merged_blocks_preserved", len(missing_merges) == 0, missing_merges)

        # 发电车价格列 CU (col 99) 缺单价时严禁写 0
        gen_zero_prices = []
        for r_i in (4, 10):
            qty = ws_b_std.cell(r_i, 98).value  # CT=98 数量
            prc = ws_b_std.cell(r_i, 99).value  # CU=99 价格(万元)
            if not _is_empty(qty) and prc is not None and (_to_float(prc) == 0.0):
                gen_zero_prices.append(f"CU{r_i}:qty={qty},price={prc}")
        _rec("A08_generator_missing_price_not_zero", len(gen_zero_prices) == 0, gen_zero_prices)

        # 6. 第 4 行右侧特定工程示例值禁全表盲克隆（跨越架 AA=27:30, AB=28:40；在线监测 BF=58 禁 =SUM 翻 26 倍）
        ws_t_std = wb_std["杆塔明细表"]
        demo_cross_frame_clones = []
        monitor_sum_clones = []
        for r_i in range(4, ws_t_std.max_row + 1):
            tid = ws_t_std.cell(r_i, 2).value
            if _is_empty(tid):
                continue
            obs = ws_t_std.cell(r_i, 15).value
            v_aa = ws_t_std.cell(r_i, 27).value
            v_ab = ws_t_std.cell(r_i, 28).value
            if _is_empty(obs) and (_to_float(v_aa) == 30.0 or _to_float(v_ab) == 40.0):
                demo_cross_frame_clones.append(f"R{r_i}({tid}):AA={v_aa},AB={v_ab}")
        for r_i in range(4, min(20, ws_t_std.max_row + 1)):
            v_bf = ws_t_std.cell(r_i, 58).value  # BF=58 在线监测安装组件数量
            if isinstance(v_bf, str) and "SUM(" in v_bf.upper():
                monitor_sum_clones.append(f"BF{r_i}:{v_bf}")
        _rec("A09_no_demo_crossing_frame_or_monitor_26x_clone",
             len(demo_cross_frame_clones) == 0 and len(monitor_sum_clones) == 0,
             {"crossing_clones": demo_cross_frame_clones[:5], "monitor_clones": monitor_sum_clones[:5]})

        # 7. 标准导入版 vs 复核溯源版 9 张业务表全单元格零数值分叉核验 (ERR-6.3)
        std_aud_diffs = []
        for sname in SHEET_ORDER:
            if sname not in wb_std.sheetnames or sname not in wb_aud.sheetnames:
                continue
            ws_s = wb_std[sname]
            ws_a = wb_aud[sname]
            max_r = max(ws_s.max_row, ws_a.max_row)
            max_c = max(ws_s.max_column, ws_a.max_column)
            for r_i in range(1, max_r + 1):
                for c_i in range(1, max_c + 1):
                    vs = ws_s.cell(r_i, c_i).value
                    va = ws_a.cell(r_i, c_i).value
                    if _is_empty(vs) and _is_empty(va):
                        continue
                    if vs != va:
                        std_aud_diffs.append(f"{sname}!R{r_i}C{c_i}:std={vs!r}!=aud={va!r}")
                        if len(std_aud_diffs) >= 20:
                            break
                if len(std_aud_diffs) >= 20:
                    break
        _rec("A10_standard_vs_audit_zero_divergence", len(std_aud_diffs) == 0, std_aud_diffs[:10])

        # 8. 《基本信息》省份尾空格/回路枚举与《基础库》B 列 $D$34:$D$42 合法枚举核验（含 #30 勘误）
        enum_bad = []
        valid_provs = {
            "广东(广州) ", "广东(深圳) ", "广东(粤港澳大湾区城市) ", "广东(其他地区) ",
            "广西 ", "云南 ", "贵州 ", "海南",
        }
        ws_h = wb_std["隐藏表（勿删）"]
        valid_circuits = {str(ws_h[f"C{r}"].value).strip() for r in range(1, 11) if ws_h[f"C{r}"].value}
        valid_fdn_types = {str(ws_h[f"D{r}"].value).strip() for r in range(34, 43) if ws_h[f"D{r}"].value}
        for r_i in range(4, 16):
            ev = ws_b_std.cell(r_i, 5).value  # E 列回路类型
            if not _is_empty(ev) and str(ev).strip() not in valid_circuits:
                enum_bad.append(f"基本信息!E{r_i}={ev!r}")
            tv = ws_b_std.cell(r_i, 20).value  # T 列省份和地区（仅检查合并锚点 T4）
            if r_i == 4 and not _is_empty(tv) and str(tv) not in valid_provs:
                enum_bad.append(f"基本信息!T4={tv!r}(must_match_dropdown_including_trailing_space)")
        for r_i in range(4, ws_fl.max_row + 1):
            if _is_empty(ws_fl.cell(r_i, 1).value):
                continue
            ft_v = ws_fl.cell(r_i, 2).value
            if not _is_empty(ft_v) and str(ft_v).strip() not in valid_fdn_types:
                enum_bad.append(f"基础库!B{r_i}({ws_fl.cell(r_i, 1).value})={ft_v!r}")
        _rec("A11_basic_dropdown_enums_exact", len(enum_bad) == 0, enum_bad[:15])

        # 9. 单项工程分卷导出隔离核验 (Q01：严禁将全工程《结构设备材料表》或 220kV 发电车原封克隆至 110kV 分卷)
        split_files = [
            export_dir / n
            for n in exported_names
            if n.endswith(".xlsx") and n not in ("tizi_standard.xlsx", "tizi_audit.xlsx", "tizi_draft.xlsx")
            and "audit" not in n
        ]
        split_violations = []
        full_mat_rows = (store.get_sheet("结构设备材料表") or {}).get("rows") or []
        full_angle_wt = next(
            (_to_float((r.get("out") or {}).get("数量（不含损耗）")) for r in full_mat_rows
             if "角钢" in str((r.get("out") or {}).get("规格") or "") and _to_float((r.get("out") or {}).get("数量（不含损耗）"))),
            None,
        )
        for sp in split_files:
            if not sp.is_file():
                continue
            wb_sp = openpyxl.load_workbook(str(sp), data_only=False)
            try:
                ws_sp_b = wb_sp["基本信息"]
                ws_sp_m = wb_sp["结构设备材料表"]
                kv_str = str(ws_sp_b.cell(4, 2).value or "")
                # 若全工程有多个分卷，单份分卷的角钢重绝不能 100% 等于全工程总角钢重
                if len(split_files) > 1 and full_angle_wt and full_angle_wt > 0:
                    sp_angle = _to_float(ws_sp_m.cell(3, 4).value)
                    if sp_angle is not None and abs(sp_angle - full_angle_wt) < 0.01:
                        split_violations.append(f"{sp.name}:cloned_100pct_struct_material({sp_angle})")
                if "110" in kv_str:
                    for gr in (4, 10):
                        g_qty = _to_float(ws_sp_b.cell(gr, 98).value)
                        if g_qty and g_qty >= 24.0:
                            split_violations.append(f"{sp.name}:leaked_220kV_generator_shifts({g_qty})")
            finally:
                wb_sp.close()
        _rec("A12_subproject_splits_no_cross_duplication", len(split_violations) == 0, {
            "split_count": len(split_files),
            "split_files": [p.name for p in split_files],
            "violations": split_violations,
        })

    finally:
        wb_tpl.close()
        wb_std.close()
        wb_aud.close()

    passed = sum(1 for v in checks_detail.values() if v["ok"])
    total = len(checks_detail)
    return {
        "template_clean_rate_pct": round(passed / max(1, total) * 100.0, 2),
        "passed_checks": passed,
        "total_checks": total,
        "all_clean": passed == total,
        "exported_files": exported_names,
        "checks": checks_detail,
    }


def _build_gateway_for_mode(mode: str) -> tuple[VlmGateway | None, Any, dict[str, Any]]:
    """构建离线确定性或在线模型网关（全程不暴露任何明文 API Key）。"""
    if mode == "deterministic":
        gw = VlmGateway(allow_env_fallback=False, llm_mode="deterministic_only")
        meta = {
            "mode": "deterministic",
            "text_configured": False,
            "vlm_configured": False,
            "llm_model": None,
            "llm_endpoint": None,
        }
        return gw, (lambda: {"allow_env_fallback": False}), meta

    # 测试密钥只在进程中读取，避免将临时测试配置写回桌面端。
    if os.environ.get("TIZI_LLM_API_KEY") and os.environ.get("TIZI_LLM_ENDPOINT") and os.environ.get("TIZI_LLM_MODEL"):
        settings = {"allow_env_fallback": False}
        for source, dest in (("TIZI_LLM_", "llm_"), ("TIZI_VLM_", "")):
            triplet = {dest + key.lower(): os.environ.get(source + key) for key in ("ENDPOINT", "MODEL", "API_KEY")}
            if all(triplet.values()):
                settings.update(triplet)
        gw = VlmGateway(**settings)
        return gw, (lambda: dict(settings)), {
            "mode": "online", "text_configured": gw.text_configured,
            "vlm_configured": gw.configured, "llm_model": gw.llm_model, "vision_model": gw.model,
        }

    # online 模式：安全调用 server.load_dev_model_defaults() 与 server.tizi_model_settings()
    import server  # noqa: WPS433

    server.load_dev_model_defaults()
    settings = server.tizi_model_settings()
    gw = VlmGateway(**settings)
    meta = {
        "mode": "online",
        "text_configured": bool(gw.text_configured),
        "vlm_configured": bool(gw.configured),
        "llm_model": settings.get("llm_model") or None,
        "llm_endpoint": settings.get("llm_endpoint") or None,
        "vision_model": settings.get("model") or None,
    }
    return gw, server.tizi_model_settings, meta


def evaluate_job_and_exports(
    job: TiziJob,
    *,
    folder: Path,
    export_eval_dir: Path,
    golden: dict[str, Any] | None = None,
    elapsed_s: float = 0.0,
    warm_elapsed_s: float | None = None,
    mode_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """对已完成提取的 TiziJob 执行 Layer A + Layer B 全维度评测并输出结构化指标卡。"""
    store = job.pipe.store
    checks = list(job.pipe.workbook_checks or [])

    export_eval_dir.mkdir(parents=True, exist_ok=True)
    pair_res = template_writer.export_workbook_pair(
        store,
        checks,
        export_eval_dir,
        include_voltage_splits=True,
        include_aux_sheets=True,
    )
    tizi_excel_export(
        workspace=None,
        store=store,
        checks=checks,
        out_dir=export_eval_dir,
        draft=True,
    )
    exported_names = list(pair_res.get("names") or ["tizi_standard.xlsx", "tizi_audit.xlsx"])

    from eval.foundation_review import export_review, nine_sheet_review
    foundation_review = export_review(store, export_eval_dir)
    layer_a = audit_exported_workbooks(export_eval_dir, exported_names, store)
    layer_b = evaluate_cell_diff(store, golden=golden, apply_longquanshan_policy="龙泉山" in str((golden or {}).get("project", "")))
    rcr_4 = compute_rcr_4(store)
    r08_ok = rcr_4["rules"]["R08_fdn_internal_conservation"]["passed"] == rcr_4["rules"]["R08_fdn_internal_conservation"]["total"]
    dadr = compute_dadr(checks, r08_ok=r08_ok)
    pcgc = compute_pcgc(store, folder, source_rel_fn=getattr(job.pipe, "source_rel", None))
    honesty = compute_hrlr_and_honesty_kpis(store, checks)

    catalog = job.workspace.read_json("01_catalog/catalog.json", default={}) or {}
    review_q = job.workspace.read_json("07_hitl/review_queue.json", default={}) or {}
    all_traces = job.workspace.read_jsonl("10_traces/trace.jsonl")
    trace_tail = all_traces[-16:]

    node_timings_ms: dict[str, int] = {}
    visual_entities = None
    for tr in all_traces:
        if tr.get("type") == "node" and tr.get("node"):
            node_timings_ms[str(tr["node"])] = int(tr.get("elapsed_ms") or 0)
            if tr["node"] == "n2_route_schema" and "visual_entities" in tr:
                visual_entities = tr.get("visual_entities")
        elif tr.get("type") == "tool" and tr.get("tool") in (
            "llm_classify_materials_and_strings",
            "llm_extract_basic_info",
            "llm_normalize_survey_soils",
            "llm_diagnose_discrepancies",
        ):
            node_timings_ms[f"tool:{tr['tool']}"] = int(tr.get("elapsed_ms") or 0)

    ocr_dual_verified_cells = 0
    for sname in CORE_FOUR_SHEETS:
        for r in (store.get_sheet(sname) or {}).get("rows") or []:
            for pv in (r.get("prov") or {}).values():
                if isinstance(pv, dict) and pv.get("method") == "ocr_dual_verified" and pv.get("status") == "confirmed":
                    ocr_dual_verified_cells += 1

    c4_per = {k: v for k, v in (layer_b.get("per_sheet") or {}).items() if k in CORE_FOUR_SHEETS}
    c4_gne = sum(v.get("golden_non_empty", 0) for v in c4_per.values())
    c4_tp = sum(v.get("tp_conf", 0) for v in c4_per.values())
    c4_abh = sum(v.get("ab_hit", 0) for v in c4_per.values())
    c4_se = sum(v.get("silent_errors", 0) for v in c4_per.values())
    c4_sor = sum(v.get("silent_omissions", 0) for v in c4_per.values())

    summaries = store.sheet_summaries()
    total_core = sum(s["rows"] * s["core_cols"] for s in summaries)
    total_filled = sum(s["filled"] for s in summaries)
    completeness_pct = round(total_filled / max(1, total_core) * 100.0, 2)

    report = {
        "eval_schema_version": "cell-diff-dual-layer-v3.1",
        "mode": mode_meta or {"mode": "custom"},
        "latency": {
            "elapsed_s": round(elapsed_s, 3),
            "warm_elapsed_s": round(warm_elapsed_s, 3) if warm_elapsed_s is not None else None,
            "node_timings_ms": node_timings_ms,
            "lazy_visual_entities": visual_entities,
        },
        "headline_kpis": {
            "SER_pct": layer_b["SER_pct"],
            "SER_core4_pct": round(c4_se / max(1, c4_tp + c4_se) * 100.0, 4) if c4_tp + c4_se else None,
            "silent_error_count": layer_b["silent_error_count"],
            "SOR_pct": layer_b["SOR_pct"],
            "SOR_core4_pct": round(c4_sor / max(1, c4_gne) * 100.0, 4) if c4_gne else None,
            "P_conf_pct": layer_b["P_conf_pct"],
            "P_raw_pct": layer_b["P_raw_pct"],
            "R_conf_pct": layer_b["R_conf_pct"],
            "R_act_pct": layer_b["R_act_pct"],
            "R_conf_core4_pct": round(c4_tp / max(1, c4_gne) * 100.0, 4) if c4_gne else None,
            "R_act_core4_pct": round((c4_tp + c4_abh) / max(1, c4_gne) * 100.0, 4) if c4_gne else None,
            "RCR_4_pct": rcr_4["overall_pct"],
            "DADR_max_pct": dadr["dadr_max_pct"],
            "PCGC_4_L1_pct": pcgc["four_core_sheets"]["L1_pct"],
            "PCGC_4_L2_pct": pcgc["four_core_sheets"]["L2_pct"],
            "PCGC_4_L3_pct": pcgc["four_core_sheets"]["L3_pct"],
            "HRLR_4_pct": honesty["hrlr"]["four_tables_hrlr_pct"],
            "HVER_pct": layer_b["HVER_pct"],
            "KPI1_ai_pending_visibility_pct": honesty["kpi1_ai_pending_visibility"]["visibility_pct"],
            "KPI2_template_clean_rate_pct": layer_a["template_clean_rate_pct"],
            "ocr_dual_verified_cells": ocr_dual_verified_cells,
            "overall_core_completeness_pct": completeness_pct,
        },
        "foundation_review": foundation_review,
        "nine_sheet_review": nine_sheet_review(store, checks),
        "layer_a_xlsx_contract": layer_a,
        "layer_b_cell_diff": layer_b,
        "rcr_4": rcr_4,
        "dadr": dadr,
        "pcgc": pcgc,
        "product_honesty_and_hitl": honesty,
        "catalog_summary": {
            "n_files": len(catalog.get("files") or []),
            "detail_docs_count": len(catalog.get("detail_docs") or []),
            "detail_doc_roles": dict(Counter(d.get("doc_role") for d in (catalog.get("detail_docs") or []))),
            "n7_queue": {
                "p0": review_q.get("p0_count"),
                "p1": review_q.get("p1_count"),
                "p2": review_q.get("p2_count"),
            },
        },
        "trace_tail": trace_tail,
    }
    return redact_secrets(report)


def main() -> int:
    parser = argparse.ArgumentParser(description="PowerCostingAI 提资模块双层逐格 Diff 评测器 (v3)")
    parser.add_argument("--folder", required=True, help="施工图目录路径（只读）")
    parser.add_argument("--template", help="线路提资单模板（只读 .xlsx，独立于施工图与真值）")
    parser.add_argument("--golden", default="", help="可选 Golden 真值路径（.json 或 .xlsx）")
    parser.add_argument(
        "--mode",
        choices=("deterministic", "online"),
        default="deterministic",
        help="运行模式：deterministic（纯离线零模型）或 online（启用开发态配置模型）",
    )
    parser.add_argument("--work-dir", default="", help="可选持久化会话与导出产物输出目录")
    parser.add_argument("--measure-warm", action="store_true", help="在同一缓存下追加测量一次热缓存重跑耗时")
    parser.add_argument("--cold-cache", action="store_true", help="运行前创建隔离空白缓存以测量真实冷启动耗时")
    parser.add_argument("--out", default="", help="评测结果 JSON 输出路径")
    parser.add_argument("--strict-gate", action="store_true", help="当 SER > 0% 或母版物理污染 > 0 时返回 exit 1")
    args = parser.parse_args()

    folder = Path(args.folder).resolve()
    if not folder.is_dir():
        raise SystemExit(f"目录不存在：{folder}")

    golden: dict[str, Any] | None = None
    golden_path = Path(args.golden) if args.golden else (ROOT / "eval" / "datasets" / "longquanshan_golden.json")
    if golden_path.is_file():
        if golden_path.suffix.lower() == ".xlsx":
            golden = load_golden_xlsx_as_dict(golden_path)
        else:
            golden = json.loads(golden_path.read_text(encoding="utf-8"))

    gw, vision_fn, mode_meta = _build_gateway_for_mode(args.mode)

    cleanup_tmp = None
    if args.work_dir:
        base_dir = Path(args.work_dir).resolve()
        base_dir.mkdir(parents=True, exist_ok=True)
    else:
        cleanup_tmp = tempfile.TemporaryDirectory(prefix="tizi_celldiff_")
        base_dir = Path(cleanup_tmp.name)

    old_cache_env = os.environ.get("TIZI_CACHE_DIR")
    original_template = template_writer.DEFAULT_TEMPLATE_PATH
    try:
        import hashlib
        template = Path(args.template).expanduser().resolve() if args.template else original_template
        if not template.is_file() or template.suffix.lower() != ".xlsx":
            raise SystemExit("需要有效的线路提资单 .xlsx 模板")
        if args.out and Path(args.out).resolve() == template:
            raise SystemExit("评测报告禁止覆盖模板")
        template_writer.DEFAULT_TEMPLATE_PATH = template
        mode_meta["template_sha256"] = hashlib.sha256(template.read_bytes()).hexdigest()
        if args.cold_cache:
            cold_cache_dir = base_dir / "isolated_cold_cache"
            if cold_cache_dir.exists():
                shutil.rmtree(cold_cache_dir, ignore_errors=True)
            cold_cache_dir.mkdir(parents=True, exist_ok=True)
            os.environ["TIZI_CACHE_DIR"] = str(cold_cache_dir)

        session_dir = base_dir / f"session_{args.mode}"
        if session_dir.exists():
            shutil.rmtree(session_dir, ignore_errors=True)
        export_eval_dir = base_dir / f"exports_{args.mode}"
        if export_eval_dir.exists():
            shutil.rmtree(export_eval_dir, ignore_errors=True)

        job = TiziJob(session_dir, vision_config_fn=vision_fn)
        job.open_folder(str(folder))
        if args.mode == "online":
            gw.desensitizer._register(folder.name, "PROJECT_ROOT")
        t0 = time.perf_counter()
        job.run_harness_graph(hitl_required=False, gateway=gw, async_run=False)
        elapsed_s = time.perf_counter() - t0
        if job.status == "error":
            raise RuntimeError(f"提资执行失败，停止评测：{job.error}")

        mode_meta.update(
            text_calls_used=getattr(gw, "text_calls_used", 0),
            text_tokens_used=gw.total_text_tokens, text_successes=gw.text_successes,
            vlm_calls_used=gw.vision_calls_used, vlm_successes=gw.vision_successes,
            vlm_tokens_used=gw.total_vision_tokens, job_status=job.status,
        )

        warm_s: float | None = None
        if args.measure_warm:
            session_warm = base_dir / f"session_{args.mode}_warm"
            if session_warm.exists():
                shutil.rmtree(session_warm, ignore_errors=True)
            gw_warm, _, _ = _build_gateway_for_mode(args.mode)
            job_warm = TiziJob(session_warm, vision_config_fn=vision_fn)
            job_warm.open_folder(str(folder))
            tw0 = time.perf_counter()
            job_warm.run_harness_graph(hitl_required=False, gateway=gw_warm, async_run=False)
            warm_s = time.perf_counter() - tw0

        report = evaluate_job_and_exports(
            job,
            folder=folder,
            export_eval_dir=export_eval_dir,
            golden=golden,
            elapsed_s=elapsed_s,
            warm_elapsed_s=warm_s,
            mode_meta=mode_meta,
        )
    finally:
        template_writer.DEFAULT_TEMPLATE_PATH = original_template
        if old_cache_env is None:
            os.environ.pop("TIZI_CACHE_DIR", None)
        else:
            os.environ["TIZI_CACHE_DIR"] = old_cache_env
        if cleanup_tmp is not None:
            cleanup_tmp.cleanup()

    txt = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(txt, encoding="utf-8")
    print(txt)

    if args.strict_gate:
        if (report["headline_kpis"]["SER_pct"] != 0.0 or not report["layer_a_xlsx_contract"]["all_clean"]
                or not report["layer_b_cell_diff"]["evaluated_truth_non_empty_cells"]
                or report["layer_b_cell_diff"]["policy_assertions"]["silent_omissions"]
                or (args.mode == "online" and not (mode_meta["text_successes"] or mode_meta["vlm_successes"]))):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
