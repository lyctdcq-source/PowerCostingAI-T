# -*- coding: utf-8 -*-
"""Tool: vlm_visual_read — 局部高清图 Visual-First 读数（含截断自外扩 +20% 重裁与校准置信度）。"""
from __future__ import annotations

import math
import re
from typing import Any, Optional

from pydantic import ValidationError

from ..harness.confidence import calibrate_confidence
from ..harness.gateway import VlmGateway
from ..harness.registry import register_tool
from ..harness.workspace import TiziWorkspace
from ..prompts import load_prompt
from ..schemas.base import ErrorCode, SideEffectLevel, ToolResult
from ..schemas.vlm import VlmFieldProposal, VlmReadResult
from .pdf_render import pdf_crop_render

_SCHEMA_TO_PROMPT = {
    "foundation_detail": "vlm_foundation_detail_v1",
    "tower_profile": "vlm_tower_profile_v1",
    "conflict_context": "vlm_tower_profile_v1",
    "generic_table": "vlm_foundation_detail_v1",
}


def _safe_entity_slug(entity_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "_", str(entity_id or "entity"))[:40]


def _try_float(v: Any) -> Optional[float]:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?", s):
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


_NUM_TOKEN_RE = re.compile(r"-?\d+(?:\.\d+)?")
_CONFUSABLE_DIGIT_PAIRS = {
    ("0", "8"), ("8", "0"),
    ("6", "9"), ("9", "6"),
    ("3", "5"), ("5", "3"),
    ("1", "7"), ("7", "1"),
    ("0", "9"), ("9", "0"),
    ("5", "8"), ("8", "5"),
}


def _extract_numeric_tokens(v: Any) -> list[float]:
    if v in (None, ""):
        return []
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return [float(v)]
    s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", str(v))
    out: list[float] = []
    for m in _NUM_TOKEN_RE.finditer(s):
        try:
            out.append(float(m.group(0)))
        except ValueError:
            pass
    return out


def _detect_digit_confusion_hint(v_str: str, o_str: str) -> str:
    vs = re.sub(r"\s+", "", str(v_str or ""))
    os_ = re.sub(r"\s+", "", str(o_str or ""))
    if len(vs) == len(os_):
        diffs = [(a, b) for a, b in zip(vs, os_) if a != b and a.isdigit() and b.isdigit()]
        confusable = [f"{a}↔{b}" for a, b in diffs if (a, b) in _CONFUSABLE_DIGIT_PAIRS]
        if confusable:
            return f"疑似小字号易混数字分歧（{', '.join(confusable[:3])}）"
    return "双源数值 Token 不一致"


def _unwrap_cell_value(raw: Any) -> tuple[Any, dict[str, Any]]:
    """支持传入标量值、dict({'text'/'value', 'bbox_pdf', 'conf', ...}) 或 StructuredTableCell。"""
    if hasattr(raw, "text") and hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    if isinstance(raw, dict):
        val = raw.get("value", raw.get("text", raw.get("raw_value")))
        return val, {
            **raw,
            "raw_value": raw.get("raw_value", raw.get("raw_text") or val),
            "normalized_value": val,
            "bbox_pdf": raw.get("bbox_pdf") or raw.get("bbox"),
            "conf": raw.get("conf", raw.get("confidence")),
        }
    return raw, {"raw_value": raw, "normalized_value": raw}


def _default_small_font_reconcile_px() -> float:
    """从 `rules.aux_20261208.yaml` 读取 `integrations.ocr.small_font_reconcile_px`（默认 18.0）。"""
    try:
        from ..aux_rules import load_aux_rules

        cfg = load_aux_rules() or {}
        integ = cfg.get("integrations") if isinstance(cfg.get("integrations"), dict) else {}
        ocr_cfg = integ.get("ocr") if isinstance(integ.get("ocr"), dict) else {}
        val = ocr_cfg.get("small_font_reconcile_px")
        if val is not None and float(val) > 0:
            return float(val)
    except Exception:  # noqa: BLE001
        pass
    return 18.0


