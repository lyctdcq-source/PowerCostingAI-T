# -*- coding: utf-8 -*-
"""《串型汇总表》（A..V 22 列）双源主备融合提取器（20261208 改造版）。

核心口径：
1. 主数据源优先采用《第二册 电气部分杆塔明细表》（`elec_tower_data`，受 `rules.aux_20261208.yaml`
   `strings.elec_tower_primary` 与最低覆盖率 `0.95` 护栏控制），缺电气塔位表或 OCR 覆盖不足时
   优雅回退《线路设备材料清册》（`electrical_rows` + `optical_rows`）；
2. 与材料清册执行逐段逐型号双源交叉核对，自动挂接 `prov[col]["dual_source"]` 与 `meta["reconcile_summary"]`，
   重点拦截两类 2 倍翻倍风险：
   - 双联耐张串（如 `2N-*`）将单联串数 ×2 误填为「组」；
   - 防振锤清册单位为「套/付」而本表为「个」时的 1:2 成对换算差；
3. 修正地线防振锤映射：所在段地线含 OPGW/光缆 → `光缆`，纯普通避雷线 → `避雷线`，双地线混配标 `pending`；
4. 按行角色显式生成 `M~V`（Col 13..22）条件默认值（保留 `O/V` X 射线探伤默认 `0` 并对 110kV+ 附风控提示），
   确保配合 `template_writer.FORBIDDEN_PROTO_DEFAULT_COLS` 既不残留第 4 行脏样例又完整输出母版默认；
5. 每条独立串型/防振锤独立成行、按 `(project, segment, role, model)` 稳定排序并携带 `project_id`。
"""
from __future__ import annotations

import re
from collections import OrderedDict

from ..harness.store import is_human_protected
from ..provenance import make_evidence, make_prov
from .materials import load_aux_20261208_rules

_ROLE_ORDER = {"susp": 0, "tens": 1, "jump": 2, "damp": 3}


def _norm_model_key(model: str) -> str:
    s = re.sub(r"\s+", "", str(model or "")).upper()
    s = s.replace("（", "(").replace("）", ")").replace("—", "-").replace("－", "-").replace("_", "-")
    return s


def _classify_susp_type(name: str, spec: str) -> str:
    """严格对齐母版《隐藏表（勿删）》G113:G123 全部 11 项串型枚举。"""
    n = str(name or "")
    sp = _norm_model_key(spec)
    is_ds = ("倒伞" in n) or sp.startswith("DS-") or ("-DS" in sp)
    is_v = (not is_ds) and ("V型" in n or "V串" in n or bool(re.match(r"^[12346]?V-", sp)))

    # 联数判定
    if "六联" in n or "六串" in n or re.match(r"^6[XV]-", sp) or "6S" in sp:
        legs = 6
    elif "四联" in n or "四串" in n or re.match(r"^4[XV]-", sp) or "4S" in sp:
        legs = 4
    elif "三联" in n or "三串" in n or re.match(r"^3[XV]-", sp) or "3S" in sp:
        legs = 3
    elif (
        "双串" in n or "双联" in n
        or re.search(r"(?:^|-)2(?:S|E2|B2|U2)", sp)
        or bool(re.match(r"^2(?:X|V|DS|T|GST)-", sp))
    ):
        legs = 2
    else:
        legs = 1

    if is_ds:
        return "倒伞型双联串" if legs >= 2 else "倒伞型单联串"
    if is_v:
        return {1: "V型单联串", 2: "V型双联串", 3: "V型三联串", 4: "V型四联串", 6: "V型六联串"}.get(legs, "V型单联串")
    return {1: "I型单联串", 2: "I型双联串", 4: "I型四联串", 6: "I型六联串"}.get(legs, "I型双联串" if legs == 3 else "I型单联串")


def _classify_jumper_type(name: str, spec: str) -> str:
    n = str(name or "")
    sp = _norm_model_key(spec)
    if "双联" in n or "双串" in n or bool(re.match(r"^2(?:GST|T|TX)-", sp)):
        return "I型双联串"
    if "V型" in n:
        return "V型单联串"
    return "I型单联串"


def _classify_damper_kind(
    name: str,
    spec: str,
    is_optical: bool = False,
    *,
    seg_has_opgw: bool | None = None,
    seg_has_plain_gw: bool | None = None,
) -> tuple[str, bool]:
    """严格对齐母版《隐藏表（勿删）》A13:A15 合法枚举：['导线', '避雷线', '光缆']。

    返回 `(kind, is_ambiguous_mixed_gw)`：
    - 光缆表或含 OPGW/光缆 → `光缆`；
    - 地线/FRY-1/2 防振锤：若该线段地线配置含 OPGW → `光缆`（若同时配普通避雷线则标 `is_ambiguous_mixed_gw=True`），
      若纯普通避雷线且无 OPGW → `避雷线`；
    - 其余导线防振锤 → `导线`。
    """
    combo = f"{name or ''} {spec or ''}"
    combo_up = combo.upper()
    if is_optical or "OPGW" in combo_up or "光缆" in combo:
        return "光缆", False

    sp = _norm_model_key(spec)
    is_gnd_damper = (
        "地线" in (name or "")
        or "避雷线" in (name or "")
        or bool(re.match(r"^FR[YH]?-[12](?:\b|/|$)", sp))
    )
    if is_gnd_damper:
        if seg_has_opgw is True:
            return "光缆", bool(seg_has_plain_gw)
        if seg_has_opgw is False:
            return "避雷线", False
        # 未提供基本信息地线配置时：显式写「避雷线」→ 避雷线；仅写「地线」或 FRY-1/2 → 保留 避雷线（或由上层光缆表覆盖）
        return "避雷线", False
    return "导线", False


def _is_ground_wire_string(name: str, spec: str) -> bool:
    s = f"{name or ''} {spec or ''}"
    return ("地线" in s or "OPGW" in s.upper() or re.match(r"^[12]?(BN|BX|GN|GX)-", _norm_model_key(spec)) is not None)


def _is_double_tension_model(model: str, raw_name: str = "") -> bool:
    sp = _norm_model_key(model)
    return (
        "双联" in (raw_name or "")
        or "双串" in (raw_name or "")
        or bool(re.match(r"^2N-", sp))
        or "2U2" in sp
        or "1U2" in sp
    )


def _parse_kv(raw) -> int:
    m = re.search(r"(\d{2,4})", str(raw or ""))
    return int(m.group(1)) if m else 0


def _parse_circuits(raw) -> int:
    s = str(raw or "")
    if "四回" in s or "4回" in s:
        return 4
    if "双回" in s or "2回" in s:
        return 2
    if "单回" in s or "1回" in s:
        return 1
    return 1


_TERMINAL_MODEL_RE = re.compile(
    r"(?:^|[-_/（(])(?:ZD|DJ|JD|JZD|GJD|GZD)(?:\d|[A-Z]|$|[-_/）)])",
    re.IGNORECASE,
)
_TERMINAL_J_RE = re.compile(
    r"(?:^|[-_/])J\d*[-_/]?(?:ZD|DJ|JD|终端)",
    re.IGNORECASE,
)


def _is_terminal_tower(tower_row: dict) -> bool:
    """识别单侧挂线终端塔（按显式标志、塔型/塔性/备注中的 终端/单侧挂线 及 ZD/-DJ/-JD/-JZD 终端代号）。"""
    if not isinstance(tower_row, dict):
        return False
    out = tower_row.get("out") or {}
    if tower_row.get("is_terminal") is True:
        return True
    explicit_flag = out.get("是否终端塔")
    if explicit_flag in (True, 1) or str(explicit_flag or "").strip().lower() in ("是", "y", "yes", "true", "1"):
        return True

    cls_txt = " ".join(
        str(out.get(k) or "")
        for k in ("杆塔分类", "塔型分类", "塔性", "杆塔性质", "使用条件")
    )
    remark_txt = " ".join(
        str(v or "")
        for v in (
            out.get("备注"), out.get("说明"),
            tower_row.get("remark"), tower_row.get("note"),
        )
    )
    mdl = str(out.get("杆塔型号") or out.get("塔型") or "").strip()
    combo = f"{cls_txt} {remark_txt} {mdl}"
    if "终端" in combo or "单侧挂线" in combo:
        return True
    mdl_up = mdl.upper()
    if _TERMINAL_MODEL_RE.search(mdl_up) or _TERMINAL_J_RE.search(mdl_up):
        return True
    return False


