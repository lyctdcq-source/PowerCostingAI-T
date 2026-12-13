# -*- coding: utf-8 -*-
"""N3-V: visual_first_extract — 对 T0 扫描页或纯图片型核心表执行 Visual-First 首轮抽取。"""
from __future__ import annotations

import os
import time
from typing import Any

from ..ocr_structured import VisualPageEvidence
from ..harness.runtime import safe_stream_emit
from ..harness.store import save_store_to_workspace
from ..prompts import load_prompt
from ..schemas.state import GraphState
from ..store import SHEET_SCHEMAS
from ..tools.pdf_render import render_table_strips
from . import NodeContext
from .n6_visual_revisit import _can_fill, _visual_cell


_SHEET_PRIMARY_KEYS = {
    "基本信息": "线路段名称",
    "杆塔明细表": "杆塔号",
    "基础明细表": "杆塔号",
    "基础库": "基础型号",
    "串型汇总表": "线路段名称",
    "勘测信息一览表": "杆塔号",
    "结构设备材料表": "材料名称",
    "电气设备材料表": "材料名称",
    "光缆设备材料表": "材料名称",
}


def _infer_scan_target_sheet(name: str, rel: str) -> str:
    """ERR-1.5：按文件名明确语义路由扫描表格目标 Sheet，未知非表扫描件（如批复/路径图）返回空跳过。"""
    txt = f"{name} {rel}"
    if any(ex in txt for ex in ("批复", "协议", "路径图", "平断面", "执照", "资质")):
        return ""
    if any(k in txt for k in ("勘察", "岩土", "地质", "土质")):
        return "勘测信息一览表"
    if any(k in txt for k in ("基础库", "基础表")):
        if SHEET_SCHEMAS.get("基础库", {}).get("manual_template_only"):
            return ""
        return "基础库"
    if "基础明细" in txt:
        return "基础明细表"
    if any(k in txt for k in ("杆塔", "塔位", "塔型", "配置")):
        return "杆塔明细表"
    return ""


