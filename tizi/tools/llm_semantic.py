# -*- coding: utf-8 -*-
"""L2 大模型深度理解与分析工具集（Text LLM）：N1-L / Tier 1 / Tier 2 / Tier 3 / N4-D。

遵循「先无损解析取证 → 再大模型三层分级理解与填表 → 最后确定性校验落表」原则：
- 所有工具均通过 LlmGateway.call_text_json 调用，自动执行双向脱敏、内容指纹缓存与预算限流；
- 所有正文/异形页抽取结果强制经过 grounding.verify_quote_in_text / verify_physical_range / check_row_alignment；
- 工件统一落盘于会话工作区 `02_semantic/` 与 `06_constraints/`，便于断点续跑与审计溯源。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Optional

from .. import cache
from ..harness.gateway import VlmGateway
from ..harness.grounding import (
    check_row_alignment,
    locate_quote_bbox,
    verify_physical_range,
    verify_quote_in_text,
)
from ..harness.registry import register_tool
from ..harness.workspace import TiziWorkspace
from ..prompts import load_prompt
from ..schemas.base import ErrorCode, SideEffectLevel, ToolResult

_VALID_ROLES = {
    "manual", "struct", "struct_note", "elec_tower", "tower_overview",
    "outage", "materials", "grounding", "rho",
    "crossing", "survey", "foundation_detail", "root_opening", "tower_profile", "other",
}
_VALID_VOLTAGES = {"35kV", "66kV", "110kV", "220kV", "330kV", "500kV", "750kV", "1000kV"}
_VALID_CIRCUITS = {
    "单回路", "已有一回,新建第二回", "已有一回,新建双回路", "已有一回,新建三回路",
    "已有一回,新建四回路", "已有一回,新建五回路", "同时架设双回路",
    "同时架设三回路", "同时架设四回路", "同时架设六回路",
}
_VALID_TERRAIN_KEYS = {
    "平地（%）", "丘陵（%）", "一般山地（%）", "高山大岭（%）",
    "峻岭（%）", "泥沼（%）", "河网（%）", "沙漠（%）",
}
_VALID_SOILS = {
    "普通土", "坚土", "松砂石", "岩石(爆破)", "岩石(人凿)",
    "泥水坑", "流砂坑", "干砂坑", "水坑", "冻土(≥300mm)",
}
_VALID_LANDS = {"耕地-水浇地", "园地", "林地", "草地", "其他农用地", "集体建设用地", "未利用地"}
_VALID_OBSTACLES = {
    "电气化铁路", "一般铁路", "高速公路(双向4车道以内)", "一般公路(双向4车道以内)",
    "高压电力线", "低压线", "弱电线", "河流(河宽50m以内)", "房屋(10m以下)", "果园、经济作物", "土路",
}
_VALID_METHODS = {
    "脚手架普通跨越", "脚手架带电跨越", "多柱组合式跨越",
    "带羊角横担柱式跨越", "无跨越架索道封网式跨越", "穿越电力线",
}
_VALID_STRUCT_ROWS = set(range(3, 29))
_VALID_STRING_TYPES = {"I型单联串", "I型双联串", "I型四联串", "V型单联串", "V型双联串"}
_VALID_DAMPER_KINDS = {"导线", "避雷线", "光缆"}


def _safe_float(val: Any) -> Optional[float]:
    if val in (None, "", "-", "—"):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"-?\d+(?:\.\d+)?", str(val))
    return float(m.group()) if m else None


# ----------------------------------------------------------------------
# 1. N1-L：工程全貌语义地图
@register_tool(
    "llm_build_project_map",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="02_semantic",
    description="N1-L：将解析后的目录与前页摘要提交 Text LLM，识别各分册角色与线路段/π接全貌语义地图",
)
def llm_build_project_map(
    *,
    workspace: Optional[TiziWorkspace] = None,
    files_info: list[dict[str, Any]],
    folder: str = "",
    gateway: Optional[VlmGateway] = None,
    cache_dir: Optional[str] = None,
) -> ToolResult[dict[str, Any]]:
    if gateway is None or not gateway.text_configured:
        return ToolResult(ok=False, code=ErrorCode.VLM_UNAVAILABLE, summary="Text LLM 未配置，跳过 N1-L 语义地图", recoverable=True)
    if not files_info:
        return ToolResult(ok=False, code=ErrorCode.INVALID_INPUT, summary="目录文件列表为空", recoverable=True)

    # ERR-1.6：优先纳入非单页详图的全部核心卷册（避免 117 份资料前 20 份被详图挤满而漏掉主表），放宽上限至 55 份
    prioritized_files = sorted(
        files_info,
        key=lambda x: (1 if any(k in str(x.get("name") or "") for k in ("基础结构图", "基础详图", "跟开表", "根开表")) else 0),
    )
    summaries = []
    for f in prioritized_files[:55]:
        rel = str(f.get("rel") or f.get("name") or "")
        fpath = str(f.get("path") or (os.path.join(folder, rel) if folder and rel else ""))
        excerpt = ""
        if fpath and os.path.isfile(fpath) and fpath.lower().endswith(".pdf"):
            try:
                doc = cache.get_doc_features(fpath, cache_dir=cache_dir)
                parts = []
                for pg in (doc.get("pages") or [])[:3]:
                    txt = re.sub(r"\s+", " ", str(pg.get("text") or "")).strip()
                    if txt:
                        parts.append(f"[P{pg.get('page', 0) + 1}] {txt[:320]}")
                excerpt = " | ".join(parts)[:700]
            except Exception:  # noqa: BLE001
                excerpt = ""
        summaries.append({
            "rel": rel,
            "name": f.get("name") or os.path.basename(rel),
            "pages": int(f.get("pages") or 0),
            "carrier": f.get("carrier") or "",
            "head_excerpt": excerpt,
        })

    sys_p, user_tmpl = load_prompt("llm_project_map_v1")
    user_p = user_tmpl.format(files_json=json.dumps(summaries, ensure_ascii=False, indent=2)[:12000])

    try:
        raw, usage = gateway.call_text_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            prompt_version="llm_project_map_v1",
            max_tokens=4096,
            cache_dir=cache_dir,
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(ok=False, code=ErrorCode.INTERNAL_ERROR, summary=f"N1-L 语义地图调用失败：{exc}", recoverable=True)

    doc_roles = []
    for item in (raw.get("doc_roles") or []):
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "other").strip()
        if role not in _VALID_ROLES:
            role = "other"
        doc_roles.append({
            "rel": str(item.get("rel") or ""),
            "role": role,
            "confidence": max(0.0, min(1.0, float(item.get("confidence") or 0.8))),
            "reason": str(item.get("reason") or "")[:120],
        })

    out = {
        "project_summary": str(raw.get("project_summary") or "")[:240],
        "doc_roles": doc_roles,
        "segments_overview": list(raw.get("segments_overview") or [])[:16],
        "notes": [str(x) for x in (raw.get("notes") or [])][:12],
        "usage": usage,
    }
    uri = workspace.write_json("02_semantic/project_semantic_map.json", out) if workspace is not None else None
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data=out,
        artifact_uri=uri,
        summary=f"N1-L 识别 {len(doc_roles)} 份分册角色、{len(out['segments_overview'])} 个线路段概况",
        meta={"token_usage": usage},
    )


# ----------------------------------------------------------------------
# 2. Tier 1：《基本信息》说明书全量相关章节语义抽取（带引用锚定）
@register_tool(
    "llm_extract_basic_info",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="02_semantic",
    description="Tier 1：将《施工图设计说明书》解析文本块提交 Text LLM 语义填表《基本信息》，强制原文引用锚定与物理值域校验",
)
def llm_extract_basic_info(
    *,
    workspace: Optional[TiziWorkspace] = None,
    pages: list[dict[str, Any]],
    rel_path: str = "",
    gateway: Optional[VlmGateway] = None,
    cache_dir: Optional[str] = None,
) -> ToolResult[dict[str, Any]]:
    if gateway is None or not gateway.text_configured:
        return ToolResult(ok=False, code=ErrorCode.VLM_UNAVAILABLE, summary="Text LLM 未配置，回退正则抽取基本信息", recoverable=True)
    if not pages:
        return ToolResult(ok=False, code=ErrorCode.INVALID_INPUT, summary="说明书页数据为空", recoverable=True)

    # 筛选含技术特性/工程概况/运距/地形/气象的关键页，控制上下文在合理窗口内（≤14000字符）
    key_kws = ("线路名称", "主要技术特性", "电压等级", "回路", "导线型号", "地线型号", "线路长度", "亘长", "地形", "运距", "覆冰", "海拔", "工程概况")
    selected_idx: list[int] = []
    for pg in pages:
        txt = pg.get("text") or ""
        score = sum(1 for k in key_kws if k in txt)
        if score >= 2:
            selected_idx.append(int(pg["page"]))
    if not selected_idx:
        selected_idx = list(range(min(len(pages), 12)))
    else:
        # 扩展相邻页防跨页截断
        expanded = set(selected_idx)
        for pi in list(selected_idx):
            if pi + 1 < len(pages):
                expanded.add(pi + 1)
        selected_idx = sorted(expanded)[:16]

    chunk_map: dict[str, tuple[int, str]] = {}
    blocks = []
    total_chars = 0
    for pi in selected_idx:
        txt = str(pages[pi].get("text") or "").strip()
        if not txt:
            continue
        cid = f"P{pi + 1}"
        snippet = txt[:2400]
        if total_chars + len(snippet) > 15000:
            break
        chunk_map[cid] = (pi, txt)
        blocks.append(f"=== chunk_id: {cid} ===\n{snippet}")
        total_chars += len(snippet)

    if not blocks:
        return ToolResult(ok=False, code=ErrorCode.INVALID_INPUT, summary="说明书无有效文字层内容", recoverable=True)

    full_source_text = "\n".join(v[1] for v in chunk_map.values())
    sys_p, user_tmpl = load_prompt("llm_basic_info_v1")
    user_p = user_tmpl.format(chunks_text="\n\n".join(blocks))

    try:
        raw, usage = gateway.call_text_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            prompt_version="llm_basic_info_v1",
            max_tokens=3072,
            cache_dir=cache_dir,
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(ok=False, code=ErrorCode.INTERNAL_ERROR, summary=f"基本信息 LLM 抽取失败：{exc}", recoverable=True)

    verified_segments = []
    rejected_quotes = 0
    for idx, seg in enumerate(raw.get("segments") or [], 1):
        if not isinstance(seg, dict):
            continue
        cid = str(seg.get("chunk_id") or "").strip().upper()
        c_pages = [chunk_map[cid][0]] if cid in chunk_map else selected_idx
        c_text = chunk_map[cid][1] if cid in chunk_map else full_source_text
        quotes = seg.get("quotes") if isinstance(seg.get("quotes"), dict) else {}

        def _ground_field(q_key: str, val: Any, field_name: str = "") -> tuple[Any, bool, str, int, Optional[list[float]]]:
            nonlocal rejected_quotes
            q = str(quotes.get(q_key) or "").strip()
            default_pg = c_pages[0] + 1 if c_pages else 1
            if val in (None, ""):
                return None, False, q, default_pg, None
            if field_name:
                ok_r, _ = verify_physical_range(field_name, val)
                if not ok_r:
                    rejected_quotes += 1
                    return None, False, q, default_pg, None
            grounded = bool(q) and (verify_quote_in_text(q, c_text) or verify_quote_in_text(q, full_source_text))
            if not grounded:
                # ERR-5.5：引文为空或核验失败时强制丢弃幻觉值置 None，绝不允许未锚定编造值溜进下游
                rejected_quotes += 1
                return None, False, q, default_pg, None
            pg_no, bbox = locate_quote_bbox(pages, c_pages, raw_quote=q, fallback_keywords=(str(val),))
            return val, True, q, pg_no, bbox

        kv_raw = str(seg.get("voltage_kv") or "").strip()
        if kv_raw in _VALID_VOLTAGES:
            kv = kv_raw
        else:
            m_kv = re.search(r"(1000|750|500|330|220|110|66|35)", kv_raw)
            kv = f"{m_kv.group(1)}kV" if m_kv else None

        circ_raw = str(seg.get("circuit") or "").strip()
        circuit_note = ""
        if circ_raw in _VALID_CIRCUITS:
            circuit = circ_raw
        elif "单双回" in circ_raw or "单、双回" in circ_raw or ("单回" in circ_raw and "双回" in circ_raw) or "混架" in circ_raw:
            circuit = None
            circuit_note = f"原文为混架「{circ_raw}」，请按同塔双回段与单回段拆分或人工选定母版回路类型"
        elif circ_raw == "双回路" or ("双回" in circ_raw and "单" not in circ_raw):
            circuit = "同时架设双回路"
        elif "单回" in circ_raw and "双" not in circ_raw:
            circuit = "单回路"
        else:
            circuit = None

        len_v = _safe_float(seg.get("length_val"))
        len_u = str(seg.get("length_unit") or "km").strip().lower()
        if len_v is not None and len_u in ("m", "米") and len_v > 100:
            len_v = round(len_v / 1000.0, 3)
        len_v, len_g, len_q, len_pg, len_bbox = _ground_field("length", len_v, "线路亘长（km）")

        hum_v = _safe_float(seg.get("human_dist_val"))
        hum_u = str(seg.get("human_dist_unit") or "km").strip().lower()
        if hum_v is not None and hum_u in ("m", "米"):
            hum_v = round(hum_v / 1000.0, 3)
        hum_v, hum_g, hum_q, hum_pg, hum_bbox = _ground_field("human_dist", hum_v, "人力运距（km）")

        car_raw_v = _safe_float(seg.get("car_dist_val"))
        car_u = str(seg.get("car_dist_unit") or "km").strip().lower()
        car_conflict = None
        car_require_explicit = False
        car_warning = ""
        car_v = car_raw_v
        if car_raw_v is not None and car_u in ("m", "米") and car_raw_v >= 5:
            car_v = round(car_raw_v / 1000.0, 3)
            car_require_explicit = True
            if hum_v is not None and car_v < hum_v:
                car_warning = f"疑似单位笔误：{car_v:g}km 低于人力运距（{hum_v:g}km），请人工裁决"
            elif car_v < 0.2:
                car_warning = f"疑似单位笔误：{car_v:g}km 低于常见汽车运距阈值（0.2km），请人工裁决"
            else:
                car_warning = f"检测到说明书运距单位疑似笔误（原文为 {car_raw_v:g}m），请人工裁决"
            car_conflict = [
                {"label": f"疑似笔误改按公里 ({car_raw_v:g}km) [推荐]", "value": float(car_raw_v)},
                {"label": f"按原文单位换算 ({car_raw_v:g}m → {car_v:g}km)", "value": car_v},
            ]
        car_v, car_g, car_q, car_pg, car_bbox = _ground_field("car_dist", car_v, "汽车运距（km）")
        if car_v is None:
            car_conflict = None
            car_require_explicit = False
            car_warning = ""
        elif car_conflict is None and ((hum_v is not None and car_v < hum_v) or car_v < 0.2):
            car_require_explicit = True
            if hum_v is not None and car_v < hum_v:
                car_warning = f"疑似单位笔误：{car_v:g}km 低于人力运距（{hum_v:g}km），请人工裁决"
            else:
                car_warning = f"疑似单位笔误：{car_v:g}km 低于常见汽车运距阈值（0.2km），请人工裁决"
            cand_km = round(car_v * 1000.0, 3) if (car_v < 0.2 and round(car_v * 1000.0, 3) >= 1.0) else None
            car_conflict = []
            if cand_km is not None:
                car_conflict.append({"label": f"疑似笔误改按公里 ({cand_km:g}km) [推荐]", "value": cand_km})
            car_conflict.append({"label": f"保留当前换算值 ({car_v:g}km)", "value": car_v})

        ice_v, ice_g, ice_q, ice_pg, ice_bbox = _ground_field("ice", _safe_float(seg.get("ice_mm")), "冰区（mm）")
        wind_raw = _safe_float(seg.get("wind_ms") if seg.get("wind_ms") is not None else seg.get("design_wind_ms"))
        wind_v, wind_g, wind_q, wind_pg, wind_bbox = _ground_field("wind", wind_raw)
        if wind_v is None and wind_raw is not None:
            # 兼容旧版 prompt 将风速引用放在 quotes.ice 中
            wind_v, wind_g, wind_q, wind_pg, wind_bbox = _ground_field("ice", wind_raw)
        alt_v, alt_g, alt_q, alt_pg, alt_bbox = _ground_field("altitude", _safe_float(seg.get("avg_altitude_m")), "平均海拔高程（m）")
        cond_v, cond_g, cond_q, cond_pg, cond_bbox = _ground_field("conductor", seg.get("conductor"))
        gw1_v, gw1_g, gw_q, gw_pg, gw_bbox = _ground_field("gw", seg.get("gw1"))
        gw2_raw = str(seg.get("gw2") or "").strip()
        gw2_g = bool(gw2_raw) and (gw2_raw.upper() in c_text.upper() or gw2_raw.upper() in full_source_text.upper() or gw1_g)
        gw2_v = gw2_raw if gw2_g else None
        if gw2_raw and not gw2_g:
            rejected_quotes += 1
        head_q = str(quotes.get("head") or seg.get("segment_title") or "")
        head_pg, head_bbox = locate_quote_bbox(pages, c_pages, raw_quote=head_q, fallback_keywords=tuple(x for x in (kv, circuit) if x))

        # 地形比例严格校验：合法键 + 总和 <= 100.5 + 必须有原文地形引用锚定（ERR-5.5）
        terrain_clean: dict[str, float] = {}
        ter_q = str(quotes.get("terrain") or "").strip()
        ter_grounded = bool(ter_q) and (verify_quote_in_text(ter_q, c_text) or verify_quote_in_text(ter_q, full_source_text))
        raw_ter = seg.get("terrain") if isinstance(seg.get("terrain"), dict) else {}
        if ter_grounded:
            for tk, tv in raw_ter.items():
                fv = _safe_float(tv)
                if tk in _VALID_TERRAIN_KEYS and fv is not None and 0 <= fv <= 100:
                    terrain_clean[tk] = fv
            if sum(terrain_clean.values()) > 100.5:
                terrain_clean = {}
        elif raw_ter:
            rejected_quotes += 1
        ter_pg, ter_bbox = locate_quote_bbox(pages, c_pages, raw_quote=ter_q, fallback_keywords=("地形", "丘陵", "山地"))

        seg_title = re.sub(r"\s+", "", str(seg.get("segment_title") or "")).strip()
        is_pi = bool(seg.get("is_pi_tap")) or ("π" in seg_title or "Π" in seg_title)
        is_dbl_seg = bool(circuit and "双回" in circuit)
        suffix = f"{kv or ''}{'双回' if is_dbl_seg else ''}{'π接段' if is_pi else '主干段'}"
        seg_name = f"线路段{idx}（{suffix}）"

        raw_ice_zones = seg.get("ice_zones")
        ice_zones_clean: list[float] = []
        if isinstance(raw_ice_zones, list):
            for iz in raw_ice_zones:
                fz = _safe_float(iz)
                if fz is not None and fz not in ice_zones_clean:
                    ice_zones_clean.append(fz)
        if not ice_zones_clean and ice_v is not None:
            ice_zones_clean = [ice_v]

        verified_segments.append({
            "seg_name": seg_name,
            "segment_title": seg_title,
            "line_title": seg_title or None,
            "sub_project_idx": idx,
            "project_id": f"proj_{idx}",
            "kv": kv,
            "circuit": circuit,
            "raw_circuit": circ_raw,
            "circuit_note": circuit_note,
            "conductor": str(cond_v).strip() if cond_v else None,
            "gw1": str(gw1_v).strip() if gw1_v else None,
            "gw2": str(gw2_v).strip() if gw2_v else None,
            "length_km": len_v,
            "human_km": hum_v,
            "car_km": car_v,
            "car_conflict": car_conflict,
            "car_require_explicit": car_require_explicit,
            "car_warning": car_warning,
            "terrain": terrain_clean,
            "avg_alt": alt_v,
            "ice_mm": ice_v,
            "ice_zones": ice_zones_clean,
            "wind_ms": wind_v,
            "self_conf": max(0.0, min(1.0, float(seg.get("self_conf") or 0.85))),
            "grounded": {
                "length": len_g, "human": hum_g, "car": car_g,
                "cond": cond_g, "gw": gw1_g, "ice": ice_g, "wind": wind_g, "alt": alt_g, "terrain": ter_grounded,
            },
            "evidence_locs": {
                "head": {"page": head_pg, "bbox": head_bbox, "quote": head_q[:120]},
                "length": {"page": len_pg, "bbox": len_bbox, "quote": len_q[:120]},
                "cond": {"page": cond_pg, "bbox": cond_bbox, "quote": cond_q[:120]},
                "gw": {"page": gw_pg, "bbox": gw_bbox, "quote": gw_q[:120]},
                "human": {"page": hum_pg, "bbox": hum_bbox, "quote": hum_q[:120]},
                "car": {"page": car_pg, "bbox": car_bbox, "quote": car_q[:120]},
                "ice": {"page": ice_pg, "bbox": ice_bbox, "quote": ice_q[:120]},
                "wind": {"page": wind_pg, "bbox": wind_bbox, "quote": wind_q[:120]},
                "alt": {"page": alt_pg, "bbox": alt_bbox, "quote": alt_q[:120]},
                "terrain": {"page": ter_pg, "bbox": ter_bbox, "quote": ter_q[:120]},
            },
        })

    out = {
        "project_name": raw.get("project_name") or None,
        "segments": verified_segments,
        "ungrounded_fields": rejected_quotes,
        "rel_path": rel_path,
        "usage": usage,
    }
    uri = workspace.write_json("02_semantic/basic_info_llm.json", out) if workspace is not None else None
    return ToolResult(
        ok=bool(verified_segments),
        code=ErrorCode.OK if verified_segments else ErrorCode.EMPTY_RESULT,
        data=out,
        artifact_uri=uri,
        summary=f"Tier 1 LLM 语义抽取《基本信息》{len(verified_segments)} 个线路段（未锚定字段 {rejected_quotes}）",
        meta={"token_usage": usage},
    )


# ----------------------------------------------------------------------
# 3. Tier 1：《勘测信息一览表》地质描述批量语义归一
@register_tool(
    "llm_normalize_survey_soils",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="02_semantic",
    description="Tier 1：将复杂岩土工程描述批量提交 Text LLM 归一到正式模板 10 项标准土质与地类字典",
)
def llm_normalize_survey_soils(
    *,
    workspace: Optional[TiziWorkspace] = None,
    descriptions: list[str],
    gateway: Optional[VlmGateway] = None,
    cache_dir: Optional[str] = None,
    no_blast_constraint: str = "",
) -> ToolResult[dict[str, Any]]:
    if gateway is None or not gateway.text_configured:
        return ToolResult(ok=False, code=ErrorCode.VLM_UNAVAILABLE, summary="Text LLM 未配置，使用本地土质正则", recoverable=True)
    uniq = []
    seen = set()
    for d in descriptions or []:
        s = str(d or "").strip()
        if s and s not in seen:
            seen.add(s)
            uniq.append(s)
    if not uniq:
        return ToolResult(ok=True, code=ErrorCode.OK, data={"mappings": {}}, summary="无待归一岩土描述")

    # 分批每批最多 30 条，避免超长输出截断
    sys_p, user_tmpl = load_prompt("llm_survey_soil_v1")
    nb_note = str(no_blast_constraint or "").strip()
    result_map: dict[str, dict[str, Any]] = {}
    total_tokens = 0
    for i in range(0, len(uniq), 30):
        batch = uniq[i : i + 30]
        user_p = user_tmpl.format(descriptions_json=json.dumps(batch, ensure_ascii=False, indent=2))
        if nb_note:
            user_p = (
                f"【工程强制施工约束】{nb_note}——凡属岩石层一律不得归类为「岩石(爆破)」，"
                f"必须归类为「岩石(人凿)」并在 reasoning 中说明依据。\n\n{user_p}"
            )
        try:
            raw, usage = gateway.call_text_json(
                system_prompt=sys_p,
                user_prompt=user_p,
                prompt_version="llm_survey_soil_v1",
                max_tokens=4096,
                cache_dir=cache_dir,
            )
            total_tokens += int((usage or {}).get("total_tokens") or 0)
        except Exception:  # noqa: BLE001
            continue
        for m in (raw.get("mappings") or []):
            if not isinstance(m, dict):
                continue
            rk = str(m.get("raw") or "").strip()
            std_soil = m.get("std_soil")
            if std_soil not in _VALID_SOILS:
                std_soil = None
            reasoning_txt = str(m.get("reasoning") or "")[:100]
            if nb_note and std_soil == "岩石(爆破)":
                std_soil = "岩石(人凿)"
                reasoning_txt = f"依据{nb_note}禁爆约束覆写为岩石(人凿)；{reasoning_txt}"[:120]
            land = m.get("land_kind")
            if land not in _VALID_LANDS:
                land = None
            if rk and (std_soil or land):
                result_map[rk] = {
                    "std_soil": std_soil,
                    "land_kind": land,
                    "reasoning": reasoning_txt,
                    "self_conf": max(0.0, min(1.0, float(m.get("self_conf") or 0.85))),
                }

    out = {"mappings": result_map, "input_count": len(uniq), "mapped_count": len(result_map), "total_tokens": total_tokens}
    uri = workspace.write_json("02_semantic/survey_soil_llm.json", out) if workspace is not None else None
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data=out,
        artifact_uri=uri,
        summary=f"Tier 1 LLM 归一岩土描述 {len(result_map)}/{len(uniq)} 条",
    )


# ----------------------------------------------------------------------
# 4. Tier 1：《敏感因素专章》交叉跨越语义抽取
@register_tool(
    "llm_extract_crossings",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="02_semantic",
    description="Tier 1：将《敏感因素专章》交叉跨越正文提交 Text LLM 语义识别障碍物、工法与杆塔归属（强制引用锚定）",
)
def llm_extract_crossings(
    *,
    workspace: Optional[TiziWorkspace] = None,
    pages: list[dict[str, Any]],
    rel_path: str = "",
    gateway: Optional[VlmGateway] = None,
    cache_dir: Optional[str] = None,
) -> ToolResult[dict[str, Any]]:
    if gateway is None or not gateway.text_configured:
        return ToolResult(ok=False, code=ErrorCode.VLM_UNAVAILABLE, summary="Text LLM 未配置，使用本地跨越正则", recoverable=True)
    if not pages:
        return ToolResult(ok=False, code=ErrorCode.INVALID_INPUT, summary="跨越文档页为空", recoverable=True)

    chunk_map: dict[str, tuple[int, str]] = {}
    blocks = []
    total_chars = 0
    in_sec = False
    for pg in pages:
        txt = str(pg.get("text") or "").strip()
        if not txt:
            continue
        if "交叉跨越" in txt or "重要跨越" in txt:
            in_sec = True
        if not in_sec:
            continue
        pi = int(pg["page"])
        cid = f"P{pi + 1}"
        snippet = txt[:2400]
        if total_chars + len(snippet) > 14000:
            break
        chunk_map[cid] = (pi, txt)
        blocks.append(f"=== chunk_id: {cid} ===\n{snippet}")
        total_chars += len(snippet)

    if not blocks:
        return ToolResult(ok=False, code=ErrorCode.EMPTY_RESULT, summary="未定位到交叉跨越正文页", recoverable=True)

    full_txt = "\n".join(v[1] for v in chunk_map.values())
    sys_p, user_tmpl = load_prompt("llm_crossing_v1")
    user_p = user_tmpl.format(chunks_text="\n\n".join(blocks))

    try:
        raw, usage = gateway.call_text_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            prompt_version="llm_crossing_v1",
            max_tokens=8192,
            cache_dir=cache_dir,
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(ok=False, code=ErrorCode.INTERNAL_ERROR, summary=f"交叉跨越 LLM 抽取失败：{exc}", recoverable=True)

    items = []
    for c in (raw.get("crossings") or []):
        if not isinstance(c, dict):
            continue
        tid = str(c.get("tower_id") or "").strip().upper()
        obs = str(c.get("obstacle") or "").strip()
        meth = str(c.get("method") or "脚手架普通跨越").strip()
        quote = str(c.get("raw_quote") or "").strip()
        cid = str(c.get("chunk_id") or "").strip().upper()
        if not tid or obs not in _VALID_OBSTACLES:
            continue
        if meth not in _VALID_METHODS:
            meth = "脚手架普通跨越"
        c_pages = [chunk_map[cid][0]] if cid in chunk_map else [v[0] for v in chunk_map.values()]
        c_src = chunk_map[cid][1] if cid in chunk_map else full_txt
        grounded = bool(quote) and (verify_quote_in_text(quote, c_src) or verify_quote_in_text(quote, full_txt))
        if not grounded:
            continue  # ERR-5.5：引文为空或未在原文核验通过时一律丢弃，严防幻觉编造跨越条目
        pg_no, bbox = locate_quote_bbox(pages, c_pages, raw_quote=quote, fallback_keywords=(tid, obs[:4]))
        items.append({
            "span": str(c.get("span") or tid),
            "tower_id": tid,
            "obstacle": obs,
            "voltage": str(c.get("voltage") or "") if obs == "高压电力线" else "",
            "circuit": str(c.get("circuit") or "") if obs == "高压电力线" else "",
            "method": meth,
            "page": pg_no,
            "bbox": bbox,
            "raw_quote": quote[:120],
            "grounded": grounded,
            "self_conf": max(0.0, min(1.0, float(c.get("self_conf") or 0.85))),
        })

    out = {"crossings": items, "rel_path": rel_path, "usage": usage}
    uri = workspace.write_json("02_semantic/crossing_llm.json", out) if workspace is not None else None
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data=out,
        artifact_uri=uri,
        summary=f"Tier 1 LLM 语义提取有效交叉跨越 {len(items)} 条",
        meta={"token_usage": usage},
    )


# ----------------------------------------------------------------------
# 5. Tier 2：《线路设备材料清册》去重物资与串型智能归类
@register_tool(
    "llm_classify_materials_and_strings",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="02_semantic",
    description="Tier 2：将材料清册去重物资词表与表注提交 Text LLM，产出结构 26 行路由、电气/光缆分流与串型分类字典（数值由程序无损搬运）",
)
def llm_classify_materials_and_strings(
    *,
    workspace: Optional[TiziWorkspace] = None,
    unique_items: list[dict[str, Any]],
    notes_excerpt: str = "",
    gateway: Optional[VlmGateway] = None,
    cache_dir: Optional[str] = None,
) -> ToolResult[dict[str, Any]]:
    if gateway is None or not gateway.text_configured:
        return ToolResult(ok=False, code=ErrorCode.VLM_UNAVAILABLE, summary="Text LLM 未配置，使用本地物资规则", recoverable=True)
    if not unique_items:
        return ToolResult(ok=True, code=ErrorCode.OK, data={"classifications": {}, "caliber_notes": []}, summary="无待归类物资")

    sys_p, user_tmpl = load_prompt("llm_material_classify_v1")
    cls_map: dict[str, dict[str, Any]] = {}
    caliber_notes: list[str] = []
    total_tokens = 0

    # 分批每批最多 25 条去重物资；多批采用受限并发（max_workers=4，受 gateway 限流保护）将 61s 压降至 <20s（提升 4）
    from concurrent.futures import ThreadPoolExecutor

    batches = [unique_items[i : i + 25] for i in range(0, len(unique_items), 25)]
    notes_txt = (notes_excerpt or "无特殊表注")[:1200]

    def _call_one_batch(batch: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        user_p = user_tmpl.format(
            notes_excerpt=notes_txt,
            items_json=json.dumps(batch, ensure_ascii=False),
        )
        try:
            return gateway.call_text_json(
                system_prompt=sys_p,
                user_prompt=user_p,
                prompt_version="llm_material_classify_v1",
                max_tokens=8192,
                cache_dir=cache_dir,
            )
        except Exception:  # noqa: BLE001
            return {}, {}

    batch_results: list[tuple[dict[str, Any], dict[str, Any]]] = []
    if len(batches) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(batches))) as pool:
            batch_results = list(pool.map(_call_one_batch, batches))
    else:
        batch_results = [_call_one_batch(b) for b in batches]

    for raw, usage in batch_results:
        if not isinstance(raw, dict):
            continue
        total_tokens += int((usage or {}).get("total_tokens") or 0)
        for n in (raw.get("caliber_notes") or []):
            sn = str(n or "").strip()
            if sn and sn not in caliber_notes:
                caliber_notes.append(sn)

        for c in (raw.get("classifications") or []):
            if not isinstance(c, dict):
                continue
            ik = str(c.get("item_key") or "").strip()
            if not ik:
                continue
            ts = str(c.get("target_sheet") or "").strip()
            if ts not in ("structural", "electrical", "optical", "exclude"):
                ts = ""
            sr = c.get("struct_row_no")
            try:
                sr = int(sr) if sr is not None else None
            except (TypeError, ValueError):
                sr = None
            if sr not in _VALID_STRUCT_ROWS:
                sr = None
            srole = str(c.get("string_role") or "none").strip()
            if srole not in ("susp", "tens", "jump", "damp", "none"):
                srole = "none"
            stype = str(c.get("string_type") or "").strip()
            if stype not in _VALID_STRING_TYPES:
                stype = ""
            dkind = str(c.get("damper_kind") or "").strip()
            if dkind not in _VALID_DAMPER_KINDS:
                dkind = ""
            cls_map[ik] = {
                "target_sheet": ts,
                "struct_row_no": sr,
                "string_role": srole,
                "string_type": stype,
                "damper_kind": dkind,
                "exclude_reason": str(c.get("exclude_reason") or "")[:80],
                "self_conf": max(0.0, min(1.0, float(c.get("self_conf") or 0.88))),
            }

    out = {
        "classifications": cls_map,
        "caliber_notes": caliber_notes,
        "input_count": len(unique_items),
        "classified_count": len(cls_map),
        "total_tokens": total_tokens,
    }
    uri = workspace.write_json("02_semantic/material_classify_llm.json", out) if workspace is not None else None
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data=out,
        artifact_uri=uri,
        summary=f"Tier 2 LLM 归类去重物资 {len(cls_map)}/{len(unique_items)} 条",
    )


# ----------------------------------------------------------------------
# 6. Tier 3（N3-F）：异形/低置信度表页全页分块 LLM 逐页提取
@register_tool(
    "llm_extract_irregular_page",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="02_semantic",
    description="Tier 3（N3-F）：对无框线/自检失败/低置信度异形表页执行全页文本块 LLM 逐页提取，含 2 行滚动上下文与行数对齐校验",
)
def llm_extract_irregular_page(
    *,
    workspace: Optional[TiziWorkspace] = None,
    target_sheet: str,
    target_fields: list[str],
    page_no: int,
    page_rows: list[dict[str, Any]],
    prev_context: list[dict[str, Any]] | None = None,
    gateway: Optional[VlmGateway] = None,
    cache_dir: Optional[str] = None,
) -> ToolResult[dict[str, Any]]:
    if gateway is None or not gateway.text_configured:
        return ToolResult(ok=False, code=ErrorCode.VLM_UNAVAILABLE, summary="Text LLM 未配置，跳过异形页逐页提取", recoverable=True)
    if not page_rows:
        return ToolResult(ok=True, code=ErrorCode.OK, data={"records": [], "alignment": {"passed": True}}, summary="空页跳过")

    sys_p, user_tmpl = load_prompt("llm_irregular_page_v1")
    user_p = user_tmpl.format(
        target_sheet=target_sheet,
        target_fields=", ".join(target_fields),
        prev_context=json.dumps((prev_context or [])[-2:], ensure_ascii=False),
        page_rows_json=json.dumps(page_rows[:80], ensure_ascii=False, indent=2)[:12000],
    )
    try:
        raw, usage = gateway.call_text_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            prompt_version="llm_irregular_page_v1",
            max_tokens=4096,
            cache_dir=cache_dir,
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(ok=False, code=ErrorCode.INTERNAL_ERROR, summary=f"异形页 P{page_no} LLM 提取失败：{exc}", recoverable=True)

    valid_row_ids = {str(r.get("row_id") or "") for r in page_rows if r.get("row_id")}
    row_text_map = {str(r.get("row_id") or ""): " ".join(str(x) for x in (r.get("texts") or [])) for r in page_rows}
    allowed_fields = set(target_fields)

    records = []
    extracted_ids = []
    for rec in (raw.get("records") or []):
        if not isinstance(rec, dict):
            continue
        rid = str(rec.get("row_id") or "").strip()
        if rid not in valid_row_ids:
            continue  # 严格拦截凭空编造的 row_id
        fields = {}
        for k, v in (rec.get("fields") or {}).items():
            if k in allowed_fields and v not in (None, ""):
                ok_r, _ = verify_physical_range(k, _safe_float(v) if k in ("呼称高", "杆塔.全高（m）", "杆塔.全重(t)", "全重") else v)
                if ok_r:
                    fields[k] = v
        if not fields:
            continue
        quote = str(rec.get("raw_quote") or "").strip()
        row_src = row_text_map.get(rid, "")
        # ERR-5.5：严禁空 quote 自动 grounded=True 免检！必须提供非空引文且在原行文本核验通过
        grounded = bool(quote) and verify_quote_in_text(quote, row_src)
        if not grounded:
            continue
        extracted_ids.append(rid)
        records.append({
            "row_id": rid,
            "is_continuation": bool(rec.get("is_continuation", False)),
            "fields": fields,
            "raw_quote": quote[:120],
            "grounded": grounded,
            "self_conf": max(0.0, min(1.0, float(rec.get("self_conf") or 0.8))),
        })

    skipped_ids = [str(x) for x in (raw.get("skipped_row_ids") or []) if str(x) in valid_row_ids]
    alignment = check_row_alignment(sorted(valid_row_ids - set(skipped_ids)), extracted_ids)

    out = {
        "target_sheet": target_sheet,
        "page_no": int(page_no),
        "records": records,
        "skipped_row_ids": skipped_ids,
        "alignment": alignment,
        "usage": usage,
    }
    uri = workspace.write_json(f"02_semantic/irregular_{target_sheet}_p{int(page_no)}.json", out) if workspace is not None else None
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data=out,
        artifact_uri=uri,
        summary=f"Tier 3 异形页 {target_sheet} P{page_no} 提取 {len(records)} 行（覆盖率 {alignment['coverage']:.0%}）",
        meta={"token_usage": usage},
    )


# ----------------------------------------------------------------------
# 7. N4-D：跨表对账异常的造价专家归因诊断
@register_tool(
    "llm_diagnose_discrepancies",
    SideEffectLevel.ARTIFACT_WRITE,
    artifact_subdir="06_constraints",
    description="N4-D：将 CHK-01~08 对账偏差与工程上下文提交 Text LLM，生成造价专家归因诊断卡与修订建议",
)
def llm_diagnose_discrepancies(
    *,
    workspace: Optional[TiziWorkspace] = None,
    checks: list[dict[str, Any]],
    context: dict[str, Any],
    round_index: int = 0,
    gateway: Optional[VlmGateway] = None,
    cache_dir: Optional[str] = None,
) -> ToolResult[dict[str, Any]]:
    if gateway is None or not gateway.text_configured:
        return ToolResult(ok=False, code=ErrorCode.VLM_UNAVAILABLE, summary="Text LLM 未配置，跳过 N4-D 归因诊断", recoverable=True)

    def _is_ok(c: dict[str, Any]) -> bool:
        if c.get("ok") is True:
            return True
        if c.get("ok") is False:
            return False
        return str(c.get("status") or "").lower() in ("ok", "pass", "skip")

    abnormal = [dict(c, code=c.get("code") or c.get("id")) for c in (checks or []) if not _is_ok(c)]
    if not abnormal:
        out = {"overall_summary": "全部跨表校验通过，无需异常归因诊断。", "diagnoses": [], "round_index": round_index}
        uri = workspace.write_json(f"06_constraints/diagnosis_round_{int(round_index)}.json", out) if workspace is not None else None
        return ToolResult(ok=True, code=ErrorCode.OK, data=out, artifact_uri=uri, summary="无异常校验项")

    sys_p, user_tmpl = load_prompt("llm_chk_diagnose_v1")
    from ..skills.loader import build_skill_context_for_prompt
    abnormal.sort(key=lambda c: not c.get("required_for_export"))
    context = dict(context or {})
    sk_ctx = context.pop("skill_context", None)
    if sk_ctx is None:
        codes = [str(c["code"]) for c in abnormal if c.get("code")]
        scope = context.get("scope") or {}
        sk_ctx = build_skill_context_for_prompt(" ".join(codes), chk_codes=codes, max_active_skills=4,
                                                region=scope.get("region", ""), design_stage=scope.get("design_stage", ""))
    sys_p = sys_p + "\n" + sk_ctx.get("prompt_block", "")
    sys_p += ("\n本批输入的实际检查结果优先于规程。不得生成导出或放行结论。仅解释本批提供的编号。"
              "每条诊断用 evidence_ids 数组列出实际引用的同编号 evidence_id，缺依据时返回空数组。")
    used_skills = sk_ctx.get("matched_skill_ids") or []

    def compact(record):
        result = {}
        for k, value in record.items():
            if len(json.dumps(value, ensure_ascii=False)) <= 1500:
                result[k] = value
            elif isinstance(value, list):
                result[k + "_count"] = len(value)
            else:
                result[k + "_omitted"] = True
        return result

    groups, batch = [], []
    for check in abnormal:
        item = compact(check)
        item["evidence_id"] = "check:" + str(check.get("code") or "")
        if batch and len(json.dumps(batch + [item], ensure_ascii=False)) > 5000:
            groups.append(batch)
            batch = []
        batch.append(item)
    groups.append(batch)
    diags, summaries, usage = [], [], {}
    evidence = context.pop("domain_rule_citations", []) + context.pop("weight_reviews", [])
    context = compact(context)

    def valid_text(value, codes):
        text = str(value or "")
        return (set(re.findall(r"CHK-\d+", text.upper())) <= codes
                and not re.search(r"放行|允许导出|可以导出|可(?:正式)?导出|准予导出|阻断导出|通过审核", text))

    for batch in groups:
        codes = {str(c["code"]) for c in batch if c.get("code")}
        facts = {**context, "evidence": []}
        for ref in evidence:
            if ref.get("status") == "skipped":
                continue
            if ref.get("code") in codes and len(json.dumps(facts, ensure_ascii=False)) + len(json.dumps(ref, ensure_ascii=False)) < 5000:
                facts["evidence"].append(ref)
        known = {ref["evidence_id"]: ref["code"] for ref in batch + facts["evidence"] if ref.get("evidence_id")}
        user_p = user_tmpl.format(checks_json=json.dumps(batch, ensure_ascii=False),
                                  context_json=json.dumps(facts, ensure_ascii=False))
        try:
            raw, tokens = gateway.call_text_json(
                system_prompt=sys_p, user_prompt=user_p, prompt_version="llm_chk_diagnose_v1",
                max_tokens=2048, cache_dir=cache_dir,
            )
            for key, count in (tokens or {}).items():
                if isinstance(count, (float, int)):
                    usage[key] = usage.get(key, 0) + count
        except Exception as exc:
            return ToolResult(ok=False, code=ErrorCode.INTERNAL_ERROR, summary=f"N4-D 对账归因诊断失败：{exc}", recoverable=True)
        if not isinstance(raw, dict):
            continue
        accepted = 0
        for d in raw.get("diagnoses") or []:
            if not isinstance(d, dict) or str(d.get("chk_code")) not in codes:
                continue
            code = d["chk_code"]
            refs = d.get("evidence_ids", [d["evidence_id"]] if "evidence_id" in d else [])
            if not isinstance(refs, list) or any(not isinstance(ref, str) or known.get(ref) != code for ref in refs):
                continue
            if any(old["chk_code"] == code for old in diags):
                continue
            if not all(valid_text(d.get(k), codes) for k in ("root_cause", "suggested_action", "category")):
                continue
            diags.append({
                "chk_code": code, "evidence_ids": list(dict.fromkeys(refs)),
                "source_check": "check:" + code, "reference_only": True,
                "category": str(d.get("category") or "统计口径差异"),
                "root_cause": str(d.get("root_cause") or "")[:300],
                "suggested_action": str(d.get("suggested_action") or "")[:300],
                "priority": d.get("priority") if d.get("priority") in ("low", "medium", "high") else "medium",
            })
            accepted += 1
        if accepted and accepted == len(raw.get("diagnoses") or []) and valid_text(raw.get("overall_summary"), codes):
            summaries.append(str(raw.get("overall_summary") or "")[:300])
    out = {
        "round_index": int(round_index), "overall_summary": "。".join(filter(None, summaries)),
        "uncited_count": sum(not d["evidence_ids"] for d in diags),
        "missing_checks": sorted({c["code"] for c in abnormal if c.get("code")} - {d["chk_code"] for d in diags}),
        "diagnoses": diags, "used_skills": used_skills, "usage": usage, "batches": len(groups),
        "skill_context": {k: v for k, v in sk_ctx.items() if k != "prompt_block"},
    }
    uri = workspace.write_json(f"06_constraints/diagnosis_round_{int(round_index)}.json", out) if workspace is not None else None
    return ToolResult(
        ok=True,
        code=ErrorCode.OK,
        data=out,
        artifact_uri=uri,
        summary=f"N4-D 生成 {len(diags)} 条专家归因诊断",
        meta={"token_usage": usage},
    )
