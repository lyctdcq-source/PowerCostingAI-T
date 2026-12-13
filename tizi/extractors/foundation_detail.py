# -*- coding: utf-8 -*-
"""《基础施工详图》材料汇总表与《编制说明》各塔位混凝土护壁工程量明细表解析器。

核心能力：
1. 针对 T3 纯矢量《基础结构图 / 基础详图》PDF：
   - 基于矢量横纵线段自动框定材料汇总子表（不依赖固定右半幅裁剪，兼容任意象限布置）；
   - 调用 `ocr_layout.ocr_multi_pdf_regions` 单进程批量识别并按 SHA-256 缓存；
   - 利用汇总表内生代数守恒（`本体砼 + 垫层砼 = 砼合计`、`HRB400 + HPB300 + 其他钢材 = 钢材合计`）
     自动校验与修复窄体字识别噪声，同时提取垫层/本体附加混凝土；
   - 兼容设计卷命名简写别名（如 `GZ24168` ↔ `GZZ24168`）。
2. 针对《杆塔及基础配置明细表编制说明》中的 T2 表格《各塔位混凝土护壁工程量明细表》：
   - 逐塔提取 A/B/C/D 四腿护壁高度(m)、有筋护壁混凝土(m³)与护壁钢筋(kg)，与结构材料表基准闭环；
   - 解析基础通用说明中的默认立柱外露高度（如未注最小埋深时外露 0.2m）。
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

try:
    import pymupdf
except ImportError:  # PyMuPDF < 1.24 兼容
    import fitz as pymupdf  # type: ignore[no-redef]

from .. import cache, ocr_layout
from ..grid_parser import GridCellExtractor
from ..provenance import UnitConverter
from ..relation.survey_relations import load_aux_rules

_STRICT_DOT_TRANS = str.maketrans({"·": ".", "．": ".", "。": "."})
_LIGATURE_MAP = (
    ("引", "31"),
    ("弱", "33"),
    ("弘", "34"),
)
_FDN_TITLE_MODEL_RE = re.compile(
    r"(?:^|[-_\s])([A-Z]{1,4}\d{3,6}(?:\([0-9.]+\))?)(?:基?础(?:结构|详|施工)图)",
    re.IGNORECASE,
)
_PAGE_TITLE_MODEL_RE = re.compile(
    r"([A-Z]{1,4}\d{3,6}(?:\([0-9.]+\))?)\s*(?:型)?基?础(?:结构|详|施工|配筋)?图",
    re.IGNORECASE,
)
_PAGE_LABEL_MODEL_RE = re.compile(
    r"(?:基础型号|基础代号|图\s*名|型\s*号|代\s*号)\s*[：:=]?\s*([A-Z]{1,4}\d{3,6}(?:\([0-9.]+\))?)",
    re.IGNORECASE,
)
_PAGE_STD_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])((?:GZZ|GZ|WK|WZ|TW|LH|YS|QG|DB|TJ|BF|L)\d{3,6}(?:\([0-9.]+\))?)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_PAGE_SKIP_TITLE_RE = re.compile(
    r"(?:混凝土护壁|护壁详图|保护帽|爬梯|排水沟|挡土墙|跟开表|根开表|拉线盘|地脚螺栓|图纸目录|设计总说明)"
)
_TOWER_ID_RE = re.compile(r"^N?[A-Z]{1,2}\d+[A-Z]?$", re.IGNORECASE)
_OUTCROP_NOTE_RE = re.compile(
    r"(?:未标注最小埋深时[，,]?\s*基础外露高度为|基础立柱露出自然地面至少)\s*(\d+(?:\.\d+)?)\s*(?:米|m)",
    re.IGNORECASE,
)
_VALID_FDN_TYPE_ENUMS = {
    "大板式", "阶梯式", "插入式", "刚性基础", "桩承台",
    "基础联系梁", "挖孔桩基础", "掏挖基础", "岩石嵌固基础",
}


def _strip_thousand_commas(s: str) -> str:
    return re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", str(s or "").strip())


def _parse_floats_strict(s: str) -> list[float]:
    """严格数值解析：仅接受前后无汉字/字母/残损小数点粘连的完整干净数字，严禁截取粘连词的小数尾段（如 '14引.68' 禁截出 68）。"""
    txt = _strip_thousand_commas(s).translate(_STRICT_DOT_TRANS)
    txt = re.sub(r"(?<=\d)，(?=\d{1,2}(?:\D|$))", ".", txt)
    out: list[float] = []
    for m in re.finditer(r"(?<![A-Za-z0-9.\u4e00-\u9fff])\d+(?:\.\d+)?(?![A-Za-z0-9.\u4e00-\u9fff])", txt):
        # 检查紧邻小数点前是否紧贴了汉字或字母（如 '引.52' 中 '.' 前是汉字）
        st, ed = m.start(), m.end()
        if st >= 2 and txt[st - 1] == "." and re.match(r"[A-Za-z\u4e00-\u9fff]", txt[st - 2]):
            continue
        try:
            out.append(float(m.group(0)))
        except ValueError:
            pass
    return out


def _parse_floats_ligature_candidates(s: str) -> list[float]:
    """窄体字粘连候选解析（仅在表内代数守恒严格成立时方可采信，且标记为 ocr_repaired）。"""
    txt = _strip_thousand_commas(s).translate(_STRICT_DOT_TRANS)
    txt = re.sub(r"(?<=\d)，(?=\d{1,2}(?:\D|$))", ".", txt)
    for k, v in _LIGATURE_MAP:
        txt = txt.replace(k, v)
    txt = re.sub(r"(?<=\d)J(?=\d)", "3", txt)
    txt = re.sub(r"(?<=\d)[Oo](?=\d)", "0", txt)
    out: list[float] = []
    for m in re.finditer(r"(?<![A-Za-z0-9.\u4e00-\u9fff])\d+(?:\.\d+)?(?![A-Za-z0-9.\u4e00-\u9fff])", txt):
        st = m.start()
        if st >= 2 and txt[st - 1] == "." and re.match(r"[A-Za-z\u4e00-\u9fff]", txt[st - 2]):
            continue
        try:
            out.append(float(m.group(0)))
        except ValueError:
            pass
    return out


def detect_adaptive_table_bbox(
    pdf_path: str,
    page_idx: int = 0,
    *,
    cache_dir=None,
) -> tuple[tuple[float, float, float, float], list[float]]:
    """全幅扫描矢量网格线聚簇，定位材料汇总表外框与水平分隔线（使用 PyMuPDF C 级 get_cdrawings + 磁盘缓存，提速 3.5×~1000×）。"""
    import json as _json

    st = os.stat(pdf_path)
    ckey = f"fdn_bbox_v1_{st.st_size}_{st.st_mtime_ns}_{page_idx}_{Path(pdf_path).stem[:24]}.json"
    cpaths = ocr_layout._cache_paths(cache_dir, ckey)
    cached = ocr_layout._read_cached_json(cpaths)
    if isinstance(cached, dict) and isinstance(cached.get("box"), list) and len(cached["box"]) == 4:
        return tuple(float(v) for v in cached["box"]), [float(y) for y in (cached.get("ys") or [])]

    with pymupdf.open(pdf_path) as doc:
        pg = doc[page_idx]
        pw, ph = float(pg.rect.width), float(pg.rect.height)
        y_limit = ph * 0.72
        x_right_min = pw * 0.62
        max_len = pw * 0.78
        right_hs: list[tuple[float, float, float]] = []
        all_segments: list[tuple[float, float, float]] = []
        # 使用 get_cdrawings() 避免构造百万级 Python Point/Rect 对象，并按外包框 O(1) 过滤 99.8% 细碎 CAD 笔画
        draws = pg.get_cdrawings() if hasattr(pg, "get_cdrawings") else pg.get_drawings()
        for dr in draws:
            rc = dr.get("rect")
            if rc is not None:
                rx0, ry0, rx1, ry1 = float(rc[0]), float(rc[1]), float(rc[2]), float(rc[3])
                if (rx1 - rx0) < 160.0 or ry0 >= y_limit:
                    continue
            for it in dr.get("items") or ():
                if it[0] != "l":
                    continue
                p1, p2 = it[1], it[2]
                y1_v = float(p1[1]) if isinstance(p1, tuple) else float(p1.y)
                y2_v = float(p2[1]) if isinstance(p2, tuple) else float(p2.y)
                if abs(y1_v - y2_v) >= 0.8 or max(y1_v, y2_v) >= y_limit:
                    continue
                x1_v = float(p1[0]) if isinstance(p1, tuple) else float(p1.x)
                x2_v = float(p2[0]) if isinstance(p2, tuple) else float(p2.x)
                x_lo, x_hi = (x1_v, x2_v) if x1_v <= x2_v else (x2_v, x1_v)
                length = x_hi - x_lo
                if x_lo > x_right_min and length >= 200.0:
                    right_hs.append((round(y1_v, 1), round(x_lo, 1), round(x_hi, 1)))
                if 160.0 <= length <= max_len:
                    all_segments.append((round(y1_v, 1), round(x_lo, 1), round(x_hi, 1)))

    # 优先采用标准图纸右中上钢筋/材料汇总表带（y < 0.72*ph 严格避开底部图签）；若非右上版式则回退全幅横线聚簇
    chosen = right_hs
    if len(chosen) < 4:
        if not all_segments:
            box_fb = (round(pw * 0.65, 1), 15.0, round(pw * 0.99, 1), round(ph * 0.58, 1))
            ocr_layout._write_cached_json(cpaths, {"box": list(box_fb), "ys": []})
            return box_fb, []
        clusters: list[list[tuple[float, float, float]]] = []
        for seg in sorted(all_segments, key=lambda s: (s[1] + s[2]) / 2.0):
            cx = (seg[1] + seg[2]) / 2.0
            placed = False
            for cl in clusters:
                cl_cx = sum((x[1] + x[2]) / 2.0 for x in cl) / len(cl)
                if abs(cx - cl_cx) <= pw * 0.22:
                    cl.append(seg)
                    placed = True
                    break
            if not placed:
                clusters.append([seg])
        chosen = max(clusters, key=len)

    x0 = min(h[1] for h in chosen)
    x1 = max(h[2] for h in chosen)
    ys: list[float] = []
    for y, _, _ in sorted(chosen):
        if not ys or abs(y - ys[-1]) > 3.0:
            ys.append(y)

    y_top = ys[max(0, len(ys) - 6)] - 5.0
    y_bot = ys[-1] + 3.0
    box = (
        max(2.0, x0 - 2.0),
        max(5.0, y_top),
        min(pw - 2.0, x1 + 2.0),
        min(ph - 5.0, y_bot),
    )
    ocr_layout._write_cached_json(cpaths, {"box": list(box), "ys": ys})
    return box, ys


def convert_dim_mm_to_m(val: float | str | None, unit: str = "") -> tuple[float | None, str]:
    """将施工图尺寸标注统一换算为 m（支持显式 `mm` 单位或 >50 毫米整数标注自动 `÷ 1000`）。"""
    if val in (None, ""):
        return None, ""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        fval = float(val)
        u_clean = str(unit or "").strip().lower()
    else:
        s = str(val).strip()
        m = re.search(r"(\d+(?:\.\d+)?)\s*(mm|cm|m|毫米|厘米|米)?", s, re.IGNORECASE)
        if not m:
            return None, ""
        fval = float(m.group(1))
        u_clean = (m.group(2) or str(unit or "")).strip().lower()
    if fval <= 0:
        return None, ""
    if u_clean in ("mm", "毫米") or (not u_clean and fval >= 50.0):
        out_m, trace = UnitConverter.convert(fval, "mm", "m", 3)
        return out_m, trace
    if u_clean in ("cm", "厘米"):
        out_m = round(fval / 100.0, 3)
        return out_m, f"{fval:g} cm ÷ 100 = {out_m:g} m"
    out_m = round(fval, 3)
    return out_m, f"{out_m:g} m"


def merge_other_steel_into_rebar(
    hrb400_kg: float | None,
    hpb300_kg: float | None,
    other_steel_kg: float | None,
    *,
    target: str = "HPB300",
) -> dict:
    """将基础施工图材料表「其他钢材」（如护板 Q235）按配置目标列归并至 HPB300 或 HRB400，并输出清晰算式轨迹。"""
    tgt = str(target or "HPB300").strip().upper()
    if tgt not in ("HPB300", "HRB400"):
        tgt = "HPB300"
    other = round(float(other_steel_kg or 0.0), 2)
    hrb_orig = round(float(hrb400_kg), 2) if hrb400_kg is not None else None
    hpb_orig = round(float(hpb300_kg), 2) if hpb300_kg is not None else None
    hrb_out = hrb_orig
    hpb_out = hpb_orig
    merged = False
    trace = ""

    if other > 0.0:
        merged = True
        if tgt == "HRB400":
            base_v = hrb_orig or 0.0
            hrb_out = round(base_v + other, 2)
            trace = f"HRB400({base_v:g}) + 其他钢材({other:g}) = {hrb_out:g} kg"
        else:
            base_v = hpb_orig or 0.0
            hpb_out = round(base_v + other, 2)
            trace = f"HPB300({base_v:g}) + 其他钢材({other:g}) = {hpb_out:g} kg"

    return {
        "hrb400_kg": hrb_out,
        "hpb300_kg": hpb_out,
        "hrb400_orig_kg": hrb_orig,
        "hpb300_orig_kg": hpb_orig,
        "other_steel_kg": other,
        "merge_target": tgt,
        "merged": merged,
        "formula_trace": trace,
    }


def _infer_dimensions_from_code(code: str, fdn_type: str = "") -> dict[str, float | str | None]:
    """从标准代号（如 WK1490(8.5) / WZ1050 / TW1280 / GZZ24140 / L3232 / LH10030）提取物理几何尺寸。

    20261208 纠偏（GAP-LIB-03）：
    - `WK` / `WZ` 人工挖孔灌注桩与 `GZZ` / `GZ` 机械钻孔灌注桩统一归入 **灌注桩 `M~O` 列**（`pile_d` / `pile_l` / `pile_branch`）；
    - `TW` 掏挖基础 / `YS` / `QG` 岩石嵌固基础归入 **原状土 `F~H` 列**；
    - `L` / `LH` 大开挖/联合基础归入 **重力式 `I~L` 列**；
    - 严格三选一互斥！
    """
    dims: dict[str, float | str | None] = {
        "orig_h": None, "orig_d": None, "orig_head_h": None,
        "grav_l": None, "grav_w": None, "grav_d": None, "grav_col_w": None,
        "pile_d": None, "pile_l": None, "pile_branch": None,
    }
    raw_up = str(code or "").replace("（", "(").replace("）", ")").strip().upper()
    m_br = re.search(r"\((\d+(?:\.\d+)?)\)", raw_up)
    bracket_len = round(float(m_br.group(1)), 3) if m_br else None
    base = raw_up.split("(", 1)[0].strip()

    # 1) 灌注桩组（M~O）：机械钻孔灌注桩 GZZ/GZ 与人工挖孔灌注桩 WK/WZ
    m_pile = re.match(r"^(?:GZZ|GZ|WK|WZ)(\d{2})(\d{2,3})$", base)
    if m_pile:
        dims["pile_d"] = round(int(m_pile.group(1)) / 10.0, 2)
        base_len = round(int(m_pile.group(2)) / 10.0, 2)
        dims["pile_l"] = bracket_len if bracket_len is not None else base_len
        dims["pile_branch"] = "否"
        return dims

    # 2) 原状土组（F~H）：掏挖基础 TW / 岩石嵌固基础 YS/QG
    m_orig = re.match(r"^(TW|YS|QG)(\d{2})(\d{2,3})$", base)
    if m_orig:
        kind, d_s, h_s = m_orig.group(1), m_orig.group(2), m_orig.group(3)
        d_m = round(int(d_s) / 10.0, 2)
        dims["orig_d"] = d_m
        dims["orig_h"] = bracket_len if bracket_len is not None else round(int(h_s) / 10.0, 2)
        dims["orig_head_h"] = round(d_m + 0.2, 2) if kind == "TW" else 0.0
        return dims

    # 3) 重力式组（I~L）：直柱大板/阶梯 L / 联合基础 LH
    m_slab = re.match(r"^L(\d{2})(\d{2})$", base)
    if m_slab:
        b_m = round(int(m_slab.group(1)) / 10.0, 2)
        h_m = round(int(m_slab.group(2)) / 10.0, 2)
        dims["grav_l"] = b_m
        dims["grav_w"] = b_m
        dims["grav_d"] = h_m
        return dims
    m_lh = re.match(r"^LH(\d{3})(\d{2})$", base)
    if m_lh:
        dims["grav_l"] = round(int(m_lh.group(1)) / 10.0, 2)
        dims["grav_d"] = round(int(m_lh.group(2)) / 10.0, 2)
        return dims
    return dims


def parse_notes_semantics(notes_text: str) -> dict:
    """解析基础施工图右侧「说明」文字框语义（一级判定基础类型、混凝土标号、加灌长度、挤扩支盘、重力式立柱宽等）。"""
    txt = str(notes_text or "").strip()
    res: dict = {
        "fdn_type": None,
        "fdn_type_pending": True,
        "fdn_type_note": "",
        "is_drilled_pile": False,
        "is_manual_dug_pile": False,
        "concrete_grade": None,
        "pile_branch": None,
        "overpour_m": None,
        "grav_col_w_m": None,
        "raw_notes": txt[:400],
    }
    if not txt:
        return res

    # 1) 基础类型两级语义映射（严格对齐 9 项母版枚举）
    if re.search(r"(机械钻孔|旋挖钻孔|钻孔灌注桩|冲孔灌注桩)", txt):
        res["fdn_type"] = None
        res["fdn_type_pending"] = True
        res["is_drilled_pile"] = True
        res["fdn_type_note"] = "施工图说明为钻孔灌注桩（母版 B 列 9 项下拉无直接对应项），留空标 pending 请人工确认下拉项"
    elif re.search(r"(人工挖孔(?:灌注)?桩|挖孔桩基础|挖孔桩)", txt):
        res["fdn_type"] = "挖孔桩基础"
        res["fdn_type_pending"] = False
        res["is_manual_dug_pile"] = True
        res["fdn_type_note"] = "由基础施工图右侧「说明」文字确认：人工挖孔灌注桩 → 挖孔桩基础"
    elif re.search(r"(掏挖(?:扩底)?基础|全掏挖|半掏挖)", txt):
        res["fdn_type"] = "掏挖基础"
        res["fdn_type_pending"] = False
        res["fdn_type_note"] = "由基础施工图右侧「说明」文字确认：掏挖基础"
    elif re.search(r"(岩石嵌固|嵌固式基础|岩石锚桩)", txt):
        res["fdn_type"] = "岩石嵌固基础"
        res["fdn_type_pending"] = False
        res["fdn_type_note"] = "由基础施工图右侧「说明」文字确认：岩石嵌固基础"
    elif re.search(r"(阶梯式|阶梯型|台阶式基础)", txt):
        res["fdn_type"] = "阶梯式"
        res["fdn_type_pending"] = False
        res["fdn_type_note"] = "由基础施工图右侧「说明」文字确认：阶梯式"
    elif re.search(r"(大板式|直柱板式|板式基础|直柱大板)", txt):
        res["fdn_type"] = "大板式"
        res["fdn_type_pending"] = False
        res["fdn_type_note"] = "由基础施工图右侧「说明」文字确认：大板式"
    elif re.search(r"(插入式|斜插式|角钢插入)", txt):
        res["fdn_type"] = "插入式"
        res["fdn_type_pending"] = False
        res["fdn_type_note"] = "由基础施工图右侧「说明」文字确认：插入式"
    elif re.search(r"(刚性基础)", txt):
        res["fdn_type"] = "刚性基础"
        res["fdn_type_pending"] = False
        res["fdn_type_note"] = "由基础施工图右侧「说明」文字确认：刚性基础"
    elif re.search(r"(桩承台|高桩承台|低桩承台)", txt):
        res["fdn_type"] = "桩承台"
        res["fdn_type_pending"] = False
        res["fdn_type_note"] = "由基础施工图右侧「说明」文字确认：桩承台"
    elif re.search(r"(基础联系梁|连系梁)", txt):
        res["fdn_type"] = "基础联系梁"
        res["fdn_type_pending"] = False
        res["fdn_type_note"] = "由基础施工图右侧「说明」文字确认：基础联系梁"

    # 2) 混凝土标号（兼容 C25/C30/C35/C30灌）
    m_gr = re.search(r"(?:基础(?:本体)?混凝土(?:强度等级)?(?:采用|为|[:：])?\s*)?(C(?:15|20|25|30|35|40|45)(?:灌)?)", txt, re.IGNORECASE)
    if m_gr:
        g_cand = m_gr.group(1).upper()
        # 避免误把 C15 垫层标号当作本体标号
        if g_cand != "C15" or "垫层" not in txt[max(0, m_gr.start() - 10):m_gr.end() + 10]:
            res["concrete_grade"] = g_cand

    # 3) 挤扩支盘桩
    if "挤扩支盘" in txt:
        res["pile_branch"] = "否" if any(k in txt for k in ("非挤扩", "不采用挤扩", "无挤扩")) else "是"

    # 4) 灌注桩加灌长度（mm → m 自动换算）
    m_ov = re.search(r"(?:超灌|加灌)(?:长度|高度)?(?:不小于|不少于|为|=|:|：)?\s*(\d+(?:\.\d+)?)\s*(mm|cm|m|毫米|米)", txt, re.IGNORECASE)
    if m_ov:
        ov_m, _ = convert_dim_mm_to_m(m_ov.group(1), m_ov.group(2))
        if ov_m is not None and 0.0 < ov_m <= 5.0:
            res["overpour_m"] = ov_m

    # 5) 重力式立柱宽（mm → m 自动换算，直接支撑勘测表云南 2021 永久占地公式！）
    m_cw = re.search(r"(?:立柱|主柱)(?:截面)?(?:宽度?|尺寸)(?:为|=|:|：)?\s*(\d+(?:\.\d+)?)(?:\s*[×xX*]\s*\d+(?:\.\d+)?)?\s*(mm|cm|m|毫米|米)?", txt, re.IGNORECASE)
    if m_cw:
        cw_m, _ = convert_dim_mm_to_m(m_cw.group(1), m_cw.group(2) or "")
        if cw_m is not None and 0.2 <= cw_m <= 4.0:
            res["grav_col_w_m"] = cw_m

    return res


def extract_notes_box_text(
    pdf_path: str,
    page_idx: int = 0,
    *,
    table_box: tuple[float, float, float, float] | None = None,
    cache_dir=None,
) -> tuple[str, list[float]]:
    """裁剪并提取基础施工图右侧「说明」文字框（优先原生矢量文字层，纯矢量无文字层回退离线 OCR）。"""
    if not pdf_path or not os.path.isfile(pdf_path):
        return "", []
    try:
        with pymupdf.open(pdf_path) as doc:
            pg = doc[page_idx]
            pw, ph = float(pg.rect.width), float(pg.rect.height)
            # 右侧说明框一般位于右上材料表下方至右下角图签上方
            x0 = round(table_box[0], 1) if table_box else round(pw * 0.62, 1)
            y0 = round(min(ph * 0.72, table_box[3] + 2.0), 1) if table_box else round(ph * 0.42, 1)
            x1 = round(pw * 0.99, 1)
            y1 = round(ph * 0.86, 1)
            if y1 - y0 < 40.0:
                y0 = round(ph * 0.42, 1)
            note_box = [x0, y0, x1, y1]
            clip = pymupdf.Rect(*note_box)
            embedded = (pg.get_text("text", clip=clip) or "").strip()
            if len(embedded) >= 8:
                return embedded, note_box
            # 兜底检查全页原生文字层中的「说明」块（兼容非右上角排布的原生文字 PDF）
            full_txt = (pg.get_text("text") or "").strip()
            if len(full_txt) >= 12 and "说明" in full_txt:
                m_note = re.search(r"(说明[：:\s][\s\S]{6,600})", full_txt)
                if m_note:
                    return m_note.group(1).strip(), note_box
            if len(full_txt) >= 12:
                # 本页具备原生文字层但无说明框，无需触发 OCR
                return "", note_box
    except Exception:  # noqa: BLE001
        return "", []

    if ocr_layout.available():
        try:
            outs = ocr_layout.ocr_multi_pdf_regions(
                [(pdf_path, page_idx, tuple(note_box))],
                dpi=300,
                preprocess="none",
                cache_dir=cache_dir,
            )
            lines = outs[0] if outs else []
            txt = "\n".join(str(ln.get("text") or "").strip() for ln in lines if ln.get("text"))
            return txt.strip(), note_box
        except Exception:  # noqa: BLE001
            pass
    return "", note_box


def extract_vlm_shape_and_dims(
    pdf_path: str,
    entity_id: str,
    *,
    page_idx: int = 0,
    gateway=None,
    workspace=None,
    missing_fields: list[str] | None = None,
) -> dict:
    """可选调用 `vlm_reader.vlm_visual_read` 识别基础几何形状（9 项基础类型）与结构立面/平面图尺寸（`mm → m`，含重力式立柱宽）。"""
    if gateway is None or not getattr(gateway, "configured", False):
        return {}
    try:
        from ..tools.vlm_reader import vlm_visual_read
    except Exception:  # noqa: BLE001
        return {}

    req_fields = missing_fields or [
        "基础类型", "重力式.底板长(m)", "重力式.底板宽(m)", "重力式.基础深度(m)", "重力式.立柱宽(m)",
        "灌注桩.桩直径(m)", "灌注桩.桩长(m)", "原状土.基础全高(m)", "原状土.基础直径(m)", "原状土.扩大头高度(m)",
    ]
    try:
        tr = vlm_visual_read(
            workspace=workspace,
            entity_id=entity_id,
            target_schema_id="foundation_detail",
            missing_fields=req_fields,
            constraint_hints="识别基础几何形状并映射至9项标准基础类型；读取结构立面/平面图尺寸标注（含重力式立柱宽），如实标注单位 mm 或 m。",
            pdf_path=pdf_path,
            doc_id=entity_id,
            page=page_idx,
            gateway=gateway,
        )
    except Exception:  # noqa: BLE001
        return {}

    if not getattr(tr, "ok", False) or not isinstance(getattr(tr, "data", None), dict):
        return {}

    field_to_key = {
        "原状土.基础全高(m)": "orig_h",
        "基础全高": "orig_h",
        "原状土.基础直径(m)": "orig_d",
        "基础直径": "orig_d",
        "原状土.扩大头高度(m)": "orig_head_h",
        "扩大头高度": "orig_head_h",
        "重力式.底板长(m)": "grav_l",
        "底板长": "grav_l",
        "重力式.底板宽(m)": "grav_w",
        "底板宽": "grav_w",
        "重力式.基础深度(m)": "grav_d",
        "基础深度": "grav_d",
        "重力式.立柱宽(m)": "grav_col_w",
        "立柱宽": "grav_col_w",
        "主柱宽": "grav_col_w",
        "灌注桩.桩直径(m)": "pile_d",
        "桩直径": "pile_d",
        "灌注桩.桩长(m)": "pile_l",
        "桩长": "pile_l",
    }

    parsed: dict = {"dims": {}, "traces": {}, "vlm_used": True}
    for prop in tr.data.get("proposals") or []:
        fname = str(prop.get("field") or "").strip()
        val = prop.get("value")
        unit = str(prop.get("unit") or "").strip()
        if fname == "基础类型" and str(val or "").strip() in _VALID_FDN_TYPE_ENUMS:
            parsed["fdn_type"] = str(val).strip()
            parsed["fdn_type_pending"] = True
            parsed["fdn_type_source"] = "vlm"
        elif fname in field_to_key and val not in (None, ""):
            m_val, m_trace = convert_dim_mm_to_m(val, unit)
            if m_val is not None:
                dk = field_to_key[fname]
                parsed["dims"][dk] = m_val
                parsed["traces"][dk] = f"VLM读图({m_trace})"
    return parsed


def _guess_fdn_type(code: str, *, has_step: bool = False, legend_map: dict[str, str] | None = None) -> tuple[str | None, bool]:
    """返回 (基础类型合法枚举或 None, 是否需标 pending 待人工核认)，严格对齐母版 B 列 9 项字典（#30 Q07）。"""
    c = (code or "").upper()
    if c.startswith(("GZZ", "GZ")):
        # #30 Q07：母版 B 列字典不含「灌注桩基础」，严禁写非法词或硬映射「桩承台」，B 列留空标 pending
        return None, True
    if c.startswith(("L", "LH", "DB", "BF", "TJ")):
        # #30 Q07：大开挖无台阶证据时 B 留空标 pending（候选大板式/阶梯式写 note）
        return ("阶梯式" if has_step else None), True
    if legend_map:
        _VALID_B = {
            "大板式", "阶梯式", "插入式", "刚性基础", "桩承台",
            "基础联系梁", "挖孔桩基础", "掏挖基础", "岩石嵌固基础",
        }
        for pfx in sorted(legend_map.keys(), key=len, reverse=True):
            if c.startswith(pfx):
                mapped = legend_map[pfx]
                return (mapped, False) if mapped in _VALID_B else (None, True)
    if c.startswith("TW"):
        return "掏挖基础", False
    if c.startswith(("WK", "WZ")):
        return "挖孔桩基础", False
    if c.startswith(("YS", "QG")):
        return "岩石嵌固基础", False
    return None, True