def _is_tension_tower(tower_row: dict) -> bool:
    if _is_terminal_tower(tower_row):
        return True
    out = tower_row.get("out") or {}
    cls_txt = str(out.get("杆塔分类") or out.get("塔型分类") or out.get("塔性") or "")
    if any(k in cls_txt for k in ("耐张", "转角", "终端", "换位")):
        return True
    if "直线" in cls_txt:
        return False
    mdl = str(out.get("杆塔型号") or "").upper()
    if re.search(r"(?:^|-)J\d|DJ|GJ|NJ|SJ|FJ|ZD|JD", mdl):
        return True
    ang = out.get("转角度数") or out.get("转角")
    try:
        if ang not in (None, "") and float(ang) > 0.0:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _estimate_tension_expected_groups(
    tens_cnt: int,
    term_cnt: int,
    circuits: int,
) -> tuple[int, str]:
    """估算线路段耐张串理论组数（每基终端塔按单侧挂线 3×回路数 计列，扣减 3×回路数）。"""
    eff_tens = max(0, int(tens_cnt or 0))
    eff_term = min(max(0, int(term_cnt or 0)), eff_tens)
    eff_circ = max(1, int(circuits or 1))
    expected = max(0, eff_tens * 6 * eff_circ - eff_term * 3 * eff_circ)
    if eff_term > 0:
        trace = (
            f"耐张理论组数 = {eff_tens}×6×{eff_circ} - 终端塔{eff_term}基×3×{eff_circ} = {expected}组"
            f"（终端塔单侧挂线修正 {eff_term} 基）"
        )
    else:
        trace = f"耐张理论组数 = {eff_tens}×6×{eff_circ} = {expected}组"
    return expected, trace


def _build_segment_context(
    basic_rows: list | None,
    tower_rows: list | None,
    electrical_rows: list | None,
    optical_rows: list | None,
    segment_registry=None,
) -> tuple[dict[str, dict], dict[str, tuple[str, str]]]:
    """聚合各线路段的工程归属、电压等级、回路数、地线 OPGW 配置及直线/耐张塔数。"""
    seg_ctx: dict[str, dict] = {}
    tower_to_seg: dict[str, tuple[str, str]] = {}

    def _ensure(seg: str) -> dict:
        seg = str(seg or "线路段1").strip() or "线路段1"
        if seg not in seg_ctx:
            pid = ""
            if segment_registry and hasattr(segment_registry, "project_for_segment"):
                p, _ = segment_registry.project_for_segment(seg)
                pid = str(p or "").strip()
            seg_ctx[seg] = {
                "segment": seg,
                "project_id": pid,
                "voltage_kv": 0,
                "circuits": 1,
                "has_opgw": None,      # True / False / None(未知)
                "has_plain_gw": None,  # True / False / None(未知)
                "straight_towers": 0,
                "tension_towers": 0,
                "terminal_towers": 0,
                "total_towers": 0,
                "order": len(seg_ctx),
            }
        return seg_ctx[seg]

    for br in basic_rows or []:
        out = br.get("out") or {}
        seg = str(out.get("线路段名称") or "").strip()
        if not seg:
            continue
        ctx = _ensure(seg)
        if br.get("project_id"):
            ctx["project_id"] = str(br["project_id"]).strip()
        kv = _parse_kv(out.get("电压等级"))
        if kv:
            ctx["voltage_kv"] = kv
        circ = _parse_circuits(out.get("回路类型"))
        if circ:
            ctx["circuits"] = circ
        gw1 = str(out.get("地线1型号") or "").strip()
        gw2 = str(out.get("地线2型号") or "").strip()
        gws = [g for g in (gw1, gw2) if g and g not in ("无", "-", "/")]
        if gws:
            has_o = any("OPGW" in g.upper() or "光缆" in g for g in gws)
            has_p = any("OPGW" not in g.upper() and "光缆" not in g for g in gws)
            ctx["has_opgw"] = has_o
            ctx["has_plain_gw"] = has_p

    for tr in tower_rows or []:
        out = tr.get("out") or {}
        seg = str(out.get("线路段名称") or "").strip() or "线路段1"
        tno = str(out.get("杆塔号") or "").strip().upper()
        ctx = _ensure(seg)
        if tr.get("project_id") and not ctx["project_id"]:
            ctx["project_id"] = str(tr["project_id"]).strip()
        if tno:
            tower_to_seg[tno] = (seg, ctx["project_id"])
            ctx["total_towers"] += 1
            if _is_tension_tower(tr):
                ctx["tension_towers"] += 1
                if _is_terminal_tower(tr):
                    ctx["terminal_towers"] += 1
            else:
                ctx["straight_towers"] += 1
        elif _is_tension_tower(tr):
            ctx["total_towers"] += 1
            ctx["tension_towers"] += 1
            if _is_terminal_tower(tr):
                ctx["terminal_towers"] += 1

    # 从光缆材料表补充确认该段是否配置 OPGW
    for r in optical_rows or []:
        out = r.get("out") or {}
        seg = str(out.get("线路段名称") or "").strip() or "线路段1"
        ctx = _ensure(seg)
        if r.get("project_id") and not ctx["project_id"]:
            ctx["project_id"] = str(r["project_id"]).strip()
        combo = f"{out.get('材料名称') or ''} {out.get('规格型号') or ''}".upper()
        if "OPGW" in combo and ctx["has_opgw"] is None:
            ctx["has_opgw"] = True

    for r in electrical_rows or []:
        out = r.get("out") or {}
        seg = str(out.get("线路段名称") or "").strip() or "线路段1"
        ctx = _ensure(seg)
        if r.get("project_id") and not ctx["project_id"]:
            ctx["project_id"] = str(r["project_id"]).strip()

    return seg_ctx, tower_to_seg


_FITTING_BLACKLIST_RE = re.compile(r"(线夹|夹具|抱箍|引流板)")


def _is_loose_fitting_blacklisted(name: str, spec: str = "") -> bool:
    """P0-7：硬禁含「线夹/夹具/抱箍/引流板」且不含「串」的金具散件被误归入绝缘子串（尤其 jump 跳线串）。"""
    nm = str(name or "").strip()
    if not nm or "串" in nm:
        return False
    return bool(_FITTING_BLACKLIST_RE.search(nm))


def _make_qty_conflict_candidates(v1, label1: str, v2, label2: str) -> list[dict]:
    """P0-1a：统一构造结构化 conflict_candidates 对象列表，严禁写入裸标量。"""
    cands: list[dict] = []
    seen = set()
    for lbl, val in ((label1, v1), (label2, v2)):
        if val is None or val in seen:
            continue
        seen.add(val)
        cands.append({"label": str(lbl), "value": val})
    return cands


