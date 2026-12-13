# -*- coding: utf-8 -*-
"""《第三册 线路停电及转供电报告》提取器——沟通记录 3.5（图 7）。

对应母版《基本信息》CS4:CU15「发电机转供」区块：
- CS4:CS9 合并为「发电车（台班）」，CT 列填数量（台班/天），CU 列填价格（万元）；
- CS10:CS15 合并为「柴油发电机」，CT 列填数量，CU 列填价格（万元）。
仅统计报告第五章「设备材料清册 / 转供措施汇总」中正式核定的保供措施，
不把现场踏勘备选建议（「建议停电跨越或采取发电车保供」）误计入工程量。
"""
from __future__ import annotations

import re

from .. import cache
from ..grid_parser import GridCellExtractor
from ..provenance import make_evidence, make_prov

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_PRICE_WAN_RE = re.compile(r"(?:发电车|发电机)[^。\n]{0,30}?(\d+(?:\.\d+)?)\s*万元")
_LINE_HDR_RE = re.compile(r"(?:^|\n)\s*[1-9一二三四五六]\s*[、.．]\s*([^\n：:]{4,55}?(?:220|110|35)kV\s*线路(?:工程)?)")


def _to_float(s: str) -> float | None:
    txt = str(s or "").strip().replace(",", "")
    if not txt or txt in ("/", "-", "—"):
        return None
    m = _NUM_RE.search(txt)
    return float(m.group(0)) if m else None


