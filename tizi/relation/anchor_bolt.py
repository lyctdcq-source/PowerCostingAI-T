"""每基地脚螺栓重（tower.anchor_bolt_kg）多输入关系计算与回填。

实现方案第 3.3 / 3.4 / 3.6 节：
- 输入槽 1（total_weight，来源：线路设备材料清册）：按结构材料表标题识别回路范围，严格换算质量单位为 kg。
- 输入槽 2（tower_count，来源：同线路有效塔基清单）：按同回路范围统计去重有效物理塔基数。
- 覆盖范围核验：当范围含钢管杆但清册仅取得角钢塔小节（或反之），暂停自动填值并标待核。
- 十进制精度：保留原精度与两位小数显示值，记录回算合计与显示尾差，逐格附清册原文证据。
"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from ..provenance import make_evidence, make_prov
from ..segments import extract_tower_prefix

ANCHOR_BOLT_COL = "地脚螺栓（kg）"
TOWER_SHEET = "杆塔明细表"

# 质量单位 → kg 换算系数（禁止对「套/组/根」等非质量单位做猜测换算）
MASS_TO_KG = {
    "t": Decimal("1000"),
    "ton": Decimal("1000"),
    "tons": Decimal("1000"),
    "吨": Decimal("1000"),
    "kg": Decimal("1"),
    "千克": Decimal("1"),
    "公斤": Decimal("1"),
}

_PAREN_CIRCUIT_RE = re.compile(r"\(\s*([A-Z](?:\s*[、,/及和&+]\s*[A-Z])*)\s*回\s*\)", re.IGNORECASE)
_BARE_CIRCUIT_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z](?:\s*[、,/及和&+]\s*[A-Z])*)\s*回", re.IGNORECASE)
_EXCLUDED_BOLT_RE = re.compile(r"拆除|退运|检测|试块|拉线|废旧")


def _nfkc(value) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def _norm_key(value) -> str:
    return "".join(_nfkc(value).split()).casefold()


def extract_circuit_codes(text: str) -> tuple[str, ...]:
    """从结构材料表标题或线路段名称中提取回路代码元组，例如「（B、C 回）」→ ('B', 'C')。"""
    cleaned = _nfkc(text).upper()
    if not cleaned:
        return ()
    match = _PAREN_CIRCUIT_RE.search(cleaned) or _BARE_CIRCUIT_RE.search(cleaned)
    if not match:
        return ()
    codes = [c for c in re.split(r"[\s、,/及和&+]+", match.group(1).strip()) if c]
    return tuple(dict.fromkeys(codes))


def _tower_circuit_code(row: dict, segment_registry=None) -> str:
    out = row.get("out") or {}
    tower_no = str(out.get("杆塔号") or "").strip()
    if tower_no:
        prefix = extract_tower_prefix(tower_no)
        if prefix:
            return prefix.upper()
    seg_name = str(out.get("线路段名称") or "").strip()
    if segment_registry is not None:
        for seg in getattr(segment_registry, "segments", ()) or ():
            if seg.get("name") == seg_name and len(seg.get("prefixes") or ()) == 1:
                return str(seg["prefixes"][0]).upper()
    codes = extract_circuit_codes(seg_name)
    return codes[0] if len(codes) == 1 else ""


def _mass_to_kg(qty, unit: str) -> Decimal | None:
    if qty is None:
        return None
    factor = MASS_TO_KG.get(_nfkc(unit).casefold())
    if factor is None:
        return None
    try:
        amount = Decimal(str(qty))
    except (InvalidOperation, ValueError):
        return None
    if amount < 0:
        return None
    return amount * factor


def _part_kind(sub_part_raw: str, remark: str) -> str:
    """区分小节覆盖范围：'pole'（仅钢管杆）、'angle'（仅角钢塔）、'all'（通用基础部分）。"""
    raw = _nfkc(sub_part_raw)
    if raw:
        has_pole = "钢管杆" in raw or "钢管塔" in raw
        has_angle = "角钢塔" in raw
        if has_pole and not has_angle:
            return "pole"
        if has_angle and not has_pole:
            return "angle"
        return "all"
    rem = _nfkc(remark)
    if ("钢管杆" in rem or "钢管塔" in rem) and "角钢塔" not in rem:
        return "pole"
    if "角钢塔" in rem and "钢管杆" not in rem and "钢管塔" not in rem:
        return "angle"
    return "all"


def _item_evidence(item: dict) -> dict:
    ev = item.get("ev")
    if isinstance(ev, dict) and ev.get("file"):
        return dict(ev)
    return make_evidence(
        f"材料清册({item.get('section_title') or item.get('segment') or '结构材料表'})",
        str(item.get("file") or ""),
        page=item.get("page"),
        bbox=item.get("bbox"),
        raw_text=f"{item.get('name', '地脚螺栓')} | {item.get('spec', '')} | {item.get('qty')} {item.get('unit', '')}".strip(" |"),
    )


def _format_decimal(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _scope_label(codes: tuple[str, ...], fallback: str) -> str:
    if codes:
        return "、".join(codes) + "回"
    return fallback or "全线"


def compute_anchor_bolt_groups(struct_raw_items: list[dict], tower_rows: list[dict], *, segment_registry=None) -> dict:
    """根据清册结构原始条目与《杆塔明细表》行集，计算各回路组的每基地脚螺栓重。

    返回结构：
    - groups: list[dict]，每组含 scope_label、circuit_codes、status、total_kg、tower_count、
      per_tower_kg、exact_kg、recomputed_kg、rounding_diff_kg、evidences、formula_trace、note、row_indices
    - skipped: list[dict]，记录单位不合法、范围冲突、分母为零等异常项
    """
    skipped = []
    bolt_items = []
    for item in struct_raw_items or []:
        name = _nfkc(item.get("name"))
        if "地脚螺栓" not in name:
            continue
        combo = f"{name}|{item.get('sub_part_raw', '')}|{item.get('sub_part', '')}|{item.get('remark', '')}"
        if _EXCLUDED_BOLT_RE.search(combo):
            skipped.append({"reason": "excluded_context", "item": name, "page": item.get("page")})
            continue
        kg = _mass_to_kg(item.get("qty"), item.get("unit") or "")
        if kg is None:
            skipped.append({
                "reason": "unsupported_unit",
                "item": name,
                "qty": item.get("qty"),
                "unit": item.get("unit"),
                "page": item.get("page"),
            })
            continue
        title = _nfkc(item.get("section_title"))
        codes = extract_circuit_codes(title)
        bolt_items.append({
            **item,
            "kg": kg,
            "codes": codes,
            "part_kind": _part_kind(item.get("sub_part_raw") or "", item.get("remark") or ""),
            "ev_obj": _item_evidence(item),
        })

    if not bolt_items:
        return {"groups": [], "skipped": skipped}

    # 按回路代码分组（有显式回路标题时按回路代码聚合；无回路代码时再尝试按全线或段名匹配）
    has_explicit_codes = any(it["codes"] for it in bolt_items)
    grouped: dict[tuple, list[dict]] = {}
    if has_explicit_codes:
        for it in bolt_items:
            if not it["codes"]:
                skipped.append({
                    "reason": "missing_circuit_scope",
                    "item": it.get("name"),
                    "page": it.get("page"),
                    "section_title": it.get("section_title"),
                })
                continue
            grouped.setdefault(("codes", it["codes"]), []).append(it)
    else:
        distinct_titles = {(_nfkc(it.get("section_title")) or _nfkc(it.get("segment"))) for it in bolt_items}
        if len(distinct_titles) <= 1:
            grouped[("all", ())] = bolt_items
        else:
            for it in bolt_items:
                seg = _nfkc(it.get("segment")) or _nfkc(it.get("section_title"))
                grouped.setdefault(("segment", (seg,)), []).append(it)

    # 检测显式回路代码重叠（例如同时出现 ('A',) 与 ('A', 'B')），阻断静默错配
    claimed_codes: dict[str, tuple[str, ...]] = {}
    overlapping_keys = set()
    for key in grouped:
        if key[0] != "codes":
            continue
        codes = key[1]
        for code in codes:
            prev = claimed_codes.get(code)
            if prev is not None and prev != codes:
                overlapping_keys.add(("codes", prev))
                overlapping_keys.add(key)
            claimed_codes[code] = codes

    # 建立杆塔明细表行索引
    rows_by_code: dict[str, list[int]] = {}
    rows_by_segment: dict[str, list[int]] = {}
    for idx, row in enumerate(tower_rows or []):
        code = _tower_circuit_code(row, segment_registry=segment_registry)
        if code:
            rows_by_code.setdefault(code, []).append(idx)
        seg_name = _nfkc((row.get("out") or {}).get("线路段名称"))
        if seg_name:
            rows_by_segment.setdefault(seg_name, []).append(idx)

    groups = []
    for key, items in grouped.items():
        mode, scope_val = key
        label = _scope_label(scope_val if mode == "codes" else (), scope_val[0] if mode == "segment" else "全线")
        evidences = [it["ev_obj"] for it in items]
        total_kg = sum((it["kg"] for it in items), Decimal("0"))
        parts_expr = " + ".join(
            f"{_format_decimal(Decimal(str(it['qty'])))}{it.get('unit') or ''}" for it in items
        )

        if key in overlapping_keys:
            skipped.append({"reason": "scope_overlap", "scope": label})
            continue

        if mode == "codes":
            row_indices = sorted({idx for c in scope_val for idx in rows_by_code.get(c, [])})
        elif mode == "all":
            row_indices = list(range(len(tower_rows or [])))
        else:
            row_indices = list(rows_by_segment.get(scope_val[0], []))

        if not row_indices:
            skipped.append({"reason": "zero_towers", "scope": label, "total_kg": str(total_kg)})
            continue

        # 按物理塔位去重计数（segment, norm(tower_no)）并分离角钢塔与钢管杆索引
        physical_keys = set()
        pole_indices: list[int] = []
        angle_indices: list[int] = []
        for idx in row_indices:
            out = (tower_rows[idx].get("out") or {})
            tno = _norm_key(out.get("杆塔号")) or f"row-{idx}"
            seg = _norm_key(out.get("线路段名称"))
            physical_keys.add((seg, tno))
            if str(out.get("杆塔类型") or "").strip() == "钢管杆":
                pole_indices.append(idx)
            else:
                angle_indices.append(idx)

        distinct_count = len(physical_keys)
        pole_count = len(pole_indices)
        angle_count = len(angle_indices)
        part_kinds = {it["part_kind"] for it in items}

        # 1) 疑似重复物理塔位：按方案 3.4 节暂停自动计算
        if distinct_count != len(row_indices):
            groups.append({
                "scope_label": label,
                "circuit_codes": list(scope_val) if mode == "codes" else [],
                "status": "pending_duplicate_tower",
                "total_kg": float(total_kg.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                "tower_count": distinct_count,
                "row_count": len(row_indices),
                "per_tower_kg": None,
                "evidences": evidences,
                "formula_trace": f"{label}：清册地脚螺栓 {parts_expr}（{_format_decimal(total_kg)} kg），但塔位表存在重复塔号（{len(row_indices)} 行 / {distinct_count} 基），已暂停计算",
                "note": f"同范围存在疑似重复塔号（{len(row_indices)} 行对应 {distinct_count} 个去重塔号），核实塔位清单后再计算",
                "row_indices": row_indices,
            })
            continue

        # 2) 覆盖范围核验（方案 3.3 / 3.6 节）：仅角钢塔小节不得直接分摊到含钢管杆的全线
        partial_reason = ""
        if pole_count > 0 and "all" not in part_kinds and "pole" not in part_kinds:
            partial_reason = f"清册仅取得角钢塔小节地脚螺栓（{parts_expr}），但本范围含 {pole_count} 基钢管杆，无法证明覆盖全线，已暂停自动填入"
        elif angle_count > 0 and "all" not in part_kinds and "angle" not in part_kinds:
            partial_reason = f"清册仅取得钢管杆小节地脚螺栓（{parts_expr}），但本范围含 {angle_count} 基角钢塔，无法证明覆盖全线，已暂停自动填入"

        if partial_reason:
            groups.append({
                "scope_label": label,
                "circuit_codes": list(scope_val) if mode == "codes" else [],
                "status": "pending_partial_scope",
                "total_kg": float(total_kg.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                "tower_count": distinct_count,
                "per_tower_kg": None,
                "evidences": evidences,
                "formula_trace": f"{label}：{partial_reason}",
                "note": partial_reason,
                "row_indices": row_indices,
            })
            continue

        # 3) Q09 / ERR-4.6：当清册分列「角钢塔部分」与「钢管杆部分」时，严格分塔类各自均摊（严禁把钢管杆重摊给角钢塔）
        def _append_computed_sub(sub_label: str, sub_items: list[dict], sub_indices: list[int], cov_tag: str, cell_status: str, extra_note: str = ""):
            if not sub_items or not sub_indices:
                return
            sub_cnt = len(sub_indices)
            sub_tot = sum((it["kg"] for it in sub_items), Decimal("0"))
            sub_expr = " + ".join(f"{_format_decimal(Decimal(str(it['qty'])))}{it.get('unit') or ''}" for it in sub_items)
            sub_evs = [it["ev_obj"] for it in sub_items]
            exact_kg = sub_tot / Decimal(sub_cnt)
            display_kg = exact_kg.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            recomputed_kg = (display_kg * Decimal(sub_cnt)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            rounding_diff_kg = (recomputed_kg - sub_tot).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            diff_sign = "+" if rounding_diff_kg > 0 else ""
            trace = (
                f"{sub_label}：({sub_expr}) = {_format_decimal(sub_tot)} kg ÷ {sub_cnt} 基 "
                f"= {display_kg:.2f} kg/基（回算合计 {recomputed_kg:.2f} kg，显示尾差 {diff_sign}{rounding_diff_kg:.2f} kg）"
            )
            note = f"按属性关系（清册地脚螺栓总重 ÷ 同塔类有效塔基数）计算{cov_tag}{extra_note}"
            groups.append({
                "scope_label": sub_label,
                "circuit_codes": list(scope_val) if mode == "codes" else [],
                "status": "computed",
                "cell_status": cell_status,
                "total_kg": float(sub_tot.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                "tower_count": sub_cnt,
                "per_tower_kg": float(display_kg),
                "exact_kg": str(exact_kg.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
                "recomputed_kg": float(recomputed_kg),
                "rounding_diff_kg": float(rounding_diff_kg),
                "evidences": sub_evs,
                "formula_trace": trace,
                "note": note,
                "row_indices": sub_indices,
            })

        if "all" not in part_kinds and "angle" in part_kinds and "pole" in part_kinds and angle_count > 0 and pole_count > 0:
            _append_computed_sub(
                f"{label}·角钢塔",
                [it for it in items if it["part_kind"] == "angle"],
                angle_indices,
                "（角钢塔专节独立均摊）",
                "confirmed",
            )
            _append_computed_sub(
                f"{label}·钢管杆",
                [it for it in items if it["part_kind"] == "pole"],
                pole_indices,
                "（钢管杆专节独立均摊）",
                "confirmed",
            )
        else:
            # 若本回路同时含角钢塔与钢管杆，但清册仅给混塔总重无法拆分，按 Q09 标 pending 待人工核认
            mixed_unsplit = (angle_count > 0 and pole_count > 0)
            cov_tag = "（基础部分混塔合计）" if mixed_unsplit else ("（钢管杆部分）" if pole_count > 0 else "（角钢塔/基础部分全量）")
            extra_note = (
                f"；本范围混有角钢塔 {angle_count} 基与钢管杆 {pole_count} 基，清册未分列两类螺栓重，均摊候选待人工核认"
                if mixed_unsplit
                else ""
            )
            _append_computed_sub(
                label,
                items,
                row_indices,
                cov_tag,
                "pending" if mixed_unsplit else "confirmed",
                extra_note,
            )

    return {"groups": groups, "skipped": skipped}


def apply_anchor_bolt_relation(store, struct_raw_items: list[dict], *, segment_registry=None) -> dict:
    """将每基地脚螺栓重的多输入计算结果回填至《杆塔明细表》H 列，并写入完整溯源。"""
    sheet = store.get_sheet(TOWER_SHEET) or {}
    tower_rows = sheet.get("rows") or []
    if not tower_rows or not struct_raw_items:
        return {"groups": [], "skipped": [], "filled": 0, "pending": 0, "conflicts": 0, "preserved_manual": 0}

    calc = compute_anchor_bolt_groups(struct_raw_items, tower_rows, segment_registry=segment_registry)
    filled = pending = conflicts = preserved_manual = 0

    for group in calc["groups"]:
        status = group["status"]
        cell_st = group.get("cell_status", "confirmed")
        for idx in group["row_indices"]:
            row = tower_rows[idx]
            out = row.setdefault("out", {})
            prov = row.setdefault("prov", {})
            cur_prov = prov.get(ANCHOR_BOLT_COL) or {}
            if cur_prov.get("method") == "manual":
                preserved_manual += 1
                continue

            if status != "computed":
                prov[ANCHOR_BOLT_COL] = make_prov(
                    "derive",
                    conf=0.4,
                    status="pending",
                    unit="kg",
                    machine_value=out.get(ANCHOR_BOLT_COL),
                    note=group["note"],
                    formula_trace=group["formula_trace"],
                    evidences=group["evidences"],
                )
                pending += 1
                continue

            value = group["per_tower_kg"]
            existing = out.get(ANCHOR_BOLT_COL)
            if existing is not None and abs(float(existing) - value) > 0.01:
                prov[ANCHOR_BOLT_COL] = make_prov(
                    "derive",
                    conf=0.5,
                    status="conflict",
                    unit="kg",
                    machine_value=value,
                    note=f"关系计算值（{value:.2f} kg）与原值（{float(existing):.2f} kg）不一致，请二选一",
                    formula_trace=group["formula_trace"],
                    evidences=group["evidences"],
                    conflict_candidates=[
                        {"label": f"关系计算（{group['scope_label']}清册均摊）：{value:.2f} kg", "value": value},
                        {"label": f"原值：{float(existing):.2f} kg", "value": float(existing)},
                    ],
                )
                out[ANCHOR_BOLT_COL] = value
                conflicts += 1
            else:
                out[ANCHOR_BOLT_COL] = value
                prov[ANCHOR_BOLT_COL] = make_prov(
                    "derive",
                    conf=0.96 if cell_st == "confirmed" else 0.78,
                    status=cell_st,
                    unit="kg",
                    machine_value=value,
                    note=group["note"],
                    formula_trace=group["formula_trace"],
                    evidences=group["evidences"],
                )
                if cell_st == "pending":
                    pending += 1
                else:
                    filled += 1

    return {
        "groups": calc["groups"],
        "skipped": calc["skipped"],
        "filled": filled,
        "pending": pending,
        "conflicts": conflicts,
        "preserved_manual": preserved_manual,
    }