def _collect_material_items(
    electrical_rows: list | None,
    optical_rows: list | None,
    llm_classifications: dict | None,
    seg_ctx: dict[str, dict],
) -> dict[str, list[dict]]:
    """从《电气设备材料表》与《光缆设备材料表》提取各线路段串型与防振锤汇总基准。"""
    cls_map = llm_classifications if isinstance(llm_classifications, dict) else {}
    raw_by_seg: dict[str, list[dict]] = OrderedDict()

    def _add(seg: str, item: dict):
        raw_by_seg.setdefault(seg, []).append(item)

    for r in electrical_rows or []:
        out = r.get("out") or {}
        prov = r.get("prov") or {}
        seg = str(out.get("线路段名称") or "线路段1").strip() or "线路段1"
        ctx = seg_ctx.get(seg) or {}
        name = str(out.get("材料名称") or "").strip()
        spec = str(out.get("规格型号") or "").strip()
        unit = str(out.get("单位") or "").strip()
        qty = out.get("设计用量（不含损耗）")
        spare = out.get("试验或备用量")
        if qty in (None, "", 0):
            continue
        evs = (prov.get("材料名称") or {}).get("evidences") or []
        pid = str(r.get("project_id") or ctx.get("project_id") or "").strip()

        if "防振锤" in name or "防振鞭" in name:
            dkind, mixed_gw = _classify_damper_kind(
                name, spec, is_optical=False,
                seg_has_opgw=ctx.get("has_opgw"),
                seg_has_plain_gw=ctx.get("has_plain_gw"),
            )
            _add(seg, {
                "role": "damp",
                "model": spec or name,
                "kind": dkind,
                "mixed_gw": mixed_gw,
                "qty": qty,
                "spare": spare,
                "unit": unit,
                "evs": evs,
                "raw": f"{name} {spec} = {qty}{unit}",
                "raw_name": name,
                "from_llm": False,
                "project_id": pid,
            })
            continue

        if _is_ground_wire_string(name, spec):
            continue

        # P0-7：散件线夹/夹具/抱箍/引流板（名称不含「串」）硬禁止进入悬垂/耐张/跳线串
        if _is_loose_fitting_blacklisted(name, spec):
            continue

        if "跳线串" in name or re.match(r"^[12346]?(GST|TX|T)-", _norm_model_key(spec)):
            _add(seg, {
                "role": "jump",
                "model": spec or name,
                "kind": _classify_jumper_type(name, spec),
                "qty": qty,
                "spare": spare,
                "unit": unit,
                "evs": evs,
                "raw": f"{name} {spec} = {qty}{unit}",
                "raw_name": name,
                "from_llm": False,
                "project_id": pid,
            })
            continue

        if ("耐张" in name and "串" in name) or re.match(r"^[12346]?N-", _norm_model_key(spec)):
            _add(seg, {
                "role": "tens",
                "model": spec or name,
                "kind": None,
                "qty": qty,
                "spare": spare,
                "unit": unit,
                "evs": evs,
                "raw": f"{name} {spec} = {qty}{unit}",
                "raw_name": name,
                "from_llm": False,
                "project_id": pid,
            })
            continue

        if ("悬垂" in name and "串" in name) or re.match(r"^[12346]?[XV]-|^DS-", _norm_model_key(spec)):
            _add(seg, {
                "role": "susp",
                "model": spec or name,
                "kind": _classify_susp_type(name, spec),
                "qty": qty,
                "spare": spare,
                "unit": unit,
                "evs": evs,
                "raw": f"{name} {spec} = {qty}{unit}",
                "raw_name": name,
                "from_llm": False,
                "project_id": pid,
            })
            continue

        l_info = cls_map.get(f"electrical|{name}|{spec}")
        if isinstance(l_info, dict) and l_info.get("string_role") in ("susp", "tens", "jump", "damp"):
            srole = l_info["string_role"]
            if srole in ("susp", "tens", "jump") and _is_loose_fitting_blacklisted(name, spec):
                continue
            if srole == "damp":
                dkind_def, mixed_gw = _classify_damper_kind(
                    name, spec, is_optical=False,
                    seg_has_opgw=ctx.get("has_opgw"),
                    seg_has_plain_gw=ctx.get("has_plain_gw"),
                )
                _add(seg, {
                    "role": "damp",
                    "model": spec or name,
                    "kind": l_info.get("damper_kind") or dkind_def,
                    "mixed_gw": mixed_gw,
                    "qty": qty, "spare": spare, "unit": unit,
                    "evs": evs, "raw": f"{name} {spec} = {qty} (LLM)", "raw_name": name,
                    "from_llm": True, "project_id": pid,
                })
            elif srole == "jump":
                _add(seg, {
                    "role": "jump",
                    "model": spec or name,
                    "kind": l_info.get("string_type") or _classify_jumper_type(name, spec),
                    "qty": qty, "spare": spare, "unit": unit,
                    "evs": evs, "raw": f"{name} {spec} = {qty} (LLM)", "raw_name": name,
                    "from_llm": True, "project_id": pid,
                })
            elif srole == "tens":
                _add(seg, {
                    "role": "tens",
                    "model": spec or name, "kind": None,
                    "qty": qty, "spare": spare, "unit": unit,
                    "evs": evs, "raw": f"{name} {spec} = {qty} (LLM)", "raw_name": name,
                    "from_llm": True, "project_id": pid,
                })
            elif srole == "susp":
                _add(seg, {
                    "role": "susp",
                    "model": spec or name,
                    "kind": l_info.get("string_type") or _classify_susp_type(name, spec),
                    "qty": qty, "spare": spare, "unit": unit,
                    "evs": evs, "raw": f"{name} {spec} = {qty} (LLM)", "raw_name": name,
                    "from_llm": True, "project_id": pid,
                })

    # 光缆防振锤
    for r in optical_rows or []:
        out = r.get("out") or {}
        prov = r.get("prov") or {}
        seg = str(out.get("线路段名称") or "线路段1").strip() or "线路段1"
        ctx = seg_ctx.get(seg) or {}
        name = str(out.get("材料名称") or "").strip()
        spec = str(out.get("规格型号") or "").strip()
        unit = str(out.get("单位") or "").strip()
        qty = out.get("设计用量（不含损耗）")
        spare = out.get("试验或备用量")
        if qty in (None, "", 0):
            continue
        if "防振锤" in name or "防振鞭" in name:
            evs = (prov.get("材料名称") or {}).get("evidences") or []
            pid = str(r.get("project_id") or ctx.get("project_id") or "").strip()
            _add(seg, {
                "role": "damp",
                "model": spec or name,
                "kind": "光缆",
                "mixed_gw": False,
                "qty": qty,
                "spare": spare,
                "unit": unit,
                "evs": evs,
                "raw": f"{name} {spec} = {qty}{unit}",
                "raw_name": name,
                "from_llm": False,
                "project_id": pid,
            })

    return raw_by_seg


def _aggregate_elec_tower_items(
    elec_tower_data: dict | None,
    tower_to_seg: dict[str, tuple[str, str]],
    seg_ctx: dict[str, dict],
) -> tuple[dict[str, dict], float, int]:
    """从《电气部分杆塔明细表》逐塔汇总各线路段悬垂串/耐张串/跳线串及导线/地线防振锤。

    返回 `(by_seg_agg, coverage_ratio, towers_with_payload)`。
    """
    towers_map = (elec_tower_data or {}).get("towers") if isinstance(elec_tower_data, dict) else None
    if not isinstance(towers_map, dict) or not towers_map:
        return {}, 0.0, 0

    default_seg = next(iter(seg_ctx.keys()), "线路段1")
    by_seg: dict[str, dict] = OrderedDict()
    matched_known_towers = 0
    towers_with_payload = 0

    def _seg_bucket(seg: str, pid: str) -> dict:
        return by_seg.setdefault(seg, {
            "segment": seg,
            "project_id": pid,
            "susp": OrderedDict(),   # norm_key -> {model, qty, towers, evs}
            "tens": OrderedDict(),
            "jump": OrderedDict(),
            "damp_cond": {"qty": 0, "towers": [], "exprs": [], "evs": []},
            "damp_gnd": {"qty": 0, "towers": [], "exprs": [], "evs": []},
        })

    for raw_tno, rec in towers_map.items():
        if not isinstance(rec, dict):
            continue
        tno = str(rec.get("tower_no") or raw_tno).strip().upper()
        has_str = bool(rec.get("insulator_strings") or rec.get("jumper_strings") or rec.get("dampers"))
        if tno in tower_to_seg:
            seg, pid = tower_to_seg[tno]
            matched_known_towers += 1
        else:
            seg = str(rec.get("segment") or default_seg).strip() or default_seg
            pid = str(rec.get("project_id") or (seg_ctx.get(seg) or {}).get("project_id") or "").strip()

        if not has_str:
            continue
        towers_with_payload += 1
        b = _seg_bucket(seg, pid)
        rel = str(rec.get("rel") or "")
        page = rec.get("page")

        for ins in rec.get("insulator_strings") or []:
            mdl = str(ins.get("model") or "").strip()
            qty = ins.get("qty")
            kind = ins.get("kind") or ("tens" if re.match(r"^[12346]?N-", _norm_model_key(mdl)) else "susp")
            if not mdl or qty in (None, 0):
                continue
            mk = _norm_model_key(mdl)
            slot = b[kind].setdefault(mk, {"model": mdl, "qty": 0, "towers": [], "evs": []})
            slot["qty"] += int(qty)
            slot["towers"].append(f"{tno}:{qty}")
            if len(slot["evs"]) < 6:
                slot["evs"].append(make_evidence(
                    f"电气塔位表({tno})", rel, page=page, bbox=ins.get("bbox"),
                    raw_text=f"{tno} {ins.get('raw') or mdl}",
                ))

        for jmp in rec.get("jumper_strings") or []:
            mdl = str(jmp.get("model") or "").strip()
            qty = jmp.get("qty")
            if not mdl or qty in (None, 0):
                continue
            mk = _norm_model_key(mdl)
            slot = b["jump"].setdefault(mk, {"model": mdl, "qty": 0, "towers": [], "evs": []})
            slot["qty"] += int(qty)
            slot["towers"].append(f"{tno}:{qty}")
            if len(slot["evs"]) < 6:
                slot["evs"].append(make_evidence(
                    f"电气塔位表({tno})", rel, page=page, bbox=jmp.get("bbox"),
                    raw_text=f"{tno} {jmp.get('raw') or mdl}",
                ))

        dmp = rec.get("dampers") or {}
        if isinstance(dmp, dict):
            c_qty = dmp.get("conductor")
            if c_qty not in (None, 0):
                b["damp_cond"]["qty"] += int(c_qty)
                c_expr = dmp.get("conductor_expr") or str(c_qty)
                b["damp_cond"]["towers"].append(f"{tno}:{c_expr}={c_qty}")
                if len(b["damp_cond"]["evs"]) < 6:
                    b["damp_cond"]["evs"].append(make_evidence(
                        f"电气塔位表({tno})", rel, page=page, bbox=dmp.get("bbox"),
                        raw_text=f"{tno} 导线防振锤 {c_expr}={c_qty}",
                    ))
            g_qty = dmp.get("ground")
            if g_qty not in (None, 0):
                b["damp_gnd"]["qty"] += int(g_qty)
                g_expr = dmp.get("ground_expr") or str(g_qty)
                b["damp_gnd"]["towers"].append(f"{tno}:{g_expr}={g_qty}")
                if len(b["damp_gnd"]["evs"]) < 6:
                    b["damp_gnd"]["evs"].append(make_evidence(
                        f"电气塔位表({tno})", rel, page=page, bbox=dmp.get("bbox"),
                        raw_text=f"{tno} 地线防振锤 {g_expr}={g_qty}",
                    ))

    if tower_to_seg:
        coverage = round(matched_known_towers / len(tower_to_seg), 4)
    else:
        coverage = 1.0 if towers_with_payload > 0 else 0.0
    return by_seg, coverage, towers_with_payload