def _pick_num_pair(text_list: list[str], strip_rx: re.Pattern | None = None, *, lo: float = 0.01, hi: float = 50000.0) -> tuple[float | None, float | None]:
    """同时提取严格数值与窄体粘连候选数值：(strict_val, ligature_cand_val)。"""
    s_vals: list[float] = []
    c_vals: list[float] = []
    for raw in text_list:
        t = strip_rx.sub("", raw) if strip_rx else raw
        for v in _parse_floats_strict(t):
            if lo <= v <= hi:
                s_vals.append(v)
        for v in _parse_floats_ligature_candidates(t):
            if lo <= v <= hi:
                c_vals.append(v)
    return (s_vals[-1] if s_vals else None), (c_vals[-1] if c_vals else None)


_STEEL_STRIP_RX = re.compile(r"[HP]*RB\s*[345][0O]{2}|[HP]*PB\s*[3J][0O]{2}|Q2\S*", re.IGNORECASE)
_CONC_STRIP_RX = re.compile(r"C\s*[1234][05O]|CI5|M3\)|M3）|M³", re.IGNORECASE)


def _match_model_from_text(text: str) -> str | None:
    """从图签/页眉/原生文字层提取基础型号（支持括号桩长变体如 `WK1490(8.5)`）。"""
    s = str(text or "").replace("（", "(").replace("）", ")").strip()
    if not s:
        return None
    for rx in (_PAGE_TITLE_MODEL_RE, _PAGE_LABEL_MODEL_RE, _PAGE_STD_CODE_RE):
        m = rx.search(s)
        if m:
            return m.group(1).strip().upper()
    return None