def make_n3v_extract_vis(ctx: NodeContext):
    def n3v_visual_first_extract(state: GraphState) -> dict[str, Any]:
        t0 = time.perf_counter()
        if ctx.gateway is None or not ctx.gateway.configured:
            return {"current_node": "n3v_extract_vis", "metrics": {"n3v_ms": 0, "n3v_skipped": True}}

        catalog = ctx.workspace.read_json(state.get("catalog_uri") or "01_catalog/catalog.json", default={}) or {}
        folder = state.get("folder") or ctx.folder
        scan_docs = [
            f for f in (catalog.get("files") or [])
            if (
                f.get("kind") == "scan"
                or str(f.get("carrier") or "").upper() in ("T0", "T2+T0")
                or int(f.get("scan_pages") or 0) > 0
            )
            # 电气部分杆塔明细表已由专用离线版面 OCR 提取器全页解析，无需重复消耗 VLM 配额
            and not ("电气" in str(f.get("name") or "") and "杆塔明细" in str(f.get("name") or ""))
        ]
        if not scan_docs:
            elapsed = int((time.perf_counter() - t0) * 1000)
            safe_stream_emit({"kind": "node_done", "node": "n3v_extract_vis", "elapsed_ms": elapsed, "summary": "无 T0 扫描件，视觉通道待命"})
            return {"current_node": "n3v_extract_vis", "metrics": {"n3v_ms": elapsed, "n3v_scan_docs": 0}}

        safe_stream_emit({"kind": "node_start", "node": "n3v_extract_vis", "title": f"T0 扫描件视觉首轮抽取（{len(scan_docs)} 份）"})
        ctx.emit("node_start", node="n3v_extract_vis", title=f"T0 扫描件视觉首轮抽取（{len(scan_docs)} 份）")

        store = ctx.ensure_store()
        crops_used = int(state.get("vlm_crops_used") or 0)
        max_crops = int(state.get("max_vlm_crops", 24))
        budget_left = max(0, max_crops - crops_used)
        max_scan_crops = min(budget_left, 6)

        sys_prompt, user_tmpl = load_prompt("vlm_scan_table_v1")
        extracted_rows_cnt = 0
        crops_done = recrops = 0
        counts = dict(matched=0, conflict=0, vlm_only=0, skipped=0)
        patched_sheets: set[str] = set()

        for sdoc in scan_docs:
            if crops_done >= max_scan_crops:
                break
            rel = str(sdoc.get("rel") or sdoc.get("name") or "")
            pdf_path = str(sdoc.get("path") or os.path.join(folder, rel))
            if not pdf_path or not os.path.isfile(pdf_path):
                continue
            target_sheet = _infer_scan_target_sheet(str(sdoc.get("name") or ""), rel)
            if target_sheet not in SHEET_SCHEMAS:
                continue
            if (
                SHEET_SCHEMAS[target_sheet].get("manual_template_only")
                and len((store.get_sheet(target_sheet) or {}).get("rows") or []) == 0
            ):
                continue
            cands = [c["key"] for c in SHEET_SCHEMAS[target_sheet]["columns"] if not c["is_default"]][:12]
            scan_indices = sdoc.get("scan_page_indices")
            if isinstance(scan_indices, list) and scan_indices:
                page_indices = [int(x) for x in scan_indices]
            else:
                page_indices = list(range(int(sdoc.get("pages") or 1)))

            for p_idx in page_indices:
                if crops_done >= max_scan_crops:
                    break
                # 提升 3：大幅面扫描页改用「表头 + 15 行高清分带滑窗」（>=220 DPI）切片，防止整页压缩失真
                strip_list = render_table_strips(
                    pdf_path, p_idx,
                    rows_per_strip=15, target_dpi=220,
                    workspace=ctx.workspace, doc_id=f"scan_{target_sheet}",
                    max_strips=max(1, max_scan_crops - crops_done),
                )
                if not strip_list:
                    crop_res = ctx.registry.invoke(
                        "pdf_crop_render",
                        workspace=ctx.workspace,
                        pdf_path=pdf_path,
                        doc_id=f"scan_{target_sheet}",
                        page=p_idx,
                        bbox=None,
                        dpi=220,
                    )
                    if not crop_res.ok or not crop_res.data:
                        continue
                    strip_list = [crop_res.data]

                reader = VisualPageEvidence(pdf_path, p_idx, ctx.cache_dir)
                scheduled = set()

                for strip in strip_list:
                    if crops_done >= max_scan_crops:
                        break
                    crops_done += 1
                    crop_abs = strip["abs_path"]
                    crop_uri = strip["png_uri"]
                    user_prompt = user_tmpl.format(
                        doc_id=rel or os.path.basename(pdf_path),
                        page_no=p_idx + 1,
                        target_sheet=target_sheet,
                        candidate_fields=", ".join(cands),
                    )
                    user_prompt += ("\n每行另附 units 字典（按字段给出原图单位，未知留空）和 field_bboxes 字典"
                                    "（各字段文字框在整张输入图中的归一化 [x0,y0,x1,y1]），并保留工程和线路段原文。")
                    try:
                        raw, usage = ctx.gateway.call_vision_json(
                            system_prompt=sys_prompt,
                            user_prompt=user_prompt,
                            image_paths=[crop_abs],
                            prompt_version="vlm_scan_table_v1",
                        )
                    except Exception:  # noqa: BLE001
                        continue

                    if ctx.tracer:
                        ctx.tracer.log_vlm(
                            entity_id=f"scan:{rel}:p{p_idx + 1}:s{strip.get('strip_index', 0) + 1}",
                            prompt_version="vlm_scan_table_v1",
                            crop_uri=crop_uri,
                            usage=usage,
                            proposals=len((raw or {}).get("rows") or []),
                            need_expand_crop=False,
                            expand_level=0,
                        )

                    raw_rows = (raw or {}).get("rows") or []
                    if not raw_rows:
                        continue

                    valid_cols = {c["key"] for c in SHEET_SCHEMAS[target_sheet]["columns"] if not c.get("formula_col")}
                    cur_sheet = store.get_sheet(target_sheet) or {}
                    existing_rows = list(cur_sheet.get("rows") or [])
                    pk_col = SHEET_SCHEMAS[target_sheet].get("primary_key") or _SHEET_PRIMARY_KEYS[target_sheet]
                    old_count = len(existing_rows)
                    patches = []
                    for rr in raw_rows:
                        if not isinstance(rr, dict) or not isinstance(rr.get("fields"), dict):
                            counts["skipped"] += 1
                            continue
                        fields = dict(rr["fields"])
                        values = {k: v.get("raw_value", v.get("value")) if isinstance(v, dict) else v
                                  for k, v in fields.items()}
                        ent_id = str(rr.get("entity_id") or values.get(pk_col) or "").strip().upper()
                        if (not ent_id or not str(rr.get("raw_quote") or "").strip()
                                or str(values.get(pk_col) or ent_id).strip().upper() != ent_id):
                            counts["skipped"] += len(fields)
                            continue
                        fields[pk_col] = ent_id
                        identity = {pk_col: ent_id}
                        for dim in ("单项工程名称", "线路段名称"):
                            if values.get(dim):
                                identity[dim] = str(values[dim]).strip().upper()
                        indexes = [i for i, row in enumerate(existing_rows)
                                   if all(str(row["out"].get(k) or "").strip().upper() == v for k, v in identity.items())]
                        if len(indexes) > 1:
                            counts["skipped"] += len(fields)
                            continue
                        if indexes:
                            r_idx = indexes[0]
                            row = existing_rows[r_idx]
                        else:
                            r_idx = len(existing_rows)
                            row = {"row_id": "|".join(identity.values()), "out": {}, "prov": {}}
                            existing_rows.append(row)
                        for key, raw_field in fields.items():
                            if key not in valid_cols or not _can_fill(row, key) or (r_idx, key) in scheduled:
                                counts["skipped"] += 1
                                continue
                            info = raw_field if isinstance(raw_field, dict) else {"raw_value": raw_field}
                            proposal = {
                                "raw_value": info.get("raw_value", info.get("value")),
                                "raw_unit": info.get("raw_unit") or info.get("unit") or (rr.get("units") or {}).get(key),
                                "bbox_in_crop": info.get("bbox_in_crop") or (rr.get("field_bboxes") or {}).get(key),
                                "raw_quote": info.get("raw_quote") or rr.get("raw_quote"),
                                "model_self_conf": rr.get("model_self_conf"),
                            }
                            if proposal["raw_value"] in (None, ""):
                                counts["skipped"] += 1
                                continue
                            value, pv = _visual_cell(reader, identity, key, proposal, strip, rel, p_idx)
                            counts[pv["consensus"]] += 1
                            scheduled.add((r_idx, key))
                            if r_idx >= old_count:
                                row["out"][key] = value
                                row["prov"][key] = pv
                                pv["actor"] = "vlm"
                            else:
                                patches.append({"sheet": target_sheet, "row_idx": r_idx, "col_key": key,
                                                "value": value, "prov": pv})

                    if len(existing_rows) > old_count:
                        files = list(dict.fromkeys([*(cur_sheet.get("source_files") or []), rel]))
                        store.set_sheet(target_sheet, existing_rows, source_files=files, meta=cur_sheet.get("meta"))
                        save_store_to_workspace(store, ctx.workspace)
                        extracted_rows_cnt += len(existing_rows) - old_count
                        patched_sheets.add(target_sheet)
                    if patches:
                        patch_res = ctx.registry.invoke(
                            "workbook_store_patch", workspace=ctx.workspace, tracer=ctx.tracer,
                            store=store, patches=patches, actor="vlm",
                        )
                        if patch_res.ok and (patch_res.data or {}).get("applied_count"):
                            patched_sheets.add(target_sheet)
                recrops += int(reader.attempted)

        elapsed = int((time.perf_counter() - t0) * 1000)
        if crops_done > 0:
            ctx.emit(
                "activity",
                category="guardrail",
                stage="workbook_tower_mat",
                title="扫描件视觉抽取与 <18px 双源互证护栏",
                target="reconcile_vlm_and_ocr",
                server="tizi/tools/vlm_reader.py",
                status="done",
                duration_ms=elapsed,
                summary=(f"已处理 {crops_done} 个裁片，新增 {extracted_rows_cnt} 行；"
                         f"实际比对 {counts['matched'] + counts['conflict']} 格，其中冲突 {counts['conflict']} 格，"
                         f"单源 {counts['vlm_only']} 格，跳过 {counts['skipped']} 项，OCR 重裁 {recrops} 次"),
                result=f"涉及表：{', '.join(sorted(patched_sheets)) or '无新增写入'}（均保留待 N7 复核）",
                source="tizi/nodes/n3v_extract_vis.py",
            )
        summary = f"扫描件视觉通道处理 {crops_done} 个裁片，新增 {extracted_rows_cnt} 行（待 N7 复核）"
        safe_stream_emit({"kind": "node_done", "node": "n3v_extract_vis", "elapsed_ms": elapsed, "summary": summary})
        ctx.emit("node_done", node="n3v_extract_vis", elapsed_ms=elapsed, summary=summary)
        out_dict: dict[str, Any] = {
            "current_node": "n3v_extract_vis",
            "vlm_crops_used": crops_used + crops_done,
            "metrics": {"n3v_ms": elapsed, "n3v_scan_docs": len(scan_docs), "n3v_counts": counts, "n3v_recrops": recrops, "n3v_rows": extracted_rows_cnt, "n3v_sheets": sorted(patched_sheets)},
        }
        if patched_sheets:
            out_dict["store_uri"] = "08_store/workbook_v2.json"
        return out_dict

    return n3v_visual_first_extract
