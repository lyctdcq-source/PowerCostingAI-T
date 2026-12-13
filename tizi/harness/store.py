# -*- coding: utf-8 -*-
"""L4 权威状态仓库扩展（harness/store.py）：人工已确认禁覆盖守卫 + P0/P1 导出门禁 + 工作区落盘。"""
from __future__ import annotations

import copy
import json
import os
import threading
import uuid
from typing import Any, Optional

from ..provenance import append_revision, make_prov
from ..schemas.hitl import ExportGateResult, ReviewQueueItem
from ..store import (
    AI_PENDING_STATUSES,
    CORE_SHEETS,
    SHEET_ORDER,
    SHEET_SCHEMAS,
    ProjectTiziStore,
    _review_basis,
    cell_display_status,
)
from ..template_writer import get_cached_template_enums, normalize_enum_value
from .workspace import TiziWorkspace


def is_human_protected(prov: Optional[dict[str, Any]]) -> bool:
    """判断单元格是否已由人工确认/修订，后续自动重跑或 VLM 重访严禁静默覆盖。"""
    if not isinstance(prov, dict):
        return False
    if prov.get("method") in ("manual", "drawing_select", "ai_chat_rule", "ai_chat_extract"):
        return True
    revs = prov.get("revisions") or []
    for rev in reversed(revs):
        if rev.get("action") in ("confirm", "manual_edit", "drawing_select", "ai_chat_rule", "ai_chat_extract", "ai_confirm"):
            return True
    return False


def patch_store_cell(
    store: ProjectTiziStore,
    *,
    sheet_name: str,
    row_idx: int,
    col_key: str,
    value: Any,
    prov: Optional[dict[str, Any]] = None,
    actor: str = "deterministic",
    allow_overwrite_human: bool = False,
) -> dict[str, Any]:
    """全系统唯一受控写格入口：强制保护已人工确认单元格。"""
    sd = store.get_sheet(sheet_name)
    rows = sd["rows"]
    if not (0 <= row_idx < len(rows)):
        raise ValueError(f"行号超出范围：{sheet_name}[{row_idx}]")
    valid_cols = {c["key"] for c in SHEET_SCHEMAS[sheet_name]["columns"]}
    if col_key not in valid_cols:
        raise ValueError(f"字段不存在：{sheet_name}.{col_key}")

    row = rows[row_idx]
    out_map = row.setdefault("out", {})
    prov_map = row.setdefault("prov", {})
    cur_prov = prov_map.get(col_key)

    if actor != "human" and not allow_overwrite_human and is_human_protected(cur_prov):
        return {
            "applied": False,
            "skipped_reason": "human_confirmed_protected",
            "sheet": sheet_name,
            "row_idx": row_idx,
            "col_key": col_key,
            "value": out_map.get(col_key),
        }

    old_val = out_map.get(col_key)
    new_val = store._coerce(value)
    out_map[col_key] = new_val

    if prov is not None:
        new_prov = copy.deepcopy(prov)
    else:
        new_prov = copy.deepcopy(cur_prov) or make_prov(actor, machine_value=new_val)
    new_prov.setdefault("machine_value", (cur_prov or {}).get("machine_value", new_val))
    new_prov["actor"] = actor
    if actor == "human" and cur_prov is not None:
        new_prov.setdefault("review_basis", _review_basis(old_val, cur_prov))
    if actor == "vlm":
        new_prov = append_revision(
            new_prov,
            action="vlm_patch",
            old_val=old_val,
            new_val=new_val,
            note=new_prov.get("note") or "VLM 局部视觉重读补全",
        )
    prov_map[col_key] = new_prov
    if hasattr(store, "bump_revision"):
        store.bump_revision()
    return {
        "applied": True,
        "sheet": sheet_name,
        "row_idx": row_idx,
        "col_key": col_key,
        "old": old_val,
        "value": new_val,
        "status": new_prov.get("status", "confirmed"),
    }