def _extract_page_foundation_model(
    pg,
    *,
    pdf_path: str,
    page_idx: int,
    cache_dir=None,
) -> str | None:
    """从多页合订本/无型号文件名 PDF 单页提取基础型号：优先右下角图签 → 页眉 → 全页原生文字层 → 离线 OCR 兜底。"""
    pw, ph = float(pg.rect.width), float(pg.rect.height)
    tb_rect = pymupdf.Rect(pw * 0.52, ph * 0.72, pw, ph)
    hdr_rect = pymupdf.Rect(0.0, 0.0, pw, ph * 0.22)

    tb_txt = (pg.get_text("text", clip=tb_rect) or "").strip()
    hdr_txt = (pg.get_text("text", clip=hdr_rect) or "").strip()

    for zone_txt in (tb_txt, hdr_txt):
        if not zone_txt:
            continue
        code = _match_model_from_text(zone_txt)
        if code:
            return code
        if _PAGE_SKIP_TITLE_RE.search(zone_txt):
            return None

    full_txt = (pg.get_text("text") or "").strip()
    if full_txt:
        # 显式图名/标签优先，避免说明中零星提及代号误判非详图页
        norm_full = full_txt.replace("（", "(").replace("）", ")")
        for rx in (_PAGE_TITLE_MODEL_RE, _PAGE_LABEL_MODEL_RE):
            m = rx.search(norm_full)
            if m:
                return m.group(1).strip().upper()
        if _PAGE_SKIP_TITLE_RE.search(norm_full) and not any(k in norm_full for k in ("HRB", "HPB", "混凝土")):
            return None
        m_std = _PAGE_STD_CODE_RE.search(norm_full)
        if m_std:
            return m_std.group(1).strip().upper()
        return None

    # 纯矢量扫描页无原生文字层时，回退离线 OCR 识别右下角图签与页眉
    if ocr_layout.available():
        try:
            tb_box = (round(pw * 0.52, 1), round(ph * 0.74, 1), round(pw * 0.99, 1), round(ph * 0.99, 1))
            hdr_box = (round(pw * 0.02, 1), 0.0, round(pw * 0.98, 1), round(ph * 0.16, 1))
            ocr_outs = ocr_layout.ocr_multi_pdf_regions(
                [(pdf_path, page_idx, tb_box), (pdf_path, page_idx, hdr_box)],
                dpi=300,
                preprocess="none",
                cache_dir=cache_dir,
            )
            for lines in ocr_outs or []:
                z_txt = " ".join(str(ln.get("text") or "").strip() for ln in (lines or []) if ln.get("text"))
                code = _match_model_from_text(z_txt)
                if code:
                    return code
                if _PAGE_SKIP_TITLE_RE.search(z_txt):
                    return None
        except Exception:  # noqa: BLE001
            return None
    return None


def _words_to_line_items(words: list[tuple], *, gap_x: float = 6.0, tol_y: float = 4.0) -> list[dict]:
    """将 PyMuPDF `get_text('words')` 按行聚簇并仅合并紧邻词元，保留左右列水平位置供材料表双栏切分。"""
    if not words:
        return []
    sorted_w = sorted(words, key=lambda w: ((float(w[1]) + float(w[3])) / 2.0, float(w[0])))
    bands: list[list[tuple]] = []
    for w in sorted_w:
        cy = (float(w[1]) + float(w[3])) / 2.0
        if not bands or abs(cy - ((float(bands[-1][0][1]) + float(bands[-1][0][3])) / 2.0)) > tol_y:
            bands.append([w])
        else:
            bands[-1].append(w)

    items: list[dict] = []
    for band in bands:
        band.sort(key=lambda w: float(w[0]))
        cur: dict | None = None
        for w in band:
            wx0, wy0, wx1, wy1, txt = float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4] or "").strip()
            if not txt:
                continue
            if cur is not None and (wx0 - cur["x1"]) <= gap_x:
                cur["text"] = f"{cur['text']} {txt}" if (cur["text"][-1].isascii() and txt[0].isascii()) else f"{cur['text']}{txt}"
                cur["x1"] = max(cur["x1"], wx1)
                cur["y0"] = min(cur["y0"], wy0)
                cur["y1"] = max(cur["y1"], wy1)
            else:
                if cur is not None:
                    items.append(cur)
                cur = {"text": txt, "x0": wx0, "y0": wy0, "x1": wx1, "y1": wy1}
        if cur is not None:
            items.append(cur)
    return items


def _has_material_table_signal(items: list[dict]) -> bool:
    """判断提取出的文本行集合是否包含有效基础材料汇总表信息（混凝土/钢筋关键字 + 至少 2 个数值）。"""
    if not items:
        return False
    joined = " ".join(str(it.get("text") or "") for it in items)
    up = joined.upper()
    has_mat_kw = any(k in up for k in ("HRB", "HPB", "混凝土", "钢材", "C25", "C30", "C35", "C15", "垫层"))
    if not has_mat_kw:
        return False
    num_cnt = sum(len(_parse_floats_strict(str(it.get("text") or ""))) for it in items)
    return num_cnt >= 2


def _extract_native_table_lines(
    pdf_path: str,
    page_idx: int,
    box: tuple[float, float, float, float],
    *,
    has_grid_lines: bool = True,
) -> tuple[list[dict], tuple[float, float, float, float], bool]:
    """Tier 1 原生矢量文字层直提：有矢量表格线时在 `box` 内直提带坐标词元；无矢量表格线或裁剪不完整时全页自动锚定材料汇总表区域。"""
    try:
        with pymupdf.open(pdf_path) as doc:
            pg = doc[page_idx]
            pw, ph = float(pg.rect.width), float(pg.rect.height)
            if has_grid_lines:
                words_box = pg.get_text("words", clip=pymupdf.Rect(*box)) or []
                items_box = _words_to_line_items(words_box)
                if _has_material_table_signal(items_box):
                    return items_box, box, True

            # 全页原生文字自动定位材料汇总表（兼容无矢量网格线或非右上角排布的原生文字 PDF）
            all_words = pg.get_text("words") or []
            if not all_words:
                return [], box, False
            all_items = _words_to_line_items(all_words)
            if not _has_material_table_signal(all_items):
                return [], box, False

            anchor_ys: list[float] = []
            tot_ys: list[float] = []
            for it in all_items:
                t = str(it.get("text") or "")
                tu = t.upper()
                cy = (it["y0"] + it["y1"]) / 2.0
                if cy > ph * 0.88:
                    continue
                if re.match(r"^(?:说明|注)\s*[：:1-9]", t.strip()):
                    continue
                if any(k in tu for k in ("HRB", "HPB", "C25", "C30", "C35", "C15", "垫层", "其他钢材", "其它钢材")) or (
                    ("混凝土" in t or "钢材" in t) and any(u in t.lower() for u in ("m3", "m³", "kg", "(", "（"))
                ):
                    anchor_ys.append(cy)
                if "合计" in t or "总计" in t:
                    tot_ys.append(cy)

            if not anchor_ys:
                return [], box, False
            y_lo = min(anchor_ys) - 18.0
            valid_tots = [y for y in tot_ys if y >= min(anchor_ys) - 2.0 and y <= max(anchor_ys) + 90.0]
            y_hi = (max(valid_tots) + 10.0) if valid_tots else (max(anchor_ys) + 32.0)

            band_items = [it for it in all_items if y_lo <= (it["y0"] + it["y1"]) / 2.0 <= y_hi]
            if not _has_material_table_signal(band_items):
                return [], box, False
            eff_box = (
                max(2.0, min(it["x0"] for it in band_items) - 4.0),
                max(2.0, min(it["y0"] for it in band_items) - 4.0),
                min(pw - 2.0, max(it["x1"] for it in band_items) + 4.0),
                min(ph - 2.0, max(it["y1"] for it in band_items) + 4.0),
            )
            return band_items, eff_box, True
    except Exception:  # noqa: BLE001
        return [], box, False


