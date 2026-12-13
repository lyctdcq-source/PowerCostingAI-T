# -*- coding: utf-8 -*-
"""《线路设备材料清册》一源三表状态机（MaterialSectionFSM）。

一次扫描《第二册 线路设备材料清册.pdf》，使用 GridCellExtractor 精确还原全部折行单元格与合并单元格，
按「单项工程 / 线路段 → 专业章节（电气材料 / 光缆材料 / 结构材料表）」状态机路由，投射产出：
1. 《结构设备材料表》（原位汇总填满固定 26 行 R03–R28，强制 kg→t / km→m 换算，产出 by_project 与 unassigned_qty）；
2. 《电气设备材料表》（C01–C09 逐条明细 + 备品/试验量 + 分单位量纲单重自校 + 供货方）；
3. 《光缆设备材料表》（独立 opt_sub_idx 游标 + 防单重误分电气 + ADSS/导引光缆 m→km 换算 + 供货方）；
4. 清册小计内生自平衡校验池（CHK-06）及独立钢材/接地/OPGW 基准（供 CHK-03/04/05/14/15 对账）。
"""
from __future__ import annotations

import functools
import os
import re
from pathlib import Path

import yaml

from .. import cache
from ..grid_parser import GridCellExtractor
from ..provenance import UnitConverter, make_evidence, make_prov
from ..store import STRUCT_MATERIAL_FIXED_ROWS

_SUBTOTAL_RE = re.compile(r"^(小计|合计|总计|共\s*计)")
_NOTE_RE = re.compile(r"^(注[:：]|说明[:：]|备注[:：]|以上为)")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_WIRE_NAME_RE = re.compile(
    r"(铝绞线|铝包钢绞线|钢芯铝绞线|架空地线|OPGW|ADSS|导引光缆|普通光缆|非金属光缆|通信光缆|进站光缆|导地线|架空绝缘导线)",
    re.IGNORECASE,
)
_OPTICAL_FITTING_EXCLUDE_WIRE_RE = re.compile(
    r"(线夹|夹具|接头盒|接续盒|终端盒|余缆架|防振锤|防振鞭|挂环|挂板|耐张串|悬垂串|金具|配线架|分纤箱|尾纤|跳纤)",
    re.IGNORECASE,
)
_OPTICAL_ITEM_RE = re.compile(
    r"(OPGW|ADSS|导引光缆|普通光缆|非金属光缆|通信光缆|进站光缆|光缆接头盒|光缆接续盒|光缆终端盒"
    r"|余缆架|光缆耐张|光缆悬垂|光缆引下|光缆防振锤|光缆防振鞭|光纤配线架|ODF|光缆金具)",
    re.IGNORECASE,
)
_CONTINUATION_RE = re.compile(r"(续表|[（(]\s*续\s*[）)]|续页|接上页)")
# 仅「首段含小数点 + 后续纯数字小数尾部」才视为折行（如 "48.50 9"）；整数多段（数量+损耗，如 "74 1"）严禁合并
_WRAPPED_NUM_RE = re.compile(r"^-?\d+\.\d+(?:\s+\d+)+$")
_DISMANTLE_TITLE_RE = re.compile(r"(拆除明细|拆除清单|旧线拆除|拆除材料表|拆除及回收)")
_DISMANTLE_HDR_RE = re.compile(r"(拆除数量|拆除重量|拆除重|最终回收量|最终回收)")
_DISMANTLE_ENG_RE = re.compile(r"工程名\s*[:：]\s*([^\s|，,。；;]{2,40})")
_SAWTOOTH_RE = re.compile(r"锯齿")

from ..aux_rules import ACCEPTED_MAT_UNITS_DEFAULT, load_aux_rules as _shared_load_aux_rules

ACCEPTED_MAT_UNITS: tuple[str, ...] = (
    ACCEPTED_MAT_UNITS_DEFAULT
    if "基" in ACCEPTED_MAT_UNITS_DEFAULT
    else tuple(ACCEPTED_MAT_UNITS_DEFAULT) + ("基",)
)
_ACCEPTED_MAT_UNITS_SET = set(ACCEPTED_MAT_UNITS) | {"基"}


def load_aux_20261208_rules(config_path: str | os.PathLike | None = None) -> dict:
    """加载 `rules.aux_20261208.yaml` 配置字典（委托统一 `tizi.aux_rules` 单一真源，支持 mtime_ns 热更新）。"""
    return _shared_load_aux_rules(config_path)


def _accepted_units_set(aux_rules: dict | None = None) -> set[str]:
    rules = aux_rules if isinstance(aux_rules, dict) else load_aux_20261208_rules()
    units = (rules.get("materials") or {}).get("accepted_units")
    if isinstance(units, (list, tuple)) and units:
        return set(units) | _ACCEPTED_MAT_UNITS_SET
    return set(_ACCEPTED_MAT_UNITS_SET)


# 完整保留母版 Sheet1!$L$2:$L$18 与《隐藏表（勿删）》D44:D58 原生合法单位（如 千米/吨/串/付/支/只/件/批/根），禁止强行改写
_STD_UNIT_MAP = {
    "米": "米", "m": "m", "延米": "m",
    "千米": "千米", "公里": "km", "km": "km",
    "吨": "吨", "t": "t",
    "千克": "kg", "公斤": "kg", "kg": "kg",
    "克": "g", "g": "g",
    "立方米": "m³", "方": "m³", "m3": "m³", "m³": "m³",
    "平方米": "平方米", "平米": "m²", "m2": "m²", "m²": "m²",
    "套": "套", "付": "付", "副": "付",
    "个": "个", "只": "只", "支": "支", "根": "根", "件": "件", "批": "批", "基": "基", "条": "根",
    "片": "片", "块": "块", "台": "台", "组": "组", "串": "串",
}


def _std_unit(raw_u: str) -> str:
    s = re.sub(r"\s+", "", str(raw_u or ""))
    if not s:
        return ""
    return _STD_UNIT_MAP.get(s, _STD_UNIT_MAP.get(s.lower(), s))


def _to_num(val):
    if val in (None, ""):
        return None
    s = str(val).strip().replace(",", "").replace("，", "")
    if not s or s in ("-", "—", "/"):
        return None
    if _WRAPPED_NUM_RE.match(s):
        merged = re.sub(r"\s+", "", s)
        if len(merged.split(".", 1)[1]) <= 4:
            s = merged
    try:
        f = float(s)
        return int(f) if f == int(f) else round(f, 4)
    except ValueError:
        m = _NUM_RE.search(s)
        if not m:
            return None
        f = float(m.group())
        return int(f) if f == int(f) else round(f, 4)


def _norm_hdr(s: str) -> str:
    return re.sub(r"[\s（）()]+", "", s or "")


def _is_header_row(texts: list) -> bool:
    joined = "".join(_norm_hdr(t) for t in texts)
    has_name = any(k in joined for k in ("材料名称", "设备名称", "器材名称", "物资名称", "名称"))
    has_qty = any(k in joined for k in ("数量", "设计用量", "用量", "净量", "计价数量"))
    has_unit = ("单位" in joined)
    return has_name and (has_qty or has_unit)


def _map_header_cols(cells: list, layout_profile=None) -> list:
    """将表头行单元格映射为标准语义键及 x 中心区间（优先精确识别本行表头文字，未知跨院列名且列数一致时回退 LayoutProfile）。"""
    lp_map: dict[int, str] = {}
    if isinstance(layout_profile, dict):
        for k, v in (layout_profile.get("column_mapping") or {}).items():
            try:
                lp_map[int(k)] = str(v)
            except (TypeError, ValueError):
                continue
    lp_max_idx = max(lp_map.keys(), default=-1)
    allow_lp_fallback = bool(lp_map) and abs(len(cells) - (lp_max_idx + 1)) <= 1

    col_defs = []
    for idx, c in enumerate(cells):
        raw_h = str(c.get("text") or "")
        h = _norm_hdr(raw_h)
        role = "other"
        unit_wt_in_tonnes = False
        unit_wt_per_km = False
        total_wt_in_tonnes = None

        if "序号" in h or "编号" == h:
            role = "seq"
        elif any(k in h for k in ("材料名称", "设备名称", "器材名称", "物资名称")) or h == "名称":
            role = "name"
        elif any(k in h for k in ("规格", "型号", "图号")):
            role = "spec"
        elif "单位重" in h or "单重" in h:
            role = "unit_wt"
            unit_wt_in_tonnes = bool(re.search(r"([（(]t[）)]|吨(?!/))", raw_h, re.IGNORECASE)) and ("kg" not in raw_h.lower())
            unit_wt_per_km = bool(re.search(r"(kg\s*/\s*km|kg\s*/\s*千米|千克\s*/\s*千米)", raw_h, re.IGNORECASE))
        elif "总重" in h or "拆除重" in h:
            role = "total_wt"
            if re.search(r"(kg|千克|公斤)", raw_h, re.IGNORECASE):
                total_wt_in_tonnes = False
            elif re.search(r"([（(]t[）)]|吨|t$)", raw_h, re.IGNORECASE):
                total_wt_in_tonnes = True
        elif "单位" in h:
            role = "unit"
        elif any(k in h for k in ("最终回收", "回收量")):
            role = "qty_recycle"
        elif any(k in h for k in ("损耗", "整盘裕度", "裕度", "盘长余量", "施工余量")):
            role = "qty_loss"  # 施工损耗/整盘裕度：严禁填入「设计用量」或「试验或备用量」！
        elif "试验" in h and not any(k in h for k in ("备用", "备品", "备件")):
            role = "qty_test"
        elif any(k in h for k in ("试验", "备用", "备品", "备件")):
            role = "qty_spare"
        elif "设计用量" in h or "设计数量" in h or "设计" in h:
            role = "qty_design"
        elif "最终" in h or "总用量" in h or "总计数量" in h or "订货数量" in h:
            role = "qty_final"
        elif any(k in h for k in ("数量", "净量", "计价数量")):
            role = "qty_design"
        elif "物资类别" in h or "供货" in h:
            role = "supplier"
        elif "备注2" in h:
            role = "remark2"
        elif "备注" in h:
            role = "remark1"
        elif allow_lp_fallback:
            lp_field = lp_map.get(idx, "")
            lp_role_map = {
                "序号": "seq", "材料名称": "name", "规格型号": "spec",
                "单重": "unit_wt", "单位": "unit", "数量": "qty_design", "备注": "remark1",
            }
            role = lp_role_map.get(lp_field, "other")
        col_defs.append({
            "role": role,
            "header": h,
            "raw_header": raw_h,
            "unit_wt_in_tonnes": unit_wt_in_tonnes,
            "unit_wt_per_km": unit_wt_per_km,
            "total_wt_in_tonnes": total_wt_in_tonnes,
            "x0": c["x0"],
            "x1": c["x1"],
            "xc": (c["x0"] + c["x1"]) / 2.0,
        })
    return col_defs


def _bind_row_to_cols(cells: list, col_defs: list) -> tuple[dict, dict]:
    """按 x 中心把当前行单元格对齐到表头定义（免疫偶发列合并）。"""
    out = {}
    out_bbox = {}
    for c in cells:
        xc = (c["x0"] + c["x1"]) / 2.0
        best = None
        best_dist = 1e9
        for cd in col_defs:
            if cd["x0"] - 4.0 <= xc <= cd["x1"] + 4.0:
                best = cd
                break
            d = abs(xc - cd["xc"])
            if d < best_dist:
                best_dist = d
                best = cd
        if best and best["role"] != "other":
            role = best["role"]
            txt = (c["text"] or "").strip()
            if txt:
                if role in out and out[role] != txt:
                    out[role] = f"{out[role]} {txt}".strip()
                else:
                    out[role] = txt
                out_bbox[role] = c["bbox"]
    return out, out_bbox


def _extract_supplier(*texts):
    for t in texts:
        s = str(t or "")
        if "甲供" in s:
            return "甲供"
        if "乙供" in s:
            return "乙供"
    return ""


def _extract_title_sig(txt: str) -> str:
    """提取章节标题中的工程名/回路代号指纹，用于识别分页续表（避免同一线路段续页重复递增游标）。"""
    t = re.sub(r"\s+", "", txt or "")
    if not t:
        return ""
    m_c = _TITLE_CIRCUIT_RE.search(t)
    if m_c:
        codes = ",".join(sorted(c.strip().upper() for c in re.split(r"[\s、,/及和&+]+", m_c.group(1)) if c.strip()))
        return f"circuit:{codes}"
    m_eng = re.search(r"工程名[:：]([^序表]{2,36})", t)
    if m_eng:
        return f"eng:{m_eng.group(1).strip('-～~')}"
    m_line = re.search(r"(\d{2,3}kV[^结构电气光缆材料表续]{2,24})", t, re.IGNORECASE)
    if m_line:
        return f"line:{m_line.group(1)}"
    return ""


def _detect_segment_label(banner_text: str, current_seg: str, sub_idx: int) -> str:
    txt = re.sub(r"\s+", "", banner_text or "")
    if not txt:
        return current_seg
    m_bc = re.search(r"[（(]([A-F][、,，]?[A-F]?回)[）)]", txt)
    if m_bc:
        return m_bc.group(1)
    m_eng = re.search(r"工程名[:：]([^序]{2,36})", txt)
    if m_eng:
        seg = m_eng.group(1).strip("-～~")
        if seg:
            if "220kV" in seg and ("π" in seg or "Ⅲ" in seg):
                return "B、C回（220kVπ接段）"
            if "110kV" in seg and "双回" in seg:
                return "D回（110kV双回段）"
            if "110kV" in seg:
                return f"110kV线路段（单项{sub_idx}）"
            if "220kV" in seg:
                return f"220kV线路段（单项{sub_idx}）"
            return seg[:28]
    if "结构材料表" in txt:
        if "B、C" in txt or "B,C" in txt:
            return "B、C回（220kVπ接段）"
        if "110kV" in txt:
            return f"110kV线路段（单项{sub_idx}）"
    return current_seg


def _detect_header_section(texts: list, current_section: str) -> str:
    """根据表头独有列指纹自动精准路由到 electrical / optical / structural / dismantle，兼容跨院语义措辞。

    修复 GAP-OPT-01：含「单重/单位重」列的光缆表绝不误分进电气表！
    修复 P0-5：含「拆除数量/拆除重量/最终回收量」表头强制进入 dismantle，且拆除态内不被普通表头拉回新建表。
    """
    joined = "".join(_norm_hdr(t) for t in texts)
    if _DISMANTLE_HDR_RE.search(joined) or _DISMANTLE_TITLE_RE.search(joined):
        return "dismantle"
    if current_section == "dismantle":
        return "dismantle"
    if any(k in joined for k in ("材料规格或型号", "物资类别", "结构材料")):
        return "structural"
    if any(k in joined for k in ("光缆", "OPGW", "ADSS", "纤芯", "芯数")):
        return "optical"
    # 处于光缆章节时，跨页续表表头（即使包含「材料名称」「单重」）应保持光缆章节，不被抢回电气表
    if current_section == "optical" and "电气" not in joined:
        return "optical"
    if "设备名称" in joined and "电气" not in joined:
        return "optical"
    if any(k in joined for k in ("材料名称", "器材名称")) and any(k in joined for k in ("单位重", "规格或图号", "单重", "型号规格")):
        return "electrical"
    return current_section