def reconcile_vlm_and_ocr(
    vlm_fields: dict[str, Any],
    ocr_fields: dict[str, Any],
    *,
    rel_tol: float = 0.015,
    abs_tol: float = 0.02,
    cell_height_px: Optional[float | dict[str, float]] = None,
    min_safe_height_px: Optional[float] = None,
) -> dict[str, dict[str, Any]]:
    """按字段比对两个独立读数。未知字高采用严格容差，一致也必须人工复核。"""
    out: dict[str, dict[str, Any]] = {}
    o_map = ocr_fields if isinstance(ocr_fields, dict) else {}
    safe_h = float(min_safe_height_px) if min_safe_height_px is not None else _default_small_font_reconcile_px()

    for k, raw_v in (vlm_fields or {}).items():
        v_val, v_meta = _unwrap_cell_value(raw_v)
        if v_val in (None, ""):
            continue
        raw_o = o_map.get(k)
        o_val, o_meta = _unwrap_cell_value(raw_o)

        eff_h: Optional[float] = None
        if isinstance(cell_height_px, dict):
            hv = cell_height_px.get(k)
            eff_h = float(hv) if hv is not None else None
        elif isinstance(cell_height_px, (int, float)):
            eff_h = float(cell_height_px)
        if eff_h is not None and (not math.isfinite(eff_h) or eff_h <= 0):
            eff_h = None
        is_small_font = eff_h is None or eff_h < safe_h
        height_label = "字高未知" if eff_h is None else f"字高 {eff_h:.1f}px"

        dual_evidence = {
            "vlm": {
                **v_meta,
                "value": v_val,
                "engine": v_meta.get("engine") or "vlm_visual",
                "bbox_pdf": v_meta.get("bbox_pdf"),
                "conf": v_meta.get("conf"),
            },
            "ocr": {
                **o_meta,
                "value": o_val,
                "engine": o_meta.get("engine") or ("ocr" if o_val not in (None, "") else ""),
                "bbox_pdf": o_meta.get("bbox_pdf"),
                "conf": o_meta.get("conf"),
            },
            "cell_height_px": eff_h,
            "min_safe_height_px": safe_h,
            "small_font_guard_triggered": is_small_font,
        }

        if o_val in (None, ""):
            out[k] = {
                "value": v_val,
                "ocr_value": None,
                "consensus": "vlm_only",
                "status": "vlm_pending",
                "conf": 0.62 if is_small_font else 0.76,
                "engine": "vlm_visual",
                "confidence_tier": "fallback_unpreset",
                "small_font_guard": is_small_font,
                "requires_high_dpi_recrop": True,
                "diff_reason": o_meta.get("reason") or f"{height_label}，缺少可定位的 OCR 同列读数",
                "dual_source_evidence": dual_evidence,
                "note": o_meta.get("reason") or f"{height_label}，仅有视觉读数，待人工确认",
                "conflict_candidates": None,
            }
            continue

        vf, of = _try_float(v_val), _try_float(o_val)
        v_nums = _extract_numeric_tokens(v_val)
        o_nums = _extract_numeric_tokens(o_val)
        diff_reason = ""

        exact_field = re.search(r"型号|牌号|标号|塔号|规格|编号|钢号|model|grade|tower_no|_id$", k, re.I)
        if v_meta.get("unit") != o_meta.get("unit") and (v_meta.get("unit") or o_meta.get("unit")):
            matched = False
            diff_reason = "双源未换算到相同单位"
        elif exact_field:
            matched = str(v_val).strip().upper() == str(o_val).strip().upper()
            if not matched:
                diff_reason = f"双源标识不一致：VLM={v_val} vs OCR={o_val}"
        elif vf is not None and of is not None:
            if is_small_font:
                # <18px 小字号强制零容忍数值分歧（防 13.9 vs 13.8 或 13.0 vs 13.9 被容差放过）
                matched = abs(vf - of) <= 1e-6
            else:
                matched = abs(vf - of) <= max(abs_tol, rel_tol * max(abs(vf), abs(of)))
            if not matched:
                hint = _detect_digit_confusion_hint(str(v_val), str(o_val))
                diff_reason = (
                    f"严格双源数值分歧（{height_label}）：VLM={v_val} vs OCR={o_val}（{hint}）"
                    if is_small_font
                    else f"双源数值超出容差：VLM={v_val} vs OCR={o_val}（{hint}）"
                )
        elif v_nums or o_nums:
            # 复合数字表达（如区间 "13.9-28.7t" vs "13.0-25.7t" 或配筋 "Φ18@200" vs "Φ16@200"）
            if _NUM_TOKEN_RE.sub("#", str(v_val).strip().upper()) != _NUM_TOKEN_RE.sub("#", str(o_val).strip().upper()):
                matched = False
                diff_reason = f"双源复合文本不一致：VLM={v_val} vs OCR={o_val}"
            elif len(v_nums) != len(o_nums):
                matched = False
                diff_reason = f"双源数字 Token 数量不一致：VLM={v_nums} vs OCR={o_nums}"
            else:
                if is_small_font:
                    matched = all(abs(a - b) <= 1e-6 for a, b in zip(v_nums, o_nums))
                else:
                    matched = all(
                        abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))
                        for a, b in zip(v_nums, o_nums)
                    )
                if not matched:
                    hint = _detect_digit_confusion_hint(str(v_val), str(o_val))
                    diff_reason = (
                        f"严格复合数值分歧（{height_label}）：VLM={v_val} vs OCR={o_val}（{hint}）"
                        if is_small_font
                        else f"复合数值 Token 不一致：VLM={v_val} vs OCR={o_val}（{hint}）"
                    )
        else:
            vn = re.sub(r"[\s\-—–_]", "", str(v_val)).upper()
            on = re.sub(r"[\s\-—–_]", "", str(o_val)).upper()
            matched = bool(vn) and vn == on
            if not matched:
                diff_reason = f"双源文本不一致：VLM={v_val} vs OCR={o_val}"

        if matched:
            out[k] = {
                "value": v_val,
                "ocr_value": o_val,
                "consensus": "matched",
                "status": "vlm_verified",
                "conf": 0.90,
                "engine": "ocr_vlm_reconciled",
                "confidence_tier": "ai_multi_step",
                "small_font_guard": is_small_font,
                "requires_high_dpi_recrop": False,
                "diff_reason": "",
                "dual_source_evidence": dual_evidence,
                "note": f"VLM 与本机离线 OCR 双模读数一致（{v_val}），待快捷确认",
                "conflict_candidates": None,
            }
        else:
            out[k] = {
                "value": v_val,
                "ocr_value": o_val,
                "consensus": "conflict",
                "status": "conflict",
                "conf": 0.45 if is_small_font else 0.50,
                "engine": "ocr_vlm_reconciled",
                "confidence_tier": "fallback_unpreset",
                "small_font_guard": is_small_font,
                "requires_high_dpi_recrop": True,
                "diff_reason": diff_reason,
                "dual_source_evidence": dual_evidence,
                "note": f"VLM（{v_val}）与本机离线 OCR（{o_val}）双模读数冲突（{diff_reason}），强制交人工裁决",
                "conflict_candidates": [
                    {"label": f"VLM 视觉读数：{v_val}", "value": v_val, "engine": dual_evidence["vlm"]["engine"]},
                    {"label": f"本机离线 OCR：{o_val}", "value": o_val, "engine": dual_evidence["ocr"]["engine"]},
                ],
            }
    return out