def _apply_conditional_defaults(
    out_r: dict,
    prov_r: dict,
    *,
    role: str,
    voltage_kv: int,
    xray_warn_min_kv: int,
) -> None:
    """按行角色显式写入 M~V（Col 13..22）条件默认值，禁止跨角色污染。"""
    need_xray_warn = (voltage_kv >= xray_warn_min_kv) if voltage_kv else False
    xray_note_o = (
        f"模板默认 0 基；本工程 {voltage_kv}kV 压接型耐张线夹请对照施工图说明确认是否需计列X射线探伤费，防漏计检测费"
        if need_xray_warn else "按母版默认填 0（压接型耐张线夹如设计有探伤要求请人工核改）"
    )
    xray_note_v = (
        f"模板默认 0 基；本工程 {voltage_kv}kV 如含压接型接续管请对照施工图说明核认X射线探伤基数"
        if need_xray_warn else "按母版安全默认填 0"
    )

    defaults = [
        ("悬垂线夹类型", "非预绞丝线夹" if role == "susp" else None, role == "susp", "导线悬垂串行条件模板默认"),
        ("悬垂安装方式", "预绞丝" if role == "susp" else None, role == "susp", "导线悬垂串行条件模板默认"),
        ("导线耐张串.X射线探伤（基）", 0 if role == "tens" else None, role == "tens", xray_note_o),
        ("导线耐张串.探伤型式", "每基单侧探伤" if role == "tens" else None, role == "tens", "导线耐张串行条件模板默认"),
        ("导线跳线串.线夹类型", "非预绞丝线夹" if role == "jump" else None, role == "jump", "导线跳线串行条件模板默认"),
        ("导线跳线串.线夹安装方式", "铝包带" if role == "jump" else None, role == "jump", "导线跳线串行条件模板默认"),
        ("防振锤.安装方式", "预绞丝" if role == "damp" else None, role == "damp", "防振锤行条件模板默认"),
        ("重锤.相数", 0, True, "按母版安全默认填 0"),
        ("重锤.每相重量(kg)", 0, True, "按母版安全默认填 0"),
        ("接续管X射线探伤数量（基）", 0, True, xray_note_v),
    ]
    for col_k, val, active, note in defaults:
        out_r[col_k] = val
        if active and val is not None:
            prov_r[col_k] = make_prov(
                "constant", conf=0.95, status="confirmed",
                machine_value=val, note=note,
            )
        else:
            prov_r[col_k] = make_prov("constant", conf=0.0, status="empty", machine_value=None)