def _classify_struct_row(name: str, spec: str, unit: str, sub_part: str, remark: str = "", context: str = ""):
    """将结构材料表原始条目映射到母版《结构设备材料表》固定行号 R03–R28。

    修复 GAP-MAT-S04：
    - R07 覆盖独立列示的基础护板/角钢护板；
    - 精准区分防坠落装置 1 系列（钢绞线式 R19~R22）与 2 系列（导轨式 R23~R28，覆盖 R24/R27/R28）。
    """
    n = (name or "").replace(" ", "")
    sp = (spec or "").replace(" ", "")
    rem = (remark or "").replace(" ", "")
    part = (sub_part or "").replace(" ", "")
    ctx = (context or "").replace(" ", "")
    combo = f"{n}|{sp}|{part}|{rem}"
    combo_ctx = f"{combo}|{ctx}"
    grade_txt = f"{n}|{sp}|{rem}".upper()
    explicit_no_hs = ("不含高强" in combo) or ("无高强" in combo)
    explicit_hs = (not explicit_no_hs) and (
        any(k in grade_txt for k in ("Q390", "Q420", "Q460"))
        or ("高强" in combo)
    )
    explicit_low_grade = any(k in grade_txt for k in ("Q235", "Q345", "Q355"))

    # 跳过基础检测/钢护筒/灌注桩充盈量/锯齿部分等（灌注桩充盈量定额已含，锯齿部分单列至 struct_meta.sawtooth_m3 防污染 R11 与 CHK-08）
    if any(k in combo for k in ("检测", "试块", "静载", "声波", "应变", "钢护筒", "拉线", "接地", "充盈", "锯齿")):
        return None
    if "角钢塔" in n or ("铁塔" in n and "角钢" in combo):
        if explicit_hs:
            return 3  # 角钢（含高强钢）
        if explicit_no_hs or explicit_low_grade:
            return 4  # 角钢（不含高强钢）
        return 3
    if "钢管杆" in n or "钢管塔" in n:
        if explicit_hs:
            return 5
        if explicit_no_hs or explicit_low_grade:
            return 6
        return 5
    if "护板" in n or "基础护板" in combo or "角钢护板" in combo or ("护板" in combo and "钢筋" in combo):
        return 7
    if "钢筋" in n or "钢筋" in sp:
        if "护壁" in rem or "护壁" in n or "护壁" in sp or "护壁" in part:
            return 9
        return 8  # 基础钢筋
    if "地脚螺栓" in n or "地脚螺母" in n or "地脚螺栓" in sp:
        return 10
    if "垫层" in n or "垫层" in rem or "垫层" in sp:
        return 13
    if "保护帽" in n or "保护帽" in rem or "保护帽" in sp:
        return 14
    if "混凝土" in n or "砼" in n or re.match(r"^C\d{2}", sp):
        if "护壁" in rem or "护壁" in n or "护壁" in part:
            return 12
        return 11  # 基础本体（含附加）
    if "排水沟" in n:
        return 15
    if "护坡" in n:
        return 16
    if "挡土墙" in n:
        return 17
    if "防撞" in n:
        return 18

    # 防坠落装置 1 系列（钢绞线式 R19~R22）与 2 系列（导轨式 R23~R28）
    is_fall_arrest = any(k in combo for k in (
        "防坠落", "防坠器", "防坠", "钢绞线", "钢丝绳", "张紧", "导轨", "转向器", "截止器", "连接器",
        "其他部件2", "其它部件2",
    )) or ("防坠" in ctx or "导轨" in ctx)
    if is_fall_arrest:
        is_series2 = (
            any(k in combo_ctx for k in ("导轨", "防坠落2", "防坠落装置2", "2系列", "系列2", "轨式"))
            or any(k in combo for k in ("导轨2", "防坠器2", "转向器2", "截止器2", "连接器2", "其他部件2", "其它部件2"))
        )
        # 导轨本体优先匹配，避免 "导轨防坠器" 被导轨截胡
        if "转向器" in combo:
            return 25
        if "截止器" in combo:
            return 26
        if "防坠器" in combo or "制动器" in combo or "自锁器" in combo:
            return 24 if (is_series2 or "防坠器2" in combo) else 20
        if "连接器" in combo:
            return 27 if (is_series2 or "连接器2" in combo) else 21
        if "张紧" in combo:
            return 22
        if "钢绞线" in combo or "钢丝绳" in combo:
            return 19
        if "其他部件" in combo or "其它部件" in combo or (is_series2 and any(k in combo for k in ("其他", "其它", "部件", "配件", "支架", "固定", "夹具"))):
            return 28
        if "导轨" in combo:
            return 23
    return None


def _convert_struct_qty(qty, src_unit: str, target_unit: str) -> tuple[float | None, bool, str, bool]:
    """按结构材料表目标单位强制执行量纲换算（修复 GAP-MAT-S01）。

    返回: (converted_qty, is_converted, trace_str, is_dim_mismatch)
    """
    if qty is None:
        return None, False, "", False
    try:
        val = float(qty)
    except (TypeError, ValueError):
        return None, False, "", False

    su_raw = str(src_unit or "").strip()
    su = _std_unit(su_raw).lower()
    tu = _std_unit(target_unit).lower()

    # 量纲守护：母版要求体积 m³，清册给长度 m → 禁止按方直填
    if tu == "m³" and su in ("m", "米", "km", "千米"):
        return None, False, "", True

    if tu in ("t", "吨"):
        if su in ("kg", "千克", "公斤"):
            out_v, _ = UnitConverter.convert(val, "kg", "t", decimals=3)
            return out_v, True, f"{val:g} kg ÷ 1000 = {out_v:g} t", False
        if su in ("g", "克"):
            out_v = round(val / 1e6, 6)
            return out_v, True, f"{val:g} g ÷ 1000000 = {out_v:g} t", False
        if su in ("t", "吨", ""):
            out_v = round(val, 3)
            return out_v, False, f"{out_v:g} t", False
        return round(val, 3), False, f"{val:g} {su_raw or target_unit}", False

    if tu in ("m", "米"):
        if su in ("km", "千米", "公里"):
            out_v, _ = UnitConverter.convert(val, "km", "m", decimals=3)
            return out_v, True, f"{val:g} km × 1000 = {out_v:g} m", False
        if su in ("mm", "毫米"):
            out_v, _ = UnitConverter.convert(val, "mm", "m", decimals=3)
            return out_v, True, f"{val:g} mm ÷ 1000 = {out_v:g} m", False
        return round(val, 3), False, f"{val:g} m", False

    return round(val, 3), False, f"{val:g} {target_unit}", False


def check_material_unit_weight(
    name: str,
    spec: str,
    qty,
    unit: str,
    unit_wt,
    total_wt,
    *,
    qty_final=None,
    unit_wt_per_km: bool = False,
    total_wt_in_tonnes: bool | None = None,
    tol: float = 0.02,
) -> dict:
    """分单位量纲行级单重自校（GAP-ELEC-04 / GAP-OPT-04 / P0-4）。

    - 优先使用含损耗清册最终数量 `qty_final` 与 `total_wt` 校核（若未闭合再回退 `qty` 复核），消除含损耗口径误报；
    - 导地线/光缆类（km / 千米 或 kg/km）：校验 `qty(km) × unit_wt(kg/km) ÷ 1000 ≈ total_wt(t)`（或 kg）
    - 计件类（串/付/套/个/片/块）：校验 `qty × unit_wt(kg) ≈ total_wt(kg)`（或 ÷1000 对比 t）
    """
    if (qty is None and qty_final is None) or unit_wt is None or total_wt is None:
        return {"checked": False, "ok": True, "mode": "skip", "trace": "", "diff_rate": 0.0}
    try:
        uw = float(unit_wt)
        tw = float(total_wt)
    except (TypeError, ValueError):
        return {"checked": False, "ok": True, "mode": "skip", "trace": "", "diff_rate": 0.0}
    if uw <= 0 or tw <= 0:
        return {"checked": False, "ok": True, "mode": "skip", "trace": "", "diff_rate": 0.0}

    q_list: list[tuple[float, str]] = []
    if qty_final is not None:
        try:
            qf = float(qty_final)
            if qf > 0:
                q_list.append((qf, "含损耗最终数量"))
        except (TypeError, ValueError):
            pass
    if qty is not None:
        try:
            qd = float(qty)
            if qd > 0 and all(abs(qd - prev_q) > 1e-9 for prev_q, _ in q_list):
                q_list.append((qd, "设计用量"))
        except (TypeError, ValueError):
            pass
    if not q_list:
        return {"checked": False, "ok": True, "mode": "skip", "trace": "", "diff_rate": 0.0}

    u_norm = _std_unit(unit).lower()
    is_km = u_norm in ("km", "千米")
    is_wire = (
        bool(_WIRE_NAME_RE.search(f"{name or ''} {spec or ''}"))
        or is_lead_in_optical_item(name, spec)
    ) and not bool(
        _OPTICAL_FITTING_EXCLUDE_WIRE_RE.search(f"{name or ''}")
    )

    def _eval_one(q: float, q_label: str) -> dict:
        basis_tag = f"[{q_label}]" if q_label == "含损耗最终数量" else ""
        if is_km or unit_wt_per_km or (is_wire and u_norm in ("m", "米")):
            q_km = q / 1000.0 if u_norm in ("m", "米") else q
            exp_kg = q_km * uw
            exp_t = exp_kg / 1000.0
            rate_t = abs(exp_t - tw) / tw
            rate_kg = abs(exp_kg - tw) / tw
            if total_wt_in_tonnes is True:
                ok = rate_t <= tol
                return {
                    "checked": True, "ok": ok, "mode": "wire_km_t", "qty_basis": q_label,
                    "expected": round(exp_t, 4), "actual": round(tw, 4), "diff_rate": round(rate_t, 4),
                    "trace": f"线材量纲自校{basis_tag}：{q_km:g} km × {uw:g} kg/km ÷ 1000 = {exp_t:.4g} t vs 清册总重 {tw:g} t（偏差 {rate_t * 100:.2f}%）",
                }
            if total_wt_in_tonnes is False:
                ok = rate_kg <= tol
                return {
                    "checked": True, "ok": ok, "mode": "wire_km_kg", "qty_basis": q_label,
                    "expected": round(exp_kg, 3), "actual": round(tw, 3), "diff_rate": round(rate_kg, 4),
                    "trace": f"线材量纲自校{basis_tag}：{q_km:g} km × {uw:g} kg/km = {exp_kg:.4g} kg vs 清册总重 {tw:g} kg（偏差 {rate_kg * 100:.2f}%）",
                }
            if rate_t <= tol:
                return {
                    "checked": True, "ok": True, "mode": "wire_km_t", "qty_basis": q_label,
                    "expected": round(exp_t, 4), "actual": round(tw, 4), "diff_rate": round(rate_t, 4),
                    "trace": f"线材量纲自校{basis_tag}：{q_km:g} km × {uw:g} kg/km ÷ 1000 = {exp_t:.4g} t vs 清册总重 {tw:g} t（偏差 {rate_t * 100:.2f}%）",
                }
            if rate_kg <= tol:
                return {
                    "checked": True, "ok": True, "mode": "wire_km_kg", "qty_basis": q_label,
                    "expected": round(exp_kg, 3), "actual": round(tw, 3), "diff_rate": round(rate_kg, 4),
                    "trace": f"线材量纲自校{basis_tag}：{q_km:g} km × {uw:g} kg/km = {exp_kg:.4g} kg vs 清册总重 {tw:g} kg（偏差 {rate_kg * 100:.2f}%）",
                }
            use_t = rate_t <= rate_kg
            if use_t:
                return {
                    "checked": True, "ok": False, "mode": "wire_km_t", "qty_basis": q_label,
                    "expected": round(exp_t, 4), "actual": round(tw, 4), "diff_rate": round(rate_t, 4),
                    "trace": f"线材量纲自校偏离{basis_tag}：{q_km:g} km × {uw:g} kg/km ÷ 1000 = {exp_t:.4g} t vs 清册总重 {tw:g} t（偏差 {rate_t * 100:.2f}% > {tol * 100:g}%）",
                }
            return {
                "checked": True, "ok": False, "mode": "wire_km_kg", "qty_basis": q_label,
                "expected": round(exp_kg, 3), "actual": round(tw, 3), "diff_rate": round(rate_kg, 4),
                "trace": f"线材量纲自校偏离{basis_tag}：{q_km:g} km × {uw:g} kg/km = {exp_kg:.4g} kg vs 清册总重 {tw:g} kg（偏差 {rate_kg * 100:.2f}% > {tol * 100:g}%）",
            }

        # 计件类：qty × unit_wt(kg) ≈ total_wt(kg)
        exp_kg = q * uw
        exp_t = exp_kg / 1000.0
        rate_kg = abs(exp_kg - tw) / tw
        rate_t = abs(exp_t - tw) / tw
        if total_wt_in_tonnes is True:
            ok = rate_t <= tol
            return {
                "checked": True, "ok": ok, "mode": "piece_t", "qty_basis": q_label,
                "expected": round(exp_t, 4), "actual": round(tw, 4), "diff_rate": round(rate_t, 4),
                "trace": f"计件单重自校{basis_tag}：{q:g} × {uw:g} kg ÷ 1000 = {exp_t:.4g} t vs 清册总重 {tw:g} t（偏差 {rate_t * 100:.2f}%）",
            }
        if total_wt_in_tonnes is None and rate_kg > tol and rate_t <= tol:
            return {
                "checked": True, "ok": True, "mode": "piece_t", "qty_basis": q_label,
                "expected": round(exp_t, 4), "actual": round(tw, 4), "diff_rate": round(rate_t, 4),
                "trace": f"计件单重自校{basis_tag}：{q:g} × {uw:g} kg ÷ 1000 = {exp_t:.4g} t vs 清册总重 {tw:g} t（偏差 {rate_t * 100:.2f}%）",
            }
        ok = rate_kg <= tol
        return {
            "checked": True, "ok": ok, "mode": "piece_kg", "qty_basis": q_label,
            "expected": round(exp_kg, 3), "actual": round(tw, 3), "diff_rate": round(rate_kg, 4),
            "trace": f"计件单重自校{basis_tag}：{q:g} × {uw:g} kg = {exp_kg:.4g} kg vs 清册总重 {tw:g} kg（偏差 {rate_kg * 100:.2f}%）",
        }

    first_res = _eval_one(q_list[0][0], q_list[0][1])
    if first_res.get("ok") or len(q_list) == 1:
        return first_res
    second_res = _eval_one(q_list[1][0], q_list[1][1])
    if second_res.get("ok"):
        return second_res
    return first_res if first_res.get("diff_rate", 1e9) <= second_res.get("diff_rate", 1e9) else second_res


