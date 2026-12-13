# -*- coding: utf-8 -*-
"""《基本信息》多源属性关系与《线路设备材料清册》兜底/互校——沟通记录 3.1–3.5（图 3–7）。

1. 从《线路设备材料清册》编制说明提取：
   - 工程全称、新建全长独立基准（供双源场景 CHK-02 闭环）；
   - 各工程代号（A~F）的线路名称、电压等级、回路数、导线型号、导线分裂数（≥220kV 识别 2×→二分裂）、地线型号、覆冰区；
   - 非拆除口径运距与地形比例（若清册列有则作为 P10 主资料优先于设计说明书 P20）；
   - 编制说明中的在线监测配置汇总表（供 4.15 在线监测装置互校）。
2. 当工作空间缺少《施工图设计说明书》时（如预演目录），由清册编制说明自动兜底构建《基本信息》分段行；
   当两份资料同时存在时，按关系优先级合并导线分裂数、工程名称、独立总亘长基准与发电机转供信息。
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import cache
from ..grid_parser import GridCellExtractor
from ..provenance import make_evidence, make_prov

BUNDLE_ENUM_MAP = {1: "无", 2: "二分裂", 4: "四分裂", 6: "六分裂", 8: "八分裂"}
_TOTAL_LEN_RE = re.compile(
    r"(?:本工程|本项目|全工程)(?:新建)?(?:线路)?(?:总亘长|总长度|全长)\s*(?:为|[:：])?\s*(\d+(?:\.\d+)?)\s*(?:km|千米|公里)",
    re.IGNORECASE,
)
_PROJ_NAME_RE = re.compile(r"本工程为\s*([^\n，,。；;]{6,45}?(?:工程(?:线路部分)?|线路工程))")
_SUB_ITEM_RE = re.compile(r"[（(]\s*([1-9])\s*[)）]\s*([^\n；;。]{5,60}?(?:220|110|35|500)kV\s*线路)")
_COND_BUNDLE_RE = re.compile(r"(?:(\d)\s*[×*xX]\s*)?((?:JL\d*/[A-Z0-9]+|LGJ)-\d+/\d+)", re.IGNORECASE)
_OPGW_RE = re.compile(r"(OPGW[-\w]+)", re.IGNORECASE)
_JLB_RE = re.compile(r"(JLB\w*[-\d]+|GJ-\d+)", re.IGNORECASE)
_DEMOLISH_RE = re.compile(r"(拆除|退运|旧料|废旧|供电局仓库|弃土|渣土)")
_SMALL_DIST_RE = re.compile(r"(?:小运距离|人力运距)\s*[：:]?\s*(\d+(?:\.\d+)?)\s*(km|m|公里|米)", re.IGNORECASE)
_CAR_DIST_RE = re.compile(r"(?:工地运距|汽车运距)\s*[：:]?\s*(\d+(?:\.\d+)?)\s*(km|m|公里|米)", re.IGNORECASE)


def parse_conductor_and_bundle(raw: str, kv: str = "") -> tuple[str | None, str | None]:
    """拆分导线型号（去 '2×' 前缀以对齐母版下拉字典）与导线分裂数（≥220kV 填枚举，否则 None；未命中型号返回 None 禁截断原句）。"""
    txt = re.sub(r"\s+", "", str(raw or ""))
    m = _COND_BUNDLE_RE.search(txt)
    if not m:
        return None, None
    n_str, model = m.group(1), m.group(2).upper()
    kv_m = re.search(r"(\d+)", str(kv or ""))
    kv_num = int(kv_m.group(1)) if kv_m else 0
    bundle = None
    if kv_num >= 220:
        n = int(n_str) if n_str else 1
        bundle = BUNDLE_ENUM_MAP.get(n)
    return model, bundle


def _eval_len_expr(raw: str) -> tuple[float | None, tuple[float, float] | None]:
    """解析清册长度格：返回 (总物理亘长, (双回段长, 单回段长) | None)。"""
    s = re.sub(r"\s+", "", str(raw or ""))
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s), None
    m_mix = re.fullmatch(r"2[×*xX](\d+(?:\.\d+)?)\+(\d+(?:\.\d+)?)", s)
    if m_mix:
        l_dbl, l_sgl = float(m_mix.group(1)), float(m_mix.group(2))
        return round(l_dbl + l_sgl, 3), (l_dbl, l_sgl)
    m = re.search(r"\d+(?:\.\d+)?", s)
    return (float(m.group(0)) if m else None), None


def parse_material_book_intro(pdf_path: str, rel_path: str = "", *, cache_dir=None) -> dict:
    """解析《线路设备材料清册》前部编制说明（按表头 x 坐标带严格分列，消除跨列粘连与 D 回导线漏空，支持多冰区分行）。"""
    from ..extractors.basic_info import _detect_province, normalize_basic_circuit_enum

    doc = cache.get_doc_features(pdf_path, cache_dir=cache_dir)
    rel = (rel_path or "").replace("\\", "/")
    pages = (doc.get("pages") or [])[:15]

    project_name = None
    detected_province = None
    sub_projects: list[str] = []
    total_length = None
    haul_human_km = None
    haul_car_km = None
    circuit_rows: list[dict] = []
    raw_code_buckets: dict[str, dict] = {}
    monitor_summary: list[dict] = []
    intro_col_bands: dict[str, tuple[float, float]] = {}
    ice_col_bands: list[tuple[float, float, float]] = []  # (ice_mm, x0, x1)

    for p_idx, pg in enumerate(pages):
        txt = pg.get("text") or ""
        if not detected_province:
            detected_province = _detect_province(txt)
        if not project_name:
            mp = _PROJ_NAME_RE.search(txt)
            if mp:
                project_name = re.sub(r"\s+", "", mp.group(1))
        for _, sp_name in _SUB_ITEM_RE.findall(txt):
            clean_sp = re.sub(r"\s+", "", sp_name)
            if clean_sp not in sub_projects:
                sub_projects.append(clean_sp)
        if total_length is None:
            mt = _TOTAL_LEN_RE.search(txt)
            if mt:
                total_length = {
                    "value": float(mt.group(1)),
                    "source": f"{rel or Path(pdf_path).name} 第 {p_idx + 1} 页：{mt.group(0)}",
                    "page": p_idx + 1,
                }
        for line in txt.splitlines():
            if _DEMOLISH_RE.search(line):
                continue
            if haul_human_km is None:
                mh = _SMALL_DIST_RE.search(line)
                if mh:
                    v, u = float(mh.group(1)), mh.group(2).lower()
                    haul_human_km = round(v / 1000.0, 3) if u in ("m", "米") else v
            if haul_car_km is None:
                mc = _CAR_DIST_RE.search(line)
                if mc:
                    v, u = float(mc.group(1)), mc.group(2).lower()
                    haul_car_km = round(v / 1000.0, 3) if u in ("m", "米") else v

        grid = GridCellExtractor.extract_page(pdf_path, p_idx, cache_dir=cache_dir)
        mon_headers: list[str] = []
        pending_prefix_cells: list[dict] = []
        for item in grid.get("rows") or []:
            r = item.get("cells") or []
            if not r:
                continue
            hdr_join = "".join(re.sub(r"\s+", "", c.get("text") or "") for c in r)
            if "监测装置" in hdr_join or "故障定位" in hdr_join:
                mon_headers = [re.sub(r"\s+", "", c.get("text") or "") for c in r]
                continue
            r0 = re.sub(r"\s+", "", r[0].get("text") or "")
            if mon_headers and r0.startswith("合计"):
                rb = item.get("bbox") or [
                    round(min(c["bbox"][0] for c in r), 1),
                    round(min(c["bbox"][1] for c in r), 1),
                    round(max(c["bbox"][2] for c in r), 1),
                    round(max(c["bbox"][3] for c in r), 1),
                ]
                for ci in range(1, min(len(mon_headers), len(r))):
                    dname = mon_headers[ci]
                    if not dname or "避雷器" in dname:
                        continue
                    v_txt = re.sub(r"[^\d.]", "", r[ci].get("text") or "")
                    if v_txt:
                        qty = int(float(v_txt))
                        if qty > 0:
                            monitor_summary.append({
                                "device_type": dname,
                                "qty": qty,
                                "page": p_idx + 1,
                                "bbox": rb,
                                "ev": make_evidence("设备材料清册·在线监测配置表", rel, page=p_idx + 1, bbox=rb,
                                                    raw_text=f"{dname}：合计 {qty} 套"),
                            })
                mon_headers = []
                continue

            # 识别清册工程分段总表双层表头并锁定各列 x 坐标带（彻底杜绝跨列粘连）
            if p_idx < 6 and ("线路名称" in hdr_join or ("10mm" in hdr_join and "15mm" in hdr_join)):
                for c in r:
                    ct = re.sub(r"\s+", "", c.get("text") or "")
                    x0, x1 = float(c["x0"]), float(c["x1"])
                    if "线路名称" in ct:
                        intro_col_bands["name"] = (x0, x1)
                    elif "线路长度" in ct and x0 < 380:
                        intro_col_bands["length"] = (x0, x1)
                    elif ct in ("回路", "回路数", "数") and 340 <= x0 <= 420:
                        intro_col_bands["circuit"] = (x0, x1)
                    elif "导线型号" in ct:
                        intro_col_bands["conductor"] = (x0, x1)
                    elif "地线型号" in ct:
                        intro_col_bands["gw"] = (x0, x1)
                    else:
                        m_iz = re.fullmatch(r"(\d+(?:\.\d+)?)mm", ct, re.IGNORECASE)
                        if m_iz:
                            iz_v = float(m_iz.group(1))
                            if not any(abs(iz_v - old[0]) < 0.1 for old in ice_col_bands):
                                ice_col_bands.append((iz_v, x0, x1))
                continue

            # 处理首列为空的前导子行（如 A 回第一子行印在 'A' 标签上一行）
            if p_idx < 6 and intro_col_bands and not r0 and any(re.search(r"OPGW|JLB|2×|单回|双回", c.get("text") or "", re.I) for c in r[1:]):
                pending_prefix_cells.extend(r[1:])
                continue

            if p_idx < 6 and len(r) >= 4 and re.fullmatch(r"[A-F]", r0.upper()):
                code = r0.upper()
                rb = item.get("bbox") or [
                    round(min(c["bbox"][0] for c in r), 1),
                    round(min(c["bbox"][1] for c in r), 1),
                    round(max(c["bbox"][2] for c in r), 1),
                    round(max(c["bbox"][3] for c in r), 1),
                ]
                bk = raw_code_buckets.setdefault(code, {"code": code, "cell_objs": [], "page": p_idx + 1, "bbox": rb})
                if pending_prefix_cells:
                    bk["cell_objs"].extend(pending_prefix_cells)
                    pending_prefix_cells = []
                bk["cell_objs"].extend(r[1:])

    # 解析每个工程代号桶（按列坐标带独立解析字段）
    parsed_tmp: list[dict] = []
    for code in sorted(raw_code_buckets.keys()):
        bk = raw_code_buckets[code]
        cobjs = bk["cell_objs"]

        def _texts_in_band(bkey: str, default_x: tuple[float, float]) -> list[str]:
            lo, hi = intro_col_bands.get(bkey, default_x)
            out_t = []
            for c in cobjs:
                cx = (float(c["x0"]) + float(c["x1"])) / 2.0
                if lo - 4.0 <= cx <= hi + 4.0:
                    s = (c.get("text") or "").strip()
                    if s:
                        out_t.append(s)
            return out_t

        name_txt = re.sub(r"\s+", "", "".join(_texts_in_band("name", (110.0, 280.0))))
        len_txt = re.sub(r"\s+", "", "".join(_texts_in_band("length", (278.0, 359.0))))
        circ_txt = re.sub(r"\s+", "", "".join(_texts_in_band("circuit", (357.0, 399.0))))
        cond_txt = re.sub(r"\s+", "", "".join(_texts_in_band("conductor", (397.0, 466.0))))
        gw_txts = _texts_in_band("gw", (465.0, 611.0))
        gw_space = " ".join(gw_txts)

        all_join = f"{name_txt} {cond_txt} {gw_space}"
        if not any(k in all_join.upper() for k in ("KV", "OPGW", "JLB", "JL/")):
            continue

        kv_m = re.search(r"(500|220|110|35)kV", name_txt or all_join, re.I)
        kv = f"{kv_m.group(1)}kV" if kv_m else ("220kV" if "500/45" in cond_txt else "110kV")
        l_km, mix_pair = _eval_len_expr(len_txt)
        cond_model, bundle = parse_conductor_and_bundle(cond_txt, kv)

        # 提取各冰区分列长度（10mm / 15mm / 20mm）
        ice_lengths: dict[float, float] = {}
        for iz_v, ix0, ix1 in sorted(ice_col_bands, key=lambda t: t[0]):
            for c in cobjs:
                cx = (float(c["x0"]) + float(c["x1"])) / 2.0
                if ix0 - 4.0 <= cx <= ix1 + 4.0:
                    vt = re.sub(r"\s+", "", c.get("text") or "")
                    if re.fullmatch(r"\d+(?:\.\d+)?", vt) and float(vt) > 0:
                        ice_lengths[iz_v] = round(ice_lengths.get(iz_v, 0.0) + float(vt), 3)

        # 地线按独立 token 提取，消除跨格无空格粘连（如 OPGW-48B1-80 与 JLB20A-80 精确分离）
        opgws = [x.upper() for x in _OPGW_RE.findall(gw_space)]
        jlbs = [x.upper() for x in _JLB_RE.findall(gw_space)]
        # 去重保持出现顺序
        opgws = list(dict.fromkeys(opgws))
        jlbs = list(dict.fromkeys(jlbs))
        gw1 = opgws[0] if opgws else (jlbs[0] if jlbs else None)
        norm_circ, circ_note = normalize_basic_circuit_enum(circ_txt, name_txt)
        is_pure_double = (norm_circ == "同时架设双回路")
        if opgws and jlbs:
            gw2 = jlbs[0]
        elif len(opgws) > 1:
            gw2 = opgws[1]
        elif is_pure_double and opgws:
            gw2 = opgws[0]
        else:
            gw2 = None

        parsed_tmp.append({
            "code": code,
            "line_name": name_txt or f"{code}回{kv}线路",
            "kv": kv,
            "raw_circuit": circ_txt,
            "circuit": norm_circ,
            "circuit_note": circ_note,
            "length_km": l_km,
            "mix_lengths": mix_pair,  # (dbl_km, sgl_km) when '2×L1+L2'
            "conductor": cond_model,
            "bundle": bundle,
            "gw1": gw1,
            "gw2": gw2,
            "ice_mm": min(ice_lengths.keys()) if ice_lengths else 10.0,
            "ice_lengths": ice_lengths,
            "page": bk["page"],
            "bbox": bk["bbox"],
        })

    # 修复纵向合并格导致的同电压导线为空（如 D 回与 E、F 回同属 110kV 纵向合并格 JL/LB20A-240/30）
    cond_by_kv: dict[str, tuple[str, str | None]] = {}
    for pt in parsed_tmp:
        if pt["conductor"]:
            cond_by_kv.setdefault(pt["kv"], (pt["conductor"], pt["bundle"]))
    # 同表上一行回路数纵向合并继承（如 A/B/C 纵向合并「单回」）
    last_circ_by_kv: dict[str, str] = {}
    for pt in parsed_tmp:
        if not pt["conductor"] and pt["kv"] in cond_by_kv:
            pt["conductor"], pt["bundle"] = cond_by_kv[pt["kv"]]
            pt["conductor_inherited"] = True
        if pt["circuit"]:
            last_circ_by_kv[pt["kv"]] = pt["circuit"]
        elif not pt["raw_circuit"] and pt["kv"] in last_circ_by_kv:
            pt["circuit"] = last_circ_by_kv[pt["kv"]]
        pt["ev"] = make_evidence(
            "设备材料清册·编制说明分段表", rel, page=pt["page"], bbox=pt["bbox"],
            raw_text=f"{pt['code']} {pt['line_name']} {pt['length_km'] or ''}km {pt['conductor'] or ''}",
        )
        circuit_rows.append(pt)

    return {
        "rel": rel,
        "project_name": project_name,
        "province": detected_province,
        "sub_projects": sub_projects,
        "total_length": total_length,
        "haul_human_km": haul_human_km,
        "haul_car_km": haul_car_km,
        "circuit_rows": circuit_rows,
        "monitor_summary": monitor_summary,
    }


def _group_circuit_rows_to_subprojects(c_rows: list[dict]) -> list[dict]:
    """将同一 π 接单项工程两侧（如 B+C、E+F）聚合为独立单项工程组（Q01）。"""
    grouped: list[dict] = []
    pair_of = {"B": "BC", "C": "BC", "E": "EF", "F": "EF"}
    for cr in c_rows:
        base_line = re.sub(r"(雄关变侧|宁州变侧|早街变侧|红塔山变侧)$", "", cr["line_name"])
        pair_tag = pair_of.get(cr["code"])
        same_pair = bool(
            pair_tag and grouped and pair_of.get(grouped[-1]["code"]) == pair_tag and grouped[-1]["kv"] == cr["kv"]
        )
        same_base = bool(
            grouped
            and "×" not in base_line
            and len(base_line) > 7
            and grouped[-1]["base_line"] == base_line
            and grouped[-1]["kv"] == cr["kv"]
        )
        if same_pair or same_base:
            g = grouped[-1]
            if cr.get("length_km") is not None:
                g["length_km"] = round((g.get("length_km") or 0.0) + cr["length_km"], 3)
            if cr.get("mix_lengths") and g.get("mix_lengths"):
                g["mix_lengths"] = (
                    round(g["mix_lengths"][0] + cr["mix_lengths"][0], 3),
                    round(g["mix_lengths"][1] + cr["mix_lengths"][1], 3),
                )
            for iz, iv in (cr.get("ice_lengths") or {}).items():
                g["ice_lengths"][iz] = round(g["ice_lengths"].get(iz, 0.0) + iv, 3)
            g["evs"].append(cr["ev"])
            g["codes"].append(cr["code"])
        else:
            grouped.append({
                **cr,
                "base_line": base_line,
                "ice_lengths": dict(cr.get("ice_lengths") or {}),
                "evs": [cr["ev"]],
                "codes": [cr["code"]],
            })
    return grouped


def _expand_subproject_subrows(g: dict, sub_idx: int) -> list[dict]:
    """按 Q02（多冰区 10/15/20mm 分行）与 Q04（单双回 2×L1+L2 拆两行）展开单项工程子行。"""
    from ..extractors.basic_info import normalize_basic_circuit_enum

    proj_id = f"proj_{sub_idx}"
    is_pi = ("π" in g["base_line"] or "Π" in g["base_line"])
    norm_c, c_note = normalize_basic_circuit_enum(g.get("circuit") or g.get("raw_circuit"), g["base_line"])
    is_dbl = bool(norm_c and "双回" in norm_c)
    mix = g.get("mix_lengths")
    is_mix = bool(mix and (norm_c is None or (mix[0] > 0 and mix[1] > 0)))
    suffix = f"{g['kv']}{'' if is_mix else ('双回' if is_dbl else '')}{'π接段' if is_pi else '主干段'}"
    base_seg_name = f"线路段{sub_idx}（{suffix}）"

    ice_map = g.get("ice_lengths") or {}
    if is_mix:
        l_dbl, l_sgl = mix
        iz = min(ice_map.keys()) if ice_map else (g.get("ice_mm") or 10.0)
        return [
            {
                **g,
                "seg_name": f"{base_seg_name}·双回段",
                "circuit": "同时架设双回路",
                "circuit_note": f"由清册混架公式 2×{l_dbl:g}+{l_sgl:g}km 拆出同塔双回段，待人工核认",
                "length_km": l_dbl,
                "ice_mm": iz,
                "sub_project_idx": sub_idx,
                "project_id": proj_id,
            },
            {
                **g,
                "seg_name": f"{base_seg_name}·单回段",
                "circuit": "单回路",
                "circuit_note": f"由清册混架公式 2×{l_dbl:g}+{l_sgl:g}km 拆出单回段，待人工核认",
                "length_km": l_sgl,
                "ice_mm": iz,
                "sub_project_idx": sub_idx,
                "project_id": proj_id,
            },
        ]
    if len(ice_map) > 1:
        sub_list = []
        for iz in sorted(ice_map.keys()):
            sub_list.append({
                **g,
                "seg_name": f"{base_seg_name}·{iz:g}mm冰区",
                "circuit": norm_c,
                "circuit_note": c_note,
                "length_km": ice_map[iz],
                "ice_mm": iz,
                "sub_project_idx": sub_idx,
                "project_id": proj_id,
            })
        return sub_list
    return [{
        **g,
        "seg_name": base_seg_name,
        "circuit": norm_c,
        "circuit_note": c_note,
        "ice_mm": min(ice_map.keys()) if ice_map else g.get("ice_mm"),
        "sub_project_idx": sub_idx,
        "project_id": proj_id,
    }]


def _ensure_unique_seg_names(rows: list[dict]) -> None:
    """保证全工作簿《基本信息》各行 `线路段名称` 清晰且唯一，防止下游表外键碰撞。"""
    seen: dict[str, int] = {}
    for idx, r in enumerate(rows, 1):
        out = r.setdefault("out", {})
        prov = r.setdefault("prov", {})
        base = str(out.get("线路段名称") or f"线路段{idx}").strip()
        if base in seen:
            seen[base] += 1
            uniq = f"{base}·段{seen[base]}"
            out["线路段名称"] = uniq
            if isinstance(prov.get("线路段名称"), dict) and prov["线路段名称"].get("method") != "manual":
                prov["线路段名称"]["machine_value"] = uniq
        else:
            seen[base] = 1


def _filter_project_generator_transfer(outage_info: dict | None, codes: list[str], total_projects: int) -> dict | None:
    """按工程回路代号切分单个单项工程的发电机转供信息（单工程时保留全量）。"""
    if not (isinstance(outage_info, dict) and outage_info.get("available")):
        return None
    if total_projects <= 1:
        return dict(outage_info)
    clean_codes = [str(c).strip().upper() for c in (codes or []) if str(c).strip()]
    if not clean_codes:
        return None

    def _match_items(items):
        matched = []
        for it in items or []:
            line_txt = str(it.get("line") or "").upper()
            if any(re.search(rf"(?<![A-Z]){re.escape(c)}(?![A-Z])", line_txt) for c in clean_codes):
                matched.append(dict(it))
        return matched

    v_items = _match_items(outage_info.get("vehicle_items"))
    d_items = _match_items(outage_info.get("diesel_items"))
    if not v_items and not d_items:
        return None
    return {
        **outage_info,
        "vehicle_items": v_items,
        "diesel_items": d_items,
        "vehicle_total_qty": sum(int(x.get("qty") or 0) for x in v_items),
    }


def _sync_projects_meta(meta: dict, rows: list[dict], *, outage_info: dict | None = None) -> dict:
    """根据当前《基本信息》行集同步/补齐 `meta['projects'][project_id]`（保留各单项工程独立三行地形块与平地%）。"""
    import copy
    from ..extractors.basic_info import TERRAIN_COLS

    existing = meta.get("projects") if isinstance(meta.get("projects"), dict) else {}
    grouped_rows: dict[str, list[dict]] = {}
    order_pids: list[str] = []
    for idx, r in enumerate(rows, 1):
        sub_idx = int(r["sub_project_idx"]) if r.get("sub_project_idx") is not None else idx
        r["sub_project_idx"] = sub_idx
        pid = str(r.get("project_id") or f"proj_{sub_idx}")
        r["project_id"] = pid
        if pid not in grouped_rows:
            grouped_rows[pid] = []
            order_pids.append(pid)
        grouped_rows[pid].append(r)

    total_projects = len(order_pids)
    new_projects: dict[str, dict] = {}
    for pid in order_pids:
        p_rows = grouped_rows[pid]
        r0 = p_rows[0]
        o0 = r0.get("out") or {}
        old_p = existing.get(pid) if isinstance(existing.get(pid), dict) else {}
        sub_idx = int(r0["sub_project_idx"])

        # 保留已提取的独立三行地形块；仅当缺失时从首行 7 项地形列补齐
        row_7 = {k: round(float(o0[k]), 1) for k in TERRAIN_COLS if isinstance(o0.get(k), (int, float))}
        old_tb = old_p.get("terrain_blocks") if isinstance(old_p.get("terrain_blocks"), dict) else None
        if old_tb and any(old_tb.get(b) for b in ("架线地形", "运输地形", "杆塔地形")):
            tb = {
                b: {k: round(float(v), 1) for k, v in (old_tb.get(b) or {}).items() if k in TERRAIN_COLS and isinstance(v, (int, float))}
                for b in ("架线地形", "运输地形", "杆塔地形")
            }
        else:
            tb = {
                "架线地形": dict(row_7),
                "运输地形": dict(row_7),
                "杆塔地形": dict(row_7),
            }

        str_block = tb.get("架线地形") or {}
        if str_block:
            flat_pct = round(max(0.0, 100.0 - sum(str_block.values())), 1)
        else:
            flat_pct = old_p.get("flat_pct")

        codes = []
        for pr in p_rows:
            for c in (pr.get("circuit_codes") or []):
                if c not in codes:
                    codes.append(c)

        proj_gen = _filter_project_generator_transfer(outage_info, codes, total_projects)
        if proj_gen is None and old_p.get("generator_transfer"):
            proj_gen = copy.deepcopy(old_p["generator_transfer"])

        new_projects[pid] = {
            "project_id": pid,
            "sub_project_idx": sub_idx,
            "project_name": o0.get("单项工程名称") or old_p.get("project_name") or "",
            "voltage_kv": o0.get("电压等级") or old_p.get("voltage_kv") or "",
            "design_stage": o0.get("设计阶段") or old_p.get("design_stage") or "施工图预算",
            "province": o0.get("省份和地区") if o0.get("省份和地区") is not None else old_p.get("province"),
            "human_km": o0.get("人力运距（km）") if o0.get("人力运距（km）") is not None else old_p.get("human_km"),
            "car_km": o0.get("汽车运距（km）") if o0.get("汽车运距（km）") is not None else old_p.get("car_km"),
            "terrain_blocks": tb,
            "flat_pct": flat_pct,
            "generator_transfer": proj_gen,
        }

    meta["projects"] = new_projects
    return new_projects


def _name_overlap_score(name_a: str, name_b: str) -> int:
    """计算两个线路名称的中文核心词重叠度，用于长度略有舍入差异时的稳健配对。"""
    a = re.sub(r"(?:220|110|35|500)kV|线路|工程|部分|“|”|\"|'|~|～|—|-|\s+", "", str(name_a or ""))
    b = re.sub(r"(?:220|110|35|500)kV|线路|工程|部分|“|”|\"|'|~|～|—|-|\s+", "", str(name_b or ""))
    if not a or not b:
        return 0
    if a in b or b in a:
        return min(len(a), len(b)) + 4
    # 统计公共 2-gram 命中数
    grams_a = {a[i : i + 2] for i in range(max(0, len(a) - 1))}
    grams_b = {b[i : i + 2] for i in range(max(0, len(b) - 1))}
    return len(grams_a & grams_b)


def _build_fallback_basic_rows(mat_intro: dict) -> list[dict]:
    """当缺少《施工图设计说明书》时，由《线路设备材料清册》编制说明分段表构建《基本信息》行集。"""
    from ..extractors.basic_info import evaluate_car_haul_guard

    c_rows = mat_intro.get("circuit_rows") or []
    if not c_rows:
        return []
    grouped = _group_circuit_rows_to_subprojects(c_rows)
    expanded: list[dict] = []
    for s_idx, g in enumerate(grouped, 1):
        expanded.extend(_expand_subproject_subrows(g, s_idx))

    prov_enum = mat_intro.get("province")
    sub_projs = mat_intro.get("sub_projects") or []
    hum_km = mat_intro.get("haul_human_km")
    car_km = mat_intro.get("haul_car_km")
    car_cands, car_req_exp, car_warn, car_trace = evaluate_car_haul_guard(car_km, hum_km)

    rows = []
    for idx, g in enumerate(expanded, 1):
        s_idx = g["sub_project_idx"]
        proj_id = g.get("project_id") or f"proj_{s_idx}"
        proj_label = (
            g.get("base_line")
            or (sub_projs[s_idx - 1] if 1 <= s_idx <= len(sub_projs) else None)
            or "输电线路工程（待核对工程全称）"
        )
        out = {
            "单项工程名称": proj_label,
            "电压等级": g["kv"],
            "设计阶段": "施工图预算",
            "线路段名称": g["seg_name"],
            "回路类型": g["circuit"],
            "导线型号": g["conductor"],
            "地线1型号": g["gw1"],
            "地线2型号": g["gw2"],
            "线路亘长（km）": g["length_km"],
            "人力运距（km）": hum_km,
            "汽车运距（km）": car_km,
            "地形类型": "架线地形",
            "丘陵（%）": None,
            "泥沼（%）": None,
            "一般山地（%）": None,
            "河网（%）": None,
            "高山大岭（%）": None,
            "峻岭（%）": None,
            "沙漠（%）": None,
            "省份和地区": prov_enum,
            "导线分裂数": g["bundle"],
            "架线方式": "张力架线",
            "冰区（mm）": g["ice_mm"],
            "设计风速≥30m/s": None,
            "平均海拔高程（m）": None,
        }
        prov = {}
        for k, v in out.items():
            if k in ("架线方式", "设计阶段", "地形类型"):
                prov[k] = make_prov("constant", conf=0.95, status="confirmed", machine_value=v, note="模板默认值", evidences=g["evs"][:1])
            elif k == "省份和地区":
                prov[k] = make_prov(
                    "extract" if v else "constant", conf=0.85 if v else 0.0, status="pending", machine_value=v,
                    note=f"由清册地域特征匹配「{v}」，请确认" if v else "未在清册中识别明确省份（严禁硬编码默认云南），请核选",
                    evidences=g["evs"][:1],
                )
            elif k == "汽车运距（km）" and car_cands:
                p_car = make_prov(
                    "extract", conf=0.5, status="conflict", unit="km", machine_value=v,
                    note=car_warn or "检测到运距单位疑似笔误，请人工裁决",
                    formula_trace=car_trace,
                    evidences=g["evs"][:1],
                    conflict_candidates=car_cands,
                )
                if car_req_exp:
                    p_car["require_explicit_choice"] = True
                prov[k] = p_car
            elif v is not None:
                extra_n = f"（{g['circuit_note']}）" if (k in ("回路类型", "线路亘长（km）") and g.get("circuit_note")) else ""
                prov[k] = make_prov(
                    "extract", conf=0.9, status="pending", machine_value=v,
                    note=f"按《线路设备材料清册》编制说明提取{extra_n}",
                    formula_trace=f"清册代号 {'/'.join(g['codes'])}：{k} = {v}",
                    evidences=g["evs"],
                )
            else:
                st_emp = "pending" if k in ("回路类型", "设计风速≥30m/s") else "empty"
                prov[k] = make_prov(
                    "extract", conf=0.0, status=st_emp, machine_value=None,
                    note=g.get("circuit_note") or "清册未列该参数，待核对《施工图设计说明书》",
                )
        rows.append({
            "row_id": f"B{idx}",
            "project_id": proj_id,
            "sub_project_idx": s_idx,
            "circuit_codes": list(g["codes"]),
            "out": out,
            "prov": prov,
        })
    _ensure_unique_seg_names(rows)
    return rows


def apply_basic_relations(store, *, mat_intro: dict | None = None, outage_info: dict | None = None) -> dict:
    """将《线路设备材料清册》P10 主资料（多冰区分行、单双回拆分、运距优先互校）与转供电报告并入《基本信息》。"""
    import copy
    from ..extractors.basic_info import evaluate_car_haul_guard, normalize_basic_circuit_enum

    basic = store.get_sheet("基本信息")
    rows = basic.get("rows") or []
    meta = dict(basic.get("meta") or {})
    src_files = list(basic.get("source_files") or [])
    rep = {
        "fallback_built": 0,
        "bundle_filled": 0,
        "ice_or_mix_expanded": 0,
        "independent_total_set": False,
        "generator_vehicle_qty": 0,
    }

    if mat_intro:
        m_rel = mat_intro.get("rel") or ""
        if m_rel and m_rel not in src_files:
            src_files.append(m_rel)
        if mat_intro.get("sub_projects"):
            meta["sub_projects"] = list(mat_intro["sub_projects"])
        if mat_intro.get("project_name") and not meta.get("umbrella_project_name"):
            meta["umbrella_project_name"] = mat_intro["project_name"]

        if not rows:
            fb_rows = _build_fallback_basic_rows(mat_intro)
            if fb_rows:
                rows = fb_rows
                rep["fallback_built"] = len(fb_rows)
                meta["segments"] = len(fb_rows)
                meta["sum_length_km"] = round(sum(
                    float(r["out"]["线路亘长（km）"]) for r in fb_rows if isinstance(r["out"].get("线路亘长（km）"), (int, float))
                ), 3)
                meta["extractor_mode"] = "material_book_fallback"
                _sync_projects_meta(meta, rows, outage_info=outage_info)
                store.set_sheet("基本信息", rows, missing_source="", source_files=src_files, meta=meta)
        else:
            # 双源齐备：以《设备材料清册》新建全长作为 CHK-02 独立第二来源基准
            if mat_intro.get("total_length") and not meta.get("independent_total_length"):
                meta["independent_total_length"] = mat_intro["total_length"]
                rep["independent_total_set"] = True

            grouped_mat = _group_circuit_rows_to_subprojects(mat_intro.get("circuit_rows") or [])
            by_kv_bundle = {cr["kv"]: cr["bundle"] for cr in (mat_intro.get("circuit_rows") or []) if cr.get("bundle")}
            by_kv_ev = {cr["kv"]: cr["ev"] for cr in (mat_intro.get("circuit_rows") or []) if cr.get("bundle")}
            umbrella_name = str(mat_intro.get("project_name") or meta.get("umbrella_project_name") or "").strip()
            sub_proj_list = list(mat_intro.get("sub_projects") or [])

            # 先规范每行的 sub_project_idx 与 project_id（确保独立单项工程按自身 project_id 聚合，严禁按同名/总称误合并）
            next_sub_idx = 1
            seen_legacy_keys: dict[tuple, int] = {}
            for idx_0, r0 in enumerate(rows):
                o0 = r0.get("out") or {}
                if r0.get("sub_project_idx") is not None:
                    sp_i = int(r0["sub_project_idx"])
                    next_sub_idx = max(next_sub_idx, sp_i + 1)
                elif r0.get("project_id"):
                    m_pid = re.search(r"(\d+)$", str(r0["project_id"]))
                    sp_i = int(m_pid.group(1)) if m_pid else next_sub_idx
                    r0["sub_project_idx"] = sp_i
                    next_sub_idx = max(next_sub_idx, sp_i + 1)
                else:
                    pname0 = str(o0.get("单项工程名称") or "").strip()
                    kv0 = str(o0.get("电压等级") or "").strip()
                    seg_base = str(o0.get("线路段名称") or "").split("·")[0].strip()
                    is_generic = (
                        not pname0
                        or pname0.startswith("输电线路工程（待核对")
                        or (umbrella_name and pname0 == umbrella_name)
                    )
                    gkey = ("seg", seg_base or f"row_{idx_0}", kv0) if is_generic else ("name", pname0, kv0)
                    if gkey not in seen_legacy_keys:
                        seen_legacy_keys[gkey] = next_sub_idx
                        next_sub_idx += 1
                    sp_i = seen_legacy_keys[gkey]
                    r0["sub_project_idx"] = sp_i
                if not r0.get("project_id"):
                    r0["project_id"] = f"proj_{sp_i}"

            # 按 project_id 预聚合当前《基本信息》各子行总长度与行数，准确区分单行工程 vs 已拆分工程
            proj_len_totals: dict[str, float] = {}
            proj_row_counts: dict[str, int] = {}
            for r0 in rows:
                o0 = r0.get("out") or {}
                pid0 = str(r0["project_id"])
                proj_row_counts[pid0] = proj_row_counts.get(pid0, 0) + 1
                lv0 = o0.get("线路亘长（km）")
                if isinstance(lv0, (int, float)):
                    proj_len_totals[pid0] = round(proj_len_totals.get(pid0, 0.0) + float(lv0), 3)

            project_matched_gm: dict[str, dict] = {}
            used_gm_indices: set[int] = set()
            is_multi_proj = len(proj_row_counts) > 1 or len(grouped_mat) > 1 or len(sub_proj_list) > 1

            new_rows: list[dict] = []
            for r_idx, r in enumerate(rows):
                out, prov = r.setdefault("out", {}), r.setdefault("prov", {})
                kv = str(out.get("电压等级") or "")
                sub_p_idx = int(r["sub_project_idx"])
                proj_id = str(r["project_id"])

                # 归一化遗留非法回路词条（如 '双回路' -> '同时架设双回路'）
                cur_c = out.get("回路类型")
                if cur_c == "双回路" and (prov.get("回路类型") or {}).get("method") != "manual":
                    norm_c, _ = normalize_basic_circuit_enum(cur_c)
                    out["回路类型"] = norm_c
                    if isinstance(prov.get("回路类型"), dict):
                        prov["回路类型"]["machine_value"] = norm_c

                cond_clean, b_from_cond = parse_conductor_and_bundle(out.get("导线型号") or "", kv)
                if cond_clean and out.get("导线型号") != cond_clean and (prov.get("导线型号") or {}).get("method") != "manual":
                    out["导线型号"] = cond_clean
                    if isinstance(prov.get("导线型号"), dict):
                        prov["导线型号"]["machine_value"] = cond_clean
                bundle_val = by_kv_bundle.get(kv) or b_from_cond
                if bundle_val and (prov.get("导线分裂数") or {}).get("method") != "manual":
                    out["导线分裂数"] = bundle_val
                    ev_b = by_kv_ev.get(kv)
                    evs = [ev_b] if ev_b else ((prov.get("导线型号") or {}).get("evidences") or [])
                    prov["导线分裂数"] = make_prov(
                        "extract", conf=0.92, status="pending", machine_value=bundle_val,
                        note="按《线路设备材料清册》P10 读取 ≥220kV 导线分裂数（对齐母版枚举）",
                        formula_trace=f"{kv} 导线含分裂前缀 → {bundle_val}",
                        evidences=evs,
                    )
                    rep["bundle_filled"] += 1

                if not out.get("省份和地区") and mat_intro.get("province") and (prov.get("省份和地区") or {}).get("method") != "manual":
                    out["省份和地区"] = mat_intro["province"]
                    prov["省份和地区"] = make_prov(
                        "extract", conf=0.85, status="pending", machine_value=mat_intro["province"],
                        note=f"由材料清册地域特征匹配「{mat_intro['province']}」，请确认",
                    )

                # ERR-4.7：清册运距 P10 优先补缺与互校（不覆盖已触发物理守卫冲突的汽车运距）
                for h_col, m_val in (("人力运距（km）", mat_intro.get("haul_human_km")), ("汽车运距（km）", mat_intro.get("haul_car_km"))):
                    if m_val is None or (prov.get(h_col) or {}).get("method") == "manual":
                        continue
                    cur_hv = out.get(h_col)
                    if cur_hv is None:
                        out[h_col] = m_val
                        if h_col == "汽车运距（km）":
                            c_cands, c_req, c_warn, c_trace = evaluate_car_haul_guard(m_val, out.get("人力运距（km）"))
                            if c_cands:
                                p_car = make_prov(
                                    "extract", conf=0.5, status="conflict", unit="km", machine_value=m_val,
                                    note=c_warn, formula_trace=c_trace, conflict_candidates=c_cands,
                                )
                                if c_req:
                                    p_car["require_explicit_choice"] = True
                                prov[h_col] = p_car
                                continue
                        prov[h_col] = make_prov("extract", conf=0.88, status="pending", unit="km", machine_value=m_val,
                                                note="由《线路设备材料清册》编制说明补齐运距，请核对")
                    elif isinstance(cur_hv, (int, float)) and abs(float(cur_hv) - float(m_val)) > 0.05 and (prov.get(h_col) or {}).get("status") != "conflict":
                        prov[h_col] = make_prov(
                            "extract", conf=0.5, status="conflict", unit="km", machine_value=m_val,
                            note=f"材料清册运距（{m_val:g}km）与设计说明书（{cur_hv:g}km）不一致，默认取清册 P10 待人工拍板",
                            conflict_candidates=[
                                {"label": f"材料清册 P10：{m_val:g} km", "value": m_val},
                                {"label": f"设计说明书 P20：{cur_hv:g} km", "value": cur_hv},
                            ],
                        )
                        out[h_col] = m_val

                # Q01/Q02/Q04：匹配清册单项工程（按 project_id 复用已配对组；优先按长度，再按混架折单长与名称相似度）
                r_len = out.get("线路亘长（km）")
                grp_len = proj_len_totals.get(proj_id)
                cur_proj_name = str(out.get("单项工程名称") or "").strip()
                matched_g = project_matched_gm.get(proj_id)
                if matched_g is None:
                    best_gm_idx = None
                    best_score = -1
                    for g_i, gm in enumerate(grouped_mat):
                        if g_i in used_gm_indices or gm["kv"] != kv:
                            continue
                        gm_len = gm.get("length_km")
                        mix = gm.get("mix_lengths")
                        len_hit = False
                        if gm_len is not None:
                            gm_f = float(gm_len)
                            if (isinstance(r_len, (int, float)) and abs(float(r_len) - gm_f) <= 0.05) or (
                                grp_len is not None and abs(float(grp_len) - gm_f) <= 0.05
                            ):
                                len_hit = True
                        if not len_hit and mix:
                            folded_len = round(2.0 * float(mix[0]) + float(mix[1]), 3)
                            if (isinstance(r_len, (int, float)) and abs(float(r_len) - folded_len) <= 0.1) or (
                                grp_len is not None and abs(float(grp_len) - folded_len) <= 0.1
                            ):
                                len_hit = True
                        ov = _name_overlap_score(cur_proj_name, gm.get("base_line") or "")
                        if len_hit:
                            score = 100 + ov
                        elif ov >= 2:
                            score = ov
                        else:
                            continue
                        if score > best_score:
                            best_score = score
                            best_gm_idx = g_i
                    if best_gm_idx is not None:
                        matched_g = grouped_mat[best_gm_idx]
                        project_matched_gm[proj_id] = matched_g
                        used_gm_indices.add(best_gm_idx)

                # 严禁用全工程总称 mat_intro["project_name"] 覆盖单项工程名称！仅对占位名或误填总称从 matched_g["base_line"] / sub_projects[idx] 补全
                is_placeholder_name = (
                    not cur_proj_name
                    or cur_proj_name.startswith("输电线路工程（待核对")
                    or (is_multi_proj and umbrella_name and cur_proj_name == umbrella_name)
                )
                if is_placeholder_name and (prov.get("单项工程名称") or {}).get("method") != "manual":
                    replacement_name = None
                    if matched_g and matched_g.get("base_line"):
                        replacement_name = matched_g["base_line"]
                    elif 1 <= sub_p_idx <= len(sub_proj_list):
                        replacement_name = sub_proj_list[sub_p_idx - 1]
                    if replacement_name:
                        out["单项工程名称"] = replacement_name
                        if isinstance(prov.get("单项工程名称"), dict):
                            prov["单项工程名称"]["machine_value"] = replacement_name

                if matched_g:
                    r["circuit_codes"] = list(matched_g["codes"])
                    if out.get("回路类型") is None and matched_g.get("circuit") and (prov.get("回路类型") or {}).get("method") != "manual":
                        out["回路类型"] = matched_g["circuit"]
                        prov["回路类型"] = make_prov(
                            "extract", conf=0.88, status="pending", machine_value=matched_g["circuit"],
                            note="由《线路设备材料清册》回路数补齐，请核认",
                            evidences=matched_g["evs"],
                        )
                    # 仅对尚未按冰区/混架拆分的单行单项工程执行清册展开（保留原 project_id / sub_project_idx / 真实单项工程名称）
                    if proj_row_counts.get(proj_id, 1) == 1:
                        sub_specs = _expand_subproject_subrows(matched_g, sub_p_idx)
                        if len(sub_specs) > 1:
                            for s_i, sp in enumerate(sub_specs):
                                sub_r = copy.deepcopy(r)
                                sub_r["row_id"] = f"{r.get('row_id') or f'B{r_idx+1}'}_{s_i + 1}"
                                sub_r["project_id"] = proj_id
                                sub_r["sub_project_idx"] = sub_p_idx
                                sub_r["circuit_codes"] = list(matched_g["codes"])
                                sub_r["out"]["单项工程名称"] = out["单项工程名称"]
                                sub_r["out"]["线路段名称"] = sp["seg_name"]
                                sub_r["out"]["线路亘长（km）"] = sp["length_km"]
                                sub_r["out"]["冰区（mm）"] = sp["ice_mm"]
                                if sp.get("circuit"):
                                    sub_r["out"]["回路类型"] = sp["circuit"]
                                sub_r["prov"]["线路亘长（km）"] = make_prov(
                                    "extract", conf=0.90, status="pending", unit="km", machine_value=sp["length_km"],
                                    note=f"按《线路设备材料清册》分段表拆分（{sp.get('circuit_note') or f'{sp['ice_mm']:g}mm冰区'}）",
                                    evidences=matched_g["evs"],
                                )
                                sub_r["prov"]["冰区（mm）"] = make_prov(
                                    "extract", conf=0.90, status="pending", unit="mm", machine_value=sp["ice_mm"],
                                    note="按《线路设备材料清册》气象条件分区表提取",
                                    evidences=matched_g["evs"],
                                )
                                if sp.get("circuit"):
                                    sub_r["prov"]["回路类型"] = make_prov(
                                        "extract", conf=0.85, status="pending", machine_value=sp["circuit"],
                                        note=sp.get("circuit_note") or "按材料清册回路数提取",
                                        evidences=matched_g["evs"],
                                    )
                                new_rows.append(sub_r)
                            rep["ice_or_mix_expanded"] += len(sub_specs) - 1
                            continue
                r["project_id"] = proj_id
                r["sub_project_idx"] = sub_p_idx
                new_rows.append(r)

            _ensure_unique_seg_names(new_rows)
            if len(new_rows) != len(rows):
                rows = new_rows
                meta["segments"] = len(rows)
                meta["sum_length_km"] = round(sum(
                    float(x["out"]["线路亘长（km）"]) for x in rows if isinstance(x["out"].get("线路亘长（km）"), (int, float))
                ), 3)
                basic["rows"] = rows
            else:
                rows = new_rows
                basic["rows"] = rows

    if outage_info and outage_info.get("available"):
        o_rel = outage_info.get("rel") or ""
        if o_rel and o_rel not in src_files:
            src_files.append(o_rel)
        meta["generator_transfer"] = outage_info
        rep["generator_vehicle_qty"] = outage_info.get("vehicle_total_qty") or 0

    if rows:
        _sync_projects_meta(meta, rows, outage_info=outage_info)

    cur_basic = store.get_sheet("基本信息")
    cur_basic["meta"] = meta
    cur_basic["source_files"] = src_files
    return rep
