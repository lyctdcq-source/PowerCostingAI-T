# -*- coding: utf-8 -*-
"""AI 对话驱动按规则修改与定向重提取引擎（Plan → Dry-Run Diff → 人工确认 → 原子落表）。

核心安全护栏：
1. 绝不执行任意代码：所有表内计算通过白名单声明式算子完成；
2. 绝不静默写表：仅生成 ChangeProposal 预览，由人工在中间栏确认卡勾选拍板后才落库；
3. 图纸定向重提强制引文锚定（verify_quote_in_text）、红框坐标回查（locate_quote_bbox）与物理值域守卫（verify_physical_range）；
4. 人工修订格默认受保护（overwrite_manual=False 时自动跳过并计数）。
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
from typing import Any, Optional

from .. import cache
from ..harness.gateway import VlmGateway
from ..harness.grounding import (
    locate_quote_bbox,
    verify_physical_range,
    verify_quote_in_text,
)
from ..harness.registry import register_tool
from ..harness.store import is_human_protected
from ..harness.workspace import TiziWorkspace
from ..prompts import load_prompt
from ..schemas.base import ErrorCode, SideEffectLevel, ToolResult
from ..store import SHEET_ORDER, SHEET_SCHEMAS, ProjectTiziStore, cell_display_status
from ..template_writer import ALLOWED_PROTO_FORMULA_COLS, FORBIDDEN_PROTO_DEFAULT_COLS

try:
    from excel_skills import validate_formula_safe as _validate_formula_safe
except Exception:  # noqa: BLE001
    def _validate_formula_safe(formula: Any) -> tuple[bool, str]:
        s = str(formula or "").strip()
        if s.startswith("=") and any(k in s.upper() for k in ("CMD|", "WEBSERVICE(", "HYPERLINK(", "INDIRECT(", "CALL(", "REGISTER.ID(", "DDE")):
            return False, "高危公式拦截"
        return True, ""

_VALID_OPS = {"set_value", "transform_column", "cross_sheet_lookup", "reextract_pdf_text", "clarify"}
_MAX_PROPOSAL_ITEMS = 300


def get_sheet_protected_columns(sheet_name: str) -> dict[str, list[str]]:
    """返回目标工作表与 template_writer.py 一致的公式列、受保护默认禁区列及虚拟只读列清单。"""
    if sheet_name not in SHEET_SCHEMAS:
        return {"formula_cols": [], "forbidden_default_cols": [], "virtual_cols": []}
    forb_indices = FORBIDDEN_PROTO_DEFAULT_COLS.get(sheet_name, set())
    formula_cols: list[str] = []
    forbidden_default_cols: list[str] = []
    virtual_cols: list[str] = []
    for col in SHEET_SCHEMAS[sheet_name]["columns"]:
        key = col["key"]
        c_idx = col.get("col_idx")
        if col.get("virtual") is True or c_idx is None:
            virtual_cols.append(key)
        if c_idx is not None and (sheet_name, int(c_idx)) in ALLOWED_PROTO_FORMULA_COLS:
            formula_cols.append(key)
        if c_idx is not None and int(c_idx) in forb_indices:
            forbidden_default_cols.append(key)
    return {
        "formula_cols": formula_cols,
        "forbidden_default_cols": forbidden_default_cols,
        "virtual_cols": virtual_cols,
    }


def check_chat_edit_column_guard(
    sheet_name: str,
    col_key: str,
    new_value: Any = None,
) -> tuple[bool, str]:
    """校验对话改表目标列及写入值：禁止污染母版公式区、受保护默认值禁区、虚拟只读列或注入高危公式。"""
    if isinstance(new_value, str):
        s_val = new_value.strip()
        if s_val:
            ok_f, f_reason = _validate_formula_safe(s_val)
            if not ok_f:
                return False, f"公式安全拦截：{f_reason}"
            if s_val.startswith("="):
                return False, "禁止通过对话改表向底稿写入原始 Excel 公式（母版公式由院标模板统一维护）"

    if sheet_name not in SHEET_SCHEMAS:
        return True, ""
    col_meta = next((c for c in SHEET_SCHEMAS[sheet_name]["columns"] if c["key"] == col_key), None)
    if col_meta is None:
        return True, ""
    c_idx = col_meta.get("col_idx")
    if col_meta.get("virtual") is True:
        return False, f"列「{col_key}」为只读虚拟归属/参考列，禁止对话改表直接写入"
    if c_idx is not None and (sheet_name, int(c_idx)) in ALLOWED_PROTO_FORMULA_COLS:
        return False, f"列「{col_key}」属于母版公式保护区（ALLOWED_PROTO_FORMULA_COLS），禁止对话改表覆写"
    if c_idx is not None and int(c_idx) in FORBIDDEN_PROTO_DEFAULT_COLS.get(sheet_name, set()):
        return False, f"列「{col_key}」属于母版受保护默认值禁区（FORBIDDEN_PROTO_DEFAULT_COLS），禁止批量对话改表覆写"
    return True, ""


def _norm_key(s: str) -> str:
    return re.sub(r"[\s（）()\[\]【】·._\-/／%℃°³²]+", "", str(s or "").strip()).lower()


def resolve_sheet_name(raw_name: str, fallback: str = "") -> str:
    s = str(raw_name or "").strip()
    if s in SHEET_SCHEMAS:
        return s
    ns = _norm_key(s)
    if ns:
        aliases = {
            "基本信息表": "基本信息",
            "杆塔表": "杆塔明细表",
            "杆塔明细": "杆塔明细表",
            "基础表": "基础明细表",
            "基础明细": "基础明细表",
            "串型表": "串型汇总表",
            "串型汇总": "串型汇总表",
            "勘测表": "勘测信息一览表",
            "勘测一览": "勘测信息一览表",
            "结构材料": "结构设备材料表",
            "结构材料表": "结构设备材料表",
            "电气材料": "电气设备材料表",
            "电气材料表": "电气设备材料表",
            "光缆材料": "光缆设备材料表",
            "光缆材料表": "光缆设备材料表",
        }
        for k, v in aliases.items():
            if _norm_key(k) == ns:
                return v
        for name in SHEET_ORDER:
            sc = SHEET_SCHEMAS[name]
            if ns in _norm_key(name) or ns == _norm_key(sc.get("short_title", "")):
                return name
    if fallback in SHEET_SCHEMAS:
        return fallback
    return ""


def resolve_col_key(sheet_name: str, raw_col: str) -> str:
    if sheet_name not in SHEET_SCHEMAS:
        return ""
    cols = SHEET_SCHEMAS[sheet_name]["columns"]
    s = str(raw_col or "").strip()
    if not s:
        return ""
    for c in cols:
        if c["key"] == s:
            return c["key"]
    ns = _norm_key(s)
    for c in cols:
        if _norm_key(c["key"]) == ns or _norm_key(c.get("label", "")) == ns:
            return c["key"]
        grp_lbl = f"{c.get('group', '')}{c.get('label', '')}"
        if grp_lbl and _norm_key(grp_lbl) == ns:
            return c["key"]
    # 次优子串包含匹配（兼容带括号单位简写如 HRB400(kg)，优先更短/更精确的列）
    ns_bare = _norm_key(re.sub(r"[（(][^（）()]{1,10}[)）]$", "", s))
    cands = []
    for c in cols:
        nk = _norm_key(c["key"])
        nl = _norm_key(c.get("label", ""))
        if (ns and (ns in nk or ns in nl)) or (ns_bare and (ns_bare in nk or ns_bare in nl)):
            cands.append((len(nk), c["key"]))
    if cands:
        cands.sort(key=lambda x: x[0])
        return cands[0][1]
    return ""


def _row_anchor(sheet_name: str, row_obj: dict[str, Any], row_idx: int) -> str:
    out = row_obj.get("out") or {}
    for k in ("杆塔号", "基础型号", "线路段名称", "材料名称", "导线悬垂串.型号"):
        v = out.get(k)
        if v not in (None, ""):
            return str(v)[:36]
    return f"第 {row_idx + 1} 行"


def _to_float(val: Any) -> Optional[float]:
    if val in (None, "", "-", "—"):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"-?\d+(?:\.\d+)?", str(val))
    return float(m.group()) if m else None


def _match_where_clause(row_out: dict[str, Any], sheet_name: str, clause: dict[str, Any]) -> bool:
    if not isinstance(clause, dict):
        return True
    col = resolve_col_key(sheet_name, clause.get("col") or "")
    if not col:
        return True
    op = str(clause.get("op") or "eq").strip().lower()
    val = clause.get("val")
    cur = row_out.get(col)
    s_cur = "" if cur is None else str(cur).strip()
    s_val = "" if val is None else str(val).strip()

    if op == "empty":
        return cur in (None, "")
    if op == "not_empty":
        return cur not in (None, "")
    if op == "eq":
        f1, f2 = _to_float(cur), _to_float(val)
        if f1 is not None and f2 is not None and s_cur.replace(".", "", 1).lstrip("-").isdigit():
            return abs(f1 - f2) < 1e-6
        return s_cur.lower() == s_val.lower()
    if op == "neq":
        return not _match_where_clause(row_out, sheet_name, {"col": col, "op": "eq", "val": val})
    if op == "contains":
        return s_val.lower() in s_cur.lower()
    if op == "not_contains":
        return s_val.lower() not in s_cur.lower()
    if op == "startswith":
        return s_cur.lower().startswith(s_val.lower())
    if op == "in":
        pool = val if isinstance(val, (list, tuple, set)) else [x.strip() for x in s_val.split(",")]
        return any(s_cur.lower() == str(x).strip().lower() for x in pool)
    if op == "regex":
        try:
            return bool(re.search(s_val, s_cur, flags=re.IGNORECASE))
        except re.error:
            return False
    if op in ("gt", "gte", "lt", "lte"):
        f1, f2 = _to_float(cur), _to_float(val)
        if f1 is None or f2 is None:
            return False
        if op == "gt":
            return f1 > f2
        if op == "gte":
            return f1 >= f2
        if op == "lt":
            return f1 < f2
        return f1 <= f2
    return True


def _select_target_rows(
    sheet_name: str,
    rows: list[dict[str, Any]],
    target_cols: list[str],
    target_spec: dict[str, Any],
) -> list[int]:
    raw_indices = target_spec.get("row_indices")
    if isinstance(raw_indices, list) and raw_indices:
        cand = []
        for x in raw_indices:
            try:
                idx = int(x)
                if 0 <= idx < len(rows) and idx not in cand:
                    cand.append(idx)
            except (TypeError, ValueError):
                continue
    else:
        cand = list(range(len(rows)))

    rf = target_spec.get("row_filter") if isinstance(target_spec.get("row_filter"), dict) else {}
    only_empty = bool(rf.get("only_empty"))
    only_pending = bool(rf.get("only_pending"))
    where_list = rf.get("where") if isinstance(rf.get("where"), list) else []

    out_indices = []
    for idx in cand:
        r = rows[idx]
        r_out = r.get("out") or {}
        r_prov = r.get("prov") or {}
        if where_list and not all(_match_where_clause(r_out, sheet_name, w) for w in where_list):
            continue
        if only_empty:
            if not any(r_out.get(c) in (None, "") for c in target_cols):
                continue
        if only_pending:
            if not any(cell_display_status(r_out.get(c), r_prov.get(c)) in ("pending", "ai_pending") for c in target_cols):
                continue
        out_indices.append(idx)
    return out_indices


def _is_cell_manual_protected(prov: Optional[dict[str, Any]]) -> bool:
    if not isinstance(prov, dict):
        return False
    if is_human_protected(prov):
        return True
    return prov.get("method") in ("manual", "drawing_select")


def _apply_transform_value(raw_val: Any, row_out: dict[str, Any], sheet_name: str, spec: dict[str, Any]) -> tuple[bool, Any, str]:
    """受限白名单表内变换（零 eval 风险）。返回 (changed_ok, new_val, trace)。"""
    kind = str(spec.get("kind") or "").strip().lower()
    src_col = resolve_col_key(sheet_name, spec.get("src_col") or "")
    val = row_out.get(src_col) if src_col else raw_val
    raw_dec = spec.get("decimals")
    decimals = 3 if raw_dec is None else max(0, min(6, int(raw_dec)))

    if kind in ("mul", "div", "add", "sub", "round"):
        fv = _to_float(val)
        if fv is None:
            return False, val, ""
        factor = float(spec.get("factor", 1.0) if spec.get("factor") is not None else 1.0)
        offset = float(spec.get("offset", 0.0) if spec.get("offset") is not None else 0.0)
        if kind == "mul":
            nv = round(fv * factor, decimals)
            tr = f"{fv:g} × {factor:g} = {nv:g}"
        elif kind == "div":
            if abs(factor) < 1e-12:
                return False, val, ""
            nv = round(fv / factor, decimals)
            tr = f"{fv:g} ÷ {factor:g} = {nv:g}"
        elif kind == "add":
            nv = round(fv + offset, decimals)
            tr = f"{fv:g} + {offset:g} = {nv:g}"
        elif kind == "sub":
            nv = round(fv - offset, decimals)
            tr = f"{fv:g} - {offset:g} = {nv:g}"
        else:
            nv = round(fv, decimals)
            tr = f"round({fv:g}, {decimals}) = {nv:g}"
        if isinstance(nv, float) and nv == int(nv) and decimals == 0:
            nv = int(nv)
        return True, nv, tr

    if kind == "copy_col":
        if not src_col:
            return False, val, ""
        return True, row_out.get(src_col), f"复制自列《{src_col}》"

    if kind == "map_dict":
        mp = spec.get("mapping") if isinstance(spec.get("mapping"), dict) else {}
        s_val = "" if val is None else str(val).strip()
        if s_val in mp:
            return True, mp[s_val], f"字典映射：{s_val} → {mp[s_val]}"
        for k, v in mp.items():
            if k and k.lower() == s_val.lower():
                return True, v, f"字典映射：{s_val} → {v}"
        if spec.get("default") is not None:
            return True, spec["default"], f"字典默认映射 → {spec['default']}"
        return False, val, ""

    if kind == "regex_extract":
        pat = str(spec.get("pattern") or "")
        if not pat or val in (None, ""):
            return False, val, ""
        try:
            m = re.search(pat, str(val))
        except re.error:
            return False, val, ""
        if not m:
            return False, val, ""
        ext = m.group(1) if m.groups() else m.group(0)
        return True, ProjectTiziStore._coerce(ext), f"正则提取 /{pat}/ → {ext}"

    if kind == "regex_replace":
        pat = str(spec.get("pattern") or "")
        rep = str(spec.get("replacement") or "")
        if not pat or val in (None, ""):
            return False, val, ""
        try:
            nv = re.sub(pat, rep, str(val))
        except re.error:
            return False, val, ""
        return True, ProjectTiziStore._coerce(nv), f"正则替换 /{pat}/ → {nv}"

    if kind == "template":
        tmpl = str(spec.get("template") or "")
        if not tmpl:
            return False, val, ""
        def _rep(m):
            ck = resolve_col_key(sheet_name, m.group(1))
            v = row_out.get(ck) if ck else ""
            return "" if v is None else str(v)
        nv = re.sub(r"\{([^{}]+)\}", _rep, tmpl)
        return True, nv, f"模板拼装 → {nv}"

    if kind == "formula_expr":
        expr_tmpl = str(spec.get("template") or spec.get("pattern") or "")
        if not expr_tmpl:
            return False, val, ""
        missing_ref = False
        used_parts: list[str] = []

        def _num_rep(m):
            nonlocal missing_ref
            ck = resolve_col_key(sheet_name, m.group(1))
            fv = _to_float(row_out.get(ck)) if ck else None
            if fv is None:
                missing_ref = True
                return "0.0"
            used_parts.append(f"{ck}={fv:g}")
            return repr(float(fv))

        concrete_expr = re.sub(r"\{([^{}]+)\}", _num_rep, expr_tmpl)
        if missing_ref:
            return False, val, ""
        ok_ev, nv = _safe_eval_arithmetic(concrete_expr, decimals=decimals)
        if not ok_ev:
            return False, val, ""
        return True, nv, f"多列算式 ({', '.join(used_parts)}) → {nv:g}"

    return False, val, ""


def _safe_eval_arithmetic(expr: str, *, decimals: int = 3) -> tuple[bool, Any]:
    """基于 Python AST 白名单的纯算术求值器（严禁属性访问与任意调用）。"""
    import ast
    import operator

    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
    }
    uops = {ast.UAdd: operator.pos, ast.USub: operator.neg}
    funcs = {"round": round, "min": min, "max": max, "abs": abs}

    def _eval(node) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in uops:
            return float(uops[type(node.op)](_eval(node.operand)))
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            rhs = _eval(node.right)
            if isinstance(node.op, ast.Div) and abs(rhs) < 1e-12:
                raise ZeroDivisionError("div by zero")
            return float(ops[type(node.op)](_eval(node.left), rhs))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in funcs and not node.keywords:
            args = [_eval(a) for a in node.args]
            if node.func.id == "round":
                if len(args) == 1:
                    return float(round(args[0]))
                if len(args) == 2:
                    return float(round(args[0], int(round(args[1]))))
                raise ValueError("invalid round args")
            return float(funcs[node.func.id](*args))
        raise ValueError("unsafe ast node")

    try:
        tree = ast.parse(expr.strip(), mode="eval")
        res = round(_eval(tree), decimals)
        if res == int(res) and decimals == 0:
            return True, int(res)
        return True, res
    except Exception:  # noqa: BLE001
        return False, None


def _local_plan_fallback(
    user_text: str,
    ui_context: dict[str, Any],
    store: ProjectTiziStore,
) -> dict[str, Any]:
    """当未配置在线 Text LLM 时的离线确定性回退规划器（支持明确指令）。"""
    txt = str(user_text or "").strip()
    active_sheet = resolve_sheet_name(ui_context.get("active_sheet") or "", fallback="杆塔明细表")
    sel = ui_context.get("selected_cell") if isinstance(ui_context.get("selected_cell"), dict) else {}
    sel_sheet = resolve_sheet_name(sel.get("sheet") or "", fallback=active_sheet)
    sel_row = sel.get("row")
    sel_col = resolve_col_key(sel_sheet, sel.get("column") or "")

    # 0) 表内悬浮胶囊前缀格式：@<表名> 第N行（...）的「<列>」单元格：改为 X / @<表名> 的「<列>」列：空值改为 X
    m_at_cell = re.search(r"@([^\s：:]+)\s*第(\d+)行[^：:]*?[「『]([^」』]+)[」』][^：:]*[：:]\s*(?:改为|修改为|设为|改成|填为)?\s*([^\s，。；;]+)", txt)
    if m_at_cell:
        sh = resolve_sheet_name(m_at_cell.group(1), fallback=active_sheet)
        r_idx = max(0, int(m_at_cell.group(2)) - 1)
        col = resolve_col_key(sh, m_at_cell.group(3))
        if sh and col and r_idx < len((store.get_sheet(sh) or {}).get("rows") or []):
            val = ProjectTiziStore._coerce(m_at_cell.group(4).strip("「」\"'"))
            return {
                "op": "set_value",
                "rule_summary": f"将《{sh}》第 {r_idx + 1} 行「{col}」修改为 {val}",
                "overwrite_manual": True,
                "target": {"sheet": sh, "scope": "cell", "columns": [col], "row_indices": [r_idx], "row_filter": {}},
                "set_spec": {"action": "edit", "value": val},
            }

    m_at_col = re.search(r"@([^\s：:]+)\s*的?[「『]([^」』]+)[」』]列[：:]\s*(?:将|把)?(空值|空白|未填)?(?:单元格)?(?:统一)?(?:改为|修改为|设为|改成|填为|填充为)\s*([^\s，。；;]+)", txt)
    if m_at_col:
        sh = resolve_sheet_name(m_at_col.group(1), fallback=active_sheet)
        col = resolve_col_key(sh, m_at_col.group(2))
        if sh and col:
            only_empty = bool(m_at_col.group(3))
            val = ProjectTiziStore._coerce(m_at_col.group(4).strip("「」\"'"))
            return {
                "op": "set_value",
                "rule_summary": f"将《{sh}》「{col}」列{'空值' if only_empty else '全部行'}设为 {val}",
                "overwrite_manual": "覆盖" in txt,
                "target": {"sheet": sh, "scope": "column", "columns": [col], "row_indices": [], "row_filter": {"only_empty": only_empty}},
                "set_spec": {"action": "edit", "value": val},
            }

    # 1) 明确指令：把当前格 / 这一格改为 X
    m_cur = re.search(r"(?:把|将)?(?:当前格|这一格|该格|选中格)(?:的值)?(?:改为|修改为|设为|改成|填为|填充为)\s*([^\s，。；;]+)", txt)
    if m_cur and sel_sheet and sel_row is not None and sel_col:
        val = ProjectTiziStore._coerce(m_cur.group(1).strip("「」\"'"))
        return {
            "op": "set_value",
            "rule_summary": f"将《{sel_sheet}》第 {int(sel_row) + 1} 行「{sel_col}」修改为 {val}",
            "overwrite_manual": True,
            "target": {"sheet": sel_sheet, "scope": "cell", "columns": [sel_col], "row_indices": [int(sel_row)], "row_filter": {}},
            "set_spec": {"action": "edit", "value": val},
        }

    # 2) 明确指令：把当前列 / 这一列空值改为 X
    m_col = re.search(r"(?:把|将)?(?:当前列|这一列|该列)(?:中的?)?(空值|空白|未填)?(?:统一)?(?:改为|修改为|设为|改成|填为|填充为)\s*([^\s，。；;]+)", txt)
    if m_col and sel_sheet and sel_col:
        only_empty = bool(m_col.group(1))
        val = ProjectTiziStore._coerce(m_col.group(2).strip("「」\"'"))
        return {
            "op": "set_value",
            "rule_summary": f"将《{sel_sheet}》「{sel_col}」列{'空值' if only_empty else '全部行'}设为 {val}",
            "overwrite_manual": "覆盖" in txt,
            "target": {"sheet": sel_sheet, "scope": "column", "columns": [sel_col], "row_indices": [], "row_filter": {"only_empty": only_empty}},
            "set_spec": {"action": "edit", "value": val},
        }

    # 3) 明确指令：把 <塔号/锚点> 的 <列名> 改为 <值>
    m_ent = re.search(r"(?:把|将)([A-Za-z0-9\-_]+)(?:塔|号|基础)?的?[「『\"']?([^\s「」『』\"'改设]+?)[」』\"']?(?:改为|修改为|设为|改成)\s*([^\s，。；;]+)", txt)
    if m_ent:
        ent_id, raw_col, raw_val = m_ent.group(1), m_ent.group(2), m_ent.group(3)
        for sname in ([active_sheet] + [s for s in SHEET_ORDER if s != active_sheet]):
            col = resolve_col_key(sname, raw_col)
            if not col:
                continue
            rows = (store.get_sheet(sname) or {}).get("rows") or []
            matched = [i for i, r in enumerate(rows) if _row_anchor(sname, r, i).upper() == ent_id.upper()]
            if matched:
                val = ProjectTiziStore._coerce(raw_val.strip("「」\"'"))
                return {
                    "op": "set_value",
                    "rule_summary": f"将《{sname}》{ent_id} 的「{col}」修改为 {val}",
                    "overwrite_manual": True,
                    "target": {"sheet": sname, "scope": "cell", "columns": [col], "row_indices": matched, "row_filter": {}},
                    "set_spec": {"action": "edit", "value": val},
                }

    return {
        "op": "clarify",
        "rule_summary": "",
        "clarify_question": "当前未配置在线大模型，本地仅支持明确写法（如「把当前格改为 23.74」「把 NA117 的全重改为 23.74」「把当前列空值设为 0.8」）。配置 Text LLM 后即可支持自然语言规则计算与图纸定向重提取。",
    }


def _collect_candidate_pdfs(
    folder: str,
    aux_sources: dict[str, Any],
    semantic_map: Optional[dict[str, Any]],
    extract_spec: dict[str, Any],
    primary_pdf: str = "",
) -> list[tuple[str, str]]:
    """按 extract_spec.source_files / source_role / N1-L 语义角色收集候选 (rel, abs_path) 列表。"""
    if not folder or not os.path.isdir(folder):
        return []
    role = str(extract_spec.get("source_role") or "any").strip().lower()
    want_files = [str(x).replace("\\", "/") for x in (extract_spec.get("source_files") or []) if x]

    all_pdfs: list[tuple[str, str]] = []
    for dp, dns, fns in os.walk(folder):
        dns[:] = [d for d in dns if not d.startswith(".")]
        for fn in sorted(fns):
            if fn.lower().endswith(".pdf"):
                ap = os.path.join(dp, fn)
                rel = os.path.relpath(ap, folder).replace("\\", "/")
                all_pdfs.append((rel, ap))
    if not all_pdfs:
        return []

    rel_map = {rel: ap for rel, ap in all_pdfs}
    picked: list[tuple[str, str]] = []
    seen = set()

    def _add(rel_k: str, ap: str = ""):
        rk = str(rel_k or "").replace("\\", "/")
        if not ap:
            ap = rel_map.get(rk) or next((p for r, p in all_pdfs if os.path.basename(r) == os.path.basename(rk)), "")
        if ap and os.path.isfile(ap) and ap not in seen:
            seen.add(ap)
            picked.append((rk or os.path.relpath(ap, folder).replace("\\", "/"), ap))

    for wf in want_files:
        _add(wf)

    if not picked and role and role != "any":
        # 1) N1-L 语义地图角色匹配
        for dr in ((semantic_map or {}).get("doc_roles") or []):
            if str(dr.get("role") or "").lower() == role:
                _add(dr.get("rel") or "")
        # 2) aux_sources 匹配
        aux = (aux_sources or {}).get(role)
        if isinstance(aux, dict) and aux.get("path"):
            _add(aux.get("rel") or aux.get("name") or "", aux["path"])
        elif isinstance(aux, list):
            for a in aux:
                if isinstance(a, dict) and a.get("path"):
                    _add(a.get("rel") or a.get("name") or "", a["path"])
        # 3) struct 主表兜底优先命中 pipeline.profile.primary
        if role == "struct" and primary_pdf:
            _add(primary_pdf)

    if not picked:
        # 兜底返回最多 4 份文本最丰富的 PDF
        return all_pdfs[:4]
    return picked[:4]


@register_tool(
    "llm_plan_table_edit",
    SideEffectLevel.READ_ONLY,
    description="将用户自然语言修改或按规则提取提资表指令规划为受限声明式 TableEditPlan JSON",
)
def llm_plan_table_edit(
    *,
    user_text: str,
    ui_context: Optional[dict[str, Any]] = None,
    store: ProjectTiziStore,
    docs_summary: Optional[list[dict[str, Any]]] = None,
    gateway: Optional[VlmGateway] = None,
    cache_dir: Optional[str] = None,
) -> ToolResult[dict[str, Any]]:
    ui_ctx = dict(ui_context or {})
    if gateway is None or not gateway.text_configured:
        plan = _local_plan_fallback(user_text, ui_ctx, store)
        return ToolResult(ok=True, code=ErrorCode.OK, data=plan, summary=f"离线规划：{plan.get('op')}")

    active_sheet = resolve_sheet_name(ui_ctx.get("active_sheet") or "", fallback="杆塔明细表")
    protected_info = get_sheet_protected_columns(active_sheet)
    ui_ctx["protected_columns"] = protected_info
    manual_protected_count = 0
    if active_sheet in SHEET_SCHEMAS:
        for _r in ((store.get_sheet(active_sheet) or {}).get("rows") or []):
            for _pv in (_r.get("prov") or {}).values():
                if _is_cell_manual_protected(_pv):
                    manual_protected_count += 1
    ui_ctx["manual_protected_cells"] = manual_protected_count

    schemas_brief = {}
    for sname in SHEET_ORDER:
        p_info = get_sheet_protected_columns(sname)
        ro_set = set(p_info["formula_cols"]) | set(p_info["virtual_cols"]) | set(p_info["forbidden_default_cols"])
        schemas_brief[sname] = [
            {
                "key": c["key"],
                "label": c["label"],
                "group": c.get("group", ""),
                "unit": c.get("unit", ""),
                **({"readonly": True} if c["key"] in ro_set else {}),
            }
            for c in SHEET_SCHEMAS[sname]["columns"]
        ]
    sample_rows = []
    if active_sheet in SHEET_SCHEMAS:
        for idx, r in enumerate(((store.get_sheet(active_sheet) or {}).get("rows") or [])[:5]):
            sample_rows.append({"row_idx": idx, "out": r.get("out") or {}})

    sys_p, user_tmpl = load_prompt("llm_table_edit_plan_v1")
    used_skills_meta: list[dict[str, Any]] = []
    try:
        from ..skills.loader import build_skill_context_for_prompt, project_scope
        scope = project_scope(store)
        sk_ctx = build_skill_context_for_prompt(
            str(user_text or ""),
            sheet_name=active_sheet,
            max_active_skills=2,
            max_body_chars=1800, region=scope.get("region", ""), design_stage=scope.get("design_stage", ""),
        )
        if sk_ctx.get("prompt_block"):
            sys_p = sys_p + "\n\n" + sk_ctx["prompt_block"]
            used_skills_meta = list(sk_ctx.get("matched_skills") or [])
    except Exception:  # noqa: BLE001
        pass

    user_p = user_tmpl.format(
        ui_context_json=json.dumps(ui_ctx, ensure_ascii=False),
        schemas_json=json.dumps(schemas_brief, ensure_ascii=False)[:10000],
        sample_rows_json=json.dumps(sample_rows, ensure_ascii=False)[:3500],
        docs_json=json.dumps((docs_summary or [])[:20], ensure_ascii=False)[:2500],
        user_text=str(user_text or "").strip(),
    )
    try:
        raw, usage = gateway.call_text_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            prompt_version="llm_table_edit_plan_v1",
            max_tokens=2048,
            cache_dir=cache_dir,
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(ok=False, code=ErrorCode.INTERNAL_ERROR, summary=f"AI 表格修改规划失败：{exc}", recoverable=True)

    if not isinstance(raw, dict) or raw.get("op") not in _VALID_OPS:
        return ToolResult(
            ok=True,
            code=ErrorCode.OK,
            data={"op": "clarify", "clarify_question": "未能识别明确的修改或提取操作，请指明目标表名、列名以及具体修改/提取规则。"},
            summary="规划结果需澄清",
        )
    raw["_usage"] = usage
    raw["_used_skills"] = used_skills_meta
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data=raw,
        summary=f"规划完成：{raw.get('op')}",
        meta={"token_usage": usage, "used_skills": [s.get("id") for s in used_skills_meta if s.get("id")]},
    )


@register_tool(
    "llm_rule_reextract",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="07_hitl",
    description="按用户自然语言提取规则从 PDF 解析文本块定向重提取指定单元格/列，并执行引文与物理值域校验",
)
def llm_rule_reextract(
    *,
    workspace: Optional[TiziWorkspace] = None,
    target_sheet: str,
    target_columns: list[str],
    user_rule: str,
    targets: list[dict[str, Any]],
    pdf_files: list[tuple[str, str]],
    page_hints: Optional[list[int]] = None,
    keywords: Optional[list[str]] = None,
    gateway: Optional[VlmGateway] = None,
    cache_dir: Optional[str] = None,
) -> ToolResult[dict[str, Any]]:
    if gateway is None or not gateway.text_configured:
        return ToolResult(ok=False, code=ErrorCode.VLM_UNAVAILABLE, summary="Text LLM 未配置，无法执行规则驱动 PDF 重提取", recoverable=True)
    if not targets or not pdf_files:
        return ToolResult(ok=False, code=ErrorCode.INVALID_INPUT, summary="缺少待提取目标或候选 PDF 文件", recoverable=True)

    # 1) 收集并按相关性排序 PDF 页文本块
    kw_pool = [str(k).strip() for k in (keywords or []) if str(k).strip()]
    anchor_pool = [str(t.get("anchor") or "").strip() for t in targets[:30] if t.get("anchor")]
    for c in target_columns:
        kw_pool.extend([p for p in re.split(r"[.（）()\s]+", c) if len(p) >= 2])
    hint_set = {int(p) - 1 for p in (page_hints or []) if str(p).isdigit() and int(p) >= 1}

    scored_pages: list[tuple[float, str, int, list[dict[str, Any]], str]] = []
    for rel, ap in pdf_files:
        try:
            doc = cache.get_doc_features(ap, cache_dir=cache_dir)
        except Exception:  # noqa: BLE001
            continue
        pages = doc.get("pages") or []
        for pg in pages:
            pi = int(pg.get("page", 0))
            txt = str(pg.get("text") or "").strip()
            if not txt:
                continue
            sc = 0.0
            if pi in hint_set:
                sc += 50.0
            for a in anchor_pool:
                if a and a in txt:
                    sc += 6.0
            for kw in kw_pool:
                if kw and kw in txt:
                    sc += 2.5
            if sc > 0 or len(pages) <= 8:
                scored_pages.append((sc, rel, pi, pages, txt))

    if not scored_pages:
        return ToolResult(ok=False, code=ErrorCode.EMPTY_RESULT, summary="候选 PDF 中未找到含文字层的相关页面（若为纯扫描图请使用图纸框选或视觉重读）", recoverable=True)

    scored_pages.sort(key=lambda x: x[0], reverse=True)
    selected_chunks = []
    chunk_meta: dict[str, tuple[str, int, list[dict[str, Any]], str]] = {}
    total_chars = 0
    for _sc, rel, pi, pages_ref, txt in scored_pages[:12]:
        cid = f"F{len(selected_chunks) + 1}_P{pi + 1}"
        snippet = txt[:2400]
        if total_chars + len(snippet) > 14000:
            break
        chunk_meta[cid] = (rel, pi, pages_ref, txt)
        selected_chunks.append(f"=== chunk_id: {cid} (file: {rel}, page: {pi + 1}) ===\n{snippet}")
        total_chars += len(snippet)

    if not selected_chunks:
        return ToolResult(ok=False, code=ErrorCode.EMPTY_RESULT, summary="未能抽取有效文本块", recoverable=True)

    chunks_text = "\n\n".join(selected_chunks)
    all_source_text = "\n".join(v[3] for v in chunk_meta.values())
    sys_p, user_tmpl = load_prompt("llm_rule_reextract_v1")

    valid_row_set = {int(t["row_idx"]) for t in targets}
    anchor_by_row = {int(t["row_idx"]): str(t.get("anchor") or "").strip() for t in targets}
    valid_col_set = set(target_columns)
    extracted_items: list[dict[str, Any]] = []
    total_tokens = 0
    not_found_notes: list[str] = []

    for i in range(0, min(len(targets), _MAX_PROPOSAL_ITEMS), 25):
        batch = targets[i : i + 25]
        user_p = user_tmpl.format(
            target_sheet=target_sheet,
            target_columns=", ".join(target_columns),
            user_rule=user_rule,
            targets_json=json.dumps(batch, ensure_ascii=False),
            chunks_text=chunks_text,
        )
        try:
            raw, usage = gateway.call_text_json(
                system_prompt=sys_p,
                user_prompt=user_p,
                prompt_version="llm_rule_reextract_v1",
                max_tokens=4096,
                cache_dir=cache_dir,
            )
            total_tokens += int((usage or {}).get("total_tokens") or 0)
        except Exception:  # noqa: BLE001
            continue

        if raw.get("not_found_reason"):
            not_found_notes.append(str(raw["not_found_reason"])[:120])

        for ext in (raw.get("extractions") or []):
            if not isinstance(ext, dict):
                continue
            try:
                ridx = int(ext.get("row_idx", -1))
            except (TypeError, ValueError):
                continue
            col_k = resolve_col_key(target_sheet, ext.get("col_key") or (target_columns[0] if len(target_columns) == 1 else ""))
            val = ext.get("value")
            if ridx not in valid_row_set or col_k not in valid_col_set or val in (None, ""):
                continue
            val_coerced = ProjectTiziStore._coerce(val)
            cid = str(ext.get("chunk_id") or "").strip().upper()
            quote = str(ext.get("raw_quote") or "").strip()

            c_info = chunk_meta.get(cid)
            if c_info is None and cid:
                # 若模型写了 P14 简写，尝试按后缀匹配
                for k_cid, v_info in chunk_meta.items():
                    if k_cid.endswith(f"_{cid}") or k_cid == cid:
                        c_info = v_info
                        break
            if c_info is None and quote:
                # 严格按引文真实命中的文本块反查来源页，严禁盲绑第一个文本块伪造出处（ERR-6.x）
                for _k_cid, v_info in chunk_meta.items():
                    if verify_quote_in_text(quote, v_info[3]):
                        c_info = v_info
                        break
            row_anchor = anchor_by_row.get(ridx, "")
            if c_info is not None:
                rel_f, pg_idx, pages_ref, c_txt = c_info
                pg_words = (pages_ref[pg_idx].get("words") or []) if 0 <= pg_idx < len(pages_ref) else None
                grounded = bool(quote) and verify_quote_in_text(
                    quote, c_txt, anchor_keyword=row_anchor, page_words=pg_words,
                )
                pg_no, bbox = (
                    locate_quote_bbox(pages_ref, [pg_idx], raw_quote=quote, fallback_keywords=(str(val_coerced),))
                    if grounded
                    else (None, None)
                )
            else:
                grounded = False
                rel_f, pg_no, bbox = "", None, None
            ok_range, range_reason = verify_physical_range(col_k, val_coerced)

            guardrail_ok = bool(grounded and ok_range)
            reasons = []
            if not grounded:
                reasons.append("未在原文找到精确引文")
            if not ok_range:
                reasons.append(range_reason or "超出物理合理值域")

            extracted_items.append({
                "row_idx": ridx,
                "col_key": col_k,
                "new_value": val_coerced,
                "grounded": grounded,
                "guardrail_ok": guardrail_ok,
                "guardrail_reason": "；".join(reasons),
                "note": str(ext.get("note") or "")[:80],
                "self_conf": max(0.0, min(1.0, float(ext.get("self_conf") or 0.85))),
                "evidence": {
                    "file": rel_f,
                    "page": pg_no,
                    "bbox": bbox,
                    "quote": quote[:120],
                },
            })

    out = {
        "extractions": extracted_items,
        "total_tokens": total_tokens,
        "chunks_used": len(selected_chunks),
        "not_found_reason": "；".join(dict.fromkeys(not_found_notes)),
    }
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data=out,
        summary=f"规则定向重提取 {len(extracted_items)} 项（检索 {len(selected_chunks)} 页文本块）",
    )


def _simulate_chk_delta(pipeline: Any, store: ProjectTiziStore, selected_items: list[dict[str, Any]], method: str, rule_summary: str) -> list[dict[str, Any]]:
    """在只读副本上预演应用提案后的 CHK-01~08 变化（绝不污染原 store）。"""
    if pipeline is None or not selected_items:
        return []
    before_checks = list(getattr(pipeline, "workbook_checks", None) or [])
    if not before_checks:
        return []
    try:
        clone = ProjectTiziStore()
        clone.load_dict(copy.deepcopy(store.to_dict()))
        clone.apply_batch_edits(selected_items, batch_id="dry_run", method=method, rule_summary=rule_summary)
        if any(it.get("sheet") in ("基础库", "基础明细表", "杆塔明细表") for it in selected_items):
            from ..extractors import foundation as foundation_ext
            foundation_ext.recalc_foundation_links(clone)
        after_checks = list(pipeline.recompute_workbook_checks(store=clone) or [])
    except Exception:  # noqa: BLE001
        return []

    before_map = {str(c.get("code") or c.get("name")): c for c in before_checks}
    deltas = []
    for ac in after_checks:
        code = str(ac.get("code") or ac.get("name"))
        bc = before_map.get(code)
        if not bc:
            continue
        b_ok, a_ok = bool(bc.get("ok")), bool(ac.get("ok"))
        b_diff, a_diff = float(bc.get("diff") or 0), float(ac.get("diff") or 0)
        if b_ok != a_ok or abs(b_diff - a_diff) > 1e-4 or bc.get("required_for_export") != ac.get("required_for_export"):
            def _lbl(c):
                if c.get("ok"):
                    return "通过"
                if c.get("kind") == "incomplete" and isinstance(c.get("coverage"), (int, float)):
                    return f"覆盖{round(float(c['coverage']) * 100)}%"
                level = "阻断" if c.get("required_for_export") else "告警"
                return f"{level} · 差值 {c.get('diff', 0)}{c.get('unit', '')}"
            deltas.append({
                "code": code,
                "name": ac.get("name") or "",
                "before": _lbl(bc),
                "after": _lbl(ac),
                "improved": (not b_ok and a_ok) or (abs(a_diff) < abs(b_diff)),
                "regressed": (b_ok and not a_ok) or (not a_ok and abs(a_diff) > abs(b_diff)),
            })
    return deltas


def plan_and_build_proposal(
    *,
    store: ProjectTiziStore,
    user_text: str,
    ui_context: Optional[dict[str, Any]] = None,
    folder: str = "",
    aux_sources: Optional[dict[str, Any]] = None,
    semantic_map: Optional[dict[str, Any]] = None,
    gateway: Optional[VlmGateway] = None,
    workspace: Optional[TiziWorkspace] = None,
    cache_dir: Optional[str] = None,
    pipeline: Any = None,
) -> dict[str, Any]:
    """端到端执行：自然语言意图规划 → 沙箱试算 Diff → CHK 预演，返回可直接给前端确认的提案对象。"""
    ui_ctx = dict(ui_context or {})
    docs_summary = []
    for dr in ((semantic_map or {}).get("doc_roles") or []):
        docs_summary.append({"rel": dr.get("rel"), "role": dr.get("role"), "reason": dr.get("reason")})
    if not docs_summary and folder and os.path.isdir(folder):
        for rel, _ap in _collect_candidate_pdfs(folder, aux_sources or {}, semantic_map, {}):
            docs_summary.append({"rel": rel, "role": "unknown"})

    plan_res = llm_plan_table_edit(
        user_text=user_text,
        ui_context=ui_ctx,
        store=store,
        docs_summary=docs_summary,
        gateway=gateway,
        cache_dir=cache_dir,
    )
    if not plan_res.ok or not isinstance(plan_res.data, dict):
        return {"ok": False, "error": plan_res.summary}

    plan = plan_res.data
    op = str(plan.get("op") or "clarify")
    if op == "clarify":
        return {
            "ok": True,
            "need_clarify": True,
            "clarify_question": plan.get("clarify_question") or "请说明需要修改或提取的工作表名、列名和具体规则。",
            "plan": plan,
        }

    target_spec = plan.get("target") if isinstance(plan.get("target"), dict) else {}
    active_fallback = resolve_sheet_name(ui_ctx.get("active_sheet") or "", fallback="杆塔明细表")
    sheet_name = resolve_sheet_name(target_spec.get("sheet") or "", fallback=active_fallback)
    if not sheet_name or sheet_name not in SHEET_SCHEMAS:
        return {"ok": True, "need_clarify": True, "clarify_question": f"未识别目标工作表「{target_spec.get('sheet') or ''}」，请从 9 张提资表中指定。"}

    raw_cols = target_spec.get("columns") or []
    if isinstance(raw_cols, str):
        raw_cols = [raw_cols]
    target_cols = []
    for rc in raw_cols:
        ck = resolve_col_key(sheet_name, rc)
        if ck and ck not in target_cols:
            target_cols.append(ck)
    if not target_cols and isinstance(ui_ctx.get("selected_cell"), dict):
        sc_col = resolve_col_key(sheet_name, ui_ctx["selected_cell"].get("column") or "")
        if sc_col:
            target_cols = [sc_col]
    if not target_cols:
        return {"ok": True, "need_clarify": True, "clarify_question": f"在《{sheet_name}》中未匹配到目标列，请指明精确列名（如：{', '.join(c['label'] for c in SHEET_SCHEMAS[sheet_name]['columns'][:8])}）。"}

    rows = (store.get_sheet(sheet_name) or {}).get("rows") or []
    if not rows:
        return {"ok": True, "need_clarify": True, "clarify_question": f"《{sheet_name}》当前尚无数据行，请先完成图纸解析。"}

    matched_indices = _select_target_rows(sheet_name, rows, target_cols, target_spec)
    overwrite_manual = bool(plan.get("overwrite_manual", False))
    rule_summary = str(plan.get("rule_summary") or user_text)[:220]
    method = "ai_chat_extract" if op == "reextract_pdf_text" else "ai_chat_rule"

    items: list[dict[str, Any]] = []
    skipped_manual = 0
    rejected_guardrail = 0
    extra_note = ""

    if op == "set_value":
        ss = plan.get("set_spec") if isinstance(plan.get("set_spec"), dict) else {}
        act = str(ss.get("action") or "edit").strip().lower()
        new_raw = None if act == "clear" else ss.get("value")
        new_coerced = None if act == "clear" else ProjectTiziStore._coerce(new_raw)
        for idx in matched_indices:
            r = rows[idx]
            r_out = r.get("out") or {}
            r_prov = r.get("prov") or {}
            for col in target_cols:
                if not overwrite_manual and _is_cell_manual_protected(r_prov.get(col)):
                    skipped_manual += 1
                    continue
                old_v = r_out.get(col)
                if act == "edit" and new_coerced == old_v:
                    continue
                ok_g, g_msg = check_chat_edit_column_guard(
                    sheet_name, col, None if act in ("clear", "flag_pending", "confirm") else new_coerced
                )
                ok_r, r_msg = (True, "") if act in ("clear", "flag_pending", "confirm") else verify_physical_range(col, new_coerced)
                ok_all = bool(ok_g and ok_r)
                reason_all = "；".join(p for p in (g_msg, r_msg) if p)
                if not ok_all:
                    rejected_guardrail += 1
                items.append({
                    "item_id": f"c_{len(items)}",
                    "sheet": sheet_name,
                    "row_idx": idx,
                    "anchor": _row_anchor(sheet_name, r, idx),
                    "col_key": col,
                    "old_value": old_v,
                    "new_value": old_v if act in ("flag_pending", "confirm") else new_coerced,
                    "action": "edit" if act == "clear" else act,
                    "grounded": True,
                    "guardrail_ok": ok_all,
                    "guardrail_reason": reason_all,
                    "selected": ok_all,
                    "note": rule_summary[:80],
                })
                if len(items) >= _MAX_PROPOSAL_ITEMS:
                    break
            if len(items) >= _MAX_PROPOSAL_ITEMS:
                break

    elif op == "transform_column":
        ts = plan.get("transform_spec") if isinstance(plan.get("transform_spec"), dict) else {}
        for idx in matched_indices:
            r = rows[idx]
            r_out = r.get("out") or {}
            r_prov = r.get("prov") or {}
            for col in target_cols:
                if not overwrite_manual and _is_cell_manual_protected(r_prov.get(col)):
                    skipped_manual += 1
                    continue
                old_v = r_out.get(col)
                ok_t, nv, tr = _apply_transform_value(old_v, r_out, sheet_name, ts)
                if not ok_t or nv == old_v:
                    continue
                ok_g, g_msg = check_chat_edit_column_guard(sheet_name, col, nv)
                ok_r, r_msg = verify_physical_range(col, nv)
                ok_all = bool(ok_g and ok_r)
                reason_all = "；".join(p for p in (g_msg, r_msg) if p)
                if not ok_all:
                    rejected_guardrail += 1
                items.append({
                    "item_id": f"c_{len(items)}",
                    "sheet": sheet_name,
                    "row_idx": idx,
                    "anchor": _row_anchor(sheet_name, r, idx),
                    "col_key": col,
                    "old_value": old_v,
                    "new_value": nv,
                    "action": "edit",
                    "formula_trace": tr,
                    "grounded": True,
                    "guardrail_ok": ok_all,
                    "guardrail_reason": reason_all,
                    "selected": ok_all,
                    "note": tr or rule_summary[:80],
                })
                if len(items) >= _MAX_PROPOSAL_ITEMS:
                    break
            if len(items) >= _MAX_PROPOSAL_ITEMS:
                break

    elif op == "cross_sheet_lookup":
        ls = plan.get("lookup_spec") if isinstance(plan.get("lookup_spec"), dict) else {}
        src_sheet = resolve_sheet_name(ls.get("source_sheet") or sheet_name, fallback=sheet_name)
        jk_tgt = resolve_col_key(sheet_name, ls.get("join_key_target") or "")
        jk_src = resolve_col_key(src_sheet, ls.get("join_key_source") or jk_tgt)
        vc_src = resolve_col_key(src_sheet, ls.get("value_col_source") or target_cols[0])
        if not (jk_tgt and jk_src and vc_src):
            return {"ok": True, "need_clarify": True, "clarify_question": "跨表关联缺少有效的关联键或取值列，请指明按哪一列匹配（例如按「杆塔型号」或「基础型号」）。"}

        src_rows = (store.get_sheet(src_sheet) or {}).get("rows") or []
        lookup_map: dict[str, tuple[Any, str]] = {}
        for sr_i, sr in enumerate(src_rows):
            so = sr.get("out") or {}
            k = str(so.get(jk_src) or "").strip().upper()
            v = so.get(vc_src)
            if k and v not in (None, "") and k not in lookup_map:
                lookup_map[k] = (v, _row_anchor(src_sheet, sr, sr_i))

        for idx in matched_indices:
            r = rows[idx]
            r_out = r.get("out") or {}
            r_prov = r.get("prov") or {}
            k = str(r_out.get(jk_tgt) or "").strip().upper()
            if not k or k not in lookup_map:
                continue
            src_v, src_anc = lookup_map[k]
            for col in target_cols:
                if not overwrite_manual and _is_cell_manual_protected(r_prov.get(col)):
                    skipped_manual += 1
                    continue
                old_v = r_out.get(col)
                if old_v == src_v:
                    continue
                ok_g, g_msg = check_chat_edit_column_guard(sheet_name, col, src_v)
                ok_r, r_msg = verify_physical_range(col, src_v)
                ok_all = bool(ok_g and ok_r)
                reason_all = "；".join(p for p in (g_msg, r_msg) if p)
                if not ok_all:
                    rejected_guardrail += 1
                tr = f"按 {jk_tgt}={k} 关联《{src_sheet}》({src_anc}) 的 {vc_src} = {src_v}"
                items.append({
                    "item_id": f"c_{len(items)}",
                    "sheet": sheet_name,
                    "row_idx": idx,
                    "anchor": _row_anchor(sheet_name, r, idx),
                    "col_key": col,
                    "old_value": old_v,
                    "new_value": src_v,
                    "action": "edit",
                    "formula_trace": tr,
                    "grounded": True,
                    "guardrail_ok": ok_all,
                    "guardrail_reason": reason_all,
                    "selected": ok_all,
                    "note": tr[:90],
                })
                if len(items) >= _MAX_PROPOSAL_ITEMS:
                    break
            if len(items) >= _MAX_PROPOSAL_ITEMS:
                break

    elif op == "reextract_pdf_text":
        es = plan.get("extract_spec") if isinstance(plan.get("extract_spec"), dict) else {}
        primary_pdf = str(((getattr(pipeline, "profile", None) or {}).get("primary")) or "") if pipeline is not None else ""
        pdf_files = _collect_candidate_pdfs(folder, aux_sources or {}, semantic_map, es, primary_pdf=primary_pdf)
        if not pdf_files:
            return {"ok": True, "need_clarify": True, "clarify_question": "当前工程目录未找到可用的 PDF 原文，无法执行图纸规则重提取。"}

        req_targets = []
        for idx in matched_indices:
            r = rows[idx]
            r_out = r.get("out") or {}
            r_prov = r.get("prov") or {}
            if not overwrite_manual and all(_is_cell_manual_protected(r_prov.get(c)) for c in target_cols):
                skipped_manual += 1
                continue
            brief = {k: v for k, v in r_out.items() if v not in (None, "")}
            req_targets.append({
                "row_idx": idx,
                "anchor": _row_anchor(sheet_name, r, idx),
                "current_values": {c: r_out.get(c) for c in target_cols},
                "row_brief": dict(list(brief.items())[:8]),
            })
            if len(req_targets) >= 60:
                break

        re_res = llm_rule_reextract(
            workspace=workspace,
            target_sheet=sheet_name,
            target_columns=target_cols,
            user_rule=str(es.get("user_rule") or user_text),
            targets=req_targets,
            pdf_files=pdf_files,
            page_hints=es.get("page_hints") or [],
            keywords=es.get("keywords") or [],
            gateway=gateway,
            cache_dir=cache_dir,
        )
        if not re_res.ok:
            return {"ok": False, "error": re_res.summary}

        re_data = re_res.data or {}
        extra_note = str(re_data.get("not_found_reason") or "")
        for ext in (re_data.get("extractions") or []):
            ridx = int(ext["row_idx"])
            col = ext["col_key"]
            r = rows[ridx]
            r_out = r.get("out") or {}
            r_prov = r.get("prov") or {}
            if not overwrite_manual and _is_cell_manual_protected(r_prov.get(col)):
                skipped_manual += 1
                continue
            old_v = r_out.get(col)
            nv = ext["new_value"]
            if nv == old_v:
                continue
            ok_g, g_msg = check_chat_edit_column_guard(sheet_name, col, nv)
            g_ok = bool(ext.get("guardrail_ok", True)) and ok_g
            g_reason = "；".join(p for p in (g_msg, str(ext.get("guardrail_reason") or "")) if p)
            if not g_ok:
                rejected_guardrail += 1
            items.append({
                "item_id": f"c_{len(items)}",
                "sheet": sheet_name,
                "row_idx": ridx,
                "anchor": _row_anchor(sheet_name, r, ridx),
                "col_key": col,
                "old_value": old_v,
                "new_value": nv,
                "action": "edit",
                "grounded": bool(ext.get("grounded")),
                "guardrail_ok": g_ok,
                "guardrail_reason": g_reason,
                "selected": g_ok,
                "note": str(ext.get("note") or rule_summary[:70]),
                "evidence": ext.get("evidence"),
            })

    for item in items:
        item["row_identity"] = store.batch_identity(item["sheet"], item["row_idx"])
        item["allow_manual"] = overwrite_manual
    selected_for_sim = [it for it in items if it.get("selected")]
    chk_delta = _simulate_chk_delta(pipeline, store, selected_for_sim, method, rule_summary)

    from ..skills.loader import review_weight_rows
    weight_reviews = review_weight_rows(store, selected_for_sim) if sheet_name in ("电气设备材料表", "光缆设备材料表") else []
    proposal_id = f"prop_{int(time.time() * 1000)}"
    proposal = {
        "proposal_id": proposal_id,
        "store_revision": store.revision,
        "status": "pending",
        "op": op,
        "method": method,
        "user_text": str(user_text or "").strip(),
        "rule_summary": rule_summary,
        "sheet": sheet_name,
        "scope": str(target_spec.get("scope") or ("cell" if len(matched_indices) == 1 else "column")),
        "columns": target_cols,
        "plan": {k: v for k, v in plan.items() if k not in ("_usage", "_used_skills")},
        "used_skills": list(plan.get("_used_skills") or []),
        "stats": {
            "matched_rows": len(matched_indices),
            "proposed_changes": len(items),
            "selected_count": len(selected_for_sim),
            "skipped_manual": skipped_manual,
            "rejected_guardrail": rejected_guardrail,
        },
        "chk_delta": chk_delta,
        "weight_reviews": weight_reviews,
        "extra_note": extra_note,
        "items": items,
        "created_at": time.strftime("%H:%M:%S"),
    }
    if workspace is not None:
        workspace.write_json("07_hitl/pending_proposal.json", proposal)
    return {"ok": True, "need_clarify": False, "proposal": proposal}