ITEM_CATEGORY_LABELS: dict[str, str] = {
    "wire": "导地线",
    "insulator": "绝缘子",
    "fitting": "金具",
    "damper": "防振锤",
    "grounding": "接地",
    "opgw": "光缆",
    "adss": "光缆",
    "lead_in": "光缆",
    "joint_box": "光缆",
    "rack": "光缆",
    "monitor": "其他",
    "other": "其他",
}


def get_item_category_label(category: str | None) -> str:
    """将材料机读分类码映射为统一前端大类筛选展示标签（导地线/绝缘子/金具/防振锤/接地/光缆/其他）。"""
    c = str(category or "").strip()
    if c in ("导地线", "绝缘子", "金具", "防振锤", "接地", "光缆", "其他"):
        return c
    return ITEM_CATEGORY_LABELS.get(c.lower(), "其他")


_STD_OPTICAL_CORE_COUNTS = frozenset({4, 6, 8, 12, 16, 24, 32, 36, 48, 60, 64, 72, 96, 128, 144, 288})
_OPGW_EXPLICIT_CORE_ZH_RE = re.compile(r"(?<![A-Za-z0-9.])(\d{1,3})\s*(?:芯|纤芯)")
_OPGW_DUAL_B_CORE_RE = re.compile(
    r"(?:OPGW|ADSS|GY[A-Z0-9]*|MGTSV|光缆)[^A-Za-z0-9]*?(?:[A-Z0-9]+/)?(\d{1,3})\s*B\d+(?:\.\d+)?\s*\+\s*(\d{1,3})\s*B\d+(?:\.\d+)?",
    re.IGNORECASE,
)
_OPGW_SINGLE_B_CORE_RE = re.compile(
    r"(?:^|[-_/\s(（])(\d{1,3})\s*(?:B[1-6](?:\.\d)?|G\.?65[257][A-Z]?|SM)(?=$|[-_/\s)）+])",
    re.IGNORECASE,
)
_OPGW_F_CORE_RE = re.compile(
    r"(?:OPGW|ADSS|GY[A-Z0-9]*)[-_/\s]+(?:[A-Z0-9]+/)?(\d{1,3})F(?=$|[-_/\s)）])",
    re.IGNORECASE,
)
_OPGW_NUMERIC_PAIR_RE = re.compile(
    r"OPGW[-_/\s]+(?:[A-Z0-9]+/)?(\d{1,3})[-_](\d{2,3})(?=$|[^0-9])",
    re.IGNORECASE,
)

_LEAD_IN_OPTICAL_EXCLUDE_RE = re.compile(
    r"(接头盒|接续盒|终端盒|分纤箱|配线架|ODF|余缆架|防振锤|防振鞭|线夹|夹具"
    r"|耐张串|悬垂串|耐张|悬垂|挂环|挂板|金具|尾纤|跳纤|光端机|套管|保护管|标识牌|警示牌|支架|抱箍|熔接)",
    re.IGNORECASE,
)
_LEAD_IN_OPTICAL_INCLUDE_RE = re.compile(
    r"(导引光缆|进站光缆|入站光缆|站内光缆|引入光缆|普通光缆|非金属光缆|非金属阻燃光缆|阻燃光缆"
    r"|管道光缆|直埋光缆|地埋光缆|GYFTZ?Y|GYT[ASY]|MGTSV|GJFJV)",
    re.IGNORECASE,
)


def extract_opgw_core_count(spec_text: str) -> int | None:
    """从 OPGW/光缆规格型号中精准提取纤芯芯数（如 OPGW-24B1-100 → 24、OPGW-48B1 → 48、24芯 → 24）。

    规避将截面积（100/120/150 mm²）或电压等级（110kV/220kV）误判为芯数。
    """
    raw = str(spec_text or "").strip()
    if not raw:
        return None
    # 剔除显式电压等级与截面积单位段，防干扰
    cleaned = re.sub(r"\d+(?:\.\d+)?\s*(?:kV|KV|mm2|mm²|㎡)", " ", raw)

    m_zh = _OPGW_EXPLICIT_CORE_ZH_RE.search(cleaned)
    if m_zh:
        n = int(m_zh.group(1))
        if 1 <= n <= 288:
            return n

    m_dual = _OPGW_DUAL_B_CORE_RE.search(cleaned)
    if m_dual:
        total = int(m_dual.group(1)) + int(m_dual.group(2))
        if 1 <= total <= 288:
            return total

    m_b = _OPGW_SINGLE_B_CORE_RE.search(cleaned)
    if m_b:
        n = int(m_b.group(1))
        if 1 <= n <= 288:
            return n

    m_f = _OPGW_F_CORE_RE.search(cleaned)
    if m_f:
        n = int(m_f.group(1))
        if 1 <= n <= 288:
            return n

    m_pair = _OPGW_NUMERIC_PAIR_RE.search(cleaned)
    if m_pair:
        n1, n2 = int(m_pair.group(1)), int(m_pair.group(2))
        if n1 in _STD_OPTICAL_CORE_COUNTS and n2 >= 40:
            return n1

    return None


def is_lead_in_optical_item(name: str, spec: str = "") -> bool:
    """识别导引光缆/进站光缆/普通非金属光缆本体，排除光缆接头盒、线夹、防振锤等附件及纯 OPGW 主缆。"""
    n = str(name or "").strip()
    sp = str(spec or "").strip()
    combo = f"{n} {sp}".strip()
    if not combo:
        return False
    if _LEAD_IN_OPTICAL_EXCLUDE_RE.search(n) or _LEAD_IN_OPTICAL_EXCLUDE_RE.search(combo):
        return False
    combo_up = combo.upper()
    if "OPGW" in combo_up and not any(k in combo for k in ("导引", "进站", "入站", "引入")):
        return False
    if _LEAD_IN_OPTICAL_INCLUDE_RE.search(combo):
        return True
    if "通信光缆" in combo and "OPGW" not in combo_up and "ADSS" not in combo_up:
        return True
    return False