def build_strings_sheet(
    electrical_rows: list | None = None,
    optical_rows: list | None = None,
    llm_classifications: dict | None = None,
    *,
    elec_tower_data: dict | None = None,
    tower_rows: list | None = None,
    basic_rows: list | None = None,
    segment_registry=None,
    aux_rules: dict | None = None,
    terminal_tower_counts: dict[str, int] | None = None,
):
    """生成《串型汇总表》（A..V 22 列）行集。

    支持：
    - `elec_tower_data` 作为主数据源 + 材料清册双源交叉核对（挂接 `dual_source` 与 2 倍翻倍告警）；
    - 无电气塔位表或 OCR 覆盖不足时自动回退材料清册（保持旧 2/3 参调用 100% 兼容）；
    - 耐张理论组数估算自动识别终端塔并扣减单侧挂线（每基终端塔按 `3×回路数` 计列）；
    - 地线防振锤按线段 OPGW 配置映射 `光缆` / `避雷线`；
    - 行角色条件默认值 `M~V` + `project_id` 携带。
    """
    rules = aux_rules if isinstance(aux_rules, dict) else load_aux_20261208_rules()
    str_cfg = rules.get("strings") or {}
    elec_primary_enabled = bool(str_cfg.get("elec_tower_primary", True))
    min_coverage = float(str_cfg.get("elec_tower_min_coverage", 0.95) or 0.95)
    xray_warn_min_kv = int(str_cfg.get("xray_warn_min_kv", 110) or 110)

    seg_ctx, tower_to_seg = _build_segment_context(
        basic_rows, tower_rows, electrical_rows, optical_rows, segment_registry=segment_registry,
    )
    if isinstance(terminal_tower_counts, dict):
        for seg_k, cnt_v in terminal_tower_counts.items():
            if seg_k in seg_ctx and cnt_v is not None:
                try:
                    seg_ctx[seg_k]["terminal_towers"] = max(0, int(cnt_v))
                except (TypeError, ValueError):
                    pass
    mat_by_seg = _collect_material_items(electrical_rows, optical_rows, llm_classifications, seg_ctx)
    elec_by_seg, elec_cov, elec_payload_cnt = _aggregate_elec_tower_items(elec_tower_data, tower_to_seg, seg_ctx)

    fallback_reason = ""
    elec_vs_mat_under_ratio: float | None = None
    ocr_under_guard_triggered = False

    # 计算双源聚合总量（串型优先，无串型时看防振锤），拦截扫描 OCR 严重漏识（偏差 > 20%）
    mat_str_total = sum(
        float(mi.get("qty") or 0)
        for items in mat_by_seg.values()
        for mi in items
        if mi.get("role") in ("susp", "tens", "jump")
    )
    elec_str_total = sum(
        float(slot.get("qty") or 0)
        for eb in elec_by_seg.values()
        for rkey in ("susp", "tens", "jump")
        for slot in (eb.get(rkey) or {}).values()
    )
    mat_damp_total = sum(
        float(mi.get("qty") or 0)
        for items in mat_by_seg.values()
        for mi in items
        if mi.get("role") == "damp"
    )
    elec_damp_total = sum(
        float((eb.get("damp_cond") or {}).get("qty") or 0) + float((eb.get("damp_gnd") or {}).get("qty") or 0)
        for eb in elec_by_seg.values()
    )
    under_tol = float(str_cfg.get("elec_tower_under_ratio_threshold", 0.20) or 0.20)
    if elec_payload_cnt > 0:
        if mat_str_total > 0:
            elec_vs_mat_under_ratio = round((mat_str_total - elec_str_total) / mat_str_total, 4)
        elif mat_damp_total > 0:
            elec_vs_mat_under_ratio = round((mat_damp_total - elec_damp_total) / mat_damp_total, 4)

    if elec_primary_enabled and elec_payload_cnt > 0 and elec_cov >= min_coverage:
        if elec_vs_mat_under_ratio is not None and elec_vs_mat_under_ratio > under_tol:
            primary_source = "materials"
            ocr_under_guard_triggered = True
            if mat_str_total > 0:
                fallback_reason = (
                    f"电气塔位表聚合串型总量({elec_str_total:g})较材料清册({mat_str_total:g})偏低 "
                    f"{elec_vs_mat_under_ratio:.1%}（>{under_tol:.0%}，疑似扫描 OCR 严重漏识），"
                    f"已自动降级以材料清册为主源并标 pending（保留双源对比）"
                )
            else:
                fallback_reason = (
                    f"电气塔位表聚合防振锤总量({elec_damp_total:g})较材料清册({mat_damp_total:g})偏低 "
                    f"{elec_vs_mat_under_ratio:.1%}（>{under_tol:.0%}，疑似扫描 OCR 严重漏识），"
                    f"已自动降级以材料清册为主源并标 pending（保留双源对比）"
                )
        else:
            primary_source = "elec_tower"
    else:
        primary_source = "materials"
        if elec_primary_enabled and elec_payload_cnt > 0 and elec_cov < min_coverage:
            fallback_reason = f"电气塔位表 OCR 覆盖率 {elec_cov:.1%} < {min_coverage:.0%}，已自动采用材料清册并待核对"

    reconcile_details: list[dict] = []
    reconcile_matched = 0
    reconcile_conflicts = 0
    reconcile_doubling = 0

    merged_items: list[dict] = []

    def _tension_theory_info(seg: str) -> tuple[int, int, int, int, str]:
        ctx = seg_ctx.get(seg) or {}
        tens_cnt = int(ctx.get("tension_towers") or 0)
        term_cnt = min(int(ctx.get("terminal_towers") or 0), tens_cnt) if tens_cnt > 0 else 0
        circuits = int(ctx.get("circuits") or 1)
        if tens_cnt <= 0:
            return 0, 0, circuits, 0, ""
        expected_groups, theory_trace = _estimate_tension_expected_groups(tens_cnt, term_cnt, circuits)
        return tens_cnt, term_cnt, circuits, expected_groups, theory_trace

    def _check_tension_doubling(seg: str, model: str, raw_name: str, qty_val) -> str:
        tens_cnt, term_cnt, circuits, expected_groups, _theory_trace = _tension_theory_info(seg)
        if tens_cnt <= 0 or qty_val is None or not _is_double_tension_model(model, raw_name):
            return ""
        q_num = float(qty_val)
        if expected_groups > 0 and abs(q_num - 2.0 * expected_groups) <= max(2.0, 0.15 * expected_groups):
            if term_cnt > 0:
                return (
                    f"2倍差告警：该段耐张塔 {tens_cnt} 基（含终端塔修正 {term_cnt} 基单侧挂线，{circuits}回）"
                    f"理论耐张串约 {expected_groups} 组（{tens_cnt}×6×{circuits}-{term_cnt}×3×{circuits}），"
                    f"当前双联耐张型号 {model} 提取为 {q_num:g}，疑似将单联串数×2误填为「组」，请核查防安装费翻倍"
                )
            return (
                f"2倍差告警：该段耐张塔 {tens_cnt} 基（{circuits}回）理论耐张串约 {expected_groups} 组，"
                f"当前双联耐张型号 {model} 提取为 {q_num:g}，疑似将单联串数×2误填为「组」，请核查防安装费翻倍"
            )
        return ""

    if primary_source == "elec_tower":
        all_segs = list(OrderedDict.fromkeys(list(elec_by_seg.keys()) + list(mat_by_seg.keys())))
        for seg in all_segs:
            eb = elec_by_seg.get(seg)
            mat_list = list(mat_by_seg.get(seg) or [])
            used_mat_idx: set[int] = set()
            ctx = seg_ctx.get(seg) or {}
            pid = (eb or {}).get("project_id") or ctx.get("project_id") or ""

            def _find_mat_match(role: str, model: str, damper_kind: str | None = None):
                mk = _norm_model_key(model)
                # 1) 精确型号匹配
                for idx, mi in enumerate(mat_list):
                    if idx in used_mat_idx or mi["role"] != role:
                        continue
                    if damper_kind and mi.get("kind") != damper_kind:
                        continue
                    if mk and _norm_model_key(mi["model"]) == mk:
                        used_mat_idx.add(idx)
                        return mi
                # 2) 防振锤按类型匹配（电气塔位表通常不列 FRY-* 型号，靠清册绑定型号）
                if role == "damp" and damper_kind:
                    cands = [
                        (idx, mi) for idx, mi in enumerate(mat_list)
                        if idx not in used_mat_idx and mi["role"] == "damp" and mi.get("kind") == damper_kind
                    ]
                    if cands:
                        idxs = [idx for idx, _ in cands]
                        for idx in idxs:
                            used_mat_idx.add(idx)
                        if len(cands) == 1:
                            return cands[0][1]
                        # 合并同类型多条清册防振锤
                        tot_q = sum(float(mi["qty"] or 0) for _, mi in cands)
                        tot_sp = sum(float(mi["spare"] or 0) for _, mi in cands if mi.get("spare") is not None)
                        models_joined = "/".join(OrderedDict.fromkeys(mi["model"] for _, mi in cands if mi.get("model")))
                        units = [mi.get("unit") for _, mi in cands if mi.get("unit")]
                        evs_all = [e for _, mi in cands for e in (mi.get("evs") or [])][:6]
                        return {
                            "role": "damp",
                            "model": models_joined,
                            "kind": damper_kind,
                            "qty": int(tot_q) if tot_q == int(tot_q) else round(tot_q, 3),
                            "spare": (int(tot_sp) if tot_sp == int(tot_sp) else round(tot_sp, 3)) if tot_sp else None,
                            "unit": units[0] if units else "",
                            "evs": evs_all,
                            "raw": " + ".join(mi["raw"] for _, mi in cands),
                            "raw_name": cands[0][1].get("raw_name", ""),
                            "from_llm": False,
                            "project_id": pid,
                        }
                return None

            if eb:
                # 悬垂串 / 耐张串 / 跳线串
                for role in ("susp", "tens", "jump"):
                    for mk, slot in eb[role].items():
                        mdl = slot["model"]
                        eqty = slot["qty"]
                        mi = _find_mat_match(role, mdl)
                        evs = list(slot["evs"]) + (list(mi["evs"])[:2] if mi else [])
                        kind_val = (
                            _classify_susp_type(mi.get("raw_name", "") if mi else "", mdl) if role == "susp"
                            else (_classify_jumper_type(mi.get("raw_name", "") if mi else "", mdl) if role == "jump" else None)
                        )
                        doubling_risk = ""
                        doubling_msg = ""
                        if mi is not None:
                            mqty = mi["qty"]
                            diff = round(float(eqty) - float(mqty), 3)
                            matched = abs(diff) < 1e-6
                            if not matched and role == "tens" and _is_double_tension_model(mdl, mi.get("raw_name", "")):
                                if abs(float(eqty) - 2.0 * float(mqty)) < 1e-6 or abs(float(mqty) - 2.0 * float(eqty)) < 1e-6:
                                    doubling_risk = "tension_double_string_group"
                                    doubling_msg = f"2倍差告警：双联耐张 {mdl} 电气塔位表({eqty})与材料清册({mqty})呈2倍关系，请核查是否把单联串数×2误填为「组」"
                            if not doubling_msg and role == "tens":
                                t_warn = _check_tension_doubling(seg, mdl, mi.get("raw_name", ""), eqty)
                                if t_warn:
                                    doubling_risk = "tension_double_string_group"
                                    doubling_msg = t_warn
                            dual_info = {
                                "primary_source": "elec_tower",
                                "elec_tower_qty": eqty,
                                "elec_tower_towers": len(slot["towers"]),
                                "material_qty": mqty,
                                "material_spare": mi.get("spare"),
                                "material_unit": mi.get("unit") or "",
                                "diff": diff,
                                "matched": matched and not doubling_risk,
                                "doubling_risk": doubling_risk,
                                "summary": (
                                    f"双源闭合：电气塔位表({len(slot['towers'])}基)={eqty} == 材料清册={mqty}"
                                    if (matched and not doubling_risk)
                                    else (doubling_msg or f"双源不一致：电气塔位表({len(slot['towers'])}基)={eqty} vs 材料清册={mqty}（差 {diff:+g}）")
                                ),
                            }
                            if matched and not doubling_risk:
                                reconcile_matched += 1
                                q_status, q_conf, cands = "confirmed", 0.99, None
                            else:
                                reconcile_conflicts += 1
                                if doubling_risk:
                                    reconcile_doubling += 1
                                q_status, q_conf = "conflict", 0.65
                                if not matched:
                                    cands = _make_qty_conflict_candidates(
                                        eqty, f"电气塔位表 ({eqty:g})",
                                        mqty, f"材料清册 ({mqty:g})",
                                    )
                                else:
                                    half_q = int(eqty // 2)
                                    cands = _make_qty_conflict_candidates(
                                        eqty, f"当前提取值 ({eqty:g})",
                                        half_q, f"按组折半 ({half_q:g}) [防双联2倍误算]",
                                    )
                            reconcile_details.append({"segment": seg, "role": role, "model": mdl, **dual_info})
                        else:
                            t_warn = _check_tension_doubling(seg, mdl, "", eqty) if role == "tens" else ""
                            if t_warn:
                                doubling_risk = "tension_double_string_group"
                                doubling_msg = t_warn
                                reconcile_conflicts += 1
                                reconcile_doubling += 1
                                half_q = int(eqty // 2)
                                q_status, q_conf = "conflict", 0.65
                                cands = _make_qty_conflict_candidates(
                                    eqty, f"电气塔位表 ({eqty:g})",
                                    half_q, f"按组折半 ({half_q:g}) [防双联2倍误算]",
                                )
                            else:
                                q_status, q_conf, cands = "ocr_pending", 0.85, None
                            dual_info = {
                                "primary_source": "elec_tower",
                                "elec_tower_qty": eqty,
                                "elec_tower_towers": len(slot["towers"]),
                                "material_qty": None,
                                "material_spare": None,
                                "material_unit": "",
                                "diff": None,
                                "matched": False,
                                "doubling_risk": doubling_risk,
                                "summary": doubling_msg or f"仅电气塔位表({len(slot['towers'])}基)={eqty}（材料清册未匹配同型号，待复核）",
                            }

                        merged_items.append({
                            "segment": seg,
                            "project_id": pid,
                            "role": role,
                            "model": mdl,
                            "kind": kind_val,
                            "qty": eqty,
                            "evs": evs,
                            "raw": f"电气塔位表逐塔累加({', '.join(slot['towers'][:8])}) = {eqty}",
                            "from_llm": False,
                            "qty_status": q_status,
                            "qty_conf": q_conf,
                            "model_status": "confirmed" if mi else "ocr_pending",
                            "model_conf": 0.98 if mi else 0.85,
                            "conflict_candidates": cands,
                            "dual_source": dual_info,
                        })

                # 导线防振锤 & 地线/光缆防振锤
                gnd_kind = "光缆"
                gnd_mixed = False
                if ctx.get("has_opgw") is False and ctx.get("has_plain_gw") is True:
                    gnd_kind = "避雷线"
                elif ctx.get("has_opgw") is True and ctx.get("has_plain_gw") is True:
                    gnd_kind = "光缆"
                    gnd_mixed = True

                for d_key, d_kind, is_mixed in (
                    ("damp_cond", "导线", False),
                    ("damp_gnd", gnd_kind, gnd_mixed),
                ):
                    db = eb[d_key]
                    if db["qty"] <= 0:
                        continue
                    eqty = db["qty"]
                    mi = _find_mat_match("damp", "", damper_kind=d_kind)
                    # 地线防振锤若未按 d_kind 命中，尝试跨 光缆/避雷线 查清册
                    if mi is None and d_key == "damp_gnd":
                        alt_k = "避雷线" if d_kind == "光缆" else "光缆"
                        mi = _find_mat_match("damp", "", damper_kind=alt_k)
                    if mi and mi.get("model"):
                        mdl = mi["model"]
                        mdl_status, mdl_conf = "confirmed", 0.95
                    else:
                        mdl = f"{d_kind}防振锤(待补型号)"
                        mdl_status, mdl_conf = "pending", 0.70

                    evs = list(db["evs"]) + (list(mi["evs"])[:2] if mi else [])
                    doubling_risk = ""
                    doubling_msg = ""
                    if mi is not None:
                        mqty = mi["qty"]
                        m_unit = mi.get("unit") or ""
                        diff = round(float(eqty) - float(mqty), 3)
                        matched = abs(diff) < 1e-6
                        if not matched and (
                            abs(float(eqty) - 2.0 * float(mqty)) < 1e-6
                            or abs(float(mqty) - 2.0 * float(eqty)) < 1e-6
                        ):
                            doubling_risk = "damper_pair_unit"
                            u_hint = f"「{m_unit}」" if m_unit else "「套/付」"
                            doubling_msg = (
                                f"2倍差告警：防振锤电气塔位表({eqty}个)与材料清册({mqty}{m_unit})呈2倍关系，"
                                f"请核查清册单位{u_hint}是否等于2个（成对），严防2倍错算"
                            )
                        spare_note = ""
                        if mi.get("spare") not in (None, 0):
                            tot_with_sp = round(float(mqty) + float(mi["spare"]), 3)
                            spare_note = f"（清册设计 {mqty:g} + 备用 {mi['spare']:g} = 总计 {tot_with_sp:g}，本表仅填设计数量不含备用）"
                        dual_info = {
                            "primary_source": "elec_tower",
                            "elec_tower_qty": eqty,
                            "elec_tower_towers": len(db["towers"]),
                            "material_qty": mqty,
                            "material_spare": mi.get("spare"),
                            "material_unit": m_unit,
                            "diff": diff,
                            "matched": matched,
                            "doubling_risk": doubling_risk,
                            "summary": (
                                f"双源闭合：电气塔位表={eqty}个 == 材料清册设计量={mqty}{m_unit}{spare_note}"
                                if matched
                                else (doubling_msg or f"双源不一致：电气塔位表={eqty}个 vs 材料清册设计量={mqty}{m_unit}（差 {diff:+g}）{spare_note}")
                            ),
                        }
                        if matched:
                            reconcile_matched += 1
                            q_status, q_conf, cands = "confirmed", 0.98, None
                        else:
                            reconcile_conflicts += 1
                            if doubling_risk:
                                reconcile_doubling += 1
                            q_status, q_conf = "conflict", 0.65
                            cands = _make_qty_conflict_candidates(
                                eqty, f"电气塔位表 ({eqty:g}个)",
                                mqty, f"材料清册 ({mqty:g}{m_unit})",
                            )
                        reconcile_details.append({"segment": seg, "role": "damp", "model": mdl, "kind": d_kind, **dual_info})
                    else:
                        q_status, q_conf, cands = "ocr_pending", 0.85, None
                        dual_info = {
                            "primary_source": "elec_tower",
                            "elec_tower_qty": eqty,
                            "elec_tower_towers": len(db["towers"]),
                            "material_qty": None,
                            "material_spare": None,
                            "material_unit": "",
                            "diff": None,
                            "matched": False,
                            "doubling_risk": "",
                            "summary": f"仅电气塔位表({len(db['towers'])}基)={eqty}个（未匹配清册型号，待核认）",
                        }

                    merged_items.append({
                        "segment": seg,
                        "project_id": pid,
                        "role": "damp",
                        "model": mdl,
                        "kind": d_kind,
                        "kind_status": "pending" if is_mixed else "confirmed",
                        "kind_note": "该线路段双地线混配（OPGW+普通避雷线），请核认地线防振锤归属" if is_mixed else "按 20261208 导线/地线防振锤口径映射",
                        "qty": eqty,
                        "evs": evs,
                        "raw": f"电气塔位表逐塔累加({', '.join(db['towers'][:8])}) = {eqty}",
                        "from_llm": False,
                        "qty_status": q_status,
                        "qty_conf": q_conf,
                        "model_status": mdl_status,
                        "model_conf": mdl_conf,
                        "conflict_candidates": cands,
                        "dual_source": dual_info,
                    })

            # 清册存在但电气塔位表未出现的补充项（防漏项，标 pending）
            for idx, mi in enumerate(mat_list):
                if idx in used_mat_idx:
                    continue
                q_val = mi["qty"]
                t_warn = _check_tension_doubling(seg, mi["model"], mi.get("raw_name", ""), q_val) if mi["role"] == "tens" else ""
                doubling_risk = "tension_double_string_group" if t_warn else ""
                if t_warn:
                    reconcile_conflicts += 1
                    reconcile_doubling += 1
                merged_items.append({
                    "segment": seg,
                    "project_id": mi.get("project_id") or pid,
                    "role": mi["role"],
                    "model": mi["model"],
                    "kind": mi["kind"],
                    "kind_status": "pending" if mi.get("mixed_gw") else ("confirmed" if mi["role"] == "damp" else "pending"),
                    "qty": q_val,
                    "evs": mi["evs"],
                    "raw": mi["raw"],
                    "from_llm": bool(mi.get("from_llm")),
                    "qty_status": "conflict" if t_warn else ("llm_pending" if mi.get("from_llm") else "pending"),
                    "qty_conf": 0.65 if t_warn else (0.76 if mi.get("from_llm") else 0.85),
                    "model_status": "llm_pending" if mi.get("from_llm") else "pending",
                    "model_conf": 0.76 if mi.get("from_llm") else 0.88,
                    "conflict_candidates": (
                        _make_qty_conflict_candidates(
                            q_val, f"材料清册原值 ({q_val:g})",
                            int(q_val // 2), f"按组折半 ({int(q_val // 2):g}) [防双联2倍误算]",
                        )
                        if t_warn else None
                    ),
                    "dual_source": {
                        "primary_source": "materials",
                        "elec_tower_qty": None,
                        "material_qty": q_val,
                        "material_spare": mi.get("spare"),
                        "material_unit": mi.get("unit") or "",
                        "diff": None,
                        "matched": False,
                        "doubling_risk": doubling_risk,
                        "summary": t_warn or f"仅材料清册存在（电气塔位表未见）：{mi['raw']}",
                    },
                })
    else:
        # 回退材料清册模式（缺电气塔位表或 OCR 覆盖率不足）
        for seg, items in mat_by_seg.items():
            ctx = seg_ctx.get(seg) or {}
            pid = ctx.get("project_id") or ""
            for mi in items:
                q_val = mi["qty"]
                role = mi["role"]
                from_llm = bool(mi.get("from_llm"))
                t_warn = _check_tension_doubling(seg, mi["model"], mi.get("raw_name", ""), q_val) if role == "tens" else ""
                m_unit = mi.get("unit") or ""
                damper_pair_warn = ""
                if role == "damp" and m_unit in ("套", "付"):
                    damper_pair_warn = f"材料清册单位为「{m_unit}」而本表计量单位为「个」，请核查是否需 ×2（成对）换算"
                doubling_risk = "tension_double_string_group" if t_warn else ("damper_pair_unit_check" if damper_pair_warn else "")

                if t_warn:
                    reconcile_conflicts += 1
                    reconcile_doubling += 1
                    half_q = int(q_val // 2)
                    q_status, q_conf = "conflict", 0.65
                    cands = _make_qty_conflict_candidates(
                        q_val, f"材料清册原值 ({q_val:g})",
                        half_q, f"按组折半 ({half_q:g}) [防双联2倍误算]",
                    )
                elif from_llm:
                    q_status, q_conf, cands = "llm_pending", 0.76, None
                elif fallback_reason:
                    q_status, q_conf, cands = "pending", 0.82, None
                elif damper_pair_warn:
                    q_status, q_conf, cands = "pending", 0.85, None
                else:
                    q_status, q_conf, cands = "confirmed", 0.94, None

                # 若因 OCR 覆盖率低或总量漏识>20% 降级，仍尽可能匹配 elec_by_seg 保留完整双源对比
                eb_fb = elec_by_seg.get(seg)
                elec_cmp_qty = None
                elec_cmp_towers = 0
                cmp_diff = None
                cmp_matched = False
                if eb_fb:
                    if role in ("susp", "tens", "jump"):
                        mk_fb = _norm_model_key(mi["model"])
                        slot_fb = (eb_fb.get(role) or {}).get(mk_fb)
                        if slot_fb:
                            elec_cmp_qty = slot_fb.get("qty")
                            elec_cmp_towers = len(slot_fb.get("towers") or [])
                    elif role == "damp":
                        d_key_fb = "damp_cond" if mi.get("kind") == "导线" else "damp_gnd"
                        db_fb = eb_fb.get(d_key_fb) or {}
                        if db_fb.get("qty"):
                            elec_cmp_qty = db_fb.get("qty")
                            elec_cmp_towers = len(db_fb.get("towers") or [])
                    if elec_cmp_qty is not None:
                        cmp_diff = round(float(elec_cmp_qty) - float(q_val), 3)
                        cmp_matched = abs(cmp_diff) < 1e-6

                if t_warn:
                    fb_summary = t_warn
                elif damper_pair_warn:
                    fb_summary = damper_pair_warn
                elif fallback_reason and elec_cmp_qty is not None:
                    fb_summary = (
                        f"{fallback_reason}；双源对比：材料清册={q_val:g}{m_unit} vs 电气塔位表({elec_cmp_towers}基)={elec_cmp_qty:g}（差 {cmp_diff:+g}）"
                    )
                elif fallback_reason:
                    fb_summary = f"{fallback_reason}；当前采用材料清册={q_val:g}{m_unit}"
                else:
                    fb_summary = f"由材料清册提取（无电气塔位表主源）：{mi['raw']}"

                dual_info = {
                    "primary_source": "materials",
                    "elec_tower_qty": elec_cmp_qty,
                    "elec_tower_towers": elec_cmp_towers,
                    "material_qty": q_val,
                    "material_spare": mi.get("spare"),
                    "material_unit": m_unit,
                    "diff": cmp_diff,
                    "matched": cmp_matched,
                    "doubling_risk": doubling_risk,
                    "downgraded_from_elec_tower": bool(ocr_under_guard_triggered or (fallback_reason and elec_payload_cnt > 0)),
                    "summary": fb_summary,
                }
                if elec_cmp_qty is not None:
                    reconcile_details.append({"segment": seg, "role": role, "model": mi["model"], **dual_info})
                    if cmp_matched and not t_warn:
                        reconcile_matched += 1
                merged_items.append({
                    "segment": seg,
                    "project_id": mi.get("project_id") or pid,
                    "role": role,
                    "model": mi["model"],
                    "kind": mi["kind"],
                    "kind_status": (
                        "llm_pending" if from_llm
                        else ("pending" if (role != "damp" or mi.get("mixed_gw")) else "confirmed")
                    ),
                    "kind_note": (
                        "该线路段双地线混配（OPGW+普通避雷线），请核认地线防振锤归属"
                        if mi.get("mixed_gw") else ("由材料清册物资名称推导串型，请核认" if role != "damp" else "按 20261208 导线/地线防振锤口径映射")
                    ),
                    "qty": q_val,
                    "evs": mi["evs"],
                    "raw": mi["raw"],
                    "from_llm": from_llm,
                    "qty_status": q_status,
                    "qty_conf": q_conf,
                    "model_status": "llm_pending" if from_llm else ("pending" if fallback_reason else "confirmed"),
                    "model_conf": 0.76 if from_llm else (0.85 if fallback_reason else 0.94),
                    "conflict_candidates": cands,
                    "dual_source": dual_info,
                })

    # 按 (project_id, segment_order, role_order, model) 稳定排序
    seg_order_map = {s: idx for idx, s in enumerate(OrderedDict.fromkeys(
        list(seg_ctx.keys()) + [it["segment"] for it in merged_items]
    ))}
    proj_order_map: dict[str, int] = {}
    for it in merged_items:
        p = it.get("project_id") or ""
        if p not in proj_order_map:
            proj_order_map[p] = len(proj_order_map)

    merged_items.sort(key=lambda it: (
        proj_order_map.get(it.get("project_id") or "", 999),
        seg_order_map.get(it["segment"], 999),
        _ROLE_ORDER.get(it["role"], 9),
        _norm_model_key(it.get("model") or ""),
    ))

    rows = []
    source_files = set()
    all_string_cols = (
        "导线悬垂串.型号", "导线悬垂串.类型", "导线悬垂串.串数",
        "导线耐张串.型号", "导线耐张串.数量(组)",
        "导线跳线串.型号", "导线跳线串.类型", "导线跳线串.串数",
        "防振锤.型号", "防振锤.类型", "防振锤.数量（个）",
    )

    for item in merged_items:
        seg = item["segment"]
        pid = item.get("project_id") or ""
        role = item["role"]
        from_llm = bool(item.get("from_llm"))
        evs = item.get("evs") or []
        ctx = seg_ctx.get(seg) or {}
        voltage_kv = int(ctx.get("voltage_kv") or 0)

        for e in evs:
            if e.get("file"):
                source_files.add(e["file"])

        out_r = {
            "线路段名称": seg,
            "导线悬垂串.型号": item["model"] if role == "susp" else None,
            "导线悬垂串.类型": item["kind"] if role == "susp" else None,
            "导线悬垂串.串数": item["qty"] if role == "susp" else None,
            "导线耐张串.型号": item["model"] if role == "tens" else None,
            "导线耐张串.数量(组)": item["qty"] if role == "tens" else None,
            "导线跳线串.型号": item["model"] if role == "jump" else None,
            "导线跳线串.类型": item["kind"] if role == "jump" else None,
            "导线跳线串.串数": item["qty"] if role == "jump" else None,
            "防振锤.型号": item["model"] if role == "damp" else None,
            "防振锤.类型": item["kind"] if role == "damp" else None,
            "防振锤.数量（个）": item["qty"] if role == "damp" else None,
        }
        prov_r = {
            "线路段名称": make_prov(
                "derive", conf=1.0, status="confirmed", machine_value=seg,
                note="按单项工程/线路段分组（严禁跨线合并）", evidences=evs[:1],
            ),
        }
        for k in all_string_cols:
            v = out_r[k]
            if v is None:
                prov_r[k] = make_prov("extract", conf=0.0, status="empty", machine_value=None)
                continue
            is_type_col = k.endswith("类型")
            is_qty_col = k.endswith(("串数", "数量(组)", "数量（个）"))
            if from_llm:
                pv = make_prov(
                    "llm_semantic",
                    conf=0.76,
                    status="llm_pending",
                    machine_value=v,
                    note="由 Tier 2 LLM 语义归类异院串型物资（待人工复核确认）",
                    formula_trace=item["raw"],
                    evidences=evs,
                )
            elif is_type_col:
                k_status = item.get("kind_status") or ("confirmed" if role == "damp" else "pending")
                k_note = item.get("kind_note") or (
                    "按 20261208 导线/地线防振锤口径映射" if role == "damp" else "由型号编码推导串型，请核认"
                )
                pv = make_prov(
                    "derive",
                    conf=0.95 if k_status == "confirmed" else 0.88,
                    status=k_status,
                    machine_value=v,
                    note=k_note,
                    formula_trace=item["raw"],
                    evidences=evs,
                )
            elif is_qty_col:
                q_status = item.get("qty_status") or "confirmed"
                q_conf = float(item.get("qty_conf") or 0.94)
                ds = dict(item.get("dual_source") or {})
                q_note = ds.get("summary") or "由材料清册逐项直取（独立成行不强拼）"
                q_trace = item["raw"]
                if role == "tens":
                    _tc, _term_c, _circ_c, _exp_g, _th_trace = _tension_theory_info(seg)
                    if _term_c > 0 and _th_trace:
                        q_trace = f"{q_trace} | {_th_trace}"
                        if "终端塔" not in q_note:
                            q_note = f"{q_note}（含终端塔单侧挂线修正 {_term_c} 基，理论耐张约 {_exp_g} 组）"
                        ds["terminal_towers"] = _term_c
                        ds["expected_tension_groups"] = _exp_g
                pv = make_prov(
                    "rollup" if primary_source == "elec_tower" else "extract",
                    conf=q_conf,
                    status=q_status,
                    machine_value=v,
                    note=q_note,
                    formula_trace=q_trace,
                    evidences=evs,
                    conflict_candidates=item.get("conflict_candidates"),
                )
                if q_status == "conflict":
                    pv["require_explicit_choice"] = True
                if ds:
                    pv["dual_source"] = ds
            else:
                m_status = item.get("model_status") or "confirmed"
                m_conf = float(item.get("model_conf") or 0.94)
                ds = item.get("dual_source") or {}
                pv = make_prov(
                    "extract",
                    conf=m_conf,
                    status=m_status,
                    machine_value=v,
                    note=(ds.get("summary") if ds else "由材料清册逐项直取（独立成行不强拼）"),
                    formula_trace=item["raw"],
                    evidences=evs,
                )
                if ds:
                    pv["dual_source"] = ds
            prov_r[k] = pv

        # M~V 行角色条件默认值
        _apply_conditional_defaults(
            out_r, prov_r, role=role, voltage_kv=voltage_kv, xray_warn_min_kv=xray_warn_min_kv,
        )

        row_obj = {
            "row_id": f"S{len(rows) + 1}",
            "string_role": role,
            "out": out_r,
            "prov": prov_r,
        }
        if pid:
            row_obj["project_id"] = pid
        rows.append(row_obj)

    unique_segs = {r["out"]["线路段名称"] for r in rows}
    terminal_by_seg = {
        s: int(c.get("terminal_towers") or 0)
        for s, c in seg_ctx.items()
        if int(c.get("terminal_towers") or 0) > 0
    }
    return {
        "rows": rows,
        "source_files": sorted(source_files),
        "meta": {
            "segments": len(unique_segs),
            "rows": len(rows),
            "primary_source": primary_source,
            "elec_tower_coverage": elec_cov,
            "elec_vs_mat_under_ratio": elec_vs_mat_under_ratio,
            "ocr_under_guard_triggered": ocr_under_guard_triggered,
            "fallback_reason": fallback_reason,
            "terminal_towers_by_segment": terminal_by_seg,
            "reconcile_summary": {
                "total_compared": len(reconcile_details),
                "matched": reconcile_matched,
                "conflicts": reconcile_conflicts,
                "doubling_risks": reconcile_doubling,
                "details": reconcile_details,
            },
        },
    }


def _extract_basic_gw_map(basic_rows: list[dict] | None) -> tuple[dict[str, dict], dict[str, dict]]:
    """从《基本信息》提取各线路段与各单项工程的地线 OPGW / 普通避雷线配置。"""
    seg_map: dict[str, dict] = {}
    proj_acc: dict[str, list[dict]] = {}
    for br in basic_rows or []:
        if not isinstance(br, dict):
            continue
        out = br.get("out") or {}
        seg = str(out.get("线路段名称") or "").strip()
        pid = str(br.get("project_id") or "").strip()
        gw1 = str(out.get("地线1型号") or "").strip()
        gw2 = str(out.get("地线2型号") or "").strip()
        gws = [g for g in (gw1, gw2) if g and g not in ("无", "-", "/", "—")]
        if not gws:
            continue
        has_o = any("OPGW" in g.upper() or "光缆" in g for g in gws)
        has_p = any("OPGW" not in g.upper() and "光缆" not in g for g in gws)
        info = {"has_opgw": has_o, "has_plain_gw": has_p, "gws": gws}
        if seg:
            seg_map[seg] = info
        if pid:
            proj_acc.setdefault(pid, []).append(info)

    proj_map: dict[str, dict] = {}
    for pid, infos in proj_acc.items():
        all_gws: list[str] = []
        for inf in infos:
            for g in inf["gws"]:
                if g not in all_gws:
                    all_gws.append(g)
        proj_map[pid] = {
            "has_opgw": any(inf["has_opgw"] for inf in infos),
            "has_plain_gw": any(inf["has_plain_gw"] for inf in infos),
            "gws": all_gws,
        }
    return seg_map, proj_map


def _is_ground_wire_damper_row(row: dict) -> bool:
    """判定《串型汇总表》某行是否为地线/光缆防振锤行（排除导线防振锤与独立 ADSS 防振锤）。"""
    if not isinstance(row, dict):
        return False
    out = row.get("out") or {}
    role = str(row.get("string_role") or "").strip()
    if role and role != "damp":
        return False
    cur_kind = str(out.get("防振锤.类型") or "").strip()
    mdl = str(out.get("防振锤.型号") or "").strip()
    qty = out.get("防振锤.数量（个）")
    if not role and not (cur_kind or mdl or qty is not None):
        return False
    if cur_kind == "导线":
        return False
    prov = row.get("prov") or {}
    trace_txt = str((prov.get("防振锤.类型") or {}).get("formula_trace") or "")
    if "ADSS" in f"{mdl} {trace_txt}".upper():
        return False
    if cur_kind in ("光缆", "避雷线"):
        return True
    sp = _norm_model_key(mdl)
    return bool(
        "地线" in mdl
        or "避雷线" in mdl
        or "OPGW" in sp
        or "光缆" in mdl
        or re.match(r"^FR[YH]?-[12](?:\b|/|$)", sp)
    )


def refresh_ground_wire_damper_targets(
    strings_rows: list[dict],
    basic_rows: list[dict],
) -> int:
    """根据《基本信息》各工程段最新的 地线1型号/地线2型号 增量刷新《串型汇总表》地线防振锤归属。

    口径：
    - 含 OPGW/光缆（且无普通避雷线）→ `光缆`（`confirmed`）；
    - 纯普通避雷线（无 OPGW/光缆）→ `避雷线`（`confirmed`）；
    - 双地线混配（OPGW + 普通避雷线）→ `光缆`（`pending`，提示人工核认）；
    - 严格尊重 `is_human_protected()`，人工确认/编辑过的单元格绝不覆盖；
    - 返回实际发生值或状态更新的行数。
    """
    if not strings_rows or not basic_rows:
        return 0

    seg_gw_map, proj_gw_map = _extract_basic_gw_map(basic_rows)
    if not seg_gw_map and not proj_gw_map:
        return 0

    updated = 0
    for row in strings_rows:
        if not _is_ground_wire_damper_row(row):
            continue
        out = row.setdefault("out", {})
        prov = row.setdefault("prov", {})
        kind_prov = prov.get("防振锤.类型")
        if is_human_protected(kind_prov):
            continue

        seg = str(out.get("线路段名称") or "").strip()
        pid = str(row.get("project_id") or "").strip()
        gw_info = seg_gw_map.get(seg) or proj_gw_map.get(pid)
        if not gw_info:
            continue

        has_opgw = bool(gw_info["has_opgw"])
        has_plain_gw = bool(gw_info["has_plain_gw"])
        gws = gw_info["gws"]
        gw_desc = " + ".join(gws)

        if has_opgw and has_plain_gw:
            new_kind = "光缆"
            new_status = "pending"
            new_conf = 0.88
            new_note = f"该线路段双地线混配（{gw_desc}），请核认地线防振锤归属"
        elif has_opgw:
            new_kind = "光缆"
            new_status = "confirmed"
            new_conf = 0.95
            new_note = f"按《基本信息》最新地线配置（{gw_desc}）含OPGW/光缆，映射为「光缆」"
        else:
            new_kind = "避雷线"
            new_status = "confirmed"
            new_conf = 0.95
            new_note = f"按《基本信息》最新地线配置（{gw_desc}）纯普通避雷线，映射为「避雷线」"

        cur_kind = str(out.get("防振锤.类型") or "").strip()
        cur_status = str((kind_prov or {}).get("status") or "").strip()
        if cur_kind == new_kind and cur_status == new_status:
            continue

        out["防振锤.类型"] = new_kind
        existing_evs = list((kind_prov or {}).get("evidences") or [])
        existing_revs = list((kind_prov or {}).get("revisions") or [])
        old_trace = str((kind_prov or {}).get("formula_trace") or "").strip()
        gw_trace = f"基本信息地线配置：{gw_desc}"
        if old_trace and "基本信息地线配置：" not in old_trace:
            new_trace = f"{old_trace} | {gw_trace}"
        elif old_trace:
            new_trace = re.sub(r"基本信息地线配置：[^|]*$", gw_trace, old_trace).strip()
        else:
            new_trace = gw_trace

        prov["防振锤.类型"] = make_prov(
            "derive",
            conf=new_conf,
            status=new_status,
            machine_value=new_kind,
            note=new_note,
            formula_trace=new_trace,
            evidences=existing_evs,
            revisions=existing_revs,
        )

        # 若型号为自动占位文本（如「避雷线防振锤(待补型号)」），同步更新占位前缀（尊重人工保护）
        cur_mdl = str(out.get("防振锤.型号") or "").strip()
        if (
            cur_kind
            and cur_kind != new_kind
            and cur_mdl == f"{cur_kind}防振锤(待补型号)"
            and not is_human_protected(prov.get("防振锤.型号"))
        ):
            out["防振锤.型号"] = f"{new_kind}防振锤(待补型号)"
            if isinstance(prov.get("防振锤.型号"), dict):
                prov["防振锤.型号"]["machine_value"] = out["防振锤.型号"]

        updated += 1

    return updated