def structured_table_block_to_lines(table_block) -> tuple[list[dict], dict[str, list[float]]]:
    """将 `StructuredTableBlock` 转为 foundation_detail 行结构并保留精确单元格 `cell_bboxes`。"""
    lines: list[dict] = []
    cell_bboxes: dict[str, list[float]] = {}
    if table_block is None:
        return lines, cell_bboxes
    tbox = list(getattr(table_block, "bbox_pdf", None) or [0.0, 0.0, 400.0, 200.0])
    tx0, ty0, tx1, ty1 = (float(v) for v in tbox) if len(tbox) == 4 else (0.0, 0.0, 400.0, 200.0)
    n_rows = max(1, int(getattr(table_block, "rows", 1) or 1))
    n_cols = max(1, int(getattr(table_block, "cols", 1) or 1))
    cw = max(1.0, (tx1 - tx0) / n_cols) if tx1 > tx0 else 60.0
    rh = max(1.0, (ty1 - ty0) / n_rows) if ty1 > ty0 else 20.0

    for c in sorted(getattr(table_block, "cells", None) or [], key=lambda x: (int(x.row), int(x.col))):
        txt = str(getattr(c, "text", "") or "").strip()
        cb = getattr(c, "bbox_pdf", None)
        if cb and len(cb) == 4:
            x0, y0, x1, y1 = (round(float(v), 2) for v in cb)
        else:
            x0 = round(tx0 + int(c.col) * cw, 2)
            y0 = round(ty0 + int(c.row) * rh, 2)
            x1 = round(tx0 + (int(c.col) + max(1, int(c.colspan))) * cw, 2)
            y1 = round(ty0 + (int(c.row) + max(1, int(c.rowspan))) * rh, 2)
        box_val = [x0, y0, x1, y1]
        if cb:
            cell_bboxes[f"r{int(c.row)}c{int(c.col)}"] = box_val
        if txt:
            lines.append({
                "text": txt,
                "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                "bbox": box_val if cb else None,
                "bbox_kind": "measured" if cb else "estimated",
                "raw_text": c.raw_text or txt,
                "table_id": table_block.table_id,
                "row": int(c.row),
                "col": int(c.col),
                "rowspan": int(c.rowspan),
                "colspan": int(c.colspan),
                "header_path": list(getattr(c, "header_path", None) or []),
                "engine": str(getattr(c, "engine", "") or ""),
            })
    return lines, cell_bboxes


def _find_material_summary(table, blocks):
    """详图上方常是配筋明细，下方才是汇总。只用唯一表头和同区实测文字框。"""
    rows = {}
    for cell in table.cells:
        rows.setdefault(cell.row, []).append(cell)
    heads = [i for i, cells in rows.items()
             if any("混凝土" in c.text or "砼" in c.text for c in cells)
             and any("钢" in c.text for c in cells)]
    if not heads:
        header = "".join(c.text for c in table.cells if c.row < 3)
        if ("混凝土" in header or "砼" in header) and "钢" in header:
            return table
        # HTML 可能把“钢材”拼到上一行末尾。只有实测坐标证实同行双表头时才恢复。
        concrete = [b for b in blocks or [] if b.get("bbox_pdf") and "混凝土" in b.get("text", "")]
        if len(concrete) != 1:
            return None
        cb = concrete[0]["bbox_pdf"]
        steel = [b["bbox_pdf"] for b in blocks if b.get("bbox_pdf") and "钢材" in b.get("text", "")]
        if sum(b[0] > cb[2] and max(b[1], cb[1]) < min(b[3], cb[3]) for b in steel) != 1:
            return None
        heads = [c.row for c in table.cells if c.row >= 3 and c.text == concrete[0]["text"]]
    if len(heads) != 1:
        return None
    first = heads[0]
    if first < 3:
        return table
    last = next((i for i in sorted(rows) if i > first and any(
        c.text.strip() in ("合计", "总计") for c in rows[i])), None)
    if last is None:
        return None
    cells = [c for c in table.cells if first <= c.row <= last and c.text.strip()]
    if not all(c.bbox_pdf for c in cells):
        # 同一 OCR 的 HTML 和行文本只是坐标对齐，不能计为双源互证。
        labels = {c.text.strip() for c in rows[first] if "混凝土" in c.text or "砼" in c.text}
        boxes = [(b["text"].strip(), b["bbox_pdf"]) for b in blocks or []
                 if b.get("text") and b.get("bbox_pdf")]
        starts = [b for text,b in boxes if text in labels]
        if len(starts) != 1:
            return None
        ends = [b for text,b in boxes if text in ("合计", "总计") and b[1] > starts[0][3]]
        if len(ends) != 1:
            return None
        measured = {}
        for text, b in boxes:
            if starts[0][1] <= (b[1]+b[3])/2 <= ends[0][3]:
                measured.setdefault(text, []).append(b)
        aligned = []
        for c in cells:
            hits = measured.get(c.text.strip(), [])
            box = c.bbox_pdf or (hits[0] if len(hits) == 1 else None)
            if not box:
                return None
            aligned.append(c.model_copy(update={"bbox_pdf": box}))
        cells = aligned
    previous_y = -1
    for row in sorted({c.row for c in cells}):
        group = sorted((c for c in cells if c.row == row), key=lambda c: c.col)
        boxes = [c.bbox_pdf for c in group]
        if max(b[1] for b in boxes) >= min(b[3] for b in boxes):
            return None
        y = sum((b[1]+b[3])/2 for b in boxes) / len(boxes)
        if y <= previous_y or any(left[2] > right[0] for left,right in zip(boxes, boxes[1:])):
            return None
        previous_y = y
    return table.model_copy(update={"cells": [c.model_copy(update={"header_path": []}) for c in cells]})


def parse_foundation_table_block(
    table_block,
    *,
    model_code: str = "",
    merge_target: str = "HPB300",
) -> dict:
    """直接消费 `StructuredTableBlock` 提取基础砼量/钢筋量与精确字段级 `cell_bboxes`。"""
    lines, raw_cell_bboxes = structured_table_block_to_lines(table_block)
    field_bboxes: dict[str, list[float]] = {}
    by_row: dict[int, list[dict]] = {}
    for ln in lines:
        by_row.setdefault(int(ln["row"]), []).append(ln)

    c_body = c_cushion = c_total = None
    hrb400 = hrb500 = hpb300 = other_st = st_total = None
    grade = ""

    for r_idx in sorted(by_row):
        row_cells = sorted(by_row[r_idx], key=lambda item: item["col"])
        row_joined = " ".join(c["text"] for c in row_cells).upper()
        for g in ("C35", "C30", "C25"):
            if g in row_joined and not grade:
                grade = g
        is_total_row = ("合计" in row_joined) or ("总计" in row_joined)

        for idx, cell in enumerate(row_cells):
            tu = cell["text"].upper()
            hpath = " ".join(cell.get("header_path") or []).upper()
            nums = _parse_floats_strict(cell["text"])
            val = nums[-1] if nums else None
            # 查找同行右侧紧邻数值格
            next_val = None
            next_box = None
            if (val is None and idx + 1 < len(row_cells)
                    and (row_cells[idx + 1]["col"] == cell["col"] + cell["colspan"]
                         or (cell["bbox"] and row_cells[idx + 1]["bbox"]
                             and re.fullmatch(r"(?:C(?:25|30|35)|HRB[45]00|HPB300)", tu)
                             and cell["x1"] <= row_cells[idx+1]["x0"]
                             and max(cell["y0"], row_cells[idx+1]["y0"]) < min(cell["y1"], row_cells[idx+1]["y1"])
                             and re.fullmatch(r"\d+(?:\.\d+)?", row_cells[idx+1]["text"])))):
                n_nums = _parse_floats_strict(row_cells[idx + 1]["text"])
                if n_nums:
                    next_val = n_nums[-1]
                    next_box = row_cells[idx + 1]["bbox"]
            eff_val = val if val is not None else next_val
            eff_box = cell["bbox"] if val is not None else next_box

            if any(k in tu for k in ("C15", "垫层")) and eff_val is not None:
                c_cushion = eff_val
                field_bboxes["cushion_concrete_m3"] = eff_box
            elif ("HRB500" in tu or "RB5" in tu or "HRB500" in hpath) and eff_val is not None:
                hrb500 = eff_val
                field_bboxes["hrb500_kg"] = eff_box
            elif ("HRB400" in tu or "RB4" in tu or "HRB400" in hpath) and eff_val is not None:
                hrb400 = eff_val
                field_bboxes["hrb400_kg"] = eff_box
            elif ("HPB300" in tu or "HPB300" in hpath) and eff_val is not None:
                hpb300 = eff_val
                field_bboxes["hpb300_kg"] = eff_box
            elif ("其他" in tu or "其它" in tu) and eff_val is not None:
                other_st = eff_val
                field_bboxes["other_steel_kg"] = eff_box
            elif (("基础" in tu or "本体" in tu or any(g in tu for g in ("C25", "C30", "C35"))) and "垫层" not in tu) and eff_val is not None:
                if c_body is None:
                    c_body = eff_val
                    field_bboxes["concrete_m3"] = eff_box
            elif is_total_row and val is not None:
                if ("混凝" in hpath or "砼" in hpath or "M3" in hpath or "M³" in hpath) or (c_total is None and val < 400.0):
                    c_total = val
                    field_bboxes["total_concrete_m3"] = cell["bbox"]
                elif ("钢" in hpath or "KG" in hpath) or st_total is None:
                    st_total = val
                    field_bboxes["steel_total_kg"] = cell["bbox"]

    sources = {}
    for key, box in field_bboxes.items():
        matches = [ln for ln in lines if box and ln["bbox"] == box]
        if len(matches) == 1:
            ln = matches[0]
            sources[key] = {"raw_text": ln["raw_text"], "bbox": box, "cell_ref": {
                k: ln[k] for k in ("table_id", "row", "col", "rowspan", "colspan", "header_path")
            }}
    merged = merge_other_steel_into_rebar(hrb400, hpb300, other_st, target=merge_target)
    steel_parts_sum = (hrb400 or 0.0) + (hrb500 or 0.0) + (hpb300 or 0.0) + (other_st or 0.0)
    steel_conserved = bool(
        st_total is not None
        and (hrb400 is not None or hrb500 is not None or hpb300 is not None)
        and abs(steel_parts_sum - st_total) <= 0.5
    )
    return {
        "model": model_code,
        "concrete_grade": grade or "C25",
        "concrete_m3": c_body,
        "cushion_concrete_m3": c_cushion,
        "cushion_unreadable": c_cushion is None and any("垫层" in ln["text"] for ln in lines),
        "total_concrete_m3": c_total,
        "hrb400_kg": merged["hrb400_kg"],
        "hrb500_kg": round(float(hrb500), 2) if hrb500 is not None else None,
        "hpb300_kg": merged["hpb300_kg"],
        "other_steel_kg": merged["other_steel_kg"],
        "steel_total_kg": st_total,
        "steel_conserved": steel_conserved,
        "cell_bboxes": {**raw_cell_bboxes, **field_bboxes},
        "field_bboxes": field_bboxes,
        "field_sources": sources,
        "engine": str(getattr(table_block, "engine", "") or "rapid_onnx_wired"),
        "table_id": str(getattr(table_block, "table_id", "") or ""),
    }


