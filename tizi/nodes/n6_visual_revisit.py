# -*- coding: utf-8 -*-
"""N6: targeted_visual_revisit — 并行 Fan-out 单实体局部视觉读数 + 确定性单位换算 + 渐进回写 Store。"""
from __future__ import annotations

import math
import re
import time
from typing import Any

from ..harness.gateway import MAX_IMAGE_EDGE_PX
from ..harness.store import is_human_protected
from ..ocr_structured import VisualPageEvidence
from ..store import SHEET_SCHEMAS
from ..tools.vlm_reader import reconcile_vlm_and_ocr
from ..harness.grounding import verify_physical_range
from ..harness.runtime import safe_stream_emit
from ..provenance import UnitConverter, make_evidence, make_prov
from . import NodeContext

_NUM_RE = re.compile(r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([^\d\s]+\d?)?")
_TARGET_UNITS = {
    c["key"]: c["unit"] for sheet in SHEET_SCHEMAS.values() for c in sheet["columns"]
    if c.get("unit")
}
_TARGET_UNITS.update({"基础.砼量(m³)": "m³", "基础钢筋量（kg）.HRB400": "kg",
                      "基础钢筋量（kg）.HPB300": "kg", "杆塔.全重(t)": "t", "杆塔.全高（m）": "m"})


def _convert_proposal_value(field_name, raw_value, raw_unit):
    """只接受完整读数。型号、塔号等文本保留原样，不能抽取其中的数字。"""
    s = str(raw_value if raw_value is not None else "").strip()
    if not s:
        return None, None
    if field_name not in _TARGET_UNITS:
        return raw_value, f"原文直取：{s}"
    m = _NUM_RE.fullmatch(s)
    if not m:
        return None, None
    inline = UnitConverter.norm_unit(m[2] or "")
    src = UnitConverter.norm_unit(str(raw_unit or "")) or inline
    if not src or (inline and inline != src):
        return None, None
    try:
        num = float(m[1].replace(",", ""))
        if not math.isfinite(num):
            return None, None
        return UnitConverter.convert(num, src, _TARGET_UNITS[field_name], decimals=12)
    except ValueError:
        return None, None


def _crop_location(crop, relative):
    box, pixels = crop.get("pdf_bbox"), crop.get("pixel_size")
    if not box or not pixels or box[2] <= box[0] or min(pixels) <= 0:
        return box, None, False
    scale = pixels[0] / (box[2] - box[0])
    bound = scale * min(1., MAX_IMAGE_EDGE_PX / max(pixels))
    if not isinstance(relative, (list, tuple)) or len(relative) != 4 or list(relative) == [0, 0, 1, 1]:
        return box, bound, False
    try:
        a, b, c, d = map(float, relative)
    except (TypeError, ValueError):
        return box, bound, False
    if not (0 <= a < c <= 1 and 0 <= b < d <= 1):
        return box, bound, False
    header = crop.get("header_bbox")
    offset = (header[3] - header[1]) if header else 0
    y0 = box[1] + pixels[1] * b / scale - offset
    y1 = box[1] + pixels[1] * d / scale - offset
    if y0 < box[1] - 1 or y1 > box[3] + 1:
        return None, bound, False
    return [box[0] + a * pixels[0] / scale, y0, box[0] + c * pixels[0] / scale, y1], bound, True


def _can_fill(row, key):
    prev = (row.get("prov") or {}).get(key) or {}
    return ((row.get("out") or {}).get(key) in (None, "") and not is_human_protected(prev)
            and prev.get("status") not in ("confirmed", "conflict", "vlm_verified"))


def _tower_weight_patch(row, value, prov, *, by_model):
    """型号级读数必须能与本行钢管杆分档交叉核对，不能跨呼高分发。"""
    ref = ((row.get("prov") or {}).get("杆塔.全重(t)") or {}).get("drawing_review")
    if not ref and not by_model:
        return prov, ""
    if not ref or ref.get("status") != "discrete":
        return None, "无本行呼高对应的离散重量，禁止按型号分发"
    model = str((row.get("out") or {}).get("杆塔型号") or "").strip().upper()
    if ref.get("model") != model or ref.get("height") != row.get("call_height"):
        return None, "塔型或呼高已变化，需重新匹配图纸"
    if type(value) not in (int, float) or not math.isclose(value, ref["weight_t"], abs_tol=1e-7):
        return None, f"与呼高 {ref['height']:g} m 对应图面 {ref['weight_t']:g} t 不符"
    # 同图读数不能作为独立来源自动确认。
    patch = dict(prov, drawing_review=ref, evidences=[*prov["evidences"], ref["evidence"]])
    if patch["status"] != "conflict":
        patch.update(status="vlm_pending", conf=min(0.78, patch["conf"]))
    return patch, ""


def _visual_cell(reader, identity, key, p, crop, source, page):
    bbox, scale, precise = _crop_location(crop, p.get("bbox_in_crop"))
    ocr = reader.lookup(identity, key, bbox, scale) if bbox else {"value": None, "reason": "视觉读数缺少有效坐标"}
    raw = p.get("raw_value")
    unit = _TARGET_UNITS.get(key, "")
    val, trace = _convert_proposal_value(key, raw, p.get("raw_unit"))
    valid = val is not None and verify_physical_range(key, val)[0]
    vlm = {
        "value": val if val is not None else raw, "raw_value": raw, "raw_unit": p.get("raw_unit") or "",
        "unit": unit if val is not None else "", "raw_text": str(p.get("raw_quote") or "")[:160],
        "bbox_pdf": bbox, "bbox_kind": "field" if precise else "crop", "engine": "vlm_visual",
        "conf": p.get("model_self_conf"), "cell_height_px": ocr.get("cell_height_px"),
    }
    if ocr.get("value") not in ("", None):
        v, o_trace = _convert_proposal_value(key, ocr["value"], ocr.get("raw_unit"))
        ocr.update(value=v, unit=unit if v is not None else "", formula_trace=o_trace)
        if v is None:
            ocr["reason"] = "OCR 原单位不明、量纲不兼容或读数不完整"
    result = reconcile_vlm_and_ocr({key: vlm}, {key: ocr}, cell_height_px=ocr.get("cell_height_px"))[key]
    if not valid:
        reason = "视觉原单位不明、量纲不兼容或读数不完整" if val is None else "读数超出物理范围"
        result.update(status="vlm_pending", consensus="skipped", conf=0., diff_reason=reason,
                      note=reason + "，暂停落值", requires_high_dpi_recrop=True, conflict_candidates=None)
        result["dual_source_evidence"]["vlm"]["normalized_value"] = None
        val = None
    evidences = []
    for kind, role in (("vlm", "视觉原文"), ("ocr", "OCR 同列核对")):
        data = result["dual_source_evidence"][kind]
        ev = make_evidence(
            role if kind == "vlm" or data.get("value") is not None else "OCR 参考（未参与比对）",
            source, page=page + 1, bbox=data.get("bbox_pdf"), engine=data.get("engine"),
            raw_text=data.get("raw_text") or str(data.get("raw_value") if data.get("raw_value") is not None else ""),
            cell_ref=data.get("cell_ref"), relation_tag="主源" if kind == "vlm" else "佐证",
            logic_bubble=result["diff_reason"] or result["note"],
        )
        for k in ("raw_value", "normalized_value", "raw_unit", "unit", "cell_height_px", "formula_trace"):
            ev[k] = data.get(k)
        ev["bbox_kind"] = data.get("bbox_kind") or ("measured" if ev["bbox"] else "missing")
        if kind == "vlm":
            ev.update(crop_uri=crop.get("png_uri"), evidence_uri=crop.get("evidence_uri"), formula_trace=trace)
        evidences.append(ev)
    pv = make_prov(
        "vlm_visual_read", conf=result["conf"], status=result["status"], machine_value=val,
        unit=unit if valid else "", formula_trace=trace or "", note=result["note"], evidences=evidences,
        engine=result["engine"], confidence_tier=result["confidence_tier"],
        conflict_candidates=result["conflict_candidates"], cell_ref=ocr.get("cell_ref"),
    )
    for k in ("dual_source_evidence", "diff_reason", "requires_high_dpi_recrop", "consensus"):
        pv[k] = result[k]
    pv["recrop_attempted"] = reader.attempted or bool(crop.get("expand_level"))
    pv["require_explicit_choice"] = result["status"] == "conflict"
    pv["missing_source_count"] = sum(not ev["bbox"] for ev in evidences)
    return val, pv


def make_n6_visual_revisit(ctx: NodeContext):
    def n6_targeted_visual_revisit(task_state: dict[str, Any]) -> dict[str, Any]:
        """支持两种调用形态：LangGraph Send 单任务字典，或常规状态全批执行。"""
        t0 = time.perf_counter()
        task = task_state.get("_send_task") or task_state
        entity_id = str(task.get("entity_id") or "")
        model_code = str(task.get("model_code") or entity_id)
        sheet = str(task.get("sheet") or "")
        row_idx = task.get("row_idx")
        target_rows = [int(r) for r in (task.get("target_rows") or ([] if row_idx is None else [row_idx]))]
        doc_path = str(task.get("doc_path") or "")
        doc_rel = str(task.get("doc_rel") or "")
        page = int(task.get("page") or 0)
        bbox = task.get("bbox")
        round_idx = int(task.get("round_index") or 1)

        res = ctx.registry.invoke(
            "vlm_visual_read",
            workspace=ctx.workspace,
            tracer=ctx.tracer,
            entity_id=model_code,
            target_schema_id=str(task.get("target_schema_id") or "foundation_detail"),
            missing_fields=list(task.get("missing_fields") or []),
            constraint_hints=str(task.get("constraint_hints") or ""),
            pdf_path=doc_path,
            doc_id=model_code,
            page=page,
            bbox=bbox,
            round_index=round_idx,
            gateway=ctx.gateway,
        )

        tried_rec = {
            "entity_id": model_code,
            "model_code": model_code,
            "doc_rel": doc_rel,
            "page": page,
            "round_index": round_idx,
            "ok": res.ok,
            "need_expand_crop": bool((res.data or {}).get("need_expand_crop", False)),
            "evidence_uri": res.artifact_uri or "",
        }
        if not res.ok or not isinstance(res.data, dict):
            return {
                "tried_crops": [tried_rec],
                "revisit_results": [{"entity_id": model_code, "applied": 0, "error": res.summary}],
            }

        proposals = res.data.get("proposals") or []
        crop_uri = str(res.data.get("crop_uri") or "")
        ev_uri = str(res.data.get("evidence_uri") or res.artifact_uri or "")
        allowed_fields = set(task.get("missing_fields") or [])
        patches = []
        store = ctx.ensure_store() if target_rows and proposals else None
        sheet_rows = ((store.get_sheet(sheet) or {}).get("rows") or []) if store else []

        decisions = []
        if target_rows and proposals:
            crop = {**(res.data.get("crop_info") or {}), "png_uri": crop_uri, "evidence_uri": ev_uri}
            crop.setdefault("pdf_bbox", bbox)
            reader = VisualPageEvidence(doc_path, page, ctx.cache_dir, allow_recrop=not crop.get("expand_level"))
            identity_key = "基础型号" if sheet == "基础库" else "杆塔型号" if task.get("model_code") else "杆塔号"
            valid = {c["key"] for c in SHEET_SCHEMAS.get(sheet, {}).get("columns", [])}
            seen = set()
            for p in proposals:
                col_key = str(p.get("field_name") or "")
                if col_key not in valid or (allowed_fields and col_key not in allowed_fields):
                    continue
                if not str(p.get("raw_quote") or "").strip() or p.get("raw_value") in (None, ""):
                    continue
                val, prov = _visual_cell(reader, {identity_key: model_code}, col_key, p, crop, doc_rel or crop_uri, page)
                for r_i in target_rows:
                    if not 0 <= r_i < len(sheet_rows) or (r_i, col_key) in seen:
                        continue
                    row = sheet_rows[r_i]
                    prev = row.get("out") or {}
                    if prev.get(identity_key) and str(prev[identity_key]).strip().upper() != model_code.strip().upper():
                        continue
                    writable = _can_fill(row, col_key)
                    cell_prov, reason = prov, ""
                    if writable and sheet == "杆塔明细表" and col_key == "杆塔.全重(t)":
                        cell_prov, reason = _tower_weight_patch(row, val, prov, by_model=identity_key == "杆塔型号")
                        writable = cell_prov is not None
                    decisions.append({"field": col_key, "row_idx": r_i, "previous": prev.get(col_key),
                                      "candidate": val, "status": (cell_prov or prov)["status"], "skipped": not writable,
                                      "dual_source_evidence": prov["dual_source_evidence"], "reason": reason or prov["diff_reason"]})
                    if writable:
                        # 一个型号可返回多个呼高的读数，错档不能占用本行的匹配机会。
                        seen.add((r_i, col_key))
                        patches.append({"sheet": sheet, "row_idx": r_i, "col_key": col_key, "value": val, "prov": cell_prov})

        applied = 0
        if patches:
            store = store or ctx.ensure_store()
            patch_res = ctx.registry.invoke(
                "workbook_store_patch",
                workspace=ctx.workspace,
                tracer=ctx.tracer,
                store=store,
                patches=patches,
                actor="vlm",
            )
            applied = sum(p["value"] is not None for p in patches) if patch_res.ok else 0
            applied = min(applied, int((patch_res.data or {}).get("applied_count") or 0))
            if applied > 0:
                ev_payload = {
                    "entity_id": model_code,
                    "sheet": sheet,
                    "row_idx": target_rows[0] if target_rows else row_idx,
                    "target_rows": target_rows,
                    "applied": applied,
                    "crop_uri": crop_uri,
                    "evidence_uri": ev_uri,
                }
                safe_stream_emit({"kind": "vlm_patch_applied", **ev_payload})
                ctx.emit("vlm_patch_applied", **ev_payload)

        elapsed = int((time.perf_counter() - t0) * 1000)
        return {
            "tried_crops": [tried_rec],
            "revisit_results": [{
                "entity_id": model_code,
                "sheet": sheet,
                "applied": applied,
                "crop_uri": crop_uri,
                "evidence_uri": ev_uri,
                "elapsed_ms": elapsed,
                "decisions": decisions,
            }],
        }

    return n6_targeted_visual_revisit