def evaluate_export_gate(
    store: ProjectTiziStore,
    *,
    human_decisions: Optional[list[dict[str, Any]]] = None,
    allow_draft_skip_unconfirmed: bool = False,
    checks: Optional[list[dict[str, Any]]] = None,
    include_aux_sheets: bool = True,
    signoff_note: str = "",
) -> ExportGateResult:
    """N8/N9 导出前硬门禁：严禁未人工裁决的 P0 冲突、非法母版枚举或未确认项静默写入标准导入版。"""
    target_sheets = SHEET_ORDER if include_aux_sheets else list(CORE_SHEETS)
    skip_chk_codes = set() if include_aux_sheets else {"CHK-06"}
    blocking_checks = [
        str(c["code"]) for c in (checks or [])
        if c.get("required_for_export") and not c.get("ok") and str(c.get("code")) not in skip_chk_codes
    ]

    p0_blocking: list[ReviewQueueItem] = []
    p1_unconfirmed: list[ReviewQueueItem] = []
    enum_sets = get_cached_template_enums()

    for sname in target_sheets:
        sc = SHEET_SCHEMAS[sname]
        # 扫描全部非虚拟业务列（含 is_default=True 列，消除默认值列冲突/待审盲区）
        check_cols = [c["key"] for c in sc["columns"] if not c.get("virtual")]
        sd = store.get_sheet(sname) or {}
        rows = sd.get("rows") or []
        for r_idx, r in enumerate(rows):
            out = r.get("out") or {}
            provs = r.get("prov") or {}
            entity_id = str(
                out.get("杆塔号") or out.get("基础型号") or out.get("线路段名称") or out.get("材料名称") or f"R{r_idx + 1}"
            )
            for col in check_cols:
                val = out.get(col)
                pv = provs.get(col) or {}
                st = str(pv.get("status") or ("confirmed" if val not in (None, "") else "empty"))
                evs = pv.get("evidences") or []
                crop_uri = next((e.get("crop_uri") for e in evs if isinstance(e, dict) and e.get("crop_uri")), None)
                ev_uri = next((e.get("evidence_uri") for e in evs if isinstance(e, dict) and e.get("evidence_uri")), None)

                # 1) P0 显式多源/量纲冲突
                if st == "conflict":
                    raw_cands = pv.get("conflict_candidates") or []
                    if isinstance(raw_cands, dict):
                        raw_cands = [raw_cands]
                    elif not isinstance(raw_cands, (list, tuple)):
                        raw_cands = [raw_cands]
                    norm_cands = [
                        dict(c) if isinstance(c, dict) else {"label": str(c), "value": c}
                        for c in raw_cands
                        if c is not None
                    ]
                    p0_blocking.append(
                        ReviewQueueItem(
                            item_id=f"P0-{sname}-{r_idx}-{col}",
                            priority="P0",
                            sheet=sname,
                            row_idx=r_idx,
                            col_key=col,
                            entity_id=entity_id,
                            current_value=val,
                            status=st,
                            calibrated_conf=float(pv.get("conf") or 0.5),
                            reason=str(pv.get("note") or "多源/量纲冲突，必须人工裁决"),
                            crop_uri=crop_uri,
                            evidence_uri=ev_uri,
                            conflict_candidates=norm_cands,
                        )
                    )
                    continue

                # 2) P0 母版隐藏表下拉枚举越界前置拦截（禁止静默丢弃导致标准版/复核版分叉）
                if val not in (None, "") and not (isinstance(val, str) and val.startswith("=")):
                    ok_enum, _, allowed_opts = normalize_enum_value(sname, col, val, enum_sets)
                    if not ok_enum:
                        p0_blocking.append(
                            ReviewQueueItem(
                                item_id=f"P0-ENUM-{sname}-{r_idx}-{col}",
                                priority="P0",
                                sheet=sname,
                                row_idx=r_idx,
                                col_key=col,
                                entity_id=entity_id,
                                current_value=val,
                                status="conflict",
                                calibrated_conf=0.3,
                                reason=(
                                    f"值「{val}」不在母版下拉字典合法枚举内"
                                    f"（可选：{', '.join(allowed_opts[:6])}），请人工裁决修正"
                                ),
                                crop_uri=crop_uri,
                                evidence_uri=ev_uri,
                                conflict_candidates=[
                                    {"value": opt, "source": "母版隐藏表合法枚举"} for opt in allowed_opts[:6]
                                ],
                            )
                        )
                        continue

                # 3) P1 未确认 AI/OCR 候选、存疑待核项、缺详图待知情签认的基础库项或低置信度项
                is_missing_fdn_ack = (
                    sname == "基础库"
                    and col == "基础.砼量(m³)"
                    and st == "pending"
                    and val in (None, "")
                    and not is_human_protected(pv)
                )
                is_low_conf_unreviewed = (
                    val not in (None, "")
                    and st == "confirmed"
                    and not is_human_protected(pv)
                    and pv.get("method") not in (None, "", "constant", "rollup", "std_lib_lookup")
                    and pv.get("conf") is not None
                    and float(pv.get("conf")) < 0.80
                )
                if (
                    st in AI_PENDING_STATUSES
                    or pv.get("flag") == "pending"
                    or (st == "pending" and val not in (None, ""))
                    or is_missing_fdn_ack
                    or is_low_conf_unreviewed
                ):
                    if st.endswith("_verified"):
                        default_reason = "大模型提取项已通过 N4 跨表守恒印证，请一键批量确认后导出"
                    elif is_missing_fdn_ack:
                        default_reason = f"基础型号 {entity_id} 缺施工详图单腿工程量，请核补参数或确认知情留空放行"
                    elif is_low_conf_unreviewed:
                        default_reason = f"自动提取置信度偏低（{float(pv.get('conf') or 0):.2f} < 0.80），需人工复核确认"
                    elif st == "pending":
                        default_reason = "确定性提取/推导存疑项尚未人工确认（如参考单价、缺塔头高回退或歧义项），请核对确认"
                    else:
                        default_reason = "AI/OCR 识别补全项未经人工确认，请对照原图核对确认"
                    p1_unconfirmed.append(
                        ReviewQueueItem(
                            item_id=f"P1-{sname}-{r_idx}-{col}",
                            priority="P1",
                            sheet=sname,
                            row_idx=r_idx,
                            col_key=col,
                            entity_id=entity_id,
                            current_value=val,
                            status=st if st != "confirmed" else "pending",
                            calibrated_conf=float(pv.get("conf") or (0.9 if st.endswith("_verified") else 0.7)),
                            reason=str(pv.get("note") or default_reason),
                            crop_uri=crop_uri,
                            evidence_uri=ev_uri,
                        )
                    )

        # 4) 独立区块（发电机转供 / 在线监测装置）待审状态扫描（PM-02 / Q11 / Q12）
        meta = sd.get("meta") or {}
        if sname == "基本信息" and isinstance(meta.get("generator_transfer"), dict):
            gen = meta["generator_transfer"]
            v_items = gen.get("vehicle_items") or []
            d_items = gen.get("diesel_items") or []
            if (v_items or d_items) and not gen.get("human_confirmed"):
                g_provs = gen.get("prov") or {}
                missing_price = any(it.get("price_wan") in (None, "") for it in (*v_items, *d_items))
                pending_qty = any(
                    (g_provs.get(k) or {}).get("status") in ("pending", "conflict", *AI_PENDING_STATUSES)
                    for k in ("vehicle_qty", "vehicle_price", "diesel_qty", "diesel_price")
                )
                if missing_price or pending_qty:
                    p1_unconfirmed.append(
                        ReviewQueueItem(
                            item_id="P1-基本信息-meta-generator_transfer",
                            priority="P1",
                            sheet="基本信息",
                            row_idx=0,
                            col_key="__meta__:generator_transfer",
                            entity_id="发电车/发电机转供",
                            current_value=gen.get("vehicle_total_qty"),
                            status="pending",
                            calibrated_conf=0.7,
                            reason="《停电及转供电报告》发电车台班折算口径或台班单价（万元）待人工核认",
                        )
                    )
        if sname == "杆塔明细表" and isinstance(meta.get("online_monitors"), dict):
            mon = meta["online_monitors"]
            devs = mon.get("devices") or []
            if devs and not mon.get("human_confirmed"):
                mon_pending = bool(mon.get("pending_components")) or any(
                    ((d.get("prov_qty") or {}).get("status") in ("pending", "conflict", *AI_PENDING_STATUSES))
                    for d in devs
                )
                if mon_pending:
                    p1_unconfirmed.append(
                        ReviewQueueItem(
                            item_id="P1-杆塔明细表-meta-online_monitors",
                            priority="P1",
                            sheet="杆塔明细表",
                            row_idx=0,
                            col_key="__meta__:online_monitors",
                            entity_id="在线监测独立块",
                            current_value=mon.get("total_device_qty"),
                            status="pending",
                            calibrated_conf=0.75,
                            reason="在线监测装置数量或 7 类安装组件数量待人工核认（未列明细组件已留空）",
                        )
                    )

    if p0_blocking:
        return ExportGateResult(
            allowed=False,
            p0_blocking=p0_blocking,
            p1_unconfirmed=p1_unconfirmed,
            message=f"存在 {len(p0_blocking)} 项 P0 阻断冲突/非法枚举未人工裁决，禁止导出标准导入版",
        )
    if p1_unconfirmed and not allow_draft_skip_unconfirmed:
        return ExportGateResult(
            allowed=False,
            p0_blocking=[],
            p1_unconfirmed=p1_unconfirmed,
            message=f"存在 {len(p1_unconfirmed)} 项待复核/AI补全项未人工确认，请先在审核台确认或显式选择草稿跳过",
        )
    clean_note = str(signoff_note or "").strip()
    if blocking_checks:
        if clean_note:
            return ExportGateResult(
                allowed=True,
                p0_blocking=[],
                p1_unconfirmed=p1_unconfirmed,
                message=f"已附偏差签发说明放行（{'、'.join(blocking_checks)}）：{clean_note[:100]}",
            )
        return ExportGateResult(
            allowed=False,
            p1_unconfirmed=p1_unconfirmed,
            message="正式交付所需工程量尚未通过校验：" + "、".join(blocking_checks),
        )
    return ExportGateResult(
        allowed=True,
        p0_blocking=[],
        p1_unconfirmed=p1_unconfirmed,
        message="导出门禁校验通过",
    )


def save_store_to_workspace(store: ProjectTiziStore, workspace: TiziWorkspace) -> str:
    """使用紧凑 JSON（无缩进）原子落盘 workbook_v2.json，大幅压缩体积与写入耗时。"""
    target = workspace.resolve_safe("08_store/workbook_v2.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(store.to_dict(), ensure_ascii=False, separators=(",", ":"))
    io_lock = getattr(workspace, "_io_lock", None)
    if io_lock is not None:
        with io_lock:
            tmp = target.with_name(f"{target.name}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, target)
    else:
        tmp = target.with_name(f"{target.name}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    return workspace.to_uri(target)


def load_store_from_workspace(workspace: TiziWorkspace) -> ProjectTiziStore:
    store = ProjectTiziStore()
    data = workspace.read_json("08_store/workbook_v2.json")
    if isinstance(data, dict):
        store.load_dict(data)
    return store


__all__ = [
    "SHEET_ORDER",
    "SHEET_SCHEMAS",
    "ProjectTiziStore",
    "cell_display_status",
    "is_human_protected",
    "patch_store_cell",
    "evaluate_export_gate",
    "save_store_to_workspace",
    "load_store_from_workspace",
]