def parse_foundation_detail_pdfs(
    fdn_files: list[dict],
    *,
    cache_dir=None,
    legend_map: dict[str, str] | None = None,
    rules_cfg: dict | None = None,
    vlm_gateway=None,
    use_vlm: bool = False,
    workspace=None,
    use_structured_ocr: bool = False,
    ocr_router=None,
    grid_events=None,
    progress_cb=None,
) -> dict[str, dict]:
    """批量解析基础施工详图 PDF（支持多页合订本 + 原生矢量文字层直提优先 → 离线 OCR 兜底 → 可选 VLM 补缺三级解析），返回 `{model_code: spec_dict}`。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    fdn_cfg = cfg.get("foundation") or {}
    merge_target = str(fdn_cfg.get("other_steel_merge_target") or "HPB300").strip().upper()
    ratio_rng = fdn_cfg.get("rebar_ratio_valid_range") or [25.0, 220.0]
    ratio_lo, ratio_hi = float(ratio_rng[0]), float(ratio_rng[1])

    # 1) 收集待解析页：(code, fmeta, page_idx)
    #    - 单页且文件名含基础型号：完全向后兼容，直接取文件名型号 + page_idx=0；
    #    - 多页合订本或文件名不含型号：逐页从右下角图签/页眉/原生文字层（及可选 OCR）提取页级型号。
    page_candidates: list[tuple[str, dict, int]] = []
    for f in fdn_files or []:
        path = str(f.get("path") or "")
        name = str(f.get("name") or os.path.basename(path))
        if not path or not os.path.isfile(path):
            continue
        if any(ex in name for ex in ("护壁", "保护帽", "爬梯", "排水沟", "挡土墙", "跟开表", "根开表", "拉线盘", "螺栓")):
            continue
        m_file = _FDN_TITLE_MODEL_RE.search(Path(name).stem.replace("（", "(").replace("）", ")"))
        try:
            with pymupdf.open(path) as doc:
                n_pages = len(doc)
                if n_pages <= 0:
                    continue
                if n_pages == 1 and m_file:
                    page_candidates.append((m_file.group(1).upper(), f, 0))
                else:
                    for p_idx in range(n_pages):
                        p_code = _extract_page_foundation_model(
                            doc[p_idx], pdf_path=path, page_idx=p_idx, cache_dir=cache_dir,
                        )
                        if not p_code and n_pages == 1 and m_file:
                            p_code = m_file.group(1).upper()
                        if p_code:
                            page_candidates.append((p_code, f, p_idx))
        except Exception:  # noqa: BLE001
            continue

    if not page_candidates:
        return {}

    # 2) 三级解析调度：Tier 1 原生矢量文字层直提优先 → 仅对无原生文字层页面走可选 StructuredOcrRouter / 批量 WinRT OCR 兜底
    resolved_pages: list[tuple[str, dict, int, tuple[float, float, float, float], list[float], list[dict], str, dict[str, list[float]]]] = []
    ocr_pending_items: list[tuple[str, dict, int, tuple[float, float, float, float], list[float]]] = []

    integ_cfg = cfg.get("integrations") if isinstance(cfg.get("integrations"), dict) else {}
    ocr_cfg = integ_cfg.get("ocr") if isinstance(integ_cfg.get("ocr"), dict) else {}
    ocr_pref = str(ocr_cfg.get("engine") or "auto").strip().lower()
    flag_allow_rapid = bool(integ_cfg.get("enable_rapid_onnx", False)) and ocr_pref not in ("winrt_only", "winrt_ocr")
    enable_struct = bool(use_structured_ocr or (ocr_router is not None) or flag_allow_rapid)

    structured = {}
    for code, f, p_idx in page_candidates:
        try:
            box, ys = detect_adaptive_table_bbox(str(f["path"]), p_idx, cache_dir=cache_dir)
        except Exception:  # noqa: BLE001
            continue
        try:
            native_lines, eff_box, native_ok = _extract_native_table_lines(
                str(f["path"]), p_idx, box, has_grid_lines=bool(ys),
            )
        except Exception:
            native_lines, eff_box, native_ok = [], box, False
        if native_ok and native_lines:
            eff_ys = ys if eff_box == box else []
            resolved_pages.append((code, f, p_idx, eff_box, eff_ys, native_lines, "native_vector", {}))
        elif enable_struct or ocr_layout.available():
            ocr_pending_items.append((code, f, p_idx, box, ys))

    if ocr_pending_items:
        still_pending = ocr_pending_items
        if enable_struct:
            try:
                router = ocr_router
                if router is None:
                    from ..ocr_structured import StructuredOcrRouter

                    router = StructuredOcrRouter(rules_cfg=cfg)
                has_engine = (ocr_router is not None) or (
                    hasattr(router, "has_structured_engine") and router.has_structured_engine()
                )
                if not has_engine:
                    still_pending = ocr_pending_items
                else:
                    from .foundation_grid import GridConflict, read_grid

                    recognize = getattr(router, "foundation_grid_recognizer", lambda: None)()
                    still_pending = []
                    for i, item in enumerate(ocr_pending_items, 1):
                        code, f, p_idx, box, ys = item
                        if progress_cb is not None and (i == 1 or i % 5 == 0 or i == len(ocr_pending_items)):
                            try:
                                progress_cb(i, len(ocr_pending_items), code)
                            except Exception:
                                pass  # 展示故障不可导致已拦截的页面重新进入宽松识别。
                        if callable(recognize):
                            event = {"model": code, "page": p_idx+1, "file": Path(f["path"]).name}
                            try:
                                grid = read_grid(f["path"], p_idx, box, recognize)
                            except GridConflict as exc:
                                if grid_events is not None:
                                    grid_events.append({**event, "status": "conflict", "reason": str(exc)})
                                # 已定位的材料汇总区有冲突，禁止再用宽松数字规则填入。
                                continue
                            except Exception as exc:
                                grid = None
                                if grid_events is not None:
                                    grid_events.append({**event, "status": "error", "reason": type(exc).__name__})
                            if grid:
                                info, st_lines = grid
                                structured[(str(f["path"]), p_idx)] = info
                                resolved_pages.append((code, f, p_idx, box, [], st_lines,
                                                       "rapid_onnx_grid", info["cell_bboxes"]))
                                if grid_events is not None:
                                    grid_events.append({**event, "status": "ocr_pending",
                                                        "unit_readings": info["unit_readings"],
                                                        "cushion_unreadable": info["cushion_unreadable"]})
                                continue
                        try:
                            sres = router.parse_pdf_page(str(f["path"]), page_index=p_idx,
                                clip_bbox_pdf=list(box), dpi=320, table_mode="wired", prefer_vector=False)
                            good = []
                            for tbl in sres.tables:
                                tbl = _find_material_summary(tbl, getattr(sres, "text_blocks", []))
                                if tbl is None:
                                    continue
                                info = parse_foundation_table_block(tbl, model_code=code, merge_target=merge_target)
                                if info["concrete_m3"] is not None and any(info[k] is not None for k in
                                        ("hrb400_kg", "hrb500_kg", "hpb300_kg")):
                                    good.append((tbl, info))
                            if len(good) == 1:
                                tbl, info = good[0]
                                st_lines, _ = structured_table_block_to_lines(tbl)
                                structured[(str(f["path"]), p_idx)] = info
                                resolved_pages.append((code, f, p_idx, box, [], st_lines, str(sres.engine), info["cell_bboxes"]))
                                continue
                        except Exception:
                            pass
                        still_pending.append(item)
            except Exception:
                if still_pending is not ocr_pending_items:
                    raise  # 进入逐页处理后禁止重放已拦截的页面。
                still_pending = ocr_pending_items

        if still_pending and ocr_layout.available():
            for code, f, p_idx, box, ys in still_pending:
                try:
                    output = ocr_layout.ocr_multi_pdf_regions([(str(f["path"]), p_idx, box)], dpi=520,
                                                            preprocess="grid", cache_dir=cache_dir)
                    if output and output[0]:
                        resolved_pages.append((code, f, p_idx, box, ys, list(output[0]), "ocr", {}))
                except Exception:
                    continue

    if not resolved_pages:
        return {}

    specs: dict[str, dict] = {}
    for code, fmeta, page_idx, box, ys, all_lines, text_source, cell_bboxes in resolved_pages:
        if not all_lines:
            continue

        # 1) 精准定位材料汇总子表上沿：优先锚定「混凝土(m3) / 钢材(kg)」列头下沿，彻底隔绝上方钢筋明细与弯钩尺寸 35/25
        hdr_col_ys: list[float] = []
        hz_ys: list[float] = []
        for ln in all_lines:
            cy = (ln["y0"] + ln["y1"]) / 2.0
            t = str(ln.get("text") or "")
            if ("混凝土" in t or "钢材" in t) and any(u in t.lower() for u in ("m3", "m³", "kg", "（", "(", "）", ")")):
                hdr_col_ys.append(cy)
            elif t.strip() == "汇总" or ("汇总" in t and len(t.strip()) <= 4):
                hz_ys.append(cy)

        if hdr_col_ys:
            sum_top_y = max(hdr_col_ys) + 4.0
        elif hz_ys:
            sum_top_y = min(hz_ys) - 14.0
        else:
            sum_top_y = ys[-5] - 2.0 if len(ys) >= 5 else box[1]
        sum_bot_y = ys[-1] + 3.0 if ys else box[3]

        # 检查上方钢筋明细行是否出现「台阶」，辅助区分阶梯式 vs 大板式
        upper_lines = [ln for ln in all_lines if (ln["y0"] + ln["y1"]) / 2.0 < sum_top_y - 2.0]
        has_step = any("台阶" in str(ln.get("text") or "") for ln in upper_lines)

        lines = [
            ln for ln in all_lines
            if sum_top_y <= (ln["y0"] + ln["y1"]) / 2.0 <= sum_bot_y
        ]
        if not lines:
            continue

        # 1b) 裁剪右侧「说明」文字框并语义解析（一级判定基础类型/标号/加灌长/重力式立柱宽）
        notes_text, notes_box = extract_notes_box_text(
            str(fmeta["path"]), page_idx, table_box=box, cache_dir=cache_dir,
        )
        notes_sem = parse_notes_semantics(notes_text)

        box_w = max(1.0, box[2] - box[0])
        rows_by_y: list[list] = []
        for ln in sorted(lines, key=lambda l: (l["y0"], l["x0"])):
            cy = (ln["y0"] + ln["y1"]) / 2.0
            if not rows_by_y or abs(cy - rows_by_y[-1][0]) > 8.5:
                rows_by_y.append([cy, [ln]])
            else:
                rows_by_y[-1][1].append(ln)

        base_code = code.split("(", 1)[0].strip().upper()
        is_slab = base_code.startswith(("L", "LH", "TJ", "DB", "BF"))

        # 两级基础类型判定：① 说明文字优先 → ② 型号前缀 + 可选 VLM 几何形状识别
        fdn_type_source = "prefix"
        fdn_type_note = ""
        if notes_sem.get("fdn_type") is not None or notes_sem.get("is_drilled_pile"):
            ftype = notes_sem.get("fdn_type")
            ftype_pending = bool(notes_sem.get("fdn_type_pending"))
            fdn_type_source = "notes"
            fdn_type_note = str(notes_sem.get("fdn_type_note") or "")
        else:
            ftype, ftype_pending = _guess_fdn_type(base_code, has_step=has_step, legend_map=legend_map)

        grade = notes_sem.get("concrete_grade") or ("C30" if base_code.startswith(("GZZ", "GZ")) else "C25")

        c_rows: list[dict] = []
        hrb_s = hrb_c = None
        hrb500_s = hrb500_c = None
        hpb_s = hpb_c = None
        other_s = other_c = None
        st_tot_s = st_tot_c = None
        cushion_raw_text = ""

        # 若无网格线裁剪区域顺带夹入下方「说明」段落，在汇总表末行（合计/总计）或说明起始行处截断
        trimmed_rows: list[list] = []
        for r_item in rows_by_y:
            rt_chk = " ".join(l["text"] for l in r_item[1]).strip()
            if trimmed_rows and re.match(r"^(?:说明|注)\s*[：:1-9]", rt_chk):
                break
            trimmed_rows.append(r_item)
            if "合计" in rt_chk or "总计" in rt_chk:
                break
        rows_by_y = trimmed_rows

        for r_idx, (_, rlines) in enumerate(rows_by_y):
            rtxt = " ".join(l["text"] for l in rlines).upper()
            is_last = (r_idx == len(rows_by_y) - 1) or ("合计" in rtxt) or ("总计" in rtxt)
            if "C35" in rtxt:
                grade = "C35"
            elif "C30" in rtxt or "C3O" in rtxt:
                grade = "C30"
            elif "C25" in rtxt and not notes_sem.get("concrete_grade"):
                grade = "C25"

            left_items = [l for l in rlines if ((l["x0"] + l["x1"]) / 2.0 - box[0]) / box_w <= 0.56]
            right_items = [l for l in rlines if ((l["x0"] + l["x1"]) / 2.0 - box[0]) / box_w > 0.56]
            ru = " ".join(l["text"] for l in right_items).upper()
            r_txts = [l["text"].upper() for l in right_items]
            rs_val, rc_val = _pick_num_pair(r_txts, _STEEL_STRIP_RX, lo=0.1, hi=50000.0)

            if any(k in ru for k in ("HRB500", "HRB5O0", "HRB50O", "RB5")):
                hrb500_s, hrb500_c = rs_val, rc_val
            elif any(k in ru for k in ("HRB", "RB4")):
                hrb_s, hrb_c = rs_val, rc_val
            elif any(k in ru for k in ("HPB", "PB3", "PBJ")):
                hpb_s, hpb_c = rs_val, rc_val
            elif "其他" in ru or "其它" in ru:
                other_s, other_c = rs_val, rc_val
            elif is_last and (rs_val is not None or rc_val is not None):
                st_tot_s, st_tot_c = rs_val, rc_val

            left_txt = " ".join(l["text"] for l in left_items)
            left_up = left_txt.upper()
            is_cushion = any(k in left_up for k in ("C15", "CI5", "垫层"))
            is_body_lbl = ("基础" in left_txt and not is_cushion) or any(g in left_up for g in ("C25", "C30", "C3O", "C35"))
            if is_cushion:
                cushion_raw_text = left_txt.strip()

            filtered_left: list[str] = []
            for l in left_items:
                t_up = l["text"].upper()
                if "混凝" in t_up and not any(g in t_up for g in ("C15", "CI5", "C2", "C3")):
                    continue
                filtered_left.append(t_up)
            ls_val, lc_val = _pick_num_pair(filtered_left, _CONC_STRIP_RX, lo=0.05, hi=400.0)
            if ls_val is not None or lc_val is not None:
                c_rows.append({
                    "is_last": is_last,
                    "is_cushion": is_cushion,
                    "is_body": is_body_lbl,
                    "s": ls_val,
                    "c": lc_val,
                })

        # 2) 混凝土量解析与 `本体砼 + 垫层砼 == 砼合计`（误差 <= 0.02）代数守恒核验
        conc_repaired = False
        conc_verified = False
        c_body: float | None = None
        c_cushion = 0.0

        tot_row = next((r for r in reversed(c_rows) if r["is_last"]), None)
        non_last_rows = [r for r in c_rows if not r["is_last"]]
        c_tot = tot_row["s"] if tot_row and tot_row["s"] is not None else (tot_row["c"] if tot_row else None)
        if tot_row and tot_row["s"] is None and tot_row["c"] is not None:
            conc_repaired = True

        if not is_slab:
            body_row = next((r for r in non_last_rows if r["is_body"] or not r["is_cushion"]), None)
            b_val = body_row["s"] if body_row and body_row["s"] is not None else (body_row["c"] if body_row else None)
            if body_row and body_row["s"] is None and body_row["c"] is not None:
                conc_repaired = True
            if b_val is not None and c_tot is not None:
                if abs(b_val - c_tot) <= 0.02:
                    c_body = b_val
                    conc_verified = True
                else:
                    est_st = (
                        (hrb_s or hrb_c or 0.0)
                        + (hrb500_s or hrb500_c or 0.0)
                        + (hpb_s or hpb_c or 0.0)
                        + (other_s or other_c or 0.0)
                    )
                    b_ok = (ratio_lo <= (est_st / b_val) <= ratio_hi) if (est_st > 0 and b_val > 0) else False
                    t_ok = (ratio_lo <= (est_st / c_tot) <= ratio_hi) if (est_st > 0 and c_tot > 0) else False
                    if t_ok and not b_ok:
                        c_body = c_tot
                        conc_repaired = True
                    elif b_ok and not t_ok:
                        c_body = b_val
                    else:
                        c_body = body_row["s"] if (body_row and body_row["s"] is not None) else (tot_row["s"] if tot_row else b_val)
                    conc_verified = False
            else:
                c_body = b_val if b_val is not None else c_tot
                conc_verified = False
        else:
            body_row = next((r for r in non_last_rows if r["is_body"] and not r["is_cushion"]), None)
            if body_row is None:
                body_row = next((r for r in non_last_rows if not r["is_cushion"]), None)
            cush_row = next((r for r in non_last_rows if r["is_cushion"]), None)

            b_s = body_row["s"] if body_row else None
            b_c = body_row["c"] if body_row else None
            cu_s = cush_row["s"] if cush_row else None
            cu_c = cush_row["c"] if cush_row else None

            if b_s is not None and cu_s is not None and c_tot is not None and abs((b_s + cu_s) - c_tot) <= 0.02:
                c_body, c_cushion = b_s, cu_s
                conc_verified = True
            elif b_s is not None and tot_row and tot_row["s"] is not None and tot_row["s"] > b_s + 0.05:
                c_body = b_s
                c_cushion = round(tot_row["s"] - b_s, 3)
                conc_verified = True
            elif b_s is not None and c_tot is not None and c_tot > b_s + 0.05:
                c_body = b_s
                c_cushion = round(c_tot - b_s, 3)
                conc_repaired = True
                conc_verified = cu_c is not None and abs((b_s + cu_c) - c_tot) <= 0.02
            elif b_s is not None:
                c_body = b_s
                c_cushion = cu_s or 0.0
                conc_verified = False
            elif b_c is not None and cu_s is not None and c_tot is not None and abs((b_c + cu_s) - c_tot) <= 0.02:
                c_body, c_cushion = b_c, cu_s
                conc_repaired = True
                conc_verified = True

        # 3) 钢材量解析与 `HRB400 + HRB500 + HPB300 + 其他钢材 == 钢材合计`（误差 <= 0.05）守恒核验
        steel_repaired = False
        steel_verified = False
        other_st = other_s if other_s is not None else (other_c or 0.0)
        if other_s is None and other_c is not None:
            steel_repaired = True

        hrb500_raw = hrb500_s if hrb500_s is not None else hrb500_c
        if hrb500_s is None and hrb500_c is not None:
            steel_repaired = True
        hrb500_num = float(hrb500_raw or 0.0)

        hrb = hrb_s
        hpb = hpb_s
        st_total = st_tot_s if st_tot_s is not None else st_tot_c
        if st_tot_s is None and st_tot_c is not None:
            steel_repaired = True

        if hrb is not None and hpb is not None and st_total is not None and abs((hrb + hrb500_num + hpb + other_st) - st_total) <= 0.05:
            steel_verified = True
        elif st_total is not None:
            cand_hrb = hrb_s if hrb_s is not None else hrb_c
            cand_hpb = hpb_s if hpb_s is not None else hpb_c
            if cand_hrb is not None and cand_hpb is not None and abs((cand_hrb + hrb500_num + cand_hpb + other_st) - st_total) <= 0.05:
                hrb, hpb = cand_hrb, cand_hpb
                steel_repaired = True
                steel_verified = True
            elif hrb_s is None and hpb_s is not None and st_tot_s is not None and st_tot_s > hpb_s + hrb500_num + other_st:
                diff_hrb = round(st_tot_s - hpb_s - hrb500_num - other_st, 2)
                if hrb_c is None or abs(diff_hrb - hrb_c) <= 0.05:
                    hrb = diff_hrb
                    steel_repaired = True
                    steel_verified = hrb_c is not None and abs(diff_hrb - hrb_c) <= 0.05
            elif hpb_s is None and hrb_s is not None and st_tot_s is not None and st_tot_s >= hrb_s + hrb500_num + other_st:
                diff_hpb = round(st_tot_s - hrb_s - hrb500_num - other_st, 2)
                if hpb_c is None or abs(diff_hpb - hpb_c) <= 0.05:
                    hpb = diff_hpb
                    steel_repaired = True
                    steel_verified = hpb_c is not None and abs(diff_hpb - hpb_c) <= 0.05
            else:
                hrb = cand_hrb
                hpb = cand_hpb

        structured_info = structured.get((str(fmeta["path"]), page_idx)) or {}
        if structured_info:
            c_body = structured_info["concrete_m3"]
            c_cushion = structured_info["cushion_concrete_m3"] or 0.0
            c_tot = structured_info["total_concrete_m3"]
            grade = structured_info["concrete_grade"]
            other_st = structured_info["other_steel_kg"] or 0.
            hrb = structured_info["hrb400_kg"]
            hpb = structured_info["hpb300_kg"]
            # 通用结构表已经归并过，逐格解析保留原始分项。下方统一归并一次。
            if other_st and not structured_info.get("raw_grid"):
                if merge_target == "HPB300" and hpb is not None:
                    hpb -= other_st
                elif merge_target == "HRB400" and hrb is not None:
                    hrb -= other_st
            hrb500_raw = structured_info["hrb500_kg"]
            hrb500_num = hrb500_raw or 0.
            st_total = structured_info["steel_total_kg"]
            steel_verified = structured_info["steel_conserved"]
            conc_verified = (not structured_info.get("cushion_unreadable") and c_tot is not None
                             and abs(c_body + c_cushion - c_tot) <= 0.02)
            conc_repaired = steel_repaired = False
        if c_body is None:
            continue

        # 3b) 20261208 升级：「其他钢材」按配置归并至目标列（默认 HPB300），保留原值与算式轨迹
        merged_st = merge_other_steel_into_rebar(hrb, hpb, other_st, target=merge_target)
        hrb_final = merged_st["hrb400_kg"]
        hpb_final = merged_st["hpb300_kg"]

        # 4) 四重硬守恒核验（含钢率校验 [ratio_lo, ratio_hi] = [25, 220] kg/m³，计入 HRB500 不静默丢弃）
        tot_steel_calc = (hrb_final or 0.0) + hrb500_num + (hpb_final or 0.0)
        steel_ratio = (tot_steel_calc / c_body) if c_body > 0 else 0.0
        ratio_ok = ratio_lo <= steel_ratio <= ratio_hi
        conc_conserved = bool(conc_verified and c_tot is not None and abs((c_body + c_cushion) - c_tot) <= 0.02 and not conc_repaired)
        steel_conserved = bool(
            steel_verified and hrb is not None and hpb is not None and st_total is not None
            and abs((hrb + hrb500_num + hpb + other_st) - st_total) <= 0.5 and not steel_repaired
        )
        quad_verified = bool(conc_conserved and steel_conserved and ratio_ok)
        verified = quad_verified and text_source == "native_vector"

        # 5) 尺寸提取（修正 WK/WZ -> 灌注桩 M~O；融合说明立柱宽与可选 VLM 形状/尺寸 mm->m）
        dims = _infer_dimensions_from_code(code, ftype or "")
        if notes_sem.get("grav_col_w_m") is not None and is_slab:
            dims["grav_col_w"] = notes_sem["grav_col_w_m"]
        if notes_sem.get("pile_branch") is not None and dims.get("pile_d") is not None:
            dims["pile_branch"] = notes_sem["pile_branch"]

        vlm_used = False
        vlm_dims_trace: dict[str, str] = {}
        need_vlm = bool(use_vlm and vlm_gateway is not None and (ftype is None or (is_slab and dims.get("grav_col_w") is None)))
        if need_vlm:
            vlm_res = extract_vlm_shape_and_dims(
                str(fmeta["path"]),
                code,
                page_idx=page_idx,
                gateway=vlm_gateway,
                workspace=workspace,
            )
            if vlm_res:
                vlm_used = True
                if ftype is None and vlm_res.get("fdn_type"):
                    ftype = vlm_res["fdn_type"]
                    ftype_pending = True
                    fdn_type_source = "vlm"
                    fdn_type_note = f"由 VLM 几何形状识别为「{ftype}」，标 vlm_pending 待人工复核"
                for dk, dv in (vlm_res.get("dims") or {}).items():
                    if dims.get(dk) is None:
                        dims[dk] = dv
                vlm_dims_trace = dict(vlm_res.get("traces") or {})

        unreadable = structured_info.get("cushion_unreadable", False)
        cushion_note = "垫层数值未读清，请对照详图" if unreadable else ""
        if c_cushion > 0:
            cushion_note = f"详图含垫层砼 {c_cushion:g}m³（{cushion_raw_text or 'C15垫层'}）"
        rec = {
            "model": code,
            "base_model": base_code,
            "fdn_type": ftype,
            "fdn_type_pending": ftype_pending,
            "fdn_type_source": fdn_type_source,
            "fdn_type_note": fdn_type_note,
            "is_drilled_pile": bool(notes_sem.get("is_drilled_pile") or base_code.startswith(("GZZ", "GZ"))),
            "is_manual_dug_pile": bool(notes_sem.get("is_manual_dug_pile") or base_code.startswith(("WK", "WZ"))),
            "overpour_m": notes_sem.get("overpour_m"),
            "notes_text": notes_sem.get("raw_notes") or "",
            "notes_box": notes_box,
            "has_step": has_step,
            "concrete_m3": round(c_body, 3),
            "cushion_concrete_m3": None if unreadable else round(c_cushion, 3),
            "cushion_note": cushion_note,
            "extra_concrete_m3": 0.0,
            "total_concrete_m3": None if unreadable and c_tot is None else round(c_tot if c_tot is not None else (c_body + c_cushion), 3),
            "hrb400_kg": hrb_final,
            "hrb500_kg": round(float(hrb500_raw), 2) if hrb500_raw is not None else None,
            "hpb300_kg": hpb_final,
            "hrb400_orig_kg": merged_st["hrb400_orig_kg"],
            "hpb300_orig_kg": merged_st["hpb300_orig_kg"],
            "other_steel_kg": merged_st["other_steel_kg"],
            "other_steel_merge_target": merged_st["merge_target"],
            "other_steel_formula_trace": merged_st["formula_trace"],
            "concrete_grade": grade,
            "steel_ratio_kg_m3": round(steel_ratio, 2),
            "conc_verified": bool(conc_conserved and ratio_ok),
            "steel_verified": bool(steel_conserved and ratio_ok),
            "ratio_ok": ratio_ok,
            "ocr_repaired": bool(conc_repaired or steel_repaired),
            "quad_verified": quad_verified,
            "arithmetic_verified": quad_verified,
            "independent_verified": False,
            "field_sources": structured_info.get("field_sources", {}),
            **{k: structured_info[k] for k in ("unit_readings", "unit_bbox", "raw_grid", "cushion_unreadable",
                                              "steel_total_kg") if k in structured_info},
            "verified": verified,
            "vlm_used": vlm_used,
            "vlm_dims_trace": vlm_dims_trace,
            "text_source": text_source,
            "rel": str(fmeta.get("rel") or fmeta.get("name") or "").replace("\\", "/"),
            "page": page_idx + 1,
            "bbox": list(box),
            **({"cell_bboxes": cell_bboxes} if cell_bboxes else {}),
            **dims,
        }
        specs[code] = rec
        if base_code.startswith("GZ") and not base_code.startswith("GZZ"):
            alias = "GZZ" + code[2:]
            specs.setdefault(alias, {**rec, "model": alias, "alias_of": code, "quad_verified": False, "verified": False})
        elif base_code.startswith("GZZ"):
            alias = "GZ" + code[3:]
            specs.setdefault(alias, {**rec, "model": alias, "alias_of": code, "quad_verified": False, "verified": False})

    return specs


def parse_foundation_type_legend(pdf_path: str, *, cache_dir=None) -> dict[str, str]:
    """从《杆塔及基础配置明细表编制说明》提取基础代号前缀映射表（TW/WK/WZ/GZZ/L/LH）。"""
    if not pdf_path or not os.path.isfile(pdf_path):
        return {}
    legend: dict[str, str] = {}
    try:
        doc = cache.get_doc_features(pdf_path, cache_dir=cache_dir)
        full_txt = "\n".join((pg.get("text") or "") for pg in (doc.get("pages") or [])[:3])
        if re.search(r"\bWK\b[^\n]{0,30}挖孔桩", full_txt):
            legend["WK"] = "挖孔桩基础"
        if re.search(r"\bWZ\b[^\n]{0,30}挖孔桩", full_txt):
            legend["WZ"] = "挖孔桩基础"
        if re.search(r"\bTW\b[^\n]{0,30}掏挖", full_txt):
            legend["TW"] = "掏挖基础"
        if re.search(r"\bGZZ\b[^\n]{0,30}灌注桩", full_txt):
            legend["GZZ"] = "灌注桩基础"
            legend["GZ"] = "灌注桩基础"
        if re.search(r"\bLH\b[^\n]{0,30}(?:联合|阶梯)", full_txt):
            legend["LH"] = "阶梯式"
        if re.search(r"\bL\b[^\n]{0,30}(?:直柱|大板|大开挖)", full_txt):
            legend["L"] = "大板式"
    except Exception:  # noqa: BLE001
        return {}
    return legend


def detect_default_outcrop_m(struct_pdf_path: str, notes_pdf_path: str = "", *, cache_dir=None) -> float | None:
    """从《杆塔及基础配置明细表》或《编制说明》提取未注最小埋深时的默认基础外露高度（m）。"""
    for p in (struct_pdf_path, notes_pdf_path):
        if not p or not os.path.isfile(p):
            continue
        try:
            doc = cache.get_doc_features(p, cache_dir=cache_dir)
            for pg in (doc.get("pages") or [])[:3]:
                m = _OUTCROP_NOTE_RE.search(pg.get("text") or "")
                if m:
                    return round(float(m.group(1)), 3)
        except Exception:  # noqa: BLE001
            continue
    return None


_ACOUSTIC_STEEL_POLE_RE = re.compile(
    r"(钢管杆[^。\n]{0,24}?(?:桩基|基础)[^。\n]{0,28}?声波透射[^\n。]*)",
    re.IGNORECASE,
)
_ACOUSTIC_LATTICE_RE = re.compile(
    r"(铁塔[^。\n]{0,24}?(?:桩基|基础)[^。\n]{0,28}?(低应变|声波透射)[^\n。]*)",
    re.IGNORECASE,
)


def parse_acoustic_test_rules(pdf_path: str, rel_path: str = "", *, cache_dir=None) -> dict:
    """从《杆塔及基础配置明细表编制说明》（如 P6 基础检测条款）提取桩基声波透射检测规则。"""
    rel = (rel_path or (os.path.basename(pdf_path) if pdf_path else "")).replace("\\", "/")
    res = {
        "steel_pole_acoustic": False,
        "lattice_tower_acoustic": False,
        "lattice_tower_method": "",
        "page": None,
        "rel": rel,
        "raw_text": "",
    }
    if not pdf_path or not os.path.isfile(pdf_path):
        return res
    try:
        doc = cache.get_doc_features(pdf_path, cache_dir=cache_dir)
    except Exception:  # noqa: BLE001
        return res

    matched_lines: list[str] = []
    for p_idx, pg in enumerate(doc.get("pages") or []):
        txt = pg.get("text") or ""
        if "声波透射" not in txt and "基础检测" not in txt and "低应变" not in txt:
            continue
        m_pole = _ACOUSTIC_STEEL_POLE_RE.search(txt)
        if m_pole:
            res["steel_pole_acoustic"] = True
            if res["page"] is None:
                res["page"] = p_idx + 1
            matched_lines.append(m_pole.group(1).strip())
        m_lat = _ACOUSTIC_LATTICE_RE.search(txt)
        if m_lat:
            method = m_lat.group(2).strip()
            res["lattice_tower_method"] = f"{method}法" if not method.endswith("法") else method
            if "声波透射" in method:
                res["lattice_tower_acoustic"] = True
            if res["page"] is None:
                res["page"] = p_idx + 1
            matched_lines.append(m_lat.group(1).strip())
    if matched_lines:
        res["raw_text"] = "；".join(dict.fromkeys(matched_lines))
    return res


def _pos_or_none(v: float | None) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 4) if f > 0 else None


def parse_retaining_wall_pdf(pdf_path: str, rel_path: str = "", *, cache_dir=None) -> dict[str, dict]:
    """解析结构编制说明中的《各塔位混凝土护壁工程量明细表》，逐塔返回四腿护壁高、护壁砼与护壁钢筋（<=0 清洗为 None）。"""
    if not pdf_path or not os.path.isfile(pdf_path):
        return {}
    doc = cache.get_doc_features(pdf_path, cache_dir=cache_dir)
    rel = (rel_path or os.path.basename(pdf_path)).replace("\\", "/")
    records: dict[str, dict] = {}
    in_wall_table = False

    for p_idx, pg in enumerate(doc.get("pages") or []):
        txt = pg.get("text") or ""
        if "护壁工程量明细表" in txt or ("护壁高度" in txt and "混凝土护壁" in txt):
            in_wall_table = True
        elif not in_wall_table:
            continue

        grid = GridCellExtractor.extract_page(pdf_path, p_idx, cache_dir=cache_dir)
        for row in grid.get("rows") or []:
            txts = [str(x or "").strip() for x in (row.get("texts") or [])]
            if len(txts) < 12:
                continue
            tid = txts[0].upper()
            if not _TOWER_ID_RE.match(tid) or tid.startswith(("AN", "GJ")):
                continue
            nums: list[float | None] = []
            for cell_txt in txts[3:]:
                s = cell_txt.replace(",", "")
                try:
                    nums.append(float(s) if s not in ("", "-", "—") else None)
                except ValueError:
                    nums.append(None)
            if len(nums) < 14:
                continue
            wall_h = [_pos_or_none(v) for v in nums[0:4]]
            wall_c = [_pos_or_none(v) for v in nums[4:8]]
            wall_c_sum = _pos_or_none(nums[8])
            wall_r = [_pos_or_none(v) for v in nums[9:13]]
            wall_r_sum = _pos_or_none(nums[13])
            if not any(v is not None for v in (*wall_h, *wall_c, *wall_r)):
                # 护壁高度/砼量/钢筋全为 0 的直柱式/联合/灌注桩塔位无混凝土护壁，清洗剔除防污染 T:W 公式
                continue
            records[tid] = {
                "tower_id": tid,
                "wall_h": wall_h,
                "wall_conc": wall_c,
                "wall_conc_sum": wall_c_sum,
                "wall_rebar": wall_r,
                "wall_rebar_sum": wall_r_sum,
                "page": p_idx + 1,
                "bbox": row.get("bbox"),
                "rel": rel,
            }
    return records


def discover_aux_section_pdfs(
    struct_pdf_path: str | None = None,
    project_root: str | None = None,
) -> dict[str, list[str]]:
    """从结构册所在工程目录/兄弟目录自动发现《排水沟施工图》与《挡土墙施工图》PDF（零 pipeline.py 侵入）。"""
    roots: list[Path] = []
    if struct_pdf_path and os.path.isfile(struct_pdf_path):
        p = Path(struct_pdf_path).resolve()
        # 优先在「三、结构部分」层级（parent.parent）查找兄弟卷「第二卷 基础施工图PDF」，最多上溯 2 层
        for anc in (p.parent, p.parent.parent, p.parent.parent.parent):
            if anc and anc.is_dir() and anc not in roots:
                roots.append(anc)
                # 仅上溯至包含「结构」或「线路」的工程目录，避免扫整个磁盘
                if any(k in anc.name for k in ("结构", "线路", "测试资料")):
                    break
    if project_root and os.path.isdir(project_root):
        pr = Path(project_root).resolve()
        if pr not in roots:
            roots.append(pr)

    wall_pdfs: list[str] = []
    ditch_pdfs: list[str] = []
    seen: set[str] = set()
    for root in roots:
        for dp, _dns, fns in os.walk(root):
            # 跳过缓存/构建目录
            low_dp = dp.lower()
            if any(skip in low_dp for skip in ("__pycache__", "runtime", "cache", ".git", "node_modules")):
                continue
            for fn in sorted(fns):
                if not fn.lower().endswith(".pdf"):
                    continue
                if "挡土墙施工图" in fn:
                    fp = os.path.join(dp, fn)
                    if fp not in seen:
                        seen.add(fp)
                        wall_pdfs.append(fp)
                elif "排水沟施工图" in fn:
                    fp = os.path.join(dp, fn)
                    if fp not in seen:
                        seen.add(fp)
                        ditch_pdfs.append(fp)
        if wall_pdfs and ditch_pdfs:
            break
    return {
        "retaining_wall_pdfs": sorted(wall_pdfs),
        "drainage_ditch_pdfs": sorted(ditch_pdfs),
    }


def _ocr_pil_images_batch(images: list) -> list[list[dict]]:
    """使用 WinRT OcrEngine 单次批量识别内存 PIL 图像列表，返回每张图的 word 列表 [{t,x,y,w,h}, ...]。"""
    if not images or not ocr_layout.available():
        return [[] for _ in images]
    with tempfile.TemporaryDirectory() as td:
        pairs: list[str] = []
        out_paths: list[str] = []
        for idx, im in enumerate(images):
            ip = os.path.join(td, f"img_{idx}.png")
            op = os.path.join(td, f"img_{idx}.json")
            im.save(ip)
            pairs.append(f"{ip}|{op}")
            out_paths.append(op)
        lst_p = os.path.join(td, "list.txt")
        ps_p = os.path.join(td, "ocr.ps1")
        Path(lst_p).write_text("\n".join(pairs), encoding="utf-8")
        Path(ps_p).write_text(ocr_layout._PS_SCRIPT, encoding="utf-8")
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_p, lst_p],
            check=True,
            capture_output=True,
            timeout=60,
        )
        results: list[list[dict]] = []
        for op in out_paths:
            words: list[dict] = []
            try:
                data = json.loads(Path(op).read_text(encoding="utf-8-sig"))
                for ln in (data.get("lines") or []):
                    ws = ln.get("words") or []
                    if isinstance(ws, dict):
                        ws = [ws]
                    for wd in ws:
                        words.append(wd)
            except (OSError, ValueError):
                pass
            results.append(words)
        return results


def _clean_aux_float(raw: str) -> float | None:
    """清理斜体/窄体 CAD 辅工标准图数值（含 弱→33/引→31 粘连修复）。"""
    s = str(raw or "").strip().translate(_STRICT_DOT_TRANS)
    s = re.sub(r"(?<=\d)[，,](?=\d{1,2}(?:\D|$))", ".", s)
    for k, v in _LIGATURE_MAP:
        s = s.replace(k, v)
    s = re.sub(r"(?<=[0-9.])O|O(?=[0-9.])", "0", s, flags=re.IGNORECASE)
    m = re.search(r"\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _parse_retaining_wall_section_pdf(pdf_path: str, *, cache_dir=None) -> dict[float, dict]:
    """解析《挡土墙施工图》标准尺寸表（如 墙高 h=1.0~5.0m、h1、h2、底宽 b、本体体积 m³/m），返回按墙高索引的单位方量表。"""
    if not pdf_path or not os.path.isfile(pdf_path):
        return {}
    st = os.stat(pdf_path)
    ckey = f"aux_wall_sec_v1_{st.st_size}_{st.st_mtime_ns}_{Path(pdf_path).stem[:28]}.json"
    cpaths = ocr_layout._cache_paths(cache_dir, ckey)
    cached = ocr_layout._read_cached_json(cpaths)
    if isinstance(cached, dict) and "by_height" in cached:
        return {float(k): v for k, v in (cached.get("by_height") or {}).items()}

    if not ocr_layout.available():
        return {}
    try:
        from PIL import Image, ImageFilter
    except ImportError:
        return {}

    by_height: dict[float, dict] = {}
    try:
        with pymupdf.open(pdf_path) as doc:
            pg = doc[0]
            pw, ph = float(pg.rect.width), float(pg.rect.height)
            draws = pg.get_cdrawings() if hasattr(pg, "get_cdrawings") else pg.get_drawings()
            hs: list[float] = []
            vs: list[float] = []
            for dr in draws:
                for it in dr.get("items") or ():
                    if it[0] != "l":
                        continue
                    p1, p2 = it[1], it[2]
                    x1, y1 = (float(p1[0]), float(p1[1])) if isinstance(p1, tuple) else (float(p1.x), float(p1.y))
                    x2, y2 = (float(p2[0]), float(p2[1])) if isinstance(p2, tuple) else (float(p2.x), float(p2.y))
                    if abs(y1 - y2) < 0.8 and min(x1, x2) > pw * 0.50 and max(y1, y2) < ph * 0.40 and abs(x2 - x1) > 180.0:
                        hs.append(round(y1, 1))
                    elif abs(x1 - x2) < 0.8 and x1 > pw * 0.50 and max(y1, y2) < ph * 0.40 and abs(y2 - y1) > 70.0:
                        vs.append(round(x1, 1))
            ys: list[float] = []
            for y in sorted(hs):
                if y >= 15.0 and (not ys or abs(y - ys[-1]) > 5.0):
                    ys.append(y)
            xs: list[float] = []
            for x in sorted(vs):
                if not xs or abs(x - xs[-1]) > 5.0:
                    xs.append(x)
            # 无标准多列尺寸表（如 2/4、3/4、4/4 节点详图）直接缓存空结果跳过
            if len(ys) < 9 or len(xs) < 6:
                ocr_layout._write_cached_json(cpaths, {"by_height": {}})
                return {}

            # 仅提取 墙高h(r1)、后趾高h1(r2)、前趾高h2(r3)、底宽b(r4)、体积m³/m(r8) 5 个关键行，打包去斜体批量 OCR
            key_row_indices = [1, 2, 3, 4, min(8, len(ys) - 2)]
            images = []
            row_spans: list[tuple[int, list[tuple[int, int]]]] = []
            for ri in key_row_indices:
                crops = []
                for ci in range(1, len(xs) - 1):
                    rect = pymupdf.Rect(xs[ci] + 2.0, ys[ri] + 2.0, xs[ci + 1] - 2.0, ys[ri + 1] - 2.0)
                    pix = pg.get_pixmap(clip=rect, dpi=350)
                    im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    w, h = im.size
                    shear = 0.25
                    im = im.transform(
                        (w, h), Image.Transform.AFFINE,
                        (1, -shear, shear * h * 0.5, 0, 1, 0),
                        resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255),
                    )
                    im = im.filter(ImageFilter.MinFilter(3))
                    g = im.convert("L")
                    bb = g.point(lambda p: 255 if p < 220 else 0).getbbox()
                    if bb:
                        im = im.crop((max(0, bb[0] - 6), 0, min(w, bb[2] + 6), h))
                    crops.append(im)
                gap, pad = 40, 40
                tot_w = sum(c.width for c in crops) + gap * max(0, len(crops) - 1) + 2 * pad
                max_h = max((c.height for c in crops), default=20) + 2 * pad
                canvas = Image.new("RGB", (tot_w, max_h), (255, 255, 255))
                x_cur = pad
                spans: list[tuple[int, int]] = []
                for c in crops:
                    canvas.paste(c, (x_cur, pad))
                    spans.append((x_cur - gap // 2, x_cur + c.width + gap // 2))
                    x_cur += c.width + gap
                images.append(canvas)
                row_spans.append((ri, spans))

            ocr_words_list = _ocr_pil_images_batch(images)
            parsed_rows: dict[int, list[float | None]] = {}
            for (ri, spans), words in zip(row_spans, ocr_words_list):
                col_txts = [""] * len(spans)
                for wd in words:
                    cx = float(wd["x"]) + float(wd["w"]) / 2.0
                    for ci, (s0, s1) in enumerate(spans):
                        if s0 <= cx <= s1:
                            col_txts[ci] += str(wd.get("t") or "")
                            break
                parsed_rows[ri] = [_clean_aux_float(t) for t in col_txts]

            h_vals = parsed_rows.get(key_row_indices[0]) or []
            h1_vals = parsed_rows.get(key_row_indices[1]) or []
            h2_vals = parsed_rows.get(key_row_indices[2]) or []
            b_vals = parsed_rows.get(key_row_indices[3]) or []
            vol_vals = parsed_rows.get(key_row_indices[4]) or []
            bbox_tbl = [round(xs[0], 1), round(ys[0], 1), round(xs[-1], 1), round(ys[-1], 1)]
            fname = os.path.basename(pdf_path)

            for ci in range(len(h_vals)):
                hv = h_vals[ci]
                bv = b_vals[ci] if ci < len(b_vals) else None
                h1v = h1_vals[ci] if ci < len(h1_vals) else None
                h2v = h2_vals[ci] if ci < len(h2_vals) else None
                vv = vol_vals[ci] if ci < len(vol_vals) else None
                if hv is None or not (0.8 <= hv <= 8.0):
                    continue
                if vv is None or not (0.5 <= vv <= 25.0):
                    continue
                excav = None
                if bv is not None and h1v is not None and h2v is not None and 0.4 <= bv <= 6.0 and 0.2 <= h1v <= 2.5 and 0.2 <= h2v <= 2.5:
                    excav = round(bv * (h1v + h2v) / 2.0, 3)
                hk = round(float(hv), 1)
                by_height[hk] = {
                    "height_m": hk,
                    "excav_m3_per_m": excav,
                    "body_m3_per_m": round(float(vv), 3),
                    "b_m": round(float(bv), 3) if bv is not None else None,
                    "h1_m": round(float(h1v), 3) if h1v is not None else None,
                    "h2_m": round(float(h2v), 3) if h2v is not None else None,
                    "file": fname,
                    "rel": fname,
                    "page": 1,
                    "bbox": bbox_tbl,
                }
    except Exception:  # noqa: BLE001
        return {}

    ocr_layout._write_cached_json(cpaths, {"by_height": {str(k): v for k, v in by_height.items()}})
    return by_height


def _parse_drainage_ditch_section_pdf(pdf_path: str, *, cache_dir=None) -> dict | None:
    """解析《排水沟施工图》标准梯形断面尺寸（上口边坡宽/底宽/沟深/M10砂浆衬砌厚），推算每米挖土方量与本体方量(m³/m)。"""
    if not pdf_path or not os.path.isfile(pdf_path):
        return None
    st = os.stat(pdf_path)
    ckey = f"aux_ditch_sec_v1_{st.st_size}_{st.st_mtime_ns}_{Path(pdf_path).stem[:28]}.json"
    cpaths = ocr_layout._cache_paths(cache_dir, ckey)
    cached = ocr_layout._read_cached_json(cpaths)
    if isinstance(cached, dict) and "spec" in cached:
        return cached["spec"]

    if not ocr_layout.available():
        return None
    try:
        from PIL import Image, ImageFilter
    except ImportError:
        return None

    spec = None
    try:
        with pymupdf.open(pdf_path) as doc:
            pg = doc[0]
            pw, ph = float(pg.rect.width), float(pg.rect.height)
            # 裁剪主断面区域并去斜体 OCR，识别梯形尺寸标注（如 150 / 500 / 150、深 500、抹面厚 50 mm）
            clip_rect = pymupdf.Rect(pw * 0.14, ph * 0.08, pw * 0.86, ph * 0.72)
            pix = pg.get_pixmap(clip=clip_rect, dpi=280)
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            w, h = im.size
            shear = 0.22
            im = im.transform(
                (w, h), Image.Transform.AFFINE,
                (1, -shear, shear * h * 0.5, 0, 1, 0),
                resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255),
            )
            im = im.filter(ImageFilter.MinFilter(3))
            words = _ocr_pil_images_batch([im])[0]

        # 收集所有干净毫米整数标注 (x, y, val_mm)
        dims: list[tuple[float, float, int]] = []
        has_mortar = False
        for wd in words:
            t = str(wd.get("t") or "").strip()
            if "砂浆" in t or "M10" in t.upper() or "MI" in t.upper():
                has_mortar = True
            # 兼容斜体 '1'→'7' 在无去斜体残余中的情况（如 150 读作 750 仅当对称出现）
            m = re.fullmatch(r"(\d{2,4})", t)
            if m:
                v = int(m.group(1))
                if 30 <= v <= 2000:
                    dims.append((float(wd["x"]), float(wd["y"]), v))

        # 在水平同一带（|dy| <= 40px）寻找三联对称上口尺寸 [side, bot, side]（如 150, 500, 150）
        side_mm = None
        bot_mm = None
        depth_mm = None
        lining_mm = None
        dims.sort(key=lambda d: (d[1], d[0]))
        for i in range(len(dims)):
            row_band = [d for d in dims if abs(d[1] - dims[i][1]) <= 45.0]
            row_band.sort(key=lambda d: d[0])
            if len(row_band) >= 3:
                for j in range(len(row_band) - 2):
                    a, b, c = row_band[j][2], row_band[j + 1][2], row_band[j + 2][2]
                    # 对称边坡（如 150, 500, 150 或斜体残余 750->150）
                    a_norm = 150 if a == 750 else a
                    c_norm = 150 if c == 750 else c
                    if a_norm == c_norm and 50 <= a_norm <= 400 and 200 <= b <= 1200:
                        side_mm, bot_mm = a_norm, b
                        # 同图下方寻找沟深（200..1200mm）与衬砌厚（30..200mm）
                        below = [d[2] for d in dims if d[1] > row_band[j][1] + 45.0]
                        depth_cands = [v for v in below if 250 <= v <= 1200]
                        lining_cands = [v for v in below if 30 <= v <= 200]
                        depth_mm = depth_cands[0] if depth_cands else bot_mm
                        lining_mm = lining_cands[0] if lining_cands else (50 if has_mortar else None)
                        break
            if side_mm is not None:
                break

        if side_mm is not None and bot_mm is not None and depth_mm is not None:
            top_m = (bot_mm + 2.0 * side_mm) / 1000.0
            bot_m = bot_mm / 1000.0
            depth_m = depth_mm / 1000.0
            excav_m3 = round((top_m + bot_m) / 2.0 * depth_m, 3)
            lining_eff_mm = lining_mm if lining_mm is not None else 50
            sloped_side_m = math.hypot(side_mm / 1000.0, depth_m)
            body_m3 = round((bot_m + 2.0 * sloped_side_m) * (lining_eff_mm / 1000.0), 3)
            fname = os.path.basename(pdf_path)
            spec = {
                "excav_m3_per_m": excav_m3,
                "body_m3_per_m": body_m3,
                "top_m": round(top_m, 3),
                "bot_m": round(bot_m, 3),
                "depth_m": round(depth_m, 3),
                "lining_m": round(lining_eff_mm / 1000.0, 3),
                "file": fname,
                "rel": fname,
                "page": 1,
                "bbox": [round(clip_rect.x0, 1), round(clip_rect.y0, 1), round(clip_rect.x1, 1), round(clip_rect.y1, 1)],
            }
    except Exception:  # noqa: BLE001
        spec = None

    ocr_layout._write_cached_json(cpaths, {"spec": spec})
    return spec


def parse_aux_section_unit_volumes(
    ditch_pdfs: list[str] | None = None,
    wall_pdfs: list[str] | None = None,
    *,
    struct_pdf_path: str | None = None,
    project_root: str | None = None,
    cache_dir=None,
) -> dict:
    """解析工程《排水沟施工图》与《挡土墙施工图》标准断面每米工程量（挖土方量 m³/m、本体方量 m³/m）。

    未显式传入 PDF 列表时，自动从 `struct_pdf_path` 所在结构卷/兄弟目录发现对应图纸。
    """
    if ditch_pdfs is None and wall_pdfs is None:
        found = discover_aux_section_pdfs(struct_pdf_path=struct_pdf_path, project_root=project_root)
        ditch_pdfs = found["drainage_ditch_pdfs"]
        wall_pdfs = found["retaining_wall_pdfs"]

    # 原 WinRT 入口仅支持 Windows。扫描件在其他平台按实测网格和标注位置复读。
    recognizer = None
    scan_errors = []
    if (wall_pdfs or ditch_pdfs) and not ocr_layout.available():
        try:
            from ..ocr_structured import StructuredOcrRouter
            recognizer = StructuredOcrRouter().foundation_grid_recognizer()
        except Exception as exc:
            scan_errors.append(type(exc).__name__)

    def raster(path, kind):
        if not callable(recognizer):
            return None
        try:
            from . import aux_raster
            reader = aux_raster.wall if kind == "wall" else aux_raster.ditch
            return reader(path,recognizer)
        except Exception as exc:
            scan_errors.append({"file":os.path.basename(path),"reason":type(exc).__name__})
            return None

    wall_by_height: dict[float, dict] = {}
    def differs(a,b):
        keys = ("excav_m3_per_m","body_m3_per_m","top_m","bot_m","depth_m","lining_m","b_m","h1_m","h2_m")
        return any(a.get(k)!=b.get(k) for k in keys)

    wall_sources: list[str] = []
    disputed = set()
    for wp in wall_pdfs or []:
        parsed = _parse_retaining_wall_section_pdf(wp, cache_dir=cache_dir) or raster(wp,"wall")
        if parsed:
            for hk, rec in parsed.items():
                if hk in wall_by_height and differs(wall_by_height[hk],rec):
                    disputed.add(hk)
                wall_by_height.setdefault(hk, rec)
            wall_sources.append(os.path.basename(wp))

    for h in sorted(disputed):
        wall_by_height.pop(h)
        scan_errors.append({"reason":"同墙高断面冲突","height_m":h})

    ditch_conflict = False
    ditch_default: dict | None = None
    ditch_sources: list[str] = []
    for dp in ditch_pdfs or []:
        dspec = _parse_drainage_ditch_section_pdf(dp, cache_dir=cache_dir) or raster(dp,"ditch")
        if dspec:
            if ditch_default is None:
                ditch_default = dspec
            elif differs(ditch_default,dspec):
                ditch_conflict = True
            ditch_sources.append(os.path.basename(dp))

    if ditch_conflict:
        scan_errors.append({"reason":"排水沟断面冲突"})
        ditch_default = None
    return {
        "scan_errors": scan_errors,
        "retaining_wall": {
            "by_height": wall_by_height,
            "source_files": sorted(set(wall_sources)),
        },
        "drainage_ditch": {
            "default": ditch_default,
            "source_files": sorted(set(ditch_sources)),
        },
    }