# 兼容对外标准命名契约（R2-提升3）
reconcile_vlm_ocr_consensus = reconcile_vlm_and_ocr
verify_vlm_ocr_consensus = reconcile_vlm_and_ocr


@register_tool(
    "vlm_visual_read",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="05_vlm_evidence",
    description="对高清局部裁切图执行 Visual-First 结构化读数，支持切框截断自外扩 1 次并落盘证据",
)
def vlm_visual_read(
    *,
    workspace: Optional[TiziWorkspace] = None,
    entity_id: str,
    target_schema_id: str = "foundation_detail",
    missing_fields: Optional[list[str]] = None,
    constraint_hints: str = "",
    pdf_path: str = "",
    doc_id: str = "",
    page: int = 0,
    bbox: Optional[list[float]] = None,
    crop_abs_path: str = "",
    crop_uri: str = "",
    round_index: int = 1,
    gateway: Optional[VlmGateway] = None,
    tracer: Any = None,
) -> ToolResult[dict[str, Any]]:
    if gateway is None or not gateway.configured:
        return ToolResult(
            ok=False,
            code=ErrorCode.VLM_UNAVAILABLE,
            summary="VLM 未配置，跳过视觉重读并转交人工审核",
            recoverable=True,
        )

    prompt_ver = _SCHEMA_TO_PROMPT.get(target_schema_id, "vlm_foundation_detail_v1")
    sys_prompt, user_tmpl = load_prompt(prompt_ver)
    user_prompt = user_tmpl.format(
        entity_id=entity_id,
        missing_fields=", ".join(missing_fields or []),
        constraint_hints=constraint_hints or "严格按图纸原文输出数值与单位，禁止估算",
    )

    cur_crop_abs = crop_abs_path
    cur_crop_uri = crop_uri
    crop_info = {}
    expand_level = 0
    expand_dir = "none"
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    parsed_result: Optional[VlmReadResult] = None

    # 最多尝试 2 次：首次读数 + 若模型报告 need_expand_crop=True 则按方向外扩 +20% 重裁 1 次
    for attempt in range(2):
        if not cur_crop_abs and pdf_path:
            cr = pdf_crop_render(
                workspace=workspace,
                pdf_path=pdf_path,
                doc_id=doc_id or entity_id,
                page=int(page),
                bbox=bbox,
                dpi=240,
                expand_level=expand_level,
                expand_direction=expand_dir if expand_level > 0 else "all",
            )
            if not cr.ok or not cr.data:
                return ToolResult(ok=False, code=cr.code, summary=f"裁切失败：{cr.summary}", recoverable=True)
            crop_info = {k: cr.data.get(k) for k in ("pdf_bbox", "pixel_size", "expand_level")}
            cur_crop_abs = cr.data["abs_path"]
            cur_crop_uri = cr.data["png_uri"]

        if not cur_crop_abs:
            return ToolResult(ok=False, code=ErrorCode.INVALID_INPUT, summary="缺少裁切图路径或 PDF 参数", recoverable=False)

        raw, usage = gateway.call_vision_json(
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            image_paths=[cur_crop_abs],
            prompt_version=prompt_ver,
        )
        for k in total_usage:
            total_usage[k] += int((usage or {}).get(k) or 0)

        # ERR-1.3 / ERR-5.3：核对 VLM 报告的图面实体代号是否与请求目标一致，若明确张冠李戴（如找 WK1055 却读到 L3232）立即丢弃
        reported_eid = re.sub(r"\s+", "", str((raw or {}).get("entity_id") or "")).upper()
        expected_eid = re.sub(r"\s+", "", str(entity_id or "")).upper()
        entity_mismatch = bool(
            reported_eid
            and expected_eid
            and reported_eid not in ("UNKNOWN", "NONE", "N/A")
            and reported_eid != expected_eid
            and not reported_eid.endswith("-" + expected_eid)
            and not expected_eid.endswith("-" + reported_eid)
        )

        # Pydantic 强 Schema 校验
        proposals: list[VlmFieldProposal] = []
        raw_props = [] if entity_mismatch else (raw.get("proposals") if isinstance(raw, dict) else [])
        for p in raw_props or []:
            try:
                proposals.append(VlmFieldProposal.model_validate(p))
            except ValidationError:
                continue

        need_expand = bool((raw or {}).get("need_expand_crop", False))
        exp_dir = str((raw or {}).get("expand_direction") or "all").lower()
        if exp_dir not in ("all", "left", "right", "top", "bottom", "none"):
            exp_dir = "all"

        avg_self_conf = (
            sum(p.model_self_conf for p in proposals) / len(proposals) if proposals else 0.0
        )
        cal_conf, _ = calibrate_confidence(source="vlm_visual_read", chk_corroborated=False, model_self_conf=avg_self_conf)

        parsed_result = VlmReadResult(
            entity_id=entity_id,
            crop_uri=cur_crop_uri,
            proposals=proposals,
            need_expand_crop=need_expand,
            expand_direction=exp_dir if need_expand else "none",
            prompt_version=prompt_ver,
            calibrated_conf=cal_conf,
            token_usage=total_usage,
        )

        if tracer is not None:
            tracer.log_vlm(
                entity_id=entity_id,
                prompt_version=prompt_ver,
                crop_uri=cur_crop_uri,
                usage=usage,
                proposals=len(proposals),
                need_expand_crop=need_expand,
                expand_level=expand_level,
            )

        # 若触发截断信号且有原始 PDF 可重裁，则外扩 +20% 重读一次
        if need_expand and attempt == 0 and pdf_path:
            expand_level = 1
            expand_dir = exp_dir if exp_dir != "none" else "all"
            cur_crop_abs = ""
            continue
        break

    assert parsed_result is not None
    ev_uri = None
    if workspace is not None:
        slug = _safe_entity_slug(entity_id)
        ev_uri = workspace.write_json(f"05_vlm_evidence/rev{int(round_index)}_{slug}.json", parsed_result.model_dump())
        parsed_result = parsed_result.model_copy(update={"evidence_uri": ev_uri})

    return ToolResult(
        ok=True,
        code=ErrorCode.CROP_TRUNCATED if (parsed_result.need_expand_crop and not parsed_result.proposals) else ErrorCode.OK,
        data={**parsed_result.model_dump(), "crop_info": crop_info},
        artifact_uri=ev_uri,
        summary=f"VLM 视觉读数 {entity_id}：产出 {len(parsed_result.proposals)} 项提议（校准置信度 {parsed_result.calibrated_conf:.2f}）",
    )