def derive_struct_untaxed_price(
    template_row: int,
    tax_incl_price: float,
    *,
    rules_cfg: dict | None = None,
) -> tuple[float | None, float | None, str]:
    """按《结构设备材料表》行号分材料税率反算不含税单价（严禁全表统一 13%）。

    读取 `rules.aux_20261208.yaml` 中 `materials.tax_rates`：
    - 钢材/塔材/钢筋/地脚螺栓/防坠落等行 `R03..R10, R19..R28` 默认 13%（0.13）；
    - 商品砼/垫层/保护帽/排水沟/护坡/挡土墙/防撞墙等行 `R11..R18` 默认 3%（0.03）。
    返回 `(round(tax_incl_price / (1 + rate), 2), rate, formula_trace)`。
    """
    if tax_incl_price is None or isinstance(tax_incl_price, bool):
        return None, None, ""
    try:
        price = float(str(tax_incl_price).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None, None, ""
    if price < 0:
        return None, None, ""

    tr_raw = str(template_row or "").strip().upper()
    if tr_raw.startswith("R"):
        tr_raw = tr_raw[1:]
    try:
        tr = int(tr_raw)
    except (TypeError, ValueError):
        return None, None, ""

    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_20261208_rules()
    mat_section = cfg.get("materials") if isinstance(cfg.get("materials"), dict) else cfg
    tax_rates = mat_section.get("tax_rates") if isinstance(mat_section, dict) else {}
    tax_rates = tax_rates if isinstance(tax_rates, dict) else {}

    def _pick_rate(*keys, fallback: float) -> float:
        for k in keys:
            if k in tax_rates and tax_rates[k] is not None:
                try:
                    rv = float(tax_rates[k])
                    return rv / 100.0 if rv > 1.0 else rv
                except (TypeError, ValueError):
                    continue
        return fallback

    row_keys = (f"R{tr:02d}", f"r{tr:02d}", str(tr), tr)
    if 3 <= tr <= 6:
        rate = _pick_rate(*row_keys, "steel_tower", "default", fallback=0.13)
        cat_label = "塔材/钢材"
    elif 7 <= tr <= 9:
        rate = _pick_rate(*row_keys, "rebar", "default", fallback=0.13)
        cat_label = "钢筋/护板"
    elif tr == 10:
        rate = _pick_rate(*row_keys, "anchor_bolt", "default", fallback=0.13)
        cat_label = "地脚螺栓"
    elif 11 <= tr <= 18:
        rate = _pick_rate(*row_keys, "concrete", fallback=0.03)
        cat_label = "商品砼/砌体混凝土"
    elif 19 <= tr <= 28:
        rate = _pick_rate(*row_keys, "fall_arrest", "default", fallback=0.13)
        cat_label = "防坠落装置"
    else:
        rate = _pick_rate(*row_keys, "default", fallback=0.13)
        cat_label = "结构材料"

    if 1.0 + rate <= 0:
        return None, None, ""

    untaxed = round(price / (1.0 + rate), 2)
    rate_out = round(rate, 4)
    pct_str = f"{rate_out * 100:g}%"
    trace = f"R{tr:02d}（{cat_label}）按税率 {pct_str} 反算：{price:g} ÷ (1 + {rate_out:g}) = {untaxed:.2f} 元"
    return untaxed, rate_out, trace


def _classify_elec_category(name: str, spec: str) -> str:
    s = f"{name or ''} {spec or ''}"
    su = s.upper()
    if any(k in s for k in ("监测", "覆冰", "微气象", "视频", "山火", "故障定位", "舞动")):
        return "monitor"
    if any(k in s for k in ("防振锤", "防振鞭")):
        return "damper"
    if any(k in s for k in ("接地", "圆钢", "降阻", "接地极", "接地模块")):
        return "grounding"
    if _WIRE_NAME_RE.search(s) and not _OPTICAL_FITTING_EXCLUDE_WIRE_RE.search(name or ""):
        return "wire"
    if "绝缘子" in s or re.search(r"(悬垂|耐张|跳线).*串", s) or re.match(r"^[12][XVNT]-", (spec or "").upper()):
        return "insulator"
    if any(k in s for k in ("线夹", "挂环", "挂板", "联板", "球头", "碗头", "间隔棒", "接续管", "修补管", "重锤", "均压环", "护线条", "预绞丝")) or "NY-" in su:
        return "fitting"
    return "other"


def _classify_optical_category(name: str, spec: str) -> str:
    s = f"{name or ''} {spec or ''}"
    su = s.upper()
    if any(k in s for k in ("防振锤", "防振鞭")):
        return "damper"
    if any(k in s for k in ("接头盒", "接续盒", "终端盒", "分纤箱", "配线架")) or "ODF" in su:
        return "joint_box"
    if "余缆架" in s:
        return "rack"
    if any(k in s for k in ("线夹", "耐张", "悬垂", "引下", "金具", "挂环", "夹具")):
        return "fitting"
    if is_lead_in_optical_item(name, spec):
        return "lead_in"
    if "ADSS" in su:
        return "adss"
    if "OPGW" in su:
        return "opgw"
    return "other"


_STEEL_GRADE_RE = re.compile(r"Q(?:235|345|355|390|420|460)[A-Z]?", re.IGNORECASE)
_TITLE_CIRCUIT_RE = re.compile(r"[（(]\s*([A-Z](?:\s*[、,/及和&+]\s*[A-Z])*)\s*回\s*[）)]", re.IGNORECASE)
_UNASSIGNED_LABEL_RE = re.compile(r"(全工程|全线汇总|汇总表|合计|总汇总|未拆分)")


def _qty_to_tonnes(qty, unit: str) -> float | None:
    if qty is None:
        return None
    try:
        v = float(qty)
    except (TypeError, ValueError):
        return None
    u = _std_unit(unit).lower()
    if u in ("kg", "千克", "公斤"):
        return v / 1000.0
    if u in ("t", "吨", ""):
        return v
    return v


def _resolve_struct_item_project_detailed(item: dict, segment_registry=None) -> tuple[str, str, bool]:
    """将结构材料表条目归属到对应的单项工程 (project_id, project_name, is_exact)。

    当存在多个单项工程且条目为混编汇总（无法唯一匹配至单一工程）时，返回 ("", "", False) 计入 unassigned_qty。
    """
    explicit_pid = str(item.get("project_id") or "").strip()
    if explicit_pid == "__unassigned__":
        return ("", "", False)
    if explicit_pid:
        return (explicit_pid, str(item.get("project_name") or "").strip(), True)

    seg_name = str(item.get("segment") or "").strip()
    sec_title = str(item.get("section_title") or "").strip()

    if segment_registry is not None:
        # 1) 优先按结构表标题中的显式回路代号（如「（B、C 回）」）匹配注册表单项工程
        m_c = _TITLE_CIRCUIT_RE.search(sec_title) or _TITLE_CIRCUIT_RE.search(seg_name)
        if m_c:
            codes = [c.strip().upper() for c in re.split(r"[\s、,/及和&+]+", m_c.group(1)) if c.strip()]
            matched_pids = {}
            for c in codes:
                for s in getattr(segment_registry, "segments", ()) or ():
                    if c in (s.get("prefixes") or ()) or c in (s.get("declared_codes") or ()):
                        pid = str(s.get("project_id") or s.get("sub_project_key") or "").strip()
                        if pid:
                            matched_pids[pid] = str(s.get("project_name") or "")
            if len(matched_pids) == 1:
                only_pid, only_pn = next(iter(matched_pids.items()))
                return (only_pid, only_pn, True)
            if len(matched_pids) > 1:
                # 同一标题跨多个单项工程（混编）→ 未拆分
                return ("", "", False)
        # 2) 按当前段名精确查注册表
        if seg_name and hasattr(segment_registry, "project_for_segment"):
            pid, pname = segment_registry.project_for_segment(seg_name)
            if pid:
                return (pid, pname, True)
        # 3) 按工程名/段名子串模糊匹配
        matched_sub = {}
        for s in getattr(segment_registry, "segments", ()) or ():
            pn = str(s.get("project_name") or "").strip()
            sn = str(s.get("name") or "").strip()
            if (pn and (pn in sec_title or pn in seg_name)) or (sn and (sn in sec_title or sn in seg_name)):
                pid = str(s.get("project_id") or s.get("sub_project_key") or "").strip()
                if pid:
                    matched_sub[pid] = pn
        if len(matched_sub) == 1:
            only_pid, only_pn = next(iter(matched_sub.items()))
            return (only_pid, only_pn, True)
        if len(matched_sub) > 1:
            return ("", "", False)
        # 4) 仅 1 个单项工程时直接归属；多工程无法匹配时判为混编未拆分
        unique_projs = {}
        for s in getattr(segment_registry, "segments", ()) or ():
            pid = str(s.get("project_id") or s.get("sub_project_key") or "").strip()
            if pid and pid not in unique_projs:
                unique_projs[pid] = str(s.get("project_name") or "")
        if len(unique_projs) == 1:
            only_pid, only_pname = next(iter(unique_projs.items()))
            return (only_pid, only_pname, True)
        if len(unique_projs) > 1:
            return ("", "", False)

    if _UNASSIGNED_LABEL_RE.search(seg_name) or _UNASSIGNED_LABEL_RE.search(sec_title):
        return ("", "", False)
    if seg_name:
        return (seg_name, seg_name, True)
    if sec_title:
        return (sec_title, sec_title, True)
    return ("", "", False)


def _resolve_struct_item_project(item: dict, segment_registry=None) -> tuple[str, str]:
    """将结构材料表条目归属到对应的单项工程 (project_id, project_name)（向后兼容接口）。"""
    pid, pname, exact = _resolve_struct_item_project_detailed(item, segment_registry=segment_registry)
    if exact and pid:
        return (pid, pname)
    seg_name = str(item.get("segment") or "").strip()
    sec_title = str(item.get("section_title") or "").strip()
    fallback_pid = seg_name or sec_title or "default"
    return (fallback_pid, seg_name)


def build_per_project_struct_bench(struct_raw_items: list[dict], segment_registry=None) -> dict[str, dict]:
    """按单项工程（project_id）聚合结构材料清册基准：角钢塔/钢管杆/地脚螺栓重量及各塔型高强钢材质牌号。"""
    acc: dict[str, dict] = {}
    for it in struct_raw_items or []:
        tr = it.get("template_row")
        if tr is None:
            tr = _classify_struct_row(
                it.get("name") or "",
                it.get("spec") or "",
                it.get("unit") or "",
                it.get("sub_part") or "",
                it.get("remark") or "",
                it.get("fall_arrest_context") or "",
            )
        if tr is None:
            continue
        qty = it.get("qty")
        if qty is None:
            continue
        pid, pname = _resolve_struct_item_project(it, segment_registry=segment_registry)
        b = acc.setdefault(pid, {
            "project_id": pid,
            "project_name": pname,
            "segments": set(),
            "angle_tower_t": 0.0,
            "steel_pole_t": 0.0,
            "anchor_bolt_t": 0.0,
            "rebar_guard_t": 0.0,
            "rebar_body_t": 0.0,
            "rebar_wall_t": 0.0,
            "concrete_body_m3": 0.0,
            "concrete_wall_m3": 0.0,
            "angle_steel_grades": [],
            "angle_hs_grades": set(),
            "angle_has_hs_kw": False,
            "angle_seen_non_hs": False,
            "pole_steel_grades": [],
            "pole_hs_grades": set(),
            "pole_has_hs_kw": False,
            "pole_seen_non_hs": False,
        })
        if pname and not b["project_name"]:
            b["project_name"] = pname
        seg = str(it.get("segment") or "").strip()
        if seg:
            b["segments"].add(seg)

        spec_txt = f"{it.get('spec') or ''} {it.get('name') or ''} {it.get('remark') or ''}"
        spec_up = spec_txt.upper()
        grades = [g.upper() for g in _STEEL_GRADE_RE.findall(spec_up)]
        q_t = _qty_to_tonnes(qty, it.get("unit") or "")

        if tr in (3, 4):
            if q_t is not None:
                b["angle_tower_t"] += q_t
            for g in grades:
                if g not in b["angle_steel_grades"]:
                    b["angle_steel_grades"].append(g)
            if any(k in spec_up for k in ("Q420", "Q460")):
                b["angle_hs_grades"].add("Q420")
            if "Q390" in spec_up:
                b["angle_hs_grades"].add("Q390")
            if ("高强" in spec_txt and "不含高强" not in spec_txt) or (
                isinstance(it.get("tower_aq_lookup"), dict) and it["tower_aq_lookup"].get("has_hs") is True
            ):
                b["angle_has_hs_kw"] = True
            if any(k in spec_up for k in ("Q235", "Q345", "Q355")) or tr == 4:
                b["angle_seen_non_hs"] = True
        elif tr in (5, 6):
            if q_t is not None:
                b["steel_pole_t"] += q_t
            for g in grades:
                if g not in b["pole_steel_grades"]:
                    b["pole_steel_grades"].append(g)
            if any(k in spec_up for k in ("Q420", "Q460")):
                b["pole_hs_grades"].add("Q420")
            if "Q390" in spec_up:
                b["pole_hs_grades"].add("Q390")
            if ("高强" in spec_txt and "不含高强" not in spec_txt) or (
                isinstance(it.get("tower_aq_lookup"), dict) and it["tower_aq_lookup"].get("has_hs") is True
            ):
                b["pole_has_hs_kw"] = True
            if any(k in spec_up for k in ("Q235", "Q345", "Q355")) or tr == 6:
                b["pole_seen_non_hs"] = True
        elif tr == 7:
            if q_t is not None:
                b["rebar_guard_t"] += q_t
        elif tr == 8:
            if q_t is not None:
                b["rebar_body_t"] += q_t
        elif tr == 9:
            if q_t is not None:
                b["rebar_wall_t"] += q_t
        elif tr == 10:
            if q_t is not None:
                b["anchor_bolt_t"] += q_t
        elif tr == 11:
            try:
                if _std_unit(it.get("unit") or "") not in ("m", "米"):
                    b["concrete_body_m3"] += float(qty)
            except (TypeError, ValueError):
                pass
        elif tr == 12:
            try:
                if _std_unit(it.get("unit") or "") not in ("m", "米"):
                    b["concrete_wall_m3"] += float(qty)
            except (TypeError, ValueError):
                pass

    out: dict[str, dict] = {}
    for pid, b in acc.items():
        ang_t = round(b["angle_tower_t"], 3) or None
        pole_t = round(b["steel_pole_t"], 3) or None
        tot_t = round((ang_t or 0.0) + (pole_t or 0.0), 3) or None

        ang_has_hs = (
            True if (b["angle_hs_grades"] or b["angle_has_hs_kw"])
            else (False if b["angle_seen_non_hs"] else None)
        )
        ang_hs_grade = (
            "Q420" if "Q420" in b["angle_hs_grades"]
            else ("Q390" if "Q390" in b["angle_hs_grades"] else None)
        )
        pole_has_hs = (
            True if (b["pole_hs_grades"] or b["pole_has_hs_kw"])
            else (False if b["pole_seen_non_hs"] else None)
        )
        pole_hs_grade = (
            "Q420" if "Q420" in b["pole_hs_grades"]
            else ("Q390" if "Q390" in b["pole_hs_grades"] else None)
        )

        out[pid] = {
            "project_id": pid,
            "project_name": b["project_name"],
            "segments": sorted(b["segments"]),
            "angle_tower_t": ang_t,
            "steel_pole_t": pole_t,
            "total_tower_t": tot_t,
            "anchor_bolt_t": round(b["anchor_bolt_t"], 3) or None,
            "rebar_guard_t": round(b["rebar_guard_t"], 3) or None,
            "rebar_body_t": round(b["rebar_body_t"], 3) or None,
            "rebar_wall_t": round(b["rebar_wall_t"], 3) or None,
            "concrete_body_m3": round(b["concrete_body_m3"], 3) or None,
            "concrete_wall_m3": round(b["concrete_wall_m3"], 3) or None,
            "angle_has_high_strength": ang_has_hs,
            "angle_high_strength_grade": ang_hs_grade,
            "angle_steel_grades": list(b["angle_steel_grades"]),
            "pole_has_high_strength": pole_has_hs,
            "pole_high_strength_grade": pole_hs_grade,
            "pole_steel_grades": list(b["pole_steel_grades"]),
        }
    return out


_POLE_TOWER_KIND_RE = re.compile(
    r"(钢管杆|钢管塔|管塔|(?:^|-)(?:GF[JZ]|GJD|GZD|GFT|GG[JZ]|SGT|GGT))",
    re.IGNORECASE,
)


def _build_tower_hs_lookup(
    tower_rows: list[dict] | None,
    segment_registry=None,
) -> dict:
    """从《杆塔明细表》AQ 列（是否含高强钢 / 高强钢）构建按单项工程、线路段与全线的角钢/钢管高强钢反查索引。"""
    if not tower_rows:
        return {}

    def _new_bucket() -> dict:
        return {
            "angle": {"yes": 0, "no": 0, "grades": []},
            "pole": {"yes": 0, "no": 0, "grades": []},
        }

    by_project: dict[str, dict] = {}
    by_segment: dict[str, dict] = {}
    global_bucket = _new_bucket()

    for tr in tower_rows:
        if not isinstance(tr, dict):
            continue
        out = tr.get("out") or {}
        t_kind = str(out.get("杆塔类型") or "").strip()
        ttype = str(out.get("杆塔型号") or "").strip()
        if t_kind == "混凝土杆" or ("混凝土杆" in ttype or "砼杆" in ttype):
            continue
        if t_kind in ("钢管杆", "钢管塔") or (not t_kind and _POLE_TOWER_KIND_RE.search(ttype)):
            kind_key = "pole"
        else:
            kind_key = "angle"

        aq_raw = out.get("是否含高强钢")
        if aq_raw in (None, ""):
            aq_raw = out.get("高强钢")
        ar_raw = str(out.get("高强钢型号") or "").strip().upper()

        flag: bool | None = None
        if aq_raw is True or aq_raw == 1:
            flag = True
        elif aq_raw is False or aq_raw == 0:
            flag = False
        elif aq_raw not in (None, ""):
            aq_s = str(aq_raw).strip()
            aq_up = aq_s.upper()
            if aq_s in ("是", "含", "有", "含高强钢") or aq_up in ("Y", "YES", "TRUE", "1") or any(
                k in aq_up for k in ("Q390", "Q420", "Q460")
            ):
                flag = True
            elif aq_s in ("否", "不含", "无", "不含高强钢") or aq_up in ("N", "NO", "FALSE", "0"):
                flag = False

        if flag is None and any(k in ar_raw for k in ("Q390", "Q420", "Q460")):
            flag = True
        if flag is None:
            continue

        seg = str(out.get("线路段名称") or "").strip()
        pid = str(tr.get("project_id") or "").strip()
        if not pid and seg and segment_registry and hasattr(segment_registry, "project_for_segment"):
            pid_r, _ = segment_registry.project_for_segment(seg)
            pid = str(pid_r or "").strip()

        targets = [global_bucket[kind_key]]
        if pid:
            targets.append(by_project.setdefault(pid, _new_bucket())[kind_key])
        if seg:
            targets.append(by_segment.setdefault(seg, _new_bucket())[kind_key])

        for slot in targets:
            if flag:
                slot["yes"] += 1
            else:
                slot["no"] += 1
            if ar_raw and ar_raw not in slot["grades"]:
                slot["grades"].append(ar_raw)

    return {
        "by_project": by_project,
        "by_segment": by_segment,
        "global": global_bucket,
    }


def _resolve_tower_hs_for_item(
    item: dict,
    kind_key: str,
    tower_hs_lookup: dict,
    segment_registry=None,
) -> dict | None:
    """按工程 → 线路段 → 全线顺序反查《杆塔明细表》AQ 高强钢标志。"""
    if not tower_hs_lookup:
        return None
    pid, pname, is_exact = _resolve_struct_item_project_detailed(item, segment_registry=segment_registry)
    seg = str(item.get("segment") or "").strip()

    candidates: list[tuple[str, dict | None]] = []
    if is_exact and pid:
        b_proj = (tower_hs_lookup.get("by_project") or {}).get(pid)
        candidates.append((f"工程:{pname or pid}", b_proj.get(kind_key) if b_proj else None))
    if seg:
        b_seg = (tower_hs_lookup.get("by_segment") or {}).get(seg)
        candidates.append((f"线路段:{seg}", b_seg.get(kind_key) if b_seg else None))
    b_glob = tower_hs_lookup.get("global")
    candidates.append(("全线", b_glob.get(kind_key) if b_glob else None))

    for scope_lbl, slot in candidates:
        if not slot:
            continue
        y_cnt = int(slot.get("yes") or 0)
        n_cnt = int(slot.get("no") or 0)
        if y_cnt == 0 and n_cnt == 0:
            continue
        return {
            "has_hs": y_cnt > 0,
            "mixed": (y_cnt > 0 and n_cnt > 0),
            "yes_cnt": y_cnt,
            "no_cnt": n_cnt,
            "grades": list(slot.get("grades") or []),
            "scope": scope_lbl,
            "kind_label": "角钢塔" if kind_key == "angle" else "钢管杆/钢管塔",
        }
    return None


def build_structural_rows_from_items(
    struct_raw_items: list[dict],
    *,
    segment_registry=None,
    llm_cls_map: dict | None = None,
    excluded_overpour: list | None = None,
    aux_rules: dict | None = None,
    tower_rows: list[dict] | None = None,
) -> tuple[list[dict], list[dict], int, int]:
    """将原始结构条目汇总投射至固定 26 行《结构设备材料表》（R03–R28）。

    支持当结构表角钢塔/钢管杆未写明钢材牌号时，按工程/段/全线反查 `tower_rows` AQ 列（是否含高强钢）精准分流 R04/R06 或 R03/R05。
    返回: (struct_rows, classified_struct_items, llm_struct_rescued, unit_conversions_applied)
    """
    rules = aux_rules if isinstance(aux_rules, dict) else load_aux_20261208_rules()
    leave_price_blank = bool((rules.get("materials") or {}).get("leave_unit_price_blank", True))
    excluded_overpour = excluded_overpour or []
    tower_hs_lookup = _build_tower_hs_lookup(tower_rows, segment_registry=segment_registry)

    buckets: dict[int, list[dict]] = {}
    classified_struct_items: list[dict] = []
    llm_struct_rescued = 0

    for it in struct_raw_items or []:
        tr_rule = it.get("template_row")
        if tr_rule is None:
            tr_rule = _classify_struct_row(
                it.get("name") or "",
                it.get("spec") or "",
                it.get("unit") or "",
                it.get("sub_part") or "",
                it.get("remark") or "",
                it.get("fall_arrest_context") or "",
            )
        ik = f"structural|{it.get('name', '')}|{it.get('spec', '')}|{it.get('sub_part', '')}|{str(it.get('remark', ''))[:24]}"
        l_info = llm_cls_map.get(ik) if isinstance(llm_cls_map, dict) else None
        it_copy = dict(it)

        if tr_rule is not None:
            tr = int(tr_rule)
            it_copy["llm_routed"] = False
            grade_txt = f"{it.get('name', '')}|{it.get('spec', '')}|{it.get('remark', '')}".upper()
            has_explicit_grade = (
                "不含高强" in grade_txt
                or "无高强" in grade_txt
                or any(g in grade_txt for g in ("Q235", "Q345", "Q355", "Q390", "Q420", "Q460", "高强"))
            )
            if tr in (3, 5) and not has_explicit_grade:
                kind_key = "angle" if tr == 3 else "pole"
                aq_res = _resolve_tower_hs_for_item(it_copy, kind_key, tower_hs_lookup, segment_registry=segment_registry)
                if aq_res is not None:
                    it_copy["tower_aq_lookup"] = aq_res
                    if aq_res["has_hs"] is False:
                        tr = 4 if tr == 3 else 6
                    it_copy["grade_ambiguous"] = False
                else:
                    it_copy["grade_ambiguous"] = True
            else:
                it_copy["grade_ambiguous"] = False
        elif l_info and l_info.get("target_sheet") == "structural" and l_info.get("struct_row_no") is not None:
            combo_chk = f"{it.get('name', '')}|{it.get('spec', '')}|{it.get('remark', '')}"
            if any(k in combo_chk for k in ("检测", "试块", "静载", "声波", "应变", "钢护筒", "充盈", "锯齿")):
                tr = None
            else:
                tr = int(l_info["struct_row_no"])
                it_copy["llm_routed"] = True
                llm_struct_rescued += 1
        else:
            tr = None

        if tr is not None and it_copy.get("qty") is not None:
            it_copy["template_row"] = tr
            buckets.setdefault(tr, []).append(it_copy)
            classified_struct_items.append(it_copy)

    sawtooth_total_m3 = 0.0
    for it in struct_raw_items or []:
        combo_sw = f"{it.get('name', '')}|{it.get('spec', '')}|{it.get('sub_part', '')}|{it.get('remark', '')}"
        if _SAWTOOTH_RE.search(combo_sw) and it.get("qty") is not None:
            try:
                sawtooth_total_m3 += float(it["qty"])
            except (TypeError, ValueError):
                pass
    sawtooth_total_m3 = round(sawtooth_total_m3, 3)

    struct_rows: list[dict] = []
    unit_conversions_applied = 0

    for tr, cat, spec_lbl, unit_lbl in STRUCT_MATERIAL_FIXED_ROWS:
        hits = buckets.get(tr) or []
        valid_hits: list[dict] = []
        unit_mismatch: list[dict] = []
        row_conversions = 0

        for x in hits:
            conv_q, is_conv, conv_trace, is_mismatch = _convert_struct_qty(
                x.get("qty"), x.get("unit") or "", unit_lbl,
            )
            if is_mismatch:
                unit_mismatch.append(x)
                continue
            if conv_q is None:
                continue
            xc = dict(x)
            xc["conv_qty"] = conv_q
            xc["is_converted"] = is_conv
            xc["conv_trace"] = conv_trace
            if is_conv:
                row_conversions += 1
            valid_hits.append(xc)

        unit_conversions_applied += row_conversions
        by_seg_qty: dict[str, float] = {}
        by_project_acc: dict[str, dict] = {}
        unassigned_qty = 0.0
        sup_qty_map: dict[str, float] = {}

        has_llm_hit = any(bool(x.get("llm_routed")) for x in hits)
        has_grade_ambig = any(bool(x.get("grade_ambiguous")) for x in hits)
        aq_lookups = [x["tower_aq_lookup"] for x in valid_hits if isinstance(x.get("tower_aq_lookup"), dict)]
        has_aq_mixed = any(bool(a.get("mixed")) for a in aq_lookups)

        if unit_mismatch and not valid_hits:
            raw_m = round(sum(float(x["qty"]) for x in unit_mismatch), 3)
            qty_status = "pending"
            qty_method = "rollup"
            mismatch_desc = " + ".join(f"{x.get('name', '')}({x['qty']:g}{x.get('unit', '')})" for x in unit_mismatch)
            if tr == 15:
                # P1-7：R15 排水沟遇「米」单位时不静默丢弃，保留原值标 pending 并注明单位换算提示
                total_qty = raw_m
                qty_conf = 0.60
                qty_note = (
                    f"单位换算提示：清册原文为长度 {raw_m:g} m，母版 R15 要求体积 {unit_lbl}，"
                    f"已暂保留原值（{raw_m:g} m）标 pending，请按排水沟设计断面换算为 {unit_lbl} 后确认"
                )
                trace = f"清册原文：{mismatch_desc}（待按断面换算 m→{unit_lbl}，暂留原值 {raw_m:g}）"
                for mx in unit_mismatch:
                    mq = round(float(mx["qty"]), 3)
                    sg = str(mx.get("section_title") or mx.get("segment") or "全线")
                    by_seg_qty[sg] = round(by_seg_qty.get(sg, 0.0) + mq, 3)
                    sup_i = str(mx.get("supplier") or "").strip()
                    if sup_i in ("甲供", "乙供"):
                        sup_qty_map[sup_i] = round(sup_qty_map.get(sup_i, 0.0) + mq, 3)
                    pid, pname, is_exact = _resolve_struct_item_project_detailed(mx, segment_registry=segment_registry)
                    if is_exact and pid:
                        bp = by_project_acc.setdefault(pid, {
                            "qty": 0.0,
                            "project_name": pname,
                            "suppliers": {},
                            "traces": [],
                            "evidences": [],
                        })
                        bp["qty"] += mq
                        if pname and not bp["project_name"]:
                            bp["project_name"] = pname
                        if sup_i in ("甲供", "乙供"):
                            bp["suppliers"][sup_i] = bp["suppliers"].get(sup_i, 0.0) + mq
                        bp["traces"].append(f"{mx.get('name', '')}({mq:g}{mx.get('unit', '')},待换算{unit_lbl})")
                        if mx.get("ev") and len(bp["evidences"]) < 6:
                            bp["evidences"].append(mx["ev"])
                    else:
                        unassigned_qty += mq
                by_project_out: dict[str, dict] = {}
                for pid, bp in by_project_acc.items():
                    p_qty = round(bp["qty"], 3)
                    p_sups = sorted(bp["suppliers"].keys())
                    p_sup = p_sups[0] if len(p_sups) == 1 else (
                        max(p_sups, key=lambda s: (bp["suppliers"][s], s == "甲供")) if len(p_sups) > 1 else None
                    )
                    by_project_out[pid] = {
                        "qty": p_qty,
                        "project_name": bp["project_name"],
                        "supplier": p_sup,
                        "trace": " + ".join(bp["traces"][:8]),
                        "evidences": bp["evidences"],
                    }
                unassigned_qty = round(unassigned_qty, 3)
            else:
                total_qty = None
                qty_conf = 0.0
                qty_note = f"量纲拦截：清册为长度 {raw_m:g} m，母版 R{tr:02d} 要求实体方量 {unit_lbl}，请按设计断面换算后录入"
                trace = f"清册原文：{mismatch_desc} → 缺断面系数，禁止按 m³ 直填"
                by_project_out = {}
                unassigned_qty = 0.0
        else:
            for vh in valid_hits:
                cq = float(vh["conv_qty"])
                sg = str(vh.get("section_title") or vh.get("segment") or "全线")
                by_seg_qty[sg] = round(by_seg_qty.get(sg, 0.0) + cq, 3)

                sup_i = str(vh.get("supplier") or "").strip()
                if sup_i in ("甲供", "乙供"):
                    sup_qty_map[sup_i] = round(sup_qty_map.get(sup_i, 0.0) + cq, 3)

                pid, pname, is_exact = _resolve_struct_item_project_detailed(vh, segment_registry=segment_registry)
                if is_exact and pid:
                    bp = by_project_acc.setdefault(pid, {
                        "qty": 0.0,
                        "project_name": pname,
                        "suppliers": {},
                        "traces": [],
                        "evidences": [],
                    })
                    bp["qty"] += cq
                    if pname and not bp["project_name"]:
                        bp["project_name"] = pname
                    if sup_i in ("甲供", "乙供"):
                        bp["suppliers"][sup_i] = bp["suppliers"].get(sup_i, 0.0) + cq
                    if vh["is_converted"]:
                        bp["traces"].append(f"{vh.get('name', '')}({vh['conv_trace']})")
                    else:
                        bp["traces"].append(f"{vh.get('name', '')}({cq:g}{unit_lbl})")
                    if vh.get("ev") and len(bp["evidences"]) < 6:
                        bp["evidences"].append(vh["ev"])
                else:
                    unassigned_qty += cq

            by_project_out: dict[str, dict] = {}
            for pid, bp in by_project_acc.items():
                p_qty = round(bp["qty"], 3)
                p_sups = sorted(bp["suppliers"].keys())
                if len(p_sups) == 1:
                    p_sup = p_sups[0]
                elif len(p_sups) > 1:
                    p_sup = max(p_sups, key=lambda s: (bp["suppliers"][s], s == "甲供"))
                else:
                    p_sup = None
                p_trace = " + ".join(bp["traces"][:8])
                if p_trace:
                    p_trace = f"{p_trace} = {p_qty:g} {unit_lbl}"
                by_project_out[pid] = {
                    "qty": p_qty,
                    "project_name": bp["project_name"],
                    "supplier": p_sup,
                    "trace": p_trace,
                    "evidences": bp["evidences"],
                }
            unassigned_qty = round(unassigned_qty, 3)

            if valid_hits:
                # 保证 sum(by_project) + unassigned_qty == total_qty 精确闭合
                total_qty = round(sum(v["qty"] for v in by_project_out.values()) + unassigned_qty, 3)
            else:
                total_qty = None

            if total_qty is None:
                qty_status, qty_method, qty_conf = "empty", "rollup", 0.0
            elif has_llm_hit:
                qty_status, qty_method, qty_conf = "llm_pending", "llm_semantic", 0.76
            elif has_grade_ambig:
                qty_status, qty_method, qty_conf = "pending", "rollup", 0.80
            elif has_aq_mixed:
                qty_status, qty_method, qty_conf = "pending", "rollup", 0.86
            elif aq_lookups:
                qty_status, qty_method, qty_conf = "confirmed", "rollup", 0.94
            else:
                qty_status, qty_method, qty_conf = "confirmed", "rollup", 0.98

            overpour_note = ""
            if tr == 11 and excluded_overpour:
                ov_sum = round(sum(float(x.get("qty") or 0) for x in excluded_overpour), 3)
                overpour_note = f"（已剔除单列灌注桩充盈量 {ov_sum:g} m³，防定额重复计取充盈系数）"
            sawtooth_note = ""
            if tr == 11 and sawtooth_total_m3 > 0:
                sawtooth_note = f"（已单列锯齿部分砼 {sawtooth_total_m3:g} m³ 至 struct_meta.sawtooth_m3，防重复计入本体砼）"
            conv_note = f"（含 {row_conversions} 项自动单位换算至 {unit_lbl}）" if row_conversions else ""
            aq_note = ""
            aq_trace = ""
            if aq_lookups:
                aq_parts = []
                seen_aq = set()
                for aq in aq_lookups:
                    key_aq = (aq["scope"], aq["kind_label"], aq["has_hs"], aq["yes_cnt"], aq["no_cnt"])
                    if key_aq in seen_aq:
                        continue
                    seen_aq.add(key_aq)
                    if aq["has_hs"]:
                        gr = f"({'/'.join(aq['grades'])})" if aq.get("grades") else ""
                        if aq.get("mixed"):
                            aq_parts.append(
                                f"[{aq['scope']}] {aq['kind_label']}AQ列含高强钢{aq['yes_cnt']}基/不含{aq['no_cnt']}基{gr}→归R{tr:02d}(混配待核)"
                            )
                        else:
                            aq_parts.append(
                                f"[{aq['scope']}] {aq['kind_label']}AQ列{aq['yes_cnt']}基含高强钢{gr}→归R{tr:02d}"
                            )
                    else:
                        aq_parts.append(
                            f"[{aq['scope']}] {aq['kind_label']}AQ列{aq['no_cnt']}基均不含高强钢→归R{tr:02d}"
                        )
                aq_joined = "；".join(aq_parts)
                aq_note = f"（清册无牌号，反查《杆塔明细表》AQ列：{aq_joined}）"
                aq_trace = f"反查杆塔明细表AQ列：{aq_joined}"
            extra_tag = (
                "（含 LLM 语义归类物资，待人工确认）" if has_llm_hit
                else (
                    "（清册未注明钢材牌号是否含高强钢 Q420/Q460，待核认）" if has_grade_ambig
                    else aq_note
                )
            )
            qty_note = (
                f"汇总清册结构材料表 {len(valid_hits)} 项{conv_note}{overpour_note}{sawtooth_note}{extra_tag}"
                if valid_hits else "本工程清册未出现该项"
            )
            trace_parts = []
            for x in valid_hits[:10]:
                seg_prefix = f"{x.get('segment', '')}:" if x.get("segment") else ""
                if x["is_converted"]:
                    trace_parts.append(f"{seg_prefix}{x.get('name', '')}[{x['conv_trace']}]")
                else:
                    trace_parts.append(f"{seg_prefix}{x.get('name', '')}({x['conv_qty']:g}{unit_lbl})")
            trace = " + ".join(trace_parts)
            if total_qty is not None:
                trace = f"{trace} = {total_qty:g} {unit_lbl}"
                if aq_trace:
                    trace = f"{trace} | {aq_trace}"

        if unit_mismatch and not valid_hits and tr != 15:
            by_project_out = {}
            unassigned_qty = 0.0

        # GAP-MAT-S04 & P0-1a：供货方严格受限为 甲供 / 乙供；混供时禁拼 "甲供/乙供"，改主重量 + status="conflict" + 结构化候选对象
        suppliers = sorted({str(x.get("supplier") or "").strip() for x in hits if x.get("supplier") in ("甲供", "乙供")})
        sup_conflict_candidates = None
        sup_note = ""
        if len(suppliers) == 1:
            sup_val = suppliers[0]
            sup_status = "llm_pending" if has_llm_hit else "confirmed"
            sup_conf = 0.98
        elif len(suppliers) > 1:
            sup_val = max(suppliers, key=lambda s: (sup_qty_map.get(s, 0.0), s == "甲供"))
            sup_status = "conflict"
            sup_conf = 0.5
            ordered_sups = [sup_val] + [s for s in suppliers if s != sup_val]
            sup_conflict_candidates = [
                {
                    "label": f"{s}（{sup_qty_map.get(s, 0.0):g}{unit_lbl}）" + (" [主重量]" if s == sup_val else ""),
                    "value": s,
                }
                for s in ordered_sups
            ]
            dist_txt = " / ".join(f"{s}:{sup_qty_map.get(s, 0.0):g}{unit_lbl}" for s in suppliers)
            sup_note = f"同汇总行存在甲供与乙供混供（{dist_txt}），已按主重量暂取「{sup_val}」并标冲突，请人工裁决"
        else:
            sup_val = None
            sup_status = "empty"
            sup_conf = 0.0

        evs = [x["ev"] for x in hits[:8] if x.get("ev")]

        out_r = {
            "材料名称": cat,
            "规格": spec_lbl,
            "单位": unit_lbl,
            "数量（不含损耗）": total_qty,
            "合同单价含税（元）": None if leave_price_blank else None,
            "合同单价不含税（元）": None if leave_price_blank else None,
            "供货方": sup_val,
        }
        sup_prov = make_prov(
            "extract",
            conf=sup_conf,
            status=sup_status,
            machine_value=sup_val,
            note=sup_note,
            evidences=evs[:2],
            conflict_candidates=sup_conflict_candidates,
        )
        if sup_status == "conflict":
            sup_prov["require_explicit_choice"] = True

        qty_prov = make_prov(
            qty_method, conf=qty_conf,
            status=qty_status,
            unit=unit_lbl, machine_value=total_qty,
            note=qty_note,
            formula_trace=trace, evidences=evs,
        )
        if aq_lookups:
            qty_prov["tower_aq_basis"] = aq_lookups

        prov_r = {
            "材料名称": make_prov("constant", conf=1.0, status="confirmed", machine_value=cat, note="院标母版固定项目"),
            "规格": make_prov("constant", conf=1.0, status="confirmed", machine_value=spec_lbl, note="院标母版固定规格"),
            "单位": make_prov("constant", conf=1.0, status="confirmed", machine_value=unit_lbl, note="院标母版固定单位"),
            "数量（不含损耗）": qty_prov,
            "合同单价含税（元）": make_prov("extract", conf=0.0, status="empty", unit="元", machine_value=None, note="材料清册不含单价，留空待补录"),
            "合同单价不含税（元）": make_prov("extract", conf=0.0, status="empty", unit="元", machine_value=None, note="材料清册不含单价，留空待补录"),
            "供货方": sup_prov,
        }
        struct_rows.append({
            "row_id": f"R{tr:02d}",
            "template_row": tr,
            "by_segment": by_seg_qty,
            "by_project": by_project_out,
            "unassigned_qty": unassigned_qty,
            "out": out_r,
            "prov": prov_r,
        })

    return struct_rows, classified_struct_items, llm_struct_rescued, unit_conversions_applied


def build_detail_material_row(
    *,
    section: str,
    row_seq: int,
    segment: str,
    name: str,
    spec: str,
    unit_raw: str,
    qty_design,
    qty_spare=None,
    qty_test=None,
    qty_loss=None,
    qty_final=None,
    unit_wt=None,
    total_wt=None,
    supplier: str = "",
    supplier_inherited: bool = False,
    page: int = 1,
    bbox=None,
    ev=None,
    unit_wt_in_tonnes: bool = False,
    unit_wt_per_km: bool = False,
    total_wt_in_tonnes: bool | None = None,
    secondary_routed_optical: bool = False,
    segment_from_fallback: bool = False,
    segment_registry=None,
    aux_rules: dict | None = None,
) -> dict:
    """构建单条《电气设备材料表》或《光缆设备材料表》记录，执行单位归一、m→km、备品合并、qty_final 降级与量纲单重自校。"""
    rules = aux_rules if isinstance(aux_rules, dict) else load_aux_20261208_rules()
    accepted_units = _accepted_units_set(rules)
    mat_cfg = rules.get("materials") or {}
    tol = float(mat_cfg.get("unit_weight_tolerance", 0.02) or 0.02)
    leave_price_blank = bool(mat_cfg.get("leave_unit_price_blank", True))

    used_qty_final = (qty_design is None and qty_final is not None)
    eff_qty = qty_design if qty_design is not None else qty_final

    # 合并试验量与备品备件列（严禁混入施工损耗与整盘裕度！）
    spare_out = None
    spare_trace = ""
    if qty_test is not None and qty_spare is not None:
        spare_out = round(float(qty_test) + float(qty_spare), 4)
        if spare_out == int(spare_out):
            spare_out = int(spare_out)
        spare_trace = f"试验量({qty_test:g}) + 备品备件({qty_spare:g}) = {spare_out:g}"
    elif qty_spare is not None:
        spare_out = qty_spare
        spare_trace = f"清册备品/备用量 = {qty_spare:g}"
    elif qty_test is not None:
        spare_out = qty_test
        spare_trace = f"清册试验量 = {qty_test:g}"

    std_u = _std_unit(unit_raw)
    qty_out = eff_qty
    converted_m_to_km = False
    qty_trace = (
        f"清册最终/总计数量兜底 = {eff_qty} {unit_raw}" if used_qty_final
        else f"清册设计用量（不含损耗）= {eff_qty} {unit_raw}"
    )

    # 架空导地线与光缆本体（OPGW/ADSS/导引光缆/非金属阻燃光缆等）m → km（≥100m，排除金具/接头盒/短引下夹具）
    is_wire_or_cable = (
        bool(_WIRE_NAME_RE.search(f"{name} {spec}"))
        or is_lead_in_optical_item(name, spec)
    ) and not bool(
        _OPTICAL_FITTING_EXCLUDE_WIRE_RE.search(name)
    )
    if std_u in ("m", "米") and eff_qty is not None and float(eff_qty) >= 100 and is_wire_or_cable:
        qty_out, conv_trace = UnitConverter.convert(eff_qty, "m", "km", decimals=3)
        std_u = "km"
        converted_m_to_km = True
        qty_trace = f"导地线/光缆定额单位归一(m→km)：{conv_trace}"
        if spare_out is not None and float(spare_out) >= 100:
            spare_out, sp_conv_trace = UnitConverter.convert(spare_out, "m", "km", decimals=3)
            spare_trace = f"{spare_trace}；同步换算(m→km)：{sp_conv_trace}"

    # 单重 t → kg 自动换算；P0-4：导地线 m → km 同步将 kg/m 单重 ×1000 转为 kg/km
    unit_wt_out = unit_wt
    unit_wt_converted = False
    unit_wt_trace = ""
    if unit_wt is not None and unit_wt_in_tonnes:
        unit_wt_out, uw_t_trace = UnitConverter.convert(unit_wt, "t", "kg", decimals=3)
        unit_wt_trace = f"单重 t→kg：{uw_t_trace}"
        unit_wt_converted = True
    if unit_wt_out is not None and converted_m_to_km and not unit_wt_per_km:
        uw_before = float(unit_wt_out)
        uw_after = round(uw_before * 1000.0, 4)
        unit_wt_out = int(uw_after) if uw_after == int(uw_after) else uw_after
        unit_wt_converted = True
        km_trace = f"导地线/光缆 m→km 同步换算单重：{uw_before:g} kg/m × 1000 = {unit_wt_out:g} kg/km"
        unit_wt_trace = f"{unit_wt_trace}；{km_trace}" if unit_wt_trace else km_trace

    qty_final_for_chk = qty_final
    if converted_m_to_km and qty_final is not None:
        try:
            qf_val = float(qty_final)
            if qf_val >= 100:
                qty_final_for_chk = round(qf_val / 1000.0, 4)
        except (TypeError, ValueError):
            qty_final_for_chk = qty_final

    # 分单位量纲行级单重自校（P0-4：优先使用含损耗 qty_final_for_chk，回退 qty_out）
    wt_chk = check_material_unit_weight(
        name, spec, qty_out, std_u, unit_wt_out, total_wt,
        qty_final=qty_final_for_chk,
        unit_wt_per_km=(unit_wt_per_km or converted_m_to_km),
        total_wt_in_tonnes=total_wt_in_tonnes,
        tol=tol,
    )
    wt_mismatch = bool(wt_chk.get("checked") and not wt_chk.get("ok"))

    loss_note = (
        f"（清册施工损耗/整盘裕度 {qty_loss} 已剥离，定额软件自动计取损耗，不填入设计或备用量）"
        if qty_loss not in (None, 0) else ""
    )

    out_row = {
        "线路段名称": segment,
        "材料名称": name,
        "规格型号": spec or None,
        "单位": std_u or None,
        "设计用量（不含损耗）": qty_out,
        "试验或备用量": spare_out,
        "单重（kg）": unit_wt_out,
        "合同单价含税（元）": None if leave_price_blank else None,
        "供货方": supplier or None,
    }

    evs = [ev] if ev else []
    prov_row = {}
    for k, v in out_row.items():
        base_note = f"框线网格提取 · 清册 P{page}"
        if secondary_routed_optical and k == "材料名称":
            base_note += "（光缆专属项二次纠偏分流至光缆表）"
        trace_k = ""
        method_k = "extract"
        conf_k = 0.98 if v is not None else 0.0
        status_k = "confirmed" if v is not None else "empty"

        if k == "线路段名称":
            if segment_from_fallback:
                conf_k = 0.85
                status_k = "pending"
                base_note += "（章节标题未明示工程名，按相邻段/顺序推断，请核认）"
        elif k == "单位":
            if v is None:
                status_k, conf_k = "empty", 0.0
            elif v in accepted_units:
                status_k, conf_k = "confirmed", 0.98
                if converted_m_to_km:
                    method_k = "derive"
                    trace_k = f"{unit_raw} → {v}"
            else:
                status_k, conf_k = "pending", 0.85
                base_note += f"（非常规计量单位「{v}」，不在造价软件认可单位集内，请核认）"
        elif k == "设计用量（不含损耗）":
            trace_k = qty_trace
            if converted_m_to_km:
                method_k = "derive"
            if used_qty_final:
                status_k = "pending"
                conf_k = 0.75
                base_note += "（缺独立设计用量列，暂以最终/总计数量兜底，请核查是否含施工损耗或整盘裕度）"
            if wt_mismatch:
                status_k = "pending"
                conf_k = min(conf_k, 0.75)
                base_note += f"；{wt_chk['trace']}"
            elif wt_chk.get("checked"):
                trace_k = f"{trace_k} | {wt_chk['trace']}"
            base_note += loss_note
        elif k == "试验或备用量":
            trace_k = spare_trace
            if qty_test is not None and qty_spare is not None:
                method_k = "derive"
            if loss_note:
                base_note = (base_note + "；" + loss_note.strip("（）")) if v is not None else loss_note.strip("（）")
        elif k == "单重（kg）":
            if unit_wt_converted:
                method_k = "derive"
                trace_k = unit_wt_trace
            if wt_mismatch:
                status_k = "pending"
                conf_k = min(conf_k, 0.75)
                base_note += f"；{wt_chk['trace']}"
            elif wt_chk.get("checked"):
                trace_k = f"{trace_k + ' | ' if trace_k else ''}{wt_chk['trace']}"
        elif k == "合同单价含税（元）":
            status_k, conf_k = "empty", 0.0
            base_note = "材料清册不含单价，留空待补录"
        elif k == "供货方":
            if v is not None and supplier_inherited:
                status_k = "pending"
                conf_k = 0.82
                base_note += "（由章节/表注默认供货方继承，请核认）"

        prov_row[k] = make_prov(
            method_k,
            conf=conf_k,
            status=status_k,
            unit=(std_u if k == "设计用量（不含损耗）" else ("kg" if k == "单重（kg）" else ("元" if k == "合同单价含税（元）" else ""))),
            machine_value=v,
            note=base_note,
            formula_trace=trace_k,
            evidences=evs,
        )

    item_cat = _classify_optical_category(name, spec) if section == "optical" else _classify_elec_category(name, spec)
    row_rec = {
        "row_id": f"{'O' if section == 'optical' else 'E'}{row_seq}",
        "page": page,
        "bbox": bbox,
        "item_category": item_cat,
        "item_category_label": get_item_category_label(item_cat),
        "unit_wt_check": wt_chk,
        "out": out_row,
        "prov": prov_row,
    }
    if segment_registry and hasattr(segment_registry, "project_for_segment"):
        ep_id, _ep_name = segment_registry.project_for_segment(segment)
        if ep_id:
            row_rec["project_id"] = ep_id
    return row_rec


def _page_structural_titles(words: list) -> list[tuple[float, str]]:
    """从页面词坐标中还原位于两表之间的结构材料表标题行（按 y 升序返回）。"""
    rows: list[list] = []
    for w in sorted(words or [], key=lambda item: (round(float(item[1]), 1), float(item[0]))):
        if len(w) < 5:
            continue
        if not rows or abs(float(w[1]) - float(rows[-1][0][1])) > 4.0:
            rows.append([w])
        else:
            rows[-1].append(w)
    titles = []
    for row in rows:
        row.sort(key=lambda item: float(item[0]))
        text = " ".join(str(item[4]).strip() for item in row if str(item[4]).strip()).strip()
        compact = re.sub(r"\s+", "", text)
        if not compact:
            continue
        if any(k in compact for k in ("结构材料表", "铁塔及基础材料", "杆塔材料")) or ("结构部分" in compact and "材料表" in compact):
            titles.append((float(row[0][1]), text))
    return titles


def parse_materials_pdf(
    path,
    rel_path="",
    cache_dir=None,
    segment_registry=None,
    layout_profile=None,
    llm_classify_fn=None,
    aux_rules=None,
    tower_rows: list[dict] | None = None,
):
    """运行 MaterialSectionFSM，一次扫描清册产出 3 张材料表与校验数据；支持 Tier 2 去重物资 LLM 语义归类（数值 100% 由程序无损搬运）。"""
    rules = aux_rules if isinstance(aux_rules, dict) else load_aux_20261208_rules()
    doc = cache.get_doc_features(path, cache_dir=cache_dir)
    rel = (rel_path or "").replace("\\", "/")

    section = ""              # electrical | optical | structural
    sub_part = ""             # 结构表内子节：铁塔部分 / 基础本体 / 基础护壁 / 拉线
    sub_part_raw = ""         # 保留原始子节标题（如「（二）基础部分（角钢塔部分）」）
    struct_title = ""         # 保留原始结构表标题（如「…线路工程（B、C 回）结构材料表」）
    fall_arrest_context = ""  # 结构表内防坠落上下文（导轨式 vs 钢绞线式）
    struct_title_just_set = False
    sec_bumped_for_table = False

    elec_sub_idx = 0
    opt_sub_idx = 0           # 独立光缆游标（修复 GAP-OPT-02）
    struct_sub_idx = 0
    last_elec_seg_sig = ""
    last_opt_seg_sig = ""
    last_struct_seg_sig = ""
    last_elec_seg = ""
    seg_from_fallback = False
    section_default_supplier = ""

    cur_seg = segment_registry.for_subproject_index(1) if segment_registry else "线路段1"
    col_defs = []

    elec_rows = []
    opt_rows = []
    struct_raw_items = []
    dismantled_items = []
    dismantle_proj_name = ""
    excluded_overpour = []
    subtotal_checks = []

    block_sum_wt = 0.0
    block_sum_qty = 0.0
    block_items = 0

    def _resolve_seg(idx_1based: int, hint_txt: str, fallback: str):
        if segment_registry:
            return segment_registry.for_subproject_index(idx_1based, hint_text=hint_txt)
        return _detect_segment_label(hint_txt, fallback, idx_1based)

    def _update_section_from_text(txt: str):
        nonlocal section, sub_part, sub_part_raw, struct_title, struct_title_just_set, fall_arrest_context
        nonlocal elec_sub_idx, opt_sub_idx, struct_sub_idx, cur_seg, col_defs
        nonlocal last_elec_seg_sig, last_opt_seg_sig, last_struct_seg_sig, last_elec_seg
        nonlocal sec_bumped_for_table, seg_from_fallback, section_default_supplier
        nonlocal block_sum_wt, block_sum_qty, block_items, dismantle_proj_name

        t = re.sub(r"\s+", "", txt or "")
        if not t:
            return

        # P0-5：优先拦截《续表：拆除明细》/拆除清单段落，按表内 工程名: 严格隔离工程归属
        if _DISMANTLE_TITLE_RE.search(t) or ("退运" in t and "拉线" in t and section == "dismantle"):
            section = "dismantle"
            struct_title_just_set = False
            fall_arrest_context = ""
            sec_bumped_for_table = True
            block_sum_wt = block_sum_qty = 0.0
            block_items = 0
            m_de = _DISMANTLE_ENG_RE.search(txt or "")
            if m_de:
                dismantle_proj_name = re.sub(r"\s+", "", m_de.group(1)).strip()
            return

        # 捕获表注中的默认供货方声明（如「除注明外均为甲供」）
        if "除注明外" in t or "均为甲供" in t or "均为乙供" in t:
            if "甲供" in t:
                section_default_supplier = "甲供"
            elif "乙供" in t:
                section_default_supplier = "乙供"

        is_cont = bool(_CONTINUATION_RE.search(t))
        title_sig = _extract_title_sig(t)

        is_struct_table_title = (
            any(k in t for k in ("结构材料表", "铁塔及基础材料", "杆塔材料"))
            or ("结构部分" in t and "材料表" in t)
        )
        is_iron_tower_part = "（一）铁塔部分" in t or "(一)铁塔部分" in t

        if any(k in t for k in ("电气材料", "导地线及金具", "金具绝缘子")) and "编制说明" not in t:
            # GAP-ELEC-01：分页续表（同签名或显式续表，且当前已在电气章节）不递增 elec_sub_idx
            is_same_elec_cont = (
                section == "electrical"
                and (is_cont or not title_sig or title_sig == last_elec_seg_sig)
            )
            section = "electrical"
            struct_title_just_set = False
            fall_arrest_context = ""
            if not is_same_elec_cont:
                elec_sub_idx += 1
                if title_sig:
                    last_elec_seg_sig = title_sig
                cur_seg = _resolve_seg(elec_sub_idx, t, f"线路段{elec_sub_idx}")
                last_elec_seg = cur_seg
                seg_from_fallback = not bool(title_sig) and (
                    segment_registry is not None and len(getattr(segment_registry, "segments", ()) or ()) > 1
                )
                sec_bumped_for_table = True
                block_sum_wt = block_sum_qty = 0.0
                block_items = 0
        elif any(k in t for k in ("光缆材料", "光缆及附件", "通信光缆", "OPGW光缆材料")) and "编制说明" not in t:
            # GAP-OPT-02：独立 opt_sub_idx 游标 + 防续表重复递增
            is_same_opt_cont = (
                section == "optical"
                and (is_cont or not title_sig or title_sig == last_opt_seg_sig)
            )
            prev_section = section
            section = "optical"
            struct_title_just_set = False
            fall_arrest_context = ""
            if not is_same_opt_cont:
                opt_sub_idx += 1
                if title_sig:
                    last_opt_seg_sig = title_sig
                    cur_seg = _resolve_seg(opt_sub_idx, t, f"线路段{opt_sub_idx}")
                    seg_from_fallback = False
                elif prev_section == "electrical" and elec_sub_idx == opt_sub_idx and last_elec_seg:
                    # 严格“一工程一电气+一光缆成对排版”且光缆章无独立工程名 → 继承紧邻前序电气段
                    cur_seg = last_elec_seg
                    seg_from_fallback = True
                else:
                    # 先全电气后全光缆排版 → 按独立 opt_sub_idx 精准回查注册表
                    cur_seg = _resolve_seg(opt_sub_idx, t, f"线路段{opt_sub_idx}")
                    seg_from_fallback = (
                        segment_registry is not None and len(getattr(segment_registry, "segments", ()) or ()) > 1
                    )
                sec_bumped_for_table = True
                block_sum_wt = block_sum_qty = 0.0
                block_items = 0
        elif is_struct_table_title or is_iron_tower_part:
            is_same_struct_cont = (
                section == "structural"
                and is_struct_table_title
                and (is_cont or (title_sig and title_sig == last_struct_seg_sig and not struct_title_just_set))
            )
            if is_struct_table_title:
                if not is_same_struct_cont:
                    struct_sub_idx += 1
                    if title_sig:
                        last_struct_seg_sig = title_sig
                    struct_title = (txt or "").strip()
                    struct_title_just_set = True
                    sub_part = ""
                    sub_part_raw = ""
                    fall_arrest_context = ""
            elif section != "structural" or not struct_title_just_set:
                struct_sub_idx += 1
                struct_title_just_set = False
            else:
                struct_title_just_set = False
            section = "structural"
            sec_bumped_for_table = True
            if "铁塔" in t:
                sub_part = "铁塔部分"
                sub_part_raw = (txt or "").strip()
            if not is_same_struct_cont:
                cur_seg = _resolve_seg(struct_sub_idx, t, f"结构段{struct_sub_idx}")
                block_sum_wt = block_sum_qty = 0.0
                block_items = 0
        elif "工程名" in t or ("220kV线路" in t and "π" in t) or ("110kV线路" in t):
            if section == "dismantle":
                m_de = _DISMANTLE_ENG_RE.search(txt or "")
                if m_de:
                    dismantle_proj_name = re.sub(r"\s+", "", m_de.group(1)).strip()
                return
            idx_now = (
                struct_sub_idx if section == "structural"
                else (opt_sub_idx if section == "optical" else (elec_sub_idx or 1))
            )
            cur_seg = _resolve_seg(idx_now, t, cur_seg)
            if section == "electrical":
                last_elec_seg = cur_seg
                if title_sig:
                    last_elec_seg_sig = title_sig
            elif section == "optical" and title_sig:
                last_opt_seg_sig = title_sig

        if section == "structural":
            if "导轨" in t and ("防坠" in t or "装置" in t or "系列" in t):
                fall_arrest_context = "导轨式防坠落"
            elif ("钢绞线" in t or "钢丝绳" in t) and "防坠" in t:
                fall_arrest_context = "钢绞线防坠落"
            if "铁塔部分" in t or "杆塔部分" in t:
                sub_part = "铁塔部分"
                sub_part_raw = (txt or "").strip()
            elif "基础护壁" in t:
                sub_part = "基础护壁"
                sub_part_raw = (txt or "").strip()
            elif "基础部分" in t or "基础本体" in t:
                sub_part = "基础本体"
                sub_part_raw = (txt or "").strip()
            elif "基础检测" in t:
                sub_part = "基础检测"
                sub_part_raw = (txt or "").strip()
            elif "拉线" in t and "注" not in t:
                sub_part = "拉线部分"
                sub_part_raw = (txt or "").strip()

    for p_idx, pg in enumerate(doc["pages"]):
        txt_all = pg.get("text") or ""
        if not section and not any(k in txt_all for k in ("电气材料", "光缆材料", "结构材料表", "导地线及金具", "光缆及附件", "铁塔及基础材料", "杆塔材料", "OPGW")):
            continue

        grid = GridCellExtractor.extract_page(path, p_idx, cache_dir=cache_dir)
        pending_titles = _page_structural_titles(pg.get("words") or [])
        title_cursor = 0
        for ln in grid.get("pre_lines") or []:
            _update_section_from_text(ln)

        for item in grid.get("rows") or []:
            item_bbox = item.get("bbox")
            item_y = float(item_bbox[1]) if isinstance(item_bbox, (list, tuple)) and len(item_bbox) >= 2 else None
            while item_y is not None and title_cursor < len(pending_titles) and pending_titles[title_cursor][0] <= item_y + 2.0:
                _update_section_from_text(pending_titles[title_cursor][1])
                title_cursor += 1
            if item.get("kind") == "banner":
                _update_section_from_text(item.get("text") or "")
                continue

            texts = item.get("texts") or []
            cells = item.get("cells") or []
            row_joined = " ".join(t for t in texts if t).strip()
            if not row_joined:
                continue

            if (len([t for t in texts if t]) <= 2 and any(k in row_joined for k in (
                "电气材料", "光缆材料", "结构材料表", "工程名:", "工程名：", "（一）", "（二）",
                "铁塔部分", "基础部分", "基础护壁", "导轨式防坠", "钢绞线防坠",
                "拆除明细", "拆除清单", "旧线拆除",
            ))) or _DISMANTLE_TITLE_RE.search(re.sub(r"\s+", "", row_joined)):
                _update_section_from_text(row_joined)
                continue

            if _is_header_row(texts):
                new_sec = _detect_header_section(texts, section)
                if new_sec != section:
                    if not sec_bumped_for_table:
                        if new_sec == "electrical":
                            elec_sub_idx += 1
                            cur_seg = _resolve_seg(elec_sub_idx, "", f"线路段{elec_sub_idx}")
                            last_elec_seg = cur_seg
                        elif new_sec == "optical":
                            opt_sub_idx += 1
                            cur_seg = _resolve_seg(opt_sub_idx, "", f"线路段{opt_sub_idx}")
                        elif new_sec == "structural":
                            struct_sub_idx += 1
                            cur_seg = _resolve_seg(struct_sub_idx, "", f"结构段{struct_sub_idx}")
                    section = new_sec
                    block_sum_wt = block_sum_qty = 0.0
                    block_items = 0
                sec_bumped_for_table = False
                col_defs = _map_header_cols(cells, layout_profile=layout_profile)
                continue

            if any(k in row_joined for k in ("变～", "π”接入", "线路工程")) and not any(_to_num(t) is not None for t in texts):
                _update_section_from_text(row_joined)
                continue

            if not section or not col_defs:
                continue

            first_nonempty = next((t for t in texts if t), "")
            if _NOTE_RE.match(first_nonempty):
                _update_section_from_text(row_joined)
                continue

            if _SUBTOTAL_RE.match(first_nonempty) or any(_SUBTOTAL_RE.match(t) for t in texts[:2]):
                vals_map, _ = _bind_row_to_cols(cells, col_defs)
                stated_wt = _to_num(vals_map.get("total_wt"))
                stated_qty = _to_num(vals_map.get("qty_final") or vals_map.get("qty_design"))
                if stated_wt is not None and block_items > 0:
                    diff = round(block_sum_wt - stated_wt, 2)
                    rate = abs(diff) / stated_wt if stated_wt else 0.0
                    subtotal_checks.append({
                        "section": section,
                        "segment": cur_seg,
                        "page": p_idx + 1,
                        "metric": "总重(kg)",
                        "actual": round(block_sum_wt, 2),
                        "expect": round(stated_wt, 2),
                        "diff": diff,
                        "rate": rate,
                        "ok": rate <= 0.005,
                        "items": block_items,
                    })
                elif stated_qty is not None and block_items > 0:
                    diff = round(block_sum_qty - stated_qty, 3)
                    rate = abs(diff) / stated_qty if stated_qty else 0.0
                    subtotal_checks.append({
                        "section": section,
                        "segment": cur_seg,
                        "page": p_idx + 1,
                        "metric": "数量",
                        "actual": round(block_sum_qty, 3),
                        "expect": round(stated_qty, 3),
                        "diff": diff,
                        "rate": rate,
                        "ok": rate <= 0.005,
                        "items": block_items,
                    })
                block_sum_wt = block_sum_qty = 0.0
                block_items = 0
                continue

            vals, bboxes = _bind_row_to_cols(cells, col_defs)
            name = (vals.get("name") or "").strip()
            spec = (vals.get("spec") or "").strip()
            unit_raw = (vals.get("unit") or "").strip()
            qty_design = _to_num(vals.get("qty_design"))
            qty_loss = _to_num(vals.get("qty_loss"))
            qty_test = _to_num(vals.get("qty_test"))
            qty_spare = _to_num(vals.get("qty_spare"))
            qty_final = _to_num(vals.get("qty_final"))
            unit_wt = _to_num(vals.get("unit_wt"))
            total_wt = _to_num(vals.get("total_wt"))
            supplier = _extract_supplier(vals.get("supplier"), vals.get("remark2"), vals.get("remark1"))
            supplier_inherited = False
            if not supplier and section_default_supplier:
                supplier = section_default_supplier
                supplier_inherited = True

            if not name and not spec:
                continue
            if qty_design is None and qty_final is None and not unit_raw:
                if section == "structural":
                    if "导轨" in f"{name}{spec}":
                        fall_arrest_context = "导轨式防坠落"
                    elif "钢绞线" in f"{name}{spec}" or "钢丝绳" in f"{name}{spec}":
                        fall_arrest_context = "钢绞线防坠落"
                continue
            if name in ("基础本体", "基础护壁", "铁塔部分", "拉线部分") and qty_design is None:
                sub_part = name
                continue

            eff_qty = qty_design if qty_design is not None else qty_final
            if total_wt is not None:
                block_sum_wt += float(total_wt)
            if eff_qty is not None:
                block_sum_qty += float(eff_qty)
            block_items += 1

            row_bbox = item["bbox"]
            ev = make_evidence(
                f"材料清册({cur_seg})", rel,
                page=p_idx + 1, bbox=row_bbox,
                raw_text=f"{name} | {spec} | {eff_qty} {unit_raw}".strip(" |"),
            )

            if section == "dismantle":
                qty_recycle = _to_num(vals.get("qty_recycle"))
                rem_d = ((vals.get("remark1") or "") + " " + (vals.get("remark2") or "")).strip()
                d_ev = make_evidence(
                    f"材料清册·拆除明细({dismantle_proj_name or '未注明工程'})", rel,
                    page=p_idx + 1, bbox=row_bbox,
                    raw_text=f"{name} | {spec} | {eff_qty} {unit_raw}".strip(" |"),
                )
                dismantled_items.append({
                    "project_name": dismantle_proj_name,
                    "segment": dismantle_proj_name or "拆除工程",
                    "name": name,
                    "spec": spec,
                    "unit": _std_unit(unit_raw),
                    "qty": eff_qty,
                    "weight_kg": total_wt,
                    "loss_kg": qty_loss,
                    "recycle_kg": qty_recycle,
                    "remark": rem_d,
                    "page": p_idx + 1,
                    "bbox": row_bbox,
                    "ev": d_ev,
                })
                continue

            if section == "structural":
                rem_txt = (vals.get("remark1") or "") + " " + (vals.get("remark2") or "")
                if "充盈" in name or "充盈" in rem_txt:
                    excluded_overpour.append({"segment": cur_seg, "qty": eff_qty, "unit": unit_raw, "page": p_idx + 1})
                if "导轨" in f"{name}{spec}{rem_txt}":
                    fall_arrest_context = "导轨式防坠落"
                elif ("钢绞线" in f"{name}{spec}" or "钢丝绳" in f"{name}{spec}") and "防坠" in f"{name}{spec}{rem_txt}":
                    fall_arrest_context = "钢绞线防坠落"
                local_part = sub_part
                if "护壁" in name or "护壁" in spec or "护壁" in rem_txt:
                    local_part = "基础护壁"
                struct_raw_items.append({
                    "segment": cur_seg,
                    "section_title": struct_title,
                    "sub_part": local_part,
                    "sub_part_raw": sub_part_raw,
                    "fall_arrest_context": fall_arrest_context,
                    "name": name,
                    "spec": spec,
                    "unit": unit_raw,
                    "qty": eff_qty,
                    "supplier": supplier,
                    "remark": rem_txt.strip(),
                    "page": p_idx + 1,
                    "bbox": row_bbox,
                    "ev": ev,
                })
            else:
                # 电气/光缆二次分流：若纯光缆专属项误落在电气章，自动分流至光缆表
                target_sec = section
                secondary_opt = False
                if section == "electrical" and (
                    _OPTICAL_ITEM_RE.search(f"{name} {spec}")
                    or is_lead_in_optical_item(name, spec)
                ):
                    target_sec = "optical"
                    secondary_opt = True
                target_list = opt_rows if target_sec == "optical" else elec_rows

                uw_col = next((cd for cd in col_defs if cd["role"] == "unit_wt"), None)
                tw_col = next((cd for cd in col_defs if cd["role"] == "total_wt"), None)

                row_rec = build_detail_material_row(
                    section=target_sec,
                    row_seq=len(target_list) + 1,
                    segment=cur_seg,
                    name=name,
                    spec=spec,
                    unit_raw=unit_raw,
                    qty_design=qty_design,
                    qty_spare=qty_spare,
                    qty_test=qty_test,
                    qty_loss=qty_loss,
                    qty_final=qty_final,
                    unit_wt=unit_wt,
                    total_wt=total_wt,
                    supplier=supplier,
                    supplier_inherited=supplier_inherited,
                    page=p_idx + 1,
                    bbox=row_bbox,
                    ev=ev,
                    unit_wt_in_tonnes=bool(uw_col and uw_col.get("unit_wt_in_tonnes")),
                    unit_wt_per_km=bool(uw_col and uw_col.get("unit_wt_per_km")),
                    total_wt_in_tonnes=(tw_col.get("total_wt_in_tonnes") if tw_col else None),
                    secondary_routed_optical=secondary_opt,
                    segment_from_fallback=seg_from_fallback,
                    segment_registry=segment_registry,
                    aux_rules=rules,
                )
                target_list.append(row_rec)

        for ln in grid.get("post_lines") or []:
            _update_section_from_text(ln)

    # Tier 2（高频确定性规则前置 + 长尾长项送 LLM）
    _ELEC_HIGHFREQ_KNOWN_RE = re.compile(
        r"(导线|钢芯铝绞线|铝包钢|地线|避雷线|OPGW|ADSS|光缆|悬垂.*串|耐张.*串|跳线串|防振锤|防振鞭"
        r"|间隔棒|避雷器|接地|接续管|修补管|并沟线夹|引下线|接续盒|余缆架|标志牌|警示牌|相位牌|驱鸟|防坠|监测装置"
        r"|绝缘子|绝缘护套|悬垂线夹|耐张线夹|楔型线夹|挂环|挂板|联板|球头|碗头|重锤|均压环|屏蔽环|防鸟|护线条|预绞丝|引流板|螺栓|螺母|销钉|紧固件|终端盒|分纤箱)",
        re.IGNORECASE,
    )
    _ELEC_HIGHFREQ_SPEC_RE = re.compile(
        r"^(?:JL/|LGJ|JLB|OPGW|ADSS|[12][XV]-|[12](?:GST|T)-|(?:BN|BX)-|FR[YH]?-|FJZ|FDZ|UG\d|XG|NY-|NL-|NX-|QP-|W\d-|U-|PH-|UL-|NUT-|FX-)",
        re.IGNORECASE,
    )
    _STRUCT_EXCLUDE_RE = re.compile(
        r"(检测|试块|静载|声波|应变|钢护筒|充盈|拉线|拉盘|拉棒|挂环|延长环|楔型线夹|球头|碗头|绝缘子|UT线夹|防卸帽|环氧树脂)"
    )

    llm_cls_map = {}
    llm_caliber_notes = []
    pre_filtered_cnt = 0
    if callable(llm_classify_fn):
        unique_items = []
        seen_keys = set()
        for it in struct_raw_items:
            ik = f"structural|{it['name']}|{it['spec']}|{it['sub_part']}|{it.get('remark', '')[:24]}"
            if ik in seen_keys:
                continue
            seen_keys.add(ik)
            tr_pre = _classify_struct_row(
                it["name"], it["spec"], it["unit"], it["sub_part"],
                it.get("remark", ""), it.get("fall_arrest_context", ""),
            )
            if tr_pre is not None or _STRUCT_EXCLUDE_RE.search(f"{it['name']}|{it['spec']}|{it.get('remark', '')}"):
                pre_filtered_cnt += 1
                continue
            unique_items.append({
                "item_key": ik, "section_hint": "structural",
                "name": it["name"], "spec": it["spec"],
                "unit": it["unit"], "sub_part": it["sub_part"],
                "remark": it.get("remark", "")[:60],
            })
        for sec_tag, rlist in (("electrical", elec_rows), ("optical", opt_rows)):
            for er in rlist:
                o = er.get("out") or {}
                nm = str(o.get("材料名称") or "").strip()
                sp = str(o.get("规格型号") or "").strip()
                ik = f"{sec_tag}|{nm}|{sp}"
                if not nm or ik in seen_keys:
                    continue
                seen_keys.add(ik)
                if _ELEC_HIGHFREQ_KNOWN_RE.search(nm) or _ELEC_HIGHFREQ_SPEC_RE.search(sp):
                    pre_filtered_cnt += 1
                    continue
                unique_items.append({
                    "item_key": ik, "section_hint": sec_tag,
                    "name": nm, "spec": sp,
                    "unit": str(o.get("单位") or ""), "sub_part": "", "remark": "",
                })
        notes_parts = []
        for pg in (doc.get("pages") or [])[:6]:
            t = str(pg.get("text") or "")
            if any(k in t for k in ("编制说明", "损耗", "备用", "说明", "注：")):
                notes_parts.append(t[:500])
        if unique_items:
            try:
                lres = llm_classify_fn(unique_items, "\n".join(notes_parts)[:1500]) or {}
                if isinstance(lres, dict):
                    llm_cls_map = lres.get("classifications") or {}
                    llm_caliber_notes = list(lres.get("caliber_notes") or [])
            except Exception:  # noqa: BLE001
                llm_cls_map = {}

    struct_rows, classified_struct_items, llm_struct_rescued, unit_conversions_applied = build_structural_rows_from_items(
        struct_raw_items,
        segment_registry=segment_registry,
        llm_cls_map=llm_cls_map,
        excluded_overpour=excluded_overpour,
        aux_rules=rules,
        tower_rows=tower_rows,
    )

    def _sval(tr_no):
        return next((r["out"]["数量（不含损耗）"] for r in struct_rows if r["template_row"] == tr_no), None)

    angle_bench = round((_sval(3) or 0) + (_sval(4) or 0), 3) or None
    pole_bench = round((_sval(5) or 0) + (_sval(6) or 0), 3) or None
    per_project_struct_bench = build_per_project_struct_bench(
        classified_struct_items, segment_registry=segment_registry,
    )

    # P1-7：单独建账锯齿部分砼（sawtooth_m3）与高价值未映射项（钢护筒 / 桩检 / 永久拉线）
    sawtooth_m3_total = 0.0
    sawtooth_m3_by_project: dict[str, float] = {}
    sawtooth_items: list[dict] = []
    unmapped_high_value: list[dict] = []
    classified_ids = {id(x) for x in classified_struct_items}
    for it in struct_raw_items:
        nm_i = str(it.get("name") or "")
        sp_i = str(it.get("spec") or "")
        rem_i = str(it.get("remark") or "")
        part_i = str(it.get("sub_part") or "")
        combo_i = f"{nm_i}|{sp_i}|{part_i}|{rem_i}"
        pid_i, pname_i = _resolve_struct_item_project(it, segment_registry=segment_registry)

        if _SAWTOOTH_RE.search(combo_i) and it.get("qty") is not None:
            try:
                sq = round(float(it["qty"]), 3)
            except (TypeError, ValueError):
                sq = None
            if sq is not None and sq > 0:
                sawtooth_m3_total = round(sawtooth_m3_total + sq, 3)
                if pid_i:
                    sawtooth_m3_by_project[pid_i] = round(sawtooth_m3_by_project.get(pid_i, 0.0) + sq, 3)
                sawtooth_items.append({
                    "project_id": pid_i,
                    "project_name": pname_i,
                    "segment": str(it.get("segment") or ""),
                    "name": nm_i,
                    "spec": sp_i,
                    "unit": _std_unit(it.get("unit") or "m³") or "m³",
                    "qty": sq,
                    "remark": rem_i,
                    "page": it.get("page"),
                })
            continue

        if id(it) in classified_ids:
            continue
        hv_cat = ""
        hv_lbl = ""
        if "钢护筒" in combo_i:
            hv_cat, hv_lbl = "steel_casing", "钢护筒"
        elif any(k in combo_i for k in ("桩身完整性", "低应变", "超声波", "声测管", "静载", "基础检测")):
            hv_cat, hv_lbl = "pile_testing", "桩检"
        elif "拉线" in combo_i or "拉盘" in combo_i or part_i == "拉线部分":
            hv_cat, hv_lbl = "permanent_guy", "永久拉线"
        if hv_cat and it.get("qty") is not None:
            unmapped_high_value.append({
                "category": hv_cat,
                "category_label": hv_lbl,
                "project_id": pid_i,
                "project_name": pname_i,
                "segment": str(it.get("segment") or ""),
                "name": nm_i,
                "spec": sp_i,
                "unit": _std_unit(it.get("unit") or ""),
                "qty": it.get("qty"),
                "remark": rem_i,
                "page": it.get("page"),
            })

    for pid_k, pb in per_project_struct_bench.items():
        pb["sawtooth_m3"] = sawtooth_m3_by_project.get(pid_k, 0.0)

    elec_wt_checked = sum(1 for r in elec_rows if (r.get("unit_wt_check") or {}).get("checked"))
    elec_wt_mismatch = sum(
        1 for r in elec_rows
        if (r.get("unit_wt_check") or {}).get("checked") and not (r.get("unit_wt_check") or {}).get("ok")
    )
    opt_wt_checked = sum(1 for r in opt_rows if (r.get("unit_wt_check") or {}).get("checked"))
    opt_wt_mismatch = sum(
        1 for r in opt_rows
        if (r.get("unit_wt_check") or {}).get("checked") and not (r.get("unit_wt_check") or {}).get("ok")
    )

    opgw_km_by_project: dict[str, float] = {}
    for r in opt_rows:
        if r.get("item_category") != "opgw":
            continue
        o = r.get("out") or {}
        q = o.get("设计用量（不含损耗）")
        if q is None:
            continue
        u = _std_unit(o.get("单位") or "").lower()
        q_km = float(q) / 1000.0 if u in ("m", "米") else float(q)
        pid = str(r.get("project_id") or o.get("线路段名称") or "default")
        opgw_km_by_project[pid] = round(opgw_km_by_project.get(pid, 0.0) + q_km, 3)

    return {
        "structural_rows": struct_rows,
        "struct_raw_items": struct_raw_items,
        "electrical_rows": elec_rows,
        "optical_rows": opt_rows,
        "dismantled_items": dismantled_items,
        "subtotal_checks": subtotal_checks,
        "excluded_overpour": excluded_overpour,
        "llm_classifications": llm_cls_map,
        "llm_caliber_notes": llm_caliber_notes,
        "per_project_struct_bench": per_project_struct_bench,
        "structural_meta": {
            "per_project_struct_bench": per_project_struct_bench,
            "unit_conversions_applied": unit_conversions_applied,
            "sawtooth_m3": sawtooth_m3_total,
            "sawtooth_m3_by_project": sawtooth_m3_by_project,
            "sawtooth_excluded_from_r11": True,
            "sawtooth_items": sawtooth_items,
            "unmapped_high_value": unmapped_high_value,
        },
        "electrical_meta": {
            "count": len(elec_rows),
            "unit_wt_checked": elec_wt_checked,
            "unit_wt_mismatch": elec_wt_mismatch,
            "dismantled_count": len(dismantled_items),
        },
        "optical_meta": {
            "count": len(opt_rows),
            "unit_wt_checked": opt_wt_checked,
            "unit_wt_mismatch": opt_wt_mismatch,
            "opgw_km_by_project": opgw_km_by_project,
        },
        "benchmarks": {
            "angle_tower_t": angle_bench,
            "steel_pole_t": pole_bench,
            "anchor_bolt_t": _sval(10),
            "rebar_guard_t": _sval(7),
            "rebar_body_t": _sval(8),
            "rebar_wall_t": _sval(9),
            "concrete_body_m3": _sval(11),
            "concrete_wall_m3": _sval(12),
            "sawtooth_m3": sawtooth_m3_total,
            "sawtooth_m3_by_project": sawtooth_m3_by_project,
            "sawtooth_excluded_from_r11": True,
            "sawtooth_items": sawtooth_items,
            "unmapped_high_value": unmapped_high_value,
            "dismantled_count": len(dismantled_items),
            "raw_structural_items": len(struct_raw_items),
            "unit_conversions_applied": unit_conversions_applied,
            "unit_wt_checked": elec_wt_checked + opt_wt_checked,
            "unit_wt_mismatch": elec_wt_mismatch + opt_wt_mismatch,
            "opgw_km_by_project": opgw_km_by_project,
            "llm_struct_rescued": llm_struct_rescued,
            "llm_classified_total": len(llm_cls_map),
            "llm_prefiltered_highfreq": pre_filtered_cnt,
            "per_project_struct_bench": per_project_struct_bench,
        },
        "source_files": [rel] if rel else [],
    }