def parse_outage_transfer_pdf(pdf_path: str, rel_path: str = "", *, cache_dir=None) -> dict:
    """解析《线路停电及转供电报告》，提取发电车（台班）与柴油发电机数量及价格（万元）。"""
    doc = cache.get_doc_features(pdf_path, cache_dir=cache_dir)
    rel = (rel_path or "").replace("\\", "/")
    pages = doc.get("pages") or []

    vehicle_items: list[dict] = []
    diesel_items: list[dict] = []
    cur_line = ""
    in_summary_chapter = False
    in_gen_table = False
    day_x_band: tuple[float, float] | None = None

    for p_idx, pg in enumerate(pages):
        txt = re.sub(r"\s*\n\s*", "\n", pg.get("text") or "")
        if "第五章" in txt or "发电车转供措施汇总" in txt:
            in_summary_chapter = True
        if "审批表" in txt or "交叉跨越情况表" in txt:
            in_summary_chapter = False
            in_gen_table = False
        if not in_summary_chapter:
            continue

        # 支持跨行折行的分线路标题（如 '2、宁州变～...\n线路：'）
        flat_txt = re.sub(r"\n(?![1-9一二三四五六]\s*[、.．])", "", txt)
        for m_ln in _LINE_HDR_RE.finditer(flat_txt):
            cur_line = re.sub(r"\s+", "", m_ln.group(1))

        grid = GridCellExtractor.extract_page(pdf_path, p_idx, cache_dir=cache_dir)
        for ln in grid.get("pre_lines") or []:
            s_ln = re.sub(r"\s+", "", ln or "")
            if "发电车转供措施汇总" in s_ln:
                in_gen_table = True
            elif "电缆旁路" in s_ln or "临时电缆" in s_ln:
                in_gen_table = False

        for item in grid.get("rows") or []:
            if item.get("kind") == "banner":
                bt = re.sub(r"\s+", "", item.get("text") or "")
                if "发电车转供措施汇总" in bt:
                    in_gen_table = True
                elif "电缆" in bt and "发电" not in bt:
                    in_gen_table = False
                continue
            r = item.get("cells") or []
            if not r:
                continue
            hdr_join = "".join(re.sub(r"\s+", "", c.get("text") or "") for c in r)
            # 识别两层表头（上层含「发电车转供」「作业时」，下层子表头含「间（天）」「作业时间（天）」「耗油量」）
            if any(k in hdr_join for k in ("作业时间", "作业时", "间（天）", "耗油量", "发电车转供")):
                in_gen_table = True
                for c in r:
                    h = re.sub(r"\s+", "", c.get("text") or "")
                    if "作业时间" in h or h in ("作业时", "间（天）", "时间（天）") or "台班" in h:
                        day_x_band = (float(c["x0"]) - 6.0, float(c["x1"]) + 6.0)
                continue
            if "序号" in hdr_join and "材料名称" in hdr_join:
                in_gen_table = False
                day_x_band = None
                continue
            if not in_gen_table:
                continue

            row_txt = " ".join((c.get("text") or "").strip() for c in r)
            compact = re.sub(r"\s+", "", row_txt)
            if not any(k in compact for k in ("应急发电车", "发电车", "柴油发电机")):
                continue
            is_diesel = "柴油" in compact and "发电车" not in compact
            val = None
            if day_x_band is not None:
                for c in r:
                    xc = (float(c["x0"]) + float(c["x1"])) / 2.0
                    if day_x_band[0] <= xc <= day_x_band[1]:
                        v = _to_float(c.get("text") or "")
                        if v is not None:
                            val = v
                            break
            if val is None:
                # 兜底：跳过序号列(c[0])、作业类型列(c[1])与 10kV 跨越次数列(c[2])，取首个台班数
                nums = []
                for c in r[2:]:
                    ct = re.sub(r"\s+", "", c.get("text") or "")
                    if "KVA" in ct.upper() or "%" in ct or ct.upper().endswith("L"):
                        continue
                    v = _to_float(ct)
                    if v is not None:
                        nums.append(v)
                if len(nums) >= 2:
                    val = nums[1]
                elif nums:
                    val = nums[0]
            if val is None or val <= 0:
                continue

            m_p = _PRICE_WAN_RE.search(txt)
            price_wan = float(m_p.group(1)) if m_p else None
            rb = item.get("bbox") or [
                round(min(c["bbox"][0] for c in r), 1),
                round(min(c["bbox"][1] for c in r), 1),
                round(max(c["bbox"][2] for c in r), 1),
                round(max(c["bbox"][3] for c in r), 1),
            ]
            kv_m = re.search(r"(500|220|110|35)kV", cur_line, re.IGNORECASE)
            line_kv = f"{kv_m.group(1)}kV" if kv_m else None
            has_24h = bool(re.search(r"24\s*[hH小时]|连续24", txt))
            rec = {
                "line": cur_line or f"第{p_idx + 1}页汇总",
                "voltage_kv": line_kv,
                "kind": "柴油发电机" if is_diesel else "发电车（台班）",
                "qty": int(val) if val == int(val) else round(val, 2),
                "price_wan": price_wan,
                "has_24h_clause": has_24h,
                "page": p_idx + 1,
                "bbox": rb,
                "raw": re.sub(r"\s+", " ", row_txt).strip()[:120],
                "ev": make_evidence(
                    "停电及转供电报告·转供措施汇总", rel, page=p_idx + 1, bbox=rb,
                    raw_text=f"{cur_line}：{re.sub(r'\\s+', ' ', row_txt).strip()[:80]}",
                ),
            }
            if is_diesel:
                diesel_items.append(rec)
            else:
                vehicle_items.append(rec)

    veh_qty = sum(x["qty"] for x in vehicle_items)
    veh_price = round(sum(x["price_wan"] for x in vehicle_items if x["price_wan"] is not None), 4) if any(
        x["price_wan"] is not None for x in vehicle_items
    ) else None
    dsl_qty = sum(x["qty"] for x in diesel_items)
    dsl_price = round(sum(x["price_wan"] for x in diesel_items if x["price_wan"] is not None), 4) if any(
        x["price_wan"] is not None for x in diesel_items
    ) else None

    veh_evs = [x["ev"] for x in vehicle_items]
    dsl_evs = [x["ev"] for x in diesel_items]
    veh_trace = " + ".join(f"{x['line']}({x['qty']:g})" for x in vehicle_items)
    if len(vehicle_items) > 1:
        veh_trace = f"{veh_trace} = {veh_qty:g} 台班"

    any_24h = any(x.get("has_24h_clause") for x in vehicle_items)
    return {
        "available": True,
        "rel": rel,
        "vehicle_items": vehicle_items,
        "diesel_items": diesel_items,
        "vehicle_total_qty": veh_qty,
        "vehicle_total_price_wan": veh_price,
        "diesel_total_qty": dsl_qty if diesel_items else None,
        "diesel_total_price_wan": dsl_price,
        "prov": {
            "vehicle_qty": make_prov(
                "rollup" if len(vehicle_items) > 1 else "extract",
                conf=0.80 if vehicle_items else 0.9,
                status="pending" if vehicle_items else "empty",
                unit="台班",
                machine_value=veh_qty if vehicle_items else None,
                note=(
                    "按《线路停电及转供电报告》第五章提取报告天数候选（原文写「1天连续24h工作」，请人工核认按 1台日 还是 8h制×3台班 计取，并按独立单项工程隔离）"
                    if (vehicle_items and any_24h)
                    else ("按《线路停电及转供电报告》第五章提取，请按单项工程核认台班数" if vehicle_items else "报告未计列发电车保供台班")
                ),
                formula_trace=veh_trace,
                evidences=veh_evs,
            ),
            # Q11：缺单价时 CU 列必须置 None + status='pending'，严禁填 0
            "vehicle_price": make_prov(
                "extract",
                conf=0.85 if veh_price is not None else 0.0,
                status="pending" if (veh_qty > 0 and veh_price is None) else ("pending" if veh_price is not None else "empty"),
                unit="万元",
                machine_value=veh_price,
                note="按转供电报告提取价格，请核认" if veh_price is not None else (
                    f"已提取发电车 {veh_qty:g} 天/台班，报告未列单价/合价（万元），留空待人工补录单价（严禁填0）" if veh_qty > 0 else "无发电车费用"
                ),
                evidences=veh_evs,
            ),
            "diesel_qty": make_prov(
                "extract", conf=0.85 if diesel_items else 0.9,
                status="pending" if diesel_items else "empty",
                machine_value=dsl_qty if diesel_items else None,
                note="报告未计列柴油发电机保供" if not diesel_items else "按转供电报告提取柴油发电机数量，请核认",
                evidences=dsl_evs,
            ),
            "diesel_price": make_prov(
                "extract",
                conf=0.85 if dsl_price is not None else 0.0,
                status="pending" if (diesel_items and dsl_price is None) else ("pending" if dsl_price is not None else "empty"),
                unit="万元",
                machine_value=dsl_price,
                note="无柴油发电机费用" if not diesel_items else "请核填柴油发电机价格（万元，严禁填0）",
                evidences=dsl_evs,
            ),
        },
    }
