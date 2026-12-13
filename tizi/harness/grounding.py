# -*- coding: utf-8 -*-
"""防幻觉确定性守卫：引用锚定校验（Citation Grounding）、物理值域守卫与逐页行数对齐校验。"""
from __future__ import annotations

import re
from typing import Any, Optional

_WS_PUNCT_RE = re.compile(r"[\s\u3000,，。.;；:：、()（）\[\]【】'\"“”`]+")

# 工程核心数值字段的物理值域守卫（同时服务 N2 自检、N3-S 语义抽取与 N6 详图重读）
PHYSICAL_RANGES: dict[str, tuple[float, float]] = {
    "呼称高": (6.0, 120.0),
    "杆塔.全高（m）": (8.0, 160.0),
    "杆塔.全重(t)": (0.3, 220.0),
    "全重": (0.3, 220.0),
    "基础.砼量(m³)": (0.2, 500.0),
    "基础钢筋量（kg）.HRB400": (0.0, 200000.0),
    "基础钢筋量（kg）.HPB300": (0.0, 200000.0),
    "推荐": (1.0, 50000.0),
    "推荐电阻率": (1.0, 50000.0),
    "线路亘长（km）": (0.01, 500.0),
    "人力运距（km）": (0.0, 100.0),
    "汽车运距（km）": (0.0, 300.0),
    "冰区（mm）": (0.0, 60.0),
    "平均海拔高程（m）": (0.0, 6000.0),
}


def norm_for_match(text: str) -> str:
    """去除空白与标点并转小写，用于鲁棒原文子串锚定。"""
    return _WS_PUNCT_RE.sub("", str(text or "")).lower()


def verify_quote_in_text(
    raw_quote: str,
    source_text: str,
    *,
    anchor_keyword: str = "",
    page_words: Optional[list[Any]] = None,
    max_row_dy: float = 20.0,
) -> bool:
    """验证大模型输出的 raw_quote 是否真实按序存在于局部窗口原文中，可选校验同行空间邻近度（防跨行张冠李戴）。"""
    q = norm_for_match(raw_quote)
    if len(q) < 2:
        return False
    src = norm_for_match(source_text)
    if not src:
        return False

    # 1) 顺序与局部窗口校验：若非连续子串，词元必须在紧凑局部窗口（≤ max(80, 3*len(q)) 字符）内按序命中 ≥80%
    if q not in src:
        tokens = re.findall(r"[a-z0-9./-]+|[\u4e00-\u9fff]{2,}", q)
        if not tokens:
            return False
        win_len = max(80, len(q) * 3)
        starts = [m.start() for m in re.finditer(re.escape(tokens[0]), src)]
        if not starts and len(tokens) > 1:
            starts = [m.start() for m in re.finditer(re.escape(tokens[1]), src)]
        window_ok = False
        for st_pos in starts[:12]:
            window = src[max(0, st_pos - 20) : st_pos + win_len]
            pos = 0
            ordered_hits = 0
            for tk in tokens:
                idx = window.find(tk, pos)
                if idx >= 0:
                    ordered_hits += 1
                    pos = idx + len(tk)
            if (ordered_hits / float(len(tokens))) >= 0.8:
                window_ok = True
                break
        if not window_ok:
            return False

    # 2) 可选同行空间邻近度守卫：校验引文关键数值词与行锚点词（如塔号/线路段名）位于同一水平行带
    if anchor_keyword and page_words:
        anc_norm = norm_for_match(anchor_keyword)
        num_tokens = re.findall(r"\d+(?:\.\d+)?", str(raw_quote))
        anc_ys = [float(w[1]) for w in page_words if len(w) >= 5 and anc_norm and anc_norm in norm_for_match(str(w[4]))]
        if anc_ys and num_tokens:
            target_num = num_tokens[0]
            val_ys = [float(w[1]) for w in page_words if len(w) >= 5 and target_num in str(w[4])]
            if val_ys and not any(abs(ay - vy) <= max_row_dy for ay in anc_ys for vy in val_ys):
                return False

    return True


def locate_quote_bbox(
    pages: list[dict[str, Any]],
    page_indices: list[int],
    raw_quote: str = "",
    fallback_keywords: tuple[str, ...] = (),
) -> tuple[int, Optional[list[float]]]:
    """根据 raw_quote 或关键词在解析页词表中反查精确页码（1-based）与 PDF bbox。"""
    if not pages:
        return 1, None
    valid_indices = [pi for pi in page_indices if 0 <= pi < len(pages)]
    if not valid_indices:
        valid_indices = list(range(min(len(pages), 10)))

    # 构造候选锚定词（优先较长的型号/数值/关键短语）
    cand_tokens: list[str] = []
    if raw_quote:
        for tk in re.findall(r"[A-Za-z0-9./×-]+|[\u4e00-\u9fff]{2,8}", str(raw_quote)):
            if len(tk) >= 2 and tk not in cand_tokens:
                cand_tokens.append(tk)
        cand_tokens.sort(key=len, reverse=True)
    for kw in fallback_keywords:
        if kw and kw not in cand_tokens:
            cand_tokens.append(kw)

    for pi in valid_indices:
        words = pages[pi].get("words") or []
        if not words:
            continue
        for tk in cand_tokens[:8]:
            hits = [w for w in words if tk in str(w[4])]
            if hits:
                y0 = hits[0][1]
                near = [w for w in words if abs(w[1] - y0) <= 8.0] or hits
                bbox = [
                    round(min(w[0] for w in near), 1),
                    round(min(w[1] for w in near), 1),
                    round(max(w[2] for w in near), 1),
                    round(max(w[3] for w in near), 1),
                ]
                return pi + 1, bbox

    return valid_indices[0] + 1, None


def verify_physical_range(field_name: str, value: Any) -> tuple[bool, str]:
    """确定性物理值域守卫：拦截违背工程常识的幻觉数值。"""
    if field_name not in PHYSICAL_RANGES or value in (None, ""):
        return True, ""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return False, f"{field_name}='{value}' 非有效数值"
    lo, hi = PHYSICAL_RANGES[field_name]
    if not (lo <= num <= hi):
        return False, f"{field_name}={num:g} 超出工程物理合理区间 [{lo}, {hi}]"
    return True, ""


def check_row_alignment(input_row_ids: list[str], extracted_row_ids: list[str]) -> dict[str, Any]:
    """Tier 3 逐页提取行数对齐校验：识别漏行与凭空编造的非法 row_id。"""
    in_set = {str(x).strip() for x in (input_row_ids or []) if str(x).strip()}
    out_list = [str(x).strip() for x in (extracted_row_ids or []) if str(x).strip()]
    out_set = set(out_list)
    missing = sorted(in_set - out_set)
    invented = sorted(out_set - in_set)
    coverage = round(len(in_set & out_set) / float(max(1, len(in_set))), 3)
    return {
        "input_count": len(in_set),
        "extracted_count": len(out_set),
        "coverage": coverage,
        "missing_row_ids": missing,
        "invented_row_ids": invented,
        "passed": len(invented) == 0 and coverage >= 0.7,
    }
