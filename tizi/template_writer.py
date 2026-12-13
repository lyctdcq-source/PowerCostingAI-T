# -*- coding: utf-8 -*-
"""院标提资单模板原位回填器（TemplateWorkbookWriter）。

基于 110kV某线路工程提资单.xlsx（13 个 Sheet：9 张业务表 + 4 张说明/字典表），实现双轨输出：
1. 标准导入版（tizi_standard.xlsx）：
   - 原位保留全部 13 个 Sheet、隐藏字典表、表头合并样式与合理默认值；
   - 严格隔离母版第 4 行特定工程示例值与伪公式（ALLOWED_PROTO_FORMULA_COLS 白名单）；
   - 《基本信息》采用槽位原位写入，100% 保护第 4~15 行合并块与 CA4:CC15 / CN4:CP15 / CW4:CX15 固定费率表；
   - 同步维护 DataValidation 区间并清理坏外部引用（#REF!），不新增多余 Sheet，100% 兼容下游计价导入。
2. 复核溯源版（tizi_audit.xlsx）：
   - 同结构副本，叠加 6 态状态底色与逐格完整证据链批注（出处相对路径、页码、bbox、推导算式）；
   - 附加《溯源总表》《双源校验报告》《人工修订记录》三张审计页。
"""
import concurrent.futures
import copy
import functools
import io
import json
import logging
import os
import re
import threading
from pathlib import Path

import openpyxl
from openpyxl.cell.cell import MergedCell
from openpyxl.comments import Comment
from openpyxl.formula.translate import Translator
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .provenance import make_prov
from .store import (
    _MAT_UNIT_OPTIONS,
    AI_PENDING_STATUSES,
    AUX_SHEETS,
    BASIC_PROJECT_FIELD_MAP,
    CORE_SHEETS,
    SHEET_ORDER,
    SHEET_SCHEMAS,
    TERRAIN_COLS,
    TERRAIN_TYPES,
    ProjectTiziStore,
    cell_display_status,
)

_LOG = logging.getLogger(__name__)

_configured_template = os.environ.get("TIZI_LINE_TEMPLATE") or os.environ.get("TIZI_FIXED_TEMPLATE_PATH")
DEFAULT_TEMPLATE_PATH = (
    Path(_configured_template).expanduser().resolve() if _configured_template else
    Path(__file__).resolve().parent / "defaults" / "templates" / "line_tizi_template.xlsx"
)

_FILLS = {
    "extract": PatternFill("solid", fgColor="E8F5E9"),     # 绿：图纸确定性直取
    "rule": PatternFill("solid", fgColor="E3F2FD"),        # 蓝：确定性推导/查表
    "pending": PatternFill("solid", fgColor="FFF8E1"),     # 黄：存疑/缺源待人工复核
    "ai_pending": PatternFill("solid", fgColor="EDE7F6"),  # 紫琥珀：AI/OCR 候选待人工确认
    "conflict": PatternFill("solid", fgColor="FFEBEE"),    # 红：多源/枚举冲突
    "manual": PatternFill("solid", fgColor="F3E5F5"),      # 紫：人工修订
    "drawing": PatternFill("solid", fgColor="E0F7FA"),     # 青：图纸框选/证据锚定
}
_THIN = Side(style="thin", color="D4D4D4")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_HDR_FILL = PatternFill("solid", fgColor="252525")
_HDR_FONT = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
_BODY_FONT = Font(name="Microsoft YaHei", size=9)

_TPL_BYTES_CACHE: dict[str, bytes] = {}
_TPL_ENUM_CACHE: dict[str, dict[tuple[str, str], list[str]]] = {}
_TPL_CACHE_LOCK = threading.Lock()
_BAD_DV_RX = re.compile(r"(\[\d+\]|#REF!)")

# Q03/Q05：严禁盲目克隆母版第 4 行特定工程示例值与伪公式！
# 仅允许《基础明细表》第 20~23 列（有筋护壁钢筋 T:W = P*50..S*50）在对应腿有护壁砼且未实提钢筋时平移公式。
ALLOWED_PROTO_FORMULA_COLS: set[tuple[str, int]] = {
    ("基础明细表", 20),
    ("基础明细表", 21),
    ("基础明细表", 22),
    ("基础明细表", 23),
}

# Q03/Q16：禁止从母版第 4 行跨行复制的特定工程样例列（防止无中生有套取定额）
FORBIDDEN_PROTO_DEFAULT_COLS: dict[str, set[int]] = {
    # 杆塔明细表：AA..AB(27..28) 特殊跨越架样例、AC..BB(29..54) 条件/杆型/高强钢/接地默认值（绝不盲目从 R4 克隆污染角钢塔）、BC..BF(55..58) 在线监测独立块
    "杆塔明细表": {*range(27, 59)},
    # 基础明细表：AK..EO(37..145) 全部默认值列禁止盲目从母版 R4 克隆（彻底消除草方格/索道/阳极/排水沟/垫层等样例污染 214 行）
    "基础明细表": set(range(37, 146)),
    # 基础库：P..AU(16..47) 全部默认值列禁止盲目从母版 R4 克隆
    "基础库": set(range(16, 48)),
    # 串型汇总表：M..V(13..22) 全部默认值列禁止盲目从母版 R4 克隆
    "串型汇总表": set(range(13, 23)),
    # 勘测信息一览表：V..AG(22..33) 全部默认值列禁止盲目从母版 R4 克隆
    "勘测信息一览表": set(range(22, 34)),
}

_CN_NUMS = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二")

# 确定性枚举同义词归并（严格仅限母版同义异形词，绝不跨业务语义猜测）
_SAFE_ENUM_SYNONYMS: dict[tuple[str, str], dict[str, str]] = {
    ("基础库", "基础类型"): {
        "大板基础": "大板式",
        "阶梯基础": "阶梯式",
        "插入式基础": "插入式",
        "桩承台基础": "桩承台",
    },
}


def _template_cache_key(tpl: Path) -> str:
    stat = tpl.stat()
    return f"{tpl.resolve()}:{stat.st_mtime_ns}:{stat.st_size}:{stat.st_ino}"


def _load_template_wb(tpl: Path):
    key = _template_cache_key(tpl)
    with _TPL_CACHE_LOCK:
        raw = _TPL_BYTES_CACHE.get(key)
        if raw is None:
            raw = tpl.read_bytes()
            _TPL_BYTES_CACHE[key] = raw
    return openpyxl.load_workbook(io.BytesIO(raw), keep_links=False)


@functools.lru_cache(maxsize=64)
def _row_ref_rx(src_row: int):
    return re.compile(rf"(?<=[A-Z]){src_row}(?!\d)")


def _translate_value(val, src_row: int, dst_row: int, col_idx: int):
    if not isinstance(val, str) or not val.startswith("=") or src_row == dst_row:
        return val
    if "$" not in val and "!" not in val and ":" not in val:
        return _row_ref_rx(src_row).sub(str(dst_row), val)
    col_letter = get_column_letter(col_idx)
    origin = f"{col_letter}{src_row}"
    target = f"{col_letter}{dst_row}"
    try:
        return Translator(val, origin=origin).translate_formula(target)
    except Exception:  # noqa: BLE001
        return val


def _sync_material_unit_range(wb) -> str:
    """双向对齐《电气/光缆设备材料表》单位验证区：保留母版 Sheet1!$L$2:$L$18 造价软件认可单位，
    并在空白行 L19+ 补齐隐藏表/SI 单位（km/kg/m³/组/根/千克 等），返回精确区间公式。"""
    if "Sheet1" not in wb.sheetnames:
        return "Sheet1!$L$2:$L$18"
    ws_s1 = wb["Sheet1"]
    existing: list[str] = []
    last_row = 1
    for r in range(2, 60):
        v = ws_s1.cell(r, 12).value
        if v not in (None, ""):
            s = str(v).strip()
            if s and s not in existing:
                existing.append(s)
            last_row = r
        elif r >= 18:
            break
    extra_pool: list[str] = list(_MAT_UNIT_OPTIONS)
    if "隐藏表（勿删）" in wb.sheetnames:
        ws_h = wb["隐藏表（勿删）"]
        for r in range(44, 59):
            hv = ws_h.cell(r, 4).value
            if hv not in (None, ""):
                hs = str(hv).strip()
                if hs and hs not in extra_pool:
                    extra_pool.append(hs)
    next_r = max(last_row + 1, 19)
    for unit_str in extra_pool:
        if unit_str not in existing:
            ws_s1.cell(next_r, 12).value = unit_str
            existing.append(unit_str)
            last_row = next_r
            next_r += 1
    end_row = max(last_row, 18)
    return f"Sheet1!$L$2:$L${end_row}"


def _sanitize_data_validations(ws, *, unit_dv_formula: str | None = None):
    """全面清理所有外部工作簿死链（如 '[1]...' / '[2]...' / '#REF!'），并修复《基本信息》G4 地线验证。"""
    if not getattr(ws, "data_validations", None):
        return
    clean = []
    for dv in list(ws.data_validations.dataValidation):
        f1 = str(dv.formula1 or "")
        f2 = str(dv.formula2 or "")
        if _BAD_DV_RX.search(f1) or _BAD_DV_RX.search(f2):
            continue
        clean.append(dv)
    if ws.title == "基本信息":
        has_g4 = any("G4" in str(dv.sqref) for dv in clean)
        if not has_g4:
            dv_gw = DataValidation(type="list", formula1="'隐藏表（勿删）'!$C$134:$C$320", allow_blank=True)
            dv_gw.add("G4:H4")
            clean.append(dv_gw)
    elif ws.title == "杆塔明细表":
        fixed_j = False
        for dv in clean:
            sq = str(dv.sqref or "")
            f1 = str(dv.formula1 or "")
            if "J4" in sq or "$BK$6:$BK$7" in f1:
                dv.formula1 = '"是,否"'
                fixed_j = True
        if not fixed_j:
            dv_j = DataValidation(type="list", formula1='"是,否"', allow_blank=True)
            dv_j.add("J4:J1048576")
            clean.append(dv_j)
    elif ws.title == "基础明细表":
        fixed_a = False
        for dv in clean:
            sq = str(dv.sqref or "")
            f1 = str(dv.formula1 or "")
            if "A4:A8" in sq or "基本信息!$D$4:$D$15" in f1 or (sq.startswith("A4") and "基本信息" in f1):
                dv.sqref = "A4:A1048576"
                fixed_a = True
        if not fixed_a:
            dv_a = DataValidation(type="list", formula1="基本信息!$D$4:$D$15", allow_blank=True)
            dv_a.add("A4:A1048576")
            clean.append(dv_a)
    elif ws.title == "串型汇总表":
        fixed_a = fixed_ch = fixed_k = False
        for dv in clean:
            f1 = str(dv.formula1 or "")
            if "基本信息!$D$4:$D$15" in f1:
                dv.sqref = "A4:A1048576"
                fixed_a = True
            elif "$G$113:$G$123" in f1:
                dv.sqref = "C4:C1048576 H4:H1048576"
                fixed_ch = True
            elif "$A$13:$A$15" in f1:
                dv.sqref = "K4:K1048576"
                fixed_k = True
        if not fixed_a:
            dv_a = DataValidation(type="list", formula1="基本信息!$D$4:$D$15", allow_blank=True)
            dv_a.add("A4:A1048576")
            clean.append(dv_a)
        if not fixed_ch:
            dv_ch = DataValidation(type="list", formula1="'隐藏表（勿删）'!$G$113:$G$123", allow_blank=True)
            dv_ch.add("C4:C1048576")
            dv_ch.add("H4:H1048576")
            clean.append(dv_ch)
        if not fixed_k:
            dv_k = DataValidation(type="list", formula1="'隐藏表（勿删）'!$A$13:$A$15", allow_blank=True)
            dv_k.add("K4:K1048576")
            clean.append(dv_k)
    elif ws.title == "结构设备材料表":
        has_g = any(str(dv.sqref or "").startswith("G3") for dv in clean)
        if not has_g:
            dv_g = DataValidation(type="list", formula1='"甲供,乙供"', allow_blank=True)
            dv_g.add("G3:G28")
            clean.append(dv_g)
    elif ws.title in ("电气设备材料表", "光缆设备材料表"):
        rebuilt = []
        for dv in clean:
            sq = str(dv.sqref or "")
            f1 = str(dv.formula1 or "")
            # 移除覆盖 A/D/I（含表头 D1/D2 与错位 E17）的旧碎片验证，由下方统一重挂干净全列范围
            if (
                "基本信息!$D$4:$D$15" in f1
                or "$C$37:$C$38" in f1
                or "$D$44:$D$58" in f1
                or "Sheet1!$L$2:$L$18" in f1
                or f1 in ('"甲供,乙供"', "'甲供,乙供'")
            ):
                continue
            rebuilt.append(dv)
        dv_a = DataValidation(type="list", formula1="基本信息!$D$4:$D$15", allow_blank=True)
        dv_a.add("A3:A1048576")
        dv_d = DataValidation(type="list", formula1=(unit_dv_formula or "Sheet1!$L$2:$L$18"), allow_blank=True)
        dv_d.add("D3:D1048576")
        dv_i = DataValidation(type="list", formula1='"甲供,乙供"', allow_blank=True)
        dv_i.add("I3:I1048576")
        rebuilt.extend([dv_a, dv_d, dv_i])
        clean = rebuilt
    ws.data_validations.dataValidation = clean


def _snapshot_proto_row(ws, proto_row: int, max_col: int):
    snap = {}
    for c in range(1, max_col + 1):
        cell = ws.cell(proto_row, c)
        snap[c] = {
            "value": cell.value,
            "_style": copy.copy(cell._style) if cell.has_style else None,
        }
    return snap


def _apply_proto_style(dst_cell, proto_info: dict):
    st = proto_info.get("_style")
    if st is not None:
        dst_cell._style = copy.copy(st)


def _unmerge_data_area(ws, start_row: int):
    """只解除数据区（>= start_row）中的示例合并单元格，绝不触碰表头区合并。"""
    for rng in list(ws.merged_cells.ranges):
        if rng.min_row >= start_row:
            ws.unmerge_cells(str(rng))


def _clear_sample_rows(ws, start_row: int, max_col: int):
    """清空模板自带的示例行内容（仅遍历已存在单元格，避免分配数万空 Cell 拖慢保存）。"""
    _unmerge_data_area(ws, start_row)
    for (r, c), cell in list(ws._cells.items()):
        if r >= start_row and c <= max_col and cell.value is not None:
            cell.value = None


def _format_bbox(bbox) -> str:
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        try:
            return f"[{','.join(f'{float(x):.1f}' for x in bbox)}]"
        except (TypeError, ValueError):
            return str(bbox)
    return ""


def _build_comment_text(val, prov: dict):
    if not prov:
        return ""
    lines = []
    method = prov.get("method") or "extract"
    status = prov.get("status") or "confirmed"
    disp = cell_display_status(val, prov)
    lines.append(f"方式：{method} | 状态：{status} ({disp})")
    if prov.get("formula_trace"):
        lines.append(f"算式：{prov['formula_trace']}")
    evs = prov.get("evidences") or []
    for idx, ev in enumerate(evs[:3], 1):
        f = str(ev.get("file") or "").replace("\\", "/")
        pg = f"P{ev['page']}" if ev.get("page") else ""
        bb = _format_bbox(ev.get("bbox"))
        lines.append(f"证据{idx} [{ev.get('role', '出处')}] {f} {pg} {bb} {ev.get('raw_text', '')[:50]}".strip())
    if not evs and prov.get("source"):
        pg = f"P{prov['page']}" if prov.get("page") else ""
        bb = _format_bbox(prov.get("bbox"))
        lines.append(f"来源：{prov['source']} {pg} {bb}".strip())
    if prov.get("note"):
        lines.append(f"说明：{prov['note']}")
    return "\n".join(lines)[:500]


def _load_hidden_enum_lists(wb) -> dict[tuple[str, str], list[str]]:
    """读取母版《隐藏表（勿删）》与内置下拉验证精确词条列表（保留母版原生尾空格如 '云南 '）。"""
    if "隐藏表（勿删）" not in wb.sheetnames:
        return {}
    ws_h = wb["隐藏表（勿删）"]

    def _rng(col: str, r1: int, r2: int) -> list[str]:
        out = []
        for r in range(r1, r2 + 1):
            v = ws_h[f"{col}{r}"].value
            if v not in (None, ""):
                s = str(v)
                if s not in out:
                    out.append(s)
        return out

    volt_basic = _rng("A", 1, 8)
    design_stages = _rng("B", 1, 3)
    basic_circuits = _rng("C", 1, 10)
    bundles = _rng("F", 1, 5)
    stringing_modes = _rng("F", 6, 7)
    provinces = [
        "广东(广州) ", "广东(深圳) ", "广东(粤港澳大湾区城市) ",
        "广东(其他地区) ", "广西 ", "云南 ", "贵州 ", "海南",
    ]
    soils = _rng("G", 1, 10)
    obs = _rng("B", 13, 31)
    circ = _rng("C", 13, 19)
    volt_cross = _rng("D", 13, 21)
    fdn_types = _rng("D", 34, 42)
    damper_kinds = _rng("A", 13, 15)
    susp_types = _rng("G", 113, 123)
    land_types = _rng("C", 79, 85)
    forest_types = _rng("C", 109, 116)
    occupy_types = _rng("C", 124, 128) or ["临时", "永久", "牵张场", "通道", "新修汽车运输道路"]
    fruit_types = _rng("G", 65, 69) or ["幼苗", "未挂果", "初挂果", "盛挂果", "衰产"]
    nonfruit_types = _rng("G", 70, 74) or ["微胸径", "微小胸径", "小胸径", "中胸径", "大胸径"]
    xray_modes = _rng("C", 86, 87) or ["每基单侧探伤", "每基双侧探伤"]
    supplier_opts = _rng("C", 37, 38) or ["甲供", "乙供"]
    dig_modes = _rng("D", 23, 25)
    arrester_types = _rng("C", 34, 35)
    max_phases = _rng("G", 16, 19)
    pole_counts = _rng("B", 47, 49) or ["单杆", "双杆", "三联杆"]
    pole_structs = _rng("B", 50, 51) or ["分段式", "整根式"]
    yes_no_f = _rng("F", 8, 9) or ["是", "否"]
    yes_no_b = _rng("B", 40, 41) or ["是", "否"]
    guy_conns = _rng("B", 123, 124) or ["楔形", "压接"]
    hground_types = _rng("B", 77, 81) or ["一般接地体", "铜覆钢", "石墨、不锈钢", "非开挖普通土", "非开挖松砂石"]
    vground_types = _rng("B", 82, 84) or ["土", "砂石土", "铜覆钢"]
    mon_comp_types = _rng("B", 104, 110) or [
        "蓄电池", "电源控制器", "太阳能板", "数据采集器 导线", "数据采集器 杆塔", "数据集中器", "系统联调",
    ]
    conc_grades = ["C10", "C15", "C20", "C25", "C30", "C35", "C40", "C20灌", "C25灌", "C30灌", "C35灌", "C40灌", "C45灌"]
    mortar_grades = _rng("D", 27, 31) or ["M15", "M10", "M7.5", "M5", "M2.5"]
    backfill_modes = _rng("B", 55, 56) or ["夯填", "松填"]
    masonry_modes = _rng("B", 65, 68) or ["干砌", "浆砌", "钢筋混凝土", "素混凝土"]
    wall_shapes = _rng("B", 63, 64) or ["斜坡形", "锥形"]
    cushion_types = ["坑底铺石", "坑底铺石灌浆", "坑底铺石加浇混凝土", "灰土垫层", "素混凝土"]
    cushion_grades = conc_grades + mortar_grades + ["灰土2:8", "灰土3:7"]
    gravel_sizes = ["碎石10", "碎石40"]
    sleeve_cnts = _rng("B", 111, 112) or ["一根", "二根"]
    sleeve_wts = _rng("B", 113, 114) or ["600kg以内", "900kg以内"]
    anticorr_conc = _rng("B", 115, 116) or ["沥青", "特殊材料"]
    cathodic_types = _rng("B", 117, 118) or ["镁合金阳极安装", "测试桩及参比电级安装"]
    anticorr_guy = _rng("B", 119, 120) or ["沥青清漆", "三油二麻沥青"]
    guy_rod_lens = ["4m以内", "4m以上"]
    road_bases = _rng("B", 72, 75) or ["块石", "塘渣", "碎石", "砂"]
    road_surfs = _rng("C", 75, 76) or ["粘土:砂", "粘土:石屑"]
    sand_fixes = ["草方格", "石方格"]
    cableway_supports = _rng("B", 85, 86) or ["木支架", "钢支架"]
    cableway_loads = _rng("B", 89, 91) or ["1t以内", "2t以内", "5t以内"]
    cableway_forms = _rng("B", 87, 88) or ["往复式", "循环式"]
    cross_methods = [
        "脚手架普通跨越", "脚手架带电跨越", "多柱组合式跨越",
        "带羊角横担柱式跨越", "无跨越架索道封网式跨越", "穿越电力线",
    ]
    mat_units: list[str] = []
    if "Sheet1" in wb.sheetnames:
        ws_s1 = wb["Sheet1"]
        for r in range(2, 60):
            v = ws_s1.cell(r, 12).value
            if v not in (None, ""):
                s = str(v).strip()
                if s and s not in mat_units:
                    mat_units.append(s)
            elif r >= 18:
                break
    for u in (*_rng("D", 44, 58), *_MAT_UNIT_OPTIONS):
        su = str(u).strip()
        if su and su not in mat_units:
            mat_units.append(su)
    return {
        ("基本信息", "电压等级"): volt_basic,
        ("基本信息", "设计阶段"): design_stages,
        ("基本信息", "回路类型"): basic_circuits,
        ("基本信息", "省份和地区"): provinces,
        ("基本信息", "导线分裂数"): bundles,
        ("基本信息", "架线方式"): stringing_modes,
        ("杆塔明细表", "是否高低腿"): ["是", "否"],
        ("杆塔明细表", "交叉跨越.障碍物种类"): obs,
        ("杆塔明细表", "交叉跨越.回路类型"): circ,
        ("杆塔明细表", "交叉跨越.电压等级"): volt_cross,
        ("杆塔明细表", "交叉跨越.跨越方式"): cross_methods,
        ("杆塔明细表", "杆塔类型"): ["角钢塔", "钢管塔", "钢管杆", "混凝土杆"],
        ("杆塔明细表", "避雷器类型"): arrester_types,
        ("杆塔明细表", "线路类型"): damper_kinds,
        ("杆塔明细表", "跳线类型"): ["软跳线", "刚性跳线"],
        ("杆塔明细表", "每侧导线横担水平排列最大相数"): max_phases,
        ("杆塔明细表", "钢管杆.杆数"): pole_counts,
        ("杆塔明细表", "钢管杆.杆结构型式"): pole_structs,
        ("杆塔明细表", "混凝土杆.杆数"): pole_counts,
        ("杆塔明细表", "混凝土杆.杆结构型式"): pole_structs,
        ("杆塔明细表", "混凝土杆.是否套筒"): yes_no_f,
        ("杆塔明细表", "拉线.连接方式"): guy_conns,
        ("杆塔明细表", "是否含高强钢"): ["是", "否"],
        ("杆塔明细表", "高强钢型号"): ["Q345", "Q390", "Q420"],
        ("杆塔明细表", "是否刷漆"): yes_no_b,
        ("杆塔明细表", "紧凑型塔"): yes_no_b,
        ("杆塔明细表", "拉线塔"): yes_no_b,
        ("杆塔明细表", "水平接地体.类型"): hground_types,
        ("杆塔明细表", "水平接地体.是否使用降阻剂"): yes_no_b,
        ("杆塔明细表", "垂直接地体.类型"): vground_types,
        ("杆塔明细表", "在线监测装置.安装组件类型"): mon_comp_types,
        ("基础库", "基础类型"): fdn_types,
        ("基础库", "混凝土标号"): conc_grades,
        ("基础库", "灌注桩.挤扩支盘桩"): ["是", "否"],
        ("基础库", "预制桩基础.接桩类型"): ["焊接桩", "硫磺胶泥接桩"],
        ("基础库", "预制桩基础.按方桩计算"): ["是", "否"],
        ("基础库", "商品砼"): ["是", "否"],
        ("基础库", "大体积混凝土"): ["是", "否"],
        ("基础库", "无筋基础"): ["是", "否"],
        ("基础库", "无模板基础"): ["是", "否"],
        ("基础库", "联梁.搭设平台"): ["是", "否"],
        ("基础库", "承台.搭设平台"): ["是", "否"],
        ("基础明细表", "护壁.标号"): conc_grades,
        ("基础明细表", "保护帽.标号"): conc_grades,
        ("基础明细表", "排水沟.回填方式"): backfill_modes,
        ("基础明细表", "排水沟.砌筑方式"): masonry_modes,
        ("基础明细表", "排水沟.标号"): conc_grades,
        ("基础明细表", "排水沟.砂浆规格"): mortar_grades,
        ("基础明细表", "尖峰及施工基面.回填方式"): backfill_modes,
        ("基础明细表", "挡土墙.类型"): wall_shapes,
        ("基础明细表", "挡土墙.砌筑方式"): masonry_modes,
        ("基础明细表", "挡土墙.标号"): conc_grades,
        ("基础明细表", "挡土墙.砂浆规格"): mortar_grades,
        ("基础明细表", "护坡.类型"): wall_shapes,
        ("基础明细表", "护坡.砌筑方式"): masonry_modes,
        ("基础明细表", "护坡.标号"): conc_grades,
        ("基础明细表", "护坡.砂浆规格"): mortar_grades,
        ("基础明细表", "喷射型护坡.标号"): conc_grades,
        ("基础明细表", "防撞墩或防撞墙.标号"): conc_grades,
        ("基础明细表", "基础垫层.A腿垫层.类型"): cushion_types,
        ("基础明细表", "基础垫层.A腿垫层.标号"): cushion_grades,
        ("基础明细表", "基础垫层.A腿垫层.碎石粒径"): gravel_sizes,
        ("基础明细表", "基础垫层.B腿垫层.类型"): cushion_types,
        ("基础明细表", "基础垫层.B腿垫层.标号"): cushion_grades,
        ("基础明细表", "基础垫层.B腿垫层.碎石粒径"): gravel_sizes,
        ("基础明细表", "基础垫层.C腿垫层.类型"): cushion_types,
        ("基础明细表", "基础垫层.C腿垫层.标号"): cushion_grades,
        ("基础明细表", "基础垫层.C腿垫层.碎石粒径"): gravel_sizes,
        ("基础明细表", "基础垫层.D腿垫层.类型"): cushion_types,
        ("基础明细表", "基础垫层.D腿垫层.标号"): cushion_grades,
        ("基础明细表", "基础垫层.D腿垫层.碎石粒径"): gravel_sizes,
        ("基础明细表", "桩基检测.A腿是否声波透射"): ["是", "否"],
        ("基础明细表", "桩基检测.B腿是否声波透射"): ["是", "否"],
        ("基础明细表", "桩基检测.C腿是否声波透射"): ["是", "否"],
        ("基础明细表", "桩基检测.D腿是否声波透射"): ["是", "否"],
        ("基础明细表", "基础参数.机械在垫板上作业"): yes_no_b,
        ("基础明细表", "底盘安装.是否绞结"): yes_no_b,
        ("基础明细表", "套筒安装.每基根数"): sleeve_cnts,
        ("基础明细表", "套筒安装.每根重量(kg)"): sleeve_wts,
        ("基础明细表", "基础防护.混凝土基础防腐.防腐材料"): anticorr_conc,
        ("基础明细表", "基础防护.混凝土基础阴极保护.阴极保护类型"): cathodic_types,
        ("基础明细表", "基础防护.拉线棒防腐.防腐材料"): anticorr_guy,
        ("基础明细表", "基础防护.拉线棒防腐.单根棒长"): guy_rod_lens,
        ("基础明细表", "施工道路修筑.道路基层.材料类型"): road_bases,
        ("基础明细表", "施工道路修筑.道路面层.材料类型"): road_surfs,
        ("基础明细表", "打桩.是否拔桩"): ["是", "否"],
        ("基础明细表", "固沙.固沙方式"): sand_fixes,
        ("基础明细表", "索道设施运输、安装.支架材质"): cableway_supports,
        ("基础明细表", "索道设施运输、安装.荷载"): cableway_loads,
        ("基础明细表", "索道设施运输、安装.索道形式"): cableway_forms,
        ("串型汇总表", "导线悬垂串.类型"): susp_types,
        ("串型汇总表", "导线跳线串.类型"): susp_types,
        ("串型汇总表", "防振锤.类型"): damper_kinds,
        ("串型汇总表", "悬垂线夹类型"): ["预绞丝线夹", "非预绞丝线夹"],
        ("串型汇总表", "悬垂安装方式"): ["预绞丝", "铝包带"],
        ("串型汇总表", "导线耐张串.探伤型式"): xray_modes,
        ("串型汇总表", "导线跳线串.线夹类型"): ["预绞丝线夹", "非预绞丝线夹"],
        ("串型汇总表", "导线跳线串.线夹安装方式"): ["预绞丝", "铝包带"],
        ("串型汇总表", "防振锤.安装方式"): ["预绞丝", "铝包带"],
        ("勘测信息一览表", "基础土质.土质类型"): soils,
        ("勘测信息一览表", "青苗.占地类型"): occupy_types,
        ("勘测信息一览表", "挂果类林木.类型"): fruit_types,
        ("勘测信息一览表", "挂果类林木.占地类型"): occupy_types,
        ("勘测信息一览表", "非挂果类林木.类型"): nonfruit_types,
        ("勘测信息一览表", "非挂果类林木.占地类型"): occupy_types,
        ("勘测信息一览表", "塔基位土地性质"): land_types,
        ("勘测信息一览表", "林地类型"): forest_types,
        ("勘测信息一览表", "挖土方式"): dig_modes,
        ("勘测信息一览表", "接地土质类型"): soils,
        ("勘测信息一览表", "排水沟土质类型"): soils,
        ("勘测信息一览表", "尖峰及施工基面土质类型"): soils,
        ("勘测信息一览表", "挡土墙土质类型"): soils,
        ("勘测信息一览表", "护坡土质类型"): soils,
        ("勘测信息一览表", "湿陷性黄土"): ["是", "否"],
        ("结构设备材料表", "供货方"): supplier_opts,
        ("电气设备材料表", "单位"): mat_units,
        ("电气设备材料表", "供货方"): supplier_opts,
        ("光缆设备材料表", "单位"): mat_units,
        ("光缆设备材料表", "供货方"): supplier_opts,
    }


def _load_hidden_enum_sets(wb) -> dict[tuple[str, str], list[str]]:
    return _load_hidden_enum_lists(wb)


def get_cached_template_enums(template_path=None) -> dict[tuple[str, str], list[str]]:
    """内存级缓存母版合法枚举表，供导出门禁（evaluate_export_gate）与校验器（validator）前置拦截调用。"""
    tpl = Path(template_path) if template_path else DEFAULT_TEMPLATE_PATH
    if not tpl.is_file():
        return {}
    key = _template_cache_key(tpl)
    with _TPL_CACHE_LOCK:
        cached = _TPL_ENUM_CACHE.get(key)
    if cached is not None:
        return cached
    wb = _load_template_wb(tpl)
    try:
        enums = _load_hidden_enum_lists(wb)
    finally:
        wb.close()
    with _TPL_CACHE_LOCK:
        _TPL_ENUM_CACHE[key] = enums
    return enums


def normalize_enum_value(
    sheet_name: str,
    col_key: str,
    val,
    enum_sets: dict[tuple[str, str], list[str]] | None = None,
) -> tuple[bool, object, list[str]]:
    """校验并规范化母版下拉枚举值（自动对齐尾空格如 '云南' -> '云南 '）。

    返回 (is_valid, canonical_value, allowed_options)。若该列无固定下拉枚举约束，返回 (True, val, [])。
    """
    if val in (None, ""):
        return True, val, []
    enums = enum_sets if enum_sets is not None else get_cached_template_enums()
    allowed = enums.get((sheet_name, col_key))
    if not allowed:
        return True, val, []
    raw_s = str(val)
    stripped = raw_s.strip()
    syn_map = _SAFE_ENUM_SYNONYMS.get((sheet_name, col_key)) or {}
    if stripped in syn_map:
        stripped = syn_map[stripped]
    for opt in allowed:
        if raw_s == opt or stripped == opt.strip():
            return True, opt, list(allowed)
    if col_key == "省份和地区":
        norm_in = re.sub(r"\s+", "", stripped.replace("（", "(").replace("）", ")"))
        for opt in allowed:
            norm_opt = re.sub(r"\s+", "", opt.strip().replace("（", "(").replace("）", ")"))
            if norm_in == norm_opt:
                return True, opt, list(allowed)
    return False, val, list(allowed)


def _coerce_numeric_only(val) -> tuple[float | int | None, str]:
    """Q15：《基础明细表》AB/AE/AH 附属土建长度列严禁写入中文描述句，仅允许纯数值。"""
    if val in (None, ""):
        return None, ""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return val, ""
    s = str(val).strip()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        f = float(s)
        return (int(f) if f == int(f) else f), ""
    return None, s


def _expand_tower_crossing_continuations(rows: list) -> list:
    """将同塔多跨越（len(crossing_items) > 1）展开为母版标准同塔号续行，同时保护主行人工修订不丢失。"""
    expanded = []
    cross_fields = (
        ("交叉跨越.障碍物种类", "obstacle", lambda v: v),
        ("交叉跨越.电压等级", "voltage", lambda v: v or None),
        ("交叉跨越.回路类型", "circuit", lambda v: v or None),
        ("交叉跨越.跨越方式", "method", lambda v: v),
        ("交叉跨越.跨越数量", "count", lambda v: int(v or 1)),
    )
    for src_idx, r in enumerate(rows or []):
        c_items = r.get("crossing_items") or []
        if len(c_items) <= 1:
            r_copy = copy.copy(r)
            r_copy["_src_row_idx"] = src_idx
            expanded.append(r_copy)
            continue
        main_row = copy.copy(r)
        main_row["_src_row_idx"] = src_idx
        main_out = dict(r.get("out") or {})
        base_prov = r.get("prov") or {}
        first = c_items[0]
        for col, ikey, conv in cross_fields:
            pv_c = base_prov.get(col) or {}
            human_edited = bool(pv_c.get("revisions")) or pv_c.get("method") in ("manual", "drawing_select", "ai_chat_rule")
            if not human_edited:
                main_out[col] = conv(first.get(ikey))
        main_row["out"] = main_out
        expanded.append(main_row)

        seg = main_out.get("线路段名称")
        tid = main_out.get("杆塔号")
        for extra_i, extra in enumerate(c_items[1:], 1):
            cont_out = {
                "线路段名称": seg,
                "杆塔号": tid,
                "交叉跨越.障碍物种类": extra.get("obstacle"),
                "交叉跨越.电压等级": extra.get("voltage") or None,
                "交叉跨越.回路类型": extra.get("circuit") or None,
                "交叉跨越.跨越方式": extra.get("method"),
                "交叉跨越.跨越数量": int(extra.get("count") or 1),
            }
            expanded.append({
                "row_id": f"{tid}_cross_{extra_i}",
                "_src_row_idx": src_idx,
                "_is_continuation": True,
                "out": cont_out,
                "prov": {k: base_prov[k] for k in cont_out if k in base_prov},
            })
    return expanded


def _should_attach_audit_comment(val, pv: dict | None, st: str) -> bool:
    if not pv:
        return False
    if st in ("pending", "ai_pending", "conflict", "manual", "drawing"):
        return True
    if val not in (None, "") and pv.get("method") != "constant":
        return True
    return False


def _attach_audit_visuals(cell, val, pv: dict | None, *, enum_invalid_note: str = ""):
    if enum_invalid_note:
        cell.fill = _FILLS["conflict"]
        base_txt = _build_comment_text(val, pv or {})
        msg = f"【母版枚举拦截】{enum_invalid_note}"
        cell.comment = Comment(f"{msg}\n{base_txt}".strip()[:500], "PowerCostingAI")
        return
    st = cell_display_status(val, pv)
    if st in _FILLS and (val not in (None, "") or st in ("pending", "ai_pending", "conflict")):
        cell.fill = _FILLS[st]
    if _should_attach_audit_comment(val, pv, st):
        ctext = _build_comment_text(val, pv or {})
        if ctext:
            cell.comment = Comment(ctext, "PowerCostingAI")


def _get_fdn_wall_value(out_map: dict, leg: str, kind: str):
    """兼容读取护壁钢筋/护壁高度字段别名。"""
    if kind == "rebar":
        for k in (f"有筋护壁钢筋.{leg}腿", f"有筋护壁.钢筋量.{leg}腿"):
            if out_map.get(k) not in (None, ""):
                return out_map.get(k)
    elif kind == "height":
        for k in (f"有筋护壁高.{leg}腿", f"有筋护壁.高度.{leg}腿", f"护壁高.{leg}腿"):
            if out_map.get(k) not in (None, ""):
                return out_map.get(k)
    return None


def _fill_survey_sheet(ws, schema: dict, rows: list, *, audit: bool = False, enum_sets: dict | None = None):
    """Q16：《勘测信息一览表》按母版每塔 4 行纵向合并结构写入（A4:A7, P4:P7..AG4:AG7），禁止覆写或克隆 W/X 假默认值。"""
    start_row = schema["data_start_row"]
    max_col = ws.max_column
    enums = enum_sets if enum_sets is not None else {}
    proto = _snapshot_proto_row(ws, start_row, max_col)
    _clear_sample_rows(ws, start_row, max_col)

    col_items = [
        (c["key"], int(c["col_idx"]))
        for c in schema["columns"]
        if not c.get("virtual") and c.get("col_idx") is not None and int(c["col_idx"]) <= max_col
    ]
    # 塔级纵向合并列：A(1) 杆塔号 与 P..AG(16..33) 塔基位/地点/挖土方式(W=23)/接地土质(X=24)/其余默认值列
    merged_tower_cols = {1, *range(16, min(34, max_col + 1))}
    layer_items = [(k, ci) for k, ci in col_items if ci not in merged_tower_cols]
    tower_items = [(k, ci) for k, ci in col_items if ci in merged_tower_cols]

    # 按杆塔号分组（保留出现顺序）
    groups: list[list[tuple[int, dict]]] = []
    group_by_tid: dict[str, list[tuple[int, dict]]] = {}
    for idx, r in enumerate(rows or []):
        tid = str((r.get("out") or {}).get("杆塔号") or "").strip()
        if tid and tid in group_by_tid:
            group_by_tid[tid].append((idx, r))
        else:
            grp = [(idx, r)]
            groups.append(grp)
            if tid:
                group_by_tid[tid] = grp

    row_map: dict[int, int] = {}
    cursor_r = start_row
    for grp in groups:
        block_h = max(4, len(grp))
        r_top = cursor_r
        r_bot = cursor_r + block_h - 1

        # 先铺齐块内单元格样式（清空值，绝不继承母版样例值）
        for rr in range(r_top, r_bot + 1):
            for c_idx, pinfo in proto.items():
                cell = ws.cell(rr, c_idx)
                _apply_proto_style(cell, pinfo)
                cell.value = None

        # 1) 写入每层基础土质与青苗（B:O 未合并行）
        for sub_i, (src_idx, row_obj) in enumerate(grp):
            dst_r = r_top + sub_i
            row_map[src_idx] = dst_r
            out_map = row_obj.get("out") or {}
            prov_map = row_obj.get("prov") or {}
            for col_key, col_idx in layer_items:
                val = out_map.get(col_key)
                pv = prov_map.get(col_key)
                enum_bad_note = ""
                if val not in (None, ""):
                    ok_e, canon_v, opts = normalize_enum_value("勘测信息一览表", col_key, val, enums)
                    if ok_e:
                        val = canon_v
                    else:
                        enum_bad_note = f"值「{val}」不在母版合法枚举内（候选：{', '.join(opts[:6])}）"
                        val = None
                cell = ws.cell(dst_r, col_idx)
                cell.value = val if val not in (None, "") else None
                if audit:
                    _attach_audit_visuals(cell, val, pv, enum_invalid_note=enum_bad_note)

        # 2) 写入塔级属性到块首行 r_top 并按母版合并 r_top:r_bot
        for col_key, col_idx in tower_items:
            val, pv = None, None
            for _src_idx, row_obj in grp:
                v_cand = (row_obj.get("out") or {}).get(col_key)
                pv_cand = (row_obj.get("prov") or {}).get(col_key)
                if v_cand not in (None, ""):
                    val, pv = v_cand, pv_cand
                    break
                if pv is None and pv_cand:
                    pv = pv_cand
            enum_bad_note = ""
            if val not in (None, ""):
                ok_e, canon_v, opts = normalize_enum_value("勘测信息一览表", col_key, val, enums)
                if ok_e:
                    val = canon_v
                else:
                    enum_bad_note = f"值「{val}」不在母版合法枚举内（候选：{', '.join(opts[:6])}）"
                    val = None
            cell = ws.cell(r_top, col_idx)
            cell.value = val if val not in (None, "") else None
            if audit:
                _attach_audit_visuals(cell, val, pv, enum_invalid_note=enum_bad_note)

        for c_idx in sorted(merged_tower_cols):
            ws.merge_cells(start_row=r_top, start_column=c_idx, end_row=r_bot, end_column=c_idx)

        cursor_r += block_h

    return row_map


def _fill_dynamic_sheet(ws, schema: dict, rows: list, *, audit: bool = False, enum_sets: dict | None = None):
    start_row = schema["data_start_row"]
    default_start = schema["default_col_start"]
    max_col = ws.max_column
    sname = schema["name"]
    enums = enum_sets if enum_sets is not None else {}
    forbidden_defaults = FORBIDDEN_PROTO_DEFAULT_COLS.get(sname, set())

    proto = _snapshot_proto_row(ws, start_row, max_col)
    _clear_sample_rows(ws, start_row, max_col)

    col_items = [
        (c["key"], c["col_idx"], bool(c.get("is_default")))
        for c in schema["columns"]
        if not c.get("virtual") and c.get("col_idx") is not None and int(c["col_idx"]) <= max_col
    ]
    written_cols_by_row = {c_idx for _, c_idx, _ in col_items}
    max_schema_col = max(written_cols_by_row, default=max_col)

    # 仅保留白名单公式列与非禁用的通用安全默认值列（绝不跨出 schema 有效物理列范围复制模板残余草稿列如串型 W..Y）
    extra_proto = []
    for c_idx in range(1, min(max_col, max_schema_col) + 1):
        if c_idx in written_cols_by_row or c_idx in forbidden_defaults:
            continue
        pinfo = proto.get(c_idx)
        if not pinfo:
            continue
        pval = pinfo["value"]
        is_formula = isinstance(pval, str) and pval.startswith("=")
        if is_formula:
            if (sname, c_idx) in ALLOWED_PROTO_FORMULA_COLS:
                extra_proto.append((c_idx, pinfo, pval))
        elif default_start and c_idx >= default_start and pval is not None:
            extra_proto.append((c_idx, pinfo, pval))

    wall_rebar_col_to_leg = {20: "A", 21: "B", 22: "C", 23: "D"}
    wall_height_col_to_leg = {24: "A", 25: "B", 26: "C", 27: "D"}
    numeric_aux_cols = {("基础明细表", 28), ("基础明细表", 31), ("基础明细表", 34)}

    row_map: dict[int, int] = {}
    for idx, row_obj in enumerate(rows):
        dst_r = start_row + idx
        s_idx = row_obj.get("_src_row_idx")
        if s_idx is not None:
            row_map.setdefault(int(s_idx), dst_r)
        else:
            row_map[idx] = dst_r
        is_cont = bool(row_obj.get("_is_continuation"))
        out_map = row_obj.get("out") or {}
        prov_map = row_obj.get("prov") or {}

        for key, col_idx, is_def_col in col_items:
            val = out_map.get(key)
            pv = prov_map.get(key)
            enum_bad_note = ""

            # Q05：《基础明细表》护壁钢筋（20..23）与护壁高（24..27）精确按腿控制
            if sname == "基础明细表" and col_idx in wall_rebar_col_to_leg:
                lg = wall_rebar_col_to_leg[col_idx]
                if val in (None, ""):
                    val = _get_fdn_wall_value(out_map, lg, "rebar")
                w_conc = out_map.get(f"有筋护壁砼.{lg}腿")
                has_wall = isinstance(w_conc, (int, float)) and w_conc > 0
                if not has_wall:
                    val = None
                elif val in (None, "") and not is_cont:
                    pinfo_w = proto.get(col_idx)
                    if pinfo_w and isinstance(pinfo_w.get("value"), str) and pinfo_w["value"].startswith("="):
                        val = _translate_value(pinfo_w["value"], start_row, dst_r, col_idx)
            elif sname == "基础明细表" and col_idx in wall_height_col_to_leg:
                lg = wall_height_col_to_leg[col_idx]
                if val in (None, ""):
                    val = _get_fdn_wall_value(out_map, lg, "height")
                w_conc = out_map.get(f"有筋护壁砼.{lg}腿")
                if not (isinstance(w_conc, (int, float)) and w_conc > 0):
                    val = None

            # Q15：附属土建长度列禁止填入中文句子，非纯数字退回批注并将单元格置空
            if (sname, col_idx) in numeric_aux_cols and val not in (None, ""):
                num_v, raw_txt = _coerce_numeric_only(val)
                if num_v is None and raw_txt:
                    pv = copy.deepcopy(pv) if pv else make_prov("extract", status="pending", machine_value=None)
                    pv["status"] = "pending"
                    pv["note"] = f"备注原文「{raw_txt}」缺纯数值长度/断面，单元格留空待人工核填；" + str(pv.get("note") or "")
                    val = None
                else:
                    val = num_v

            # 母版枚举规范化与一致性处理（消除标准版/复核版静默分叉）
            if val not in (None, "") and not (isinstance(val, str) and val.startswith("=")):
                ok_enum, canon_val, allowed_opts = normalize_enum_value(sname, key, val, enums)
                if ok_enum:
                    val = canon_val
                else:
                    enum_bad_note = f"值「{val}」不在母版合法枚举内（候选：{', '.join(allowed_opts[:6])}）"
                    val = None

            cell = ws.cell(dst_r, col_idx)
            pinfo = proto.get(col_idx)
            if pinfo:
                _apply_proto_style(cell, pinfo)

            if val not in (None, ""):
                cell.value = val
            elif (
                not is_cont
                and is_def_col
                and default_start
                and col_idx >= default_start
                and col_idx not in forbidden_defaults
                and pinfo
                and pinfo.get("value") is not None
                and not (isinstance(pinfo.get("value"), str) and pinfo["value"].startswith("="))
            ):
                cell.value = pinfo["value"]
            elif (
                not is_cont
                and (sname, col_idx) in ALLOWED_PROTO_FORMULA_COLS
                and pinfo
                and isinstance(pinfo.get("value"), str)
                and pinfo["value"].startswith("=")
            ):
                # 仅在对应护壁砼 > 0 时才允许回填护壁钢筋估算公式
                lg = wall_rebar_col_to_leg.get(col_idx, "")
                w_conc = out_map.get(f"有筋护壁砼.{lg}腿") if lg else None
                if isinstance(w_conc, (int, float)) and w_conc > 0:
                    cell.value = _translate_value(pinfo["value"], start_row, dst_r, col_idx)
                else:
                    cell.value = None
            else:
                cell.value = None

            if audit:
                _attach_audit_visuals(cell, val, pv, enum_invalid_note=enum_bad_note)

        # 2) 未被 schema 显式覆盖的通用安全默认值列（跨越续行不复制，防计价重算）
        if not is_cont:
            fdn_type = str(out_map.get("基础类型") or "") if sname == "基础库" else ""
            for c_idx, pinfo, pval in extra_proto:
                if sname == "基础库":
                    if c_idx in (18, 19) and "灌注桩" not in fdn_type:
                        continue
                    if c_idx in (24, 25, 26, 27, 28, 29, 30, 31) and "预制桩" not in fdn_type:
                        continue
                cell = ws.cell(dst_r, c_idx)
                _apply_proto_style(cell, pinfo)
                cell.value = _translate_value(pval, start_row, dst_r, c_idx)
    return row_map


def _first_non_empty_in_rows(rows: list, col_key: str):
    for idx, r in enumerate(rows or []):
        out = r.get("out") or {}
        if out.get(col_key) not in (None, ""):
            return out.get(col_key), (r.get("prov") or {}).get(col_key), idx
    if rows:
        return None, (rows[0].get("prov") or {}).get(col_key), 0
    return None, None, 0


def _fill_basic_sheet_inplace(ws, sheet_data: dict, *, audit: bool = False, enum_sets: dict | None = None):
    """Q02 & Q03：《基本信息》槽位原位写入器。

    - 严禁调用 _clear_sample_rows 解合并或破坏右侧固定区：
      完整保留第 4~15 行合并块及 CA4:CC15、CN4:CP15、CW4:CX15 三张 12 行固定费率调整表！
    - 工程级合并锚点（A4, B4, C4, J4, K4, T4）写入第 4 行锚点格；若未提取到省份则清空样例 '云南 '。
    - 分段/多冰区子行（D:I 线路类型与亘长、X:AB 分裂数/架线方式/冰区/风速/海拔）逐槽写入 R4..R15，
      清空未用槽位样例（'线路类型二~十二'、风速 25、海拔 1800、冰区 10）。
    """
    rows = (sheet_data or {}).get("rows") or []
    # 空表也要执行模板示例清理，不能把原模板工程名或冰区当作本次提资。
    enums = enum_sets if enum_sets is not None else {}
    n_rows = len(rows)

    # 快照第 4 行全量 1..113 列样式与默认值（良性架线默认列 W=23, AC..BA=29..53 与其余扩展分段列）
    benign_seg_cols = [23, *range(29, 54)]
    benign_seg_col_set = set(benign_seg_cols)
    max_proto_col = min(113, ws.max_column)
    proto_seg = {
        c: {
            "value": ws.cell(4, c).value,
            "_style": copy.copy(ws.cell(4, c)._style) if ws.cell(4, c).has_style else None,
        }
        for c in range(1, max_proto_col + 1)
    }

    basic_schema_cols = [
        c for c in SHEET_SCHEMAS["基本信息"]["columns"]
        if not c.get("virtual") and c.get("col_idx") is not None
    ]
    project_schema_cols = [c for c in basic_schema_cols if c.get("scope") == "project"]
    segment_schema_cols = [
        c for c in basic_schema_cols
        if c.get("scope") == "segment" and c["col_idx"] not in (97, 98, 99)
    ]

    # 若分段超过 12 行，将全部工程级纵向合并块从第 15 行平滑扩展至 3 + n_rows（绝不触碰 CA/CN/CW 固定表）
    slot_end = max(15, 3 + n_rows)
    if n_rows > 12:
        expandable_cols = {c["col_idx"] for c in project_schema_cols}
        for rng in list(ws.merged_cells.ranges):
            if rng.min_row == 4 and rng.max_row == 15 and rng.min_col == rng.max_col and rng.min_col in expandable_cols:
                col_i = rng.min_col
                ws.unmerge_cells(str(rng))
                ws.merge_cells(start_row=4, start_column=col_i, end_row=slot_end, end_column=col_i)

    # 解析单工程/首工程 meta["projects"][pid] 用于兜底读取 project_defaults
    sheet_meta = (sheet_data or {}).get("meta") or {}
    meta_projects = sheet_meta.get("projects") if isinstance(sheet_meta.get("projects"), dict) else {}
    primary_proj_ent = None
    first_pid = str((rows[0] or {}).get("project_id") or "").strip() if rows else ""
    if first_pid and isinstance(meta_projects.get(first_pid), dict):
        primary_proj_ent = meta_projects[first_pid]
    elif len(meta_projects) == 1:
        sole_ent = next(iter(meta_projects.values()))
        if isinstance(sole_ent, dict):
            primary_proj_ent = sole_ent
    primary_proj_defaults = (
        primary_proj_ent.get("project_defaults")
        if isinstance(primary_proj_ent, dict) and isinstance(primary_proj_ent.get("project_defaults"), dict)
        else {}
    )

    # 1) 全量遍历所有 scope == "project" 工程级合并锚点列写入 R4（不清除未改动列的母版默认文本）
    #    仅 5 个核心工程列（A/B/J/K/T）在无值时强制清空母版特定工程样例（'110kV线路工程'/'云南 '等）
    must_clear_project_cols = {1, 2, 10, 11, 20}
    always_audit_project_cols = {1, 2, 3, 10, 11, 20}
    for col_def in project_schema_cols:
        col_key = col_def["key"]
        col_idx = col_def["col_idx"]
        if col_idx > ws.max_column:
            continue
        val, pv, _ = _first_non_empty_in_rows(rows, col_key)
        if val in (None, "") and isinstance(primary_proj_ent, dict):
            if col_key in BASIC_PROJECT_FIELD_MAP:
                cand_v = primary_proj_ent.get(BASIC_PROJECT_FIELD_MAP[col_key])
                if cand_v not in (None, ""):
                    val = cand_v
            elif primary_proj_defaults.get(col_key) not in (None, ""):
                val = primary_proj_defaults.get(col_key)
        enum_bad_note = ""
        if val not in (None, ""):
            ok_e, canon_v, opts = normalize_enum_value("基本信息", col_key, val, enums)
            if ok_e:
                val = canon_v
            else:
                enum_bad_note = f"值「{val}」不在母版合法枚举内（候选：{', '.join(opts[:6])}）"
                val = None
        cell = ws.cell(4, col_idx)
        if val not in (None, ""):
            cell.value = val
        elif col_idx in must_clear_project_cols or enum_bad_note:
            cell.value = None
        if audit and (col_idx in always_audit_project_cols or val not in (None, "") or pv is not None or enum_bad_note):
            _attach_audit_visuals(cell, val, pv, enum_invalid_note=enum_bad_note)

    # 2) 先清空核心分段槽位（R4..slot_end 的 D:I [4..9] 与 X:AB [24..28]），彻底清除 '线路类型二~十二' 及 10/25/1800 样例
    core_seg_cols = {4, 5, 6, 7, 8, 9, 24, 25, 26, 27, 28}
    core_seg_allow_tpl_default = {25}  # 架线方式未填时允许保留良性默认 '张力架线'
    # 固定模板清单/费率表区域（CA4:CC15 / CN4:CP15 / CW4:CX15），严禁无故清空或覆写
    fixed_template_list_cols = {79, 80, 81, 92, 93, 94, 101, 102}

    for r_clear in range(4, slot_end + 1):
        for c_idx in core_seg_cols:
            ws.cell(r_clear, c_idx).value = None
        if r_clear >= 4 + n_rows:
            for c_idx in benign_seg_cols:
                ws.cell(r_clear, c_idx).value = None

    # 3) 按序原位写入每个线路段 / 冰区子行的全部 scope == "segment" 列（含 80+ 默认列与人工编辑值，绝不回滚覆盖）
    row_map: dict[int, int] = {}
    for idx, row_obj in enumerate(rows):
        dst_r = 4 + idx
        row_map[idx] = dst_r
        out_map = row_obj.get("out") or {}
        prov_map = row_obj.get("prov") or {}

        for col_def in segment_schema_cols:
            col_key = col_def["key"]
            col_idx = col_def["col_idx"]
            if col_idx > ws.max_column:
                continue
            val = out_map.get(col_key)
            pv = prov_map.get(col_key)
            pinfo = proto_seg.get(col_idx)
            cell = ws.cell(dst_r, col_idx)

            if col_idx in core_seg_cols:
                enum_bad_note = ""
                if val not in (None, ""):
                    ok_e, canon_v, opts = normalize_enum_value("基本信息", col_key, val, enums)
                    if ok_e:
                        val = canon_v
                    else:
                        enum_bad_note = f"值「{val}」不在母版合法枚举内（候选：{', '.join(opts[:6])}）"
                        val = None
                if pinfo:
                    _apply_proto_style(cell, pinfo)
                if val not in (None, ""):
                    cell.value = val
                elif col_idx in core_seg_allow_tpl_default and pinfo and pinfo.get("value") is not None:
                    cell.value = pinfo["value"]
                else:
                    cell.value = None
                if audit:
                    _attach_audit_visuals(cell, val, pv, enum_invalid_note=enum_bad_note)
            elif col_idx in benign_seg_col_set:
                if pinfo:
                    _apply_proto_style(cell, pinfo)
                if val not in (None, ""):
                    enum_bad_note = ""
                    ok_e, canon_v, opts = normalize_enum_value("基本信息", col_key, val, enums)
                    if ok_e:
                        val = canon_v
                    else:
                        enum_bad_note = f"值「{val}」不在母版合法枚举内（候选：{', '.join(opts[:6])}）"
                        val = None
                    if val not in (None, ""):
                        cell.value = val
                    elif enum_bad_note:
                        cell.value = None
                    if audit:
                        _attach_audit_visuals(cell, val, pv, enum_invalid_note=enum_bad_note)
                else:
                    # 仅在用户/提取未赋值时保留良性架线默认配置（AD=30 设 '线路一'~'线路十二'）
                    if col_idx == 30 and idx < len(_CN_NUMS):
                        cell.value = f"线路{_CN_NUMS[idx]}"
                    elif dst_r > 4 and pinfo and pinfo.get("value") is not None:
                        cell.value = pinfo["value"]
            elif col_idx in fixed_template_list_cols:
                # 保护 CA4:CC15 / CN4:CP15 / CW4:CX15 固定模板文本；仅当人工显式编辑且非合并从属格时写入
                if isinstance(cell, MergedCell):
                    continue
                is_explicit_edit = bool(
                    pv and (pv.get("method") in ("manual", "drawing_select", "ai_chat_rule", "ai_chat_extract") or pv.get("revisions"))
                )
                if val not in (None, "") and is_explicit_edit:
                    enum_bad_note = ""
                    ok_e, canon_v, opts = normalize_enum_value("基本信息", col_key, val, enums)
                    if ok_e:
                        val = canon_v
                    else:
                        enum_bad_note = f"值「{val}」不在母版合法枚举内（候选：{', '.join(opts[:6])}）"
                        val = None
                    if val not in (None, ""):
                        cell.value = val
                    if audit:
                        _attach_audit_visuals(cell, val, pv, enum_invalid_note=enum_bad_note)
            else:
                # 其余分段默认列（索道运输 BK..BN、10kV带电 CQ..CR、一笔性费用 CY..DB、拆除工作 DC..DI）
                if isinstance(cell, MergedCell):
                    continue
                if val not in (None, ""):
                    enum_bad_note = ""
                    ok_e, canon_v, opts = normalize_enum_value("基本信息", col_key, val, enums)
                    if ok_e:
                        val = canon_v
                    else:
                        enum_bad_note = f"值「{val}」不在母版合法枚举内（候选：{', '.join(opts[:6])}）"
                        val = None
                    if dst_r > 4 and pinfo:
                        _apply_proto_style(cell, pinfo)
                    if val not in (None, ""):
                        cell.value = val
                    if audit:
                        _attach_audit_visuals(cell, val, pv, enum_invalid_note=enum_bad_note)

    # 4) 原位回填 L4:S15 三块纵向合并地形区与 CS4:CU15 发电机转供区
    _fill_basic_terrain_blocks(ws, sheet_data, n_rows, audit=audit)
    _fill_basic_generator_block(ws, sheet_data, audit=audit)
    return row_map


def _fill_basic_terrain_blocks(ws, sheet_data: dict, n_rows: int, *, audit: bool = False):
    """原位恢复《基本信息》纵向三块合并地形区（架线地形 / 运输地形 / 杆塔地形）。

    - 单工程或线路段行数 <= 4 时，原位写入母版固定区 L4:S7 / L8:S11 / L12:S15；
    - 合并总表多线路段行数 > 4（与 r8 运输地形同行重叠）时，自动将三块地形动态下移至线路段下方（起始行 4 + n_rows），消除同行重叠；
    - Q02/Q03：无论是否提取到地形，必须先清除母版自带的 20/50/30 示例比例，绝不残留假地形数据！
    """
    if ws.max_column < 19:
        return
    terrain_cols = [
        ("丘陵（%）", 13), ("泥沼（%）", 14), ("一般山地（%）", 15),
        ("河网（%）", 16), ("高山大岭（%）", 17), ("峻岭（%）", 18), ("沙漠（%）", 19),
    ]
    proto_styles = {c: copy.copy(ws.cell(4, c)._style) if ws.cell(4, c).has_style else None for c in range(12, 20)}
    terrain_start = 4 if int(n_rows or 0) <= 4 else (4 + int(n_rows))
    clear_end = max(15, terrain_start + 11)
    for rng in list(ws.merged_cells.ranges):
        if rng.min_col >= 12 and rng.max_col <= 19 and 4 <= rng.min_row <= clear_end:
            ws.unmerge_cells(str(rng))
    for r in range(4, clear_end + 1):
        for c in range(12, 20):
            cell = ws.cell(r, c)
            cell.value = None
            if proto_styles[c] is not None:
                cell._style = copy.copy(proto_styles[c])

    t_blocks = dict(((sheet_data or {}).get("meta") or {}).get("terrain_blocks") or {})
    rows = (sheet_data or {}).get("rows") or []
    if not t_blocks and rows:
        r0_out = rows[0].get("out") or {}
        row_terrain = {k: r0_out.get(k) for k, _ in terrain_cols if r0_out.get(k) not in (None, "")}
        if row_terrain:
            t_blocks = {"架线地形": row_terrain, "运输地形": row_terrain, "杆塔地形": row_terrain}

    for b_idx, b_name in enumerate(("架线地形", "运输地形", "杆塔地形")):
        r_top = terrain_start + b_idx * 4
        r_bot = r_top + 3
        b_vals = t_blocks.get(b_name) or {}
        c_lbl = ws.cell(r_top, 12, value=b_name)
        if audit and t_blocks:
            c_lbl.fill = _FILLS["rule"]
        ws.merge_cells(start_row=r_top, start_column=12, end_row=r_bot, end_column=12)
        for key, c_idx in terrain_cols:
            v = b_vals.get(key)
            c_val = ws.cell(r_top, c_idx, value=v if v not in (None, "", 0) else None)
            if audit and v not in (None, "", 0):
                r0_pv = ((rows[0].get("prov") or {}).get(key)) if rows else None
                st = cell_display_status(v, r0_pv) if r0_pv else ("extract" if b_name == "架线地形" else "rule")
                c_val.fill = _FILLS.get(st, _FILLS["rule"])
                if r0_pv:
                    ctext = _build_comment_text(v, r0_pv)
                    if ctext:
                        c_val.comment = Comment(ctext, "PowerCostingAI")
            ws.merge_cells(start_row=r_top, start_column=c_idx, end_row=r_bot, end_column=c_idx)


def _fill_basic_generator_block(ws, sheet_data: dict, *, audit: bool = False):
    """Q11：原位回填《基本信息》CS4:CU15 发电机转供独立区块（缺单价严格保持 None，严禁填 0！）。"""
    if ws.max_column < 99:
        return
    proto_style = {c: copy.copy(ws.cell(4, c)._style) if ws.cell(4, c).has_style else None for c in (97, 98, 99)}
    for rng in list(ws.merged_cells.ranges):
        if rng.min_col >= 97 and rng.max_col <= 99 and rng.min_row >= 4:
            ws.unmerge_cells(str(rng))
    max_clear = max(15, ws.max_row)
    for r in range(4, max_clear + 1):
        for c in (97, 98, 99):
            cell = ws.cell(r, c)
            cell.value = None
            if r <= 15 and proto_style[c] is not None:
                cell._style = copy.copy(proto_style[c])

    ws.cell(4, 97).value = "发电车（台班）"
    ws.cell(10, 97).value = "柴油发电机"
    ws.merge_cells("CS4:CS9")
    ws.merge_cells("CS10:CS15")

    b_meta = (sheet_data or {}).get("meta") or {}
    gen = b_meta.get("generator_transfer") or {}
    outage_fb = b_meta.get("outage_transfer") or {}
    v_items = list(gen.get("vehicle_items") or [])[:6]
    d_items = list(gen.get("diesel_items") or [])[:6]
    if not v_items and outage_fb.get("vehicle_shifts") not in (None, "", 0):
        v_items = [{"qty": outage_fb.get("vehicle_shifts"), "price_wan": outage_fb.get("vehicle_price")}]
    if not d_items and outage_fb.get("diesel_shifts") not in (None, "", 0):
        d_items = [{"qty": outage_fb.get("diesel_shifts"), "price_wan": outage_fb.get("diesel_price")}]
    provs = gen.get("prov") or {}

    if v_items:
        for i, it in enumerate(v_items):
            r = 4 + i
            c_qty = ws.cell(r, 98, value=it.get("qty"))
            # Q11 铁律：报告未列单价（price_wan is None）时必须留空 None，严禁填 0 导致转供电费归零！
            p_val = it.get("price_wan") if it.get("price_wan") not in (None, "") else None
            c_prc = ws.cell(r, 99, value=p_val)
            if audit:
                q_pv = it.get("prov_qty") or provs.get("vehicle_qty") or {}
                p_pv = it.get("prov_price") or provs.get("vehicle_price") or make_prov(
                    "extract", status="pending", machine_value=None, note="报告未给出发电车台班单价（万元），留空待人工补录",
                )
                c_qty.fill = _FILLS.get(cell_display_status(it.get("qty"), q_pv), _FILLS["pending"])
                c_prc.fill = _FILLS["extract" if p_val is not None and p_pv.get("status") == "confirmed" else "pending"]
                q_txt = _build_comment_text(it.get("qty"), q_pv)
                if q_txt:
                    c_qty.comment = Comment(q_txt, "PowerCostingAI")
                p_txt = _build_comment_text(p_val, p_pv)
                if p_txt:
                    c_prc.comment = Comment(p_txt, "PowerCostingAI")

    if d_items:
        for i, it in enumerate(d_items):
            r = 10 + i
            c_qty = ws.cell(r, 98, value=it.get("qty"))
            p_val = it.get("price_wan") if it.get("price_wan") not in (None, "") else None
            c_prc = ws.cell(r, 99, value=p_val)
            if audit:
                c_qty.fill = _FILLS["pending"]
                c_prc.fill = _FILLS["extract" if p_val is not None else "pending"]


def _fill_online_monitor_block(ws, sheet_data: dict, *, audit: bool = False):
    """Q12：独立行游标回填《杆塔明细表》BC:BF 在线监测装置区块。

    清册未单列 7 类安装组件明细（components 为空或 qty 为 None/pending）时，BE:BF 保持 None 留空，
    严禁将 =SUM($BD$4:$BD$N) 盲填 7 次导致系统联调等翻 26 倍！
    """
    if ws.max_column < 58:
        return
    proto_style = {c: copy.copy(ws.cell(4, c)._style) if ws.cell(4, c).has_style else None for c in range(55, 59)}
    for r in range(4, ws.max_row + 1):
        for c in range(55, 59):
            ws.cell(r, c).value = None

    mon = ((sheet_data or {}).get("meta") or {}).get("online_monitors") or {}
    devices = mon.get("devices") or []
    components = mon.get("components") or []
    if not devices:
        ws.cell(4, 56).value = 0
        ws.cell(4, 58).value = 0
        return

    for i, dev in enumerate(devices):
        r = 4 + i
        c_type = ws.cell(r, 55, value=dev.get("device_type"))
        c_qty = ws.cell(r, 56, value=dev.get("qty"))
        if proto_style[55] is not None:
            c_type._style = copy.copy(proto_style[55])
        if proto_style[56] is not None:
            c_qty._style = copy.copy(proto_style[56])
        if audit:
            pv_q = dev.get("prov_qty") or {}
            st_q = cell_display_status(dev.get("qty"), pv_q) if pv_q else "extract"
            c_type.fill = _FILLS.get(st_q, _FILLS["extract"])
            c_qty.fill = _FILLS.get(st_q, _FILLS["extract"])
            ctext = _build_comment_text(dev.get("qty"), pv_q)
            if ctext:
                c_qty.comment = Comment(ctext, "PowerCostingAI")

    # 仅当组件条目具备明确已核实数量（explicit / human_confirmed / 非汇总公式硬猜）时写入 BE:BF，否则留空防翻倍
    explicit_comps = [
        c for c in components
        if isinstance(c, dict)
        and c.get("qty") not in (None, "")
        and (
            c.get("explicit") is True
            or mon.get("human_confirmed") is True
            or (
                (c.get("prov") or {}).get("status") == "confirmed"
                and (c.get("prov") or {}).get("method") != "rollup"
            )
        )
    ]
    for i, comp in enumerate(explicit_comps):
        r = 4 + i
        c_comp = ws.cell(r, 57, value=comp.get("component_type"))
        c_cqty = ws.cell(r, 58, value=comp.get("qty"))
        if proto_style[57] is not None:
            c_comp._style = copy.copy(proto_style[57])
        if proto_style[58] is not None:
            c_cqty._style = copy.copy(proto_style[58])
        if audit:
            c_cqty.fill = _FILLS["manual" if mon.get("human_confirmed") else "extract"]
            ctext = _build_comment_text(comp.get("qty"), comp.get("prov") or {})
            if ctext:
                c_cqty.comment = Comment(ctext, "PowerCostingAI")


def _clear_fixed_struct_sheet(ws):
    for tr in range(3, 29):
        for col_idx in (4, 5, 6, 7):
            ws.cell(tr, col_idx).value = None


def _fill_fixed_struct_sheet(ws, schema: dict, rows: list, *, audit: bool = False):
    """原位填充《结构设备材料表》固定 26 行（R03–R28），绝不改动 C01–C03 固定项目名。"""
    _clear_fixed_struct_sheet(ws)
    by_spec = {}
    idx_by_id = {id(r): i for i, r in enumerate(rows)}
    row_map: dict[int, int] = {}
    for r in rows:
        out = r.get("out") or {}
        key = (str(out.get("材料名称") or "").strip(), str(out.get("规格") or "").strip())
        by_spec[key] = r
        if r.get("template_row"):
            by_spec[int(r["template_row"])] = r

    cur_cat = ""
    for tr in range(3, 29):
        c1 = ws.cell(tr, 1).value
        if c1:
            cur_cat = str(c1).strip()
        spec = str(ws.cell(tr, 2).value or "").strip()
        rec = by_spec.get(tr) or by_spec.get((cur_cat, spec))
        if not rec:
            continue
        if id(rec) in idx_by_id:
            row_map[idx_by_id[id(rec)]] = tr
        out_map = rec.get("out") or {}
        prov_map = rec.get("prov") or {}
        for col_key, col_idx in [
            ("数量（不含损耗）", 4),
            ("合同单价含税（元）", 5),
            ("合同单价不含税（元）", 6),
            ("供货方", 7),
        ]:
            val = out_map.get(col_key)
            pv = prov_map.get(col_key)
            cell = ws.cell(tr, col_idx)
            if val not in (None, ""):
                cell.value = val
            if audit and (val not in (None, "") or cell_display_status(val, pv) in ("pending", "ai_pending", "conflict")):
                _attach_audit_visuals(cell, val, pv)
    return row_map


def _format_evidence_summary(pv: dict) -> tuple[str, str, str, str]:
    evs = pv.get("evidences") or []
    if evs and isinstance(evs[0], dict):
        e0 = evs[0]
        f0 = str(e0.get("file") or "").replace("\\", "/")
        p0 = str(e0.get("page") or "")
        b0 = _format_bbox(e0.get("bbox"))
        all_summary = " | ".join(
            f"[{e.get('role', '出处')}] {str(e.get('file') or '').replace(chr(92), '/')} P{e.get('page') or ''} {_format_bbox(e.get('bbox'))}".strip()
            for e in evs[:5]
            if isinstance(e, dict)
        )
        return f0, p0, b0, all_summary
    f_fb = str(pv.get("source") or "").replace("\\", "/")
    p_fb = str(pv.get("page") or "")
    b_fb = _format_bbox(pv.get("bbox"))
    return f_fb, p_fb, b_fb, (f"{f_fb} P{p_fb} {b_fb}".strip() if f_fb else "")


def _append_audit_sheets(
    wb,
    store,
    checks,
    excel_row_maps: dict[str, dict[int, int]] | None = None,
    signoff_note: str = "",
):
    from datetime import datetime as _dt
    row_maps = excel_row_maps or {}
    clean_signoff = str(signoff_note or getattr(store, "signoff_note", "") or "").strip()
    # 1) 溯源总表（升级：输出续行展开后精确 Excel 行号 + 完整相对路径 + 页码 + bbox + 全证据链 + 独立区块）
    ws_p = wb.create_sheet("溯源总表")
    hdrs = [
        "工作表", "Excel行号", "关键标识", "字段", "现值", "机器原值",
        "状态", "方式", "推导算式", "主证据相对路径", "页码", "坐标BBox", "多源证据链摘要", "证据数量",
    ]
    ws_p.append(hdrs)
    for c in range(1, len(hdrs) + 1):
        cell = ws_p.cell(1, c)
        cell.fill = _HDR_FILL
        cell.font = _HDR_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for sname in SHEET_ORDER:
        sd = store.get_sheet(sname)
        rows = sd.get("rows") or []
        start_r = SHEET_SCHEMAS[sname]["data_start_row"]
        rmap = row_maps.get(sname) or {}
        for idx, r in enumerate(rows):
            excel_r = rmap.get(idx) or (start_r + idx)
            out = r.get("out") or {}
            prov = r.get("prov") or {}
            anchor = out.get("杆塔号") or out.get("基础型号") or out.get("材料名称") or out.get("线路段名称") or f"R{idx + 1}"
            for col_k, pv in prov.items():
                if not isinstance(pv, dict):
                    continue
                val = out.get(col_k)
                st_disp = cell_display_status(val, pv)
                if val in (None, "") and st_disp not in ("pending", "ai_pending", "conflict"):
                    continue
                if pv.get("method") == "constant" and not pv.get("revisions") and st_disp not in ("pending", "ai_pending", "conflict"):
                    continue
                evs = pv.get("evidences") or []
                f0, p0, b0, all_ev_txt = _format_evidence_summary(pv)
                ws_p.append([
                    sname, int(excel_r), str(anchor), col_k,
                    val, pv.get("machine_value"),
                    st_disp, pv.get("method", ""),
                    pv.get("formula_trace", ""), f0, p0, b0, all_ev_txt[:400], len(evs),
                ])

        # 独立 meta 区块溯源记录（发电机转供、在线监测）
        meta = sd.get("meta") or {}
        if sname == "基本信息" and isinstance(meta.get("generator_transfer"), dict):
            gen = meta["generator_transfer"]
            g_provs = gen.get("prov") or {}
            for i, it in enumerate((gen.get("vehicle_items") or [])[:6]):
                pv_q = it.get("prov_qty") or g_provs.get("vehicle_qty") or {}
                f0, p0, b0, all_ev_txt = _format_evidence_summary(pv_q)
                ws_p.append([
                    "基本信息", 4 + i, "发电车（台班）", f"发电机转供.数量({it.get('line') or i + 1})",
                    it.get("qty"), pv_q.get("machine_value", it.get("qty")),
                    cell_display_status(it.get("qty"), pv_q), pv_q.get("method", "extract"),
                    pv_q.get("formula_trace", ""), f0, p0, b0, all_ev_txt[:400], len(pv_q.get("evidences") or []),
                ])
        if sname == "杆塔明细表" and isinstance(meta.get("online_monitors"), dict):
            mon = meta["online_monitors"]
            for i, dev in enumerate(mon.get("devices") or []):
                pv_q = dev.get("prov_qty") or {}
                f0, p0, b0, all_ev_txt = _format_evidence_summary(pv_q)
                ws_p.append([
                    "杆塔明细表", 4 + i, str(dev.get("device_type") or ""), "在线监测装置.装置数量",
                    dev.get("qty"), pv_q.get("machine_value", dev.get("qty")),
                    cell_display_status(dev.get("qty"), pv_q), pv_q.get("method", "extract"),
                    pv_q.get("formula_trace", ""), f0, p0, b0, all_ev_txt[:400], len(pv_q.get("evidences") or []),
                ])

    # 2) 双源校验报告
    ws_c = wb.create_sheet("双源校验报告")
    chdrs = ["编号", "校验项目", "提取实得", "独立基准", "单位", "差值", "偏差率", "容差", "结论", "说明"]
    ws_c.append(chdrs)
    for c in range(1, len(chdrs) + 1):
        cell = ws_c.cell(1, c)
        cell.fill = _HDR_FILL
        cell.font = _HDR_FONT
    for i, chk in enumerate(checks or [], 1):
        ws_c.append([
            chk.get("code") or f"CHK-{i:02d}",
            chk.get("name", ""),
            chk.get("actual"),
            chk.get("expect"),
            chk.get("unit", ""),
            chk.get("diff"),
            f"{(chk.get('rate') or 0) * 100:.2f}%" if chk.get("rate") is not None else "—",
            f"{(chk.get('tolerance') or 0) * 100:.2f}%" if chk.get("tolerance_unit") != chk.get("unit") else f"{chk.get('tolerance')}{chk.get('unit', '')}",
            "通过" if chk.get("ok") else ("缺独立基准" if chk.get("kind") == "missing_baseline" else "超差/待核"),
            chk.get("note", ""),
        ])
    if clean_signoff:
        ws_c.append([
            "SIGNOFF",
            "复核说明/签发说明",
            "",
            "",
            "",
            "",
            "",
            "",
            "已签发",
            clean_signoff,
        ])
        s_row = ws_c.max_row
        for c in range(1, len(chdrs) + 1):
            sc = ws_c.cell(s_row, c)
            sc.fill = _FILLS["manual"]
            if c in (1, 2, 9):
                sc.font = Font(name="Microsoft YaHei", size=9, bold=True)

    # 2b) 多工程分卷导出时，若结构材料表存在混编未拆分项，写入参考分摊建议明细防止漏算
    unassigned_sugs = (
        ((store.get_sheet("结构设备材料表") or {}).get("meta") or {}).get("unassigned_struct_suggestions")
        or compute_unassigned_struct_suggestions(store)
    )
    if unassigned_sugs:
        for sug_idx, sug in enumerate(unassigned_sugs, 1):
            parts = "；".join(
                f"{p.get('project_name') or p.get('project_id')}: {p.get('suggested_qty'):g}{sug.get('unit') or ''} ({float(p.get('weight_ratio') or 0) * 100:.1f}%)"
                for p in (sug.get("suggestions") or [])
            )
            ws_c.append([
                f"SPLIT-S{sug_idx:02d}",
                f"未拆分结构材料分摊参考 · {sug.get('name', '')}/{sug.get('spec', '')}",
                sug.get("unassigned_qty"),
                sug.get("total_qty"),
                sug.get("unit", ""),
                None,
                "—",
                "—",
                "待分摊核填",
                f"{sug.get('basis_label') or '参考权重'}：{parts}",
            ])
            u_row = ws_c.max_row
            for c in range(1, len(chdrs) + 1):
                uc = ws_c.cell(u_row, c)
                uc.fill = _FILLS["pending"]

    # 3) 人工修订记录
    ws_r = wb.create_sheet("人工修订记录")
    rhdrs = ["工作表", "行号", "标识", "字段", "原值", "新值", "类型", "时间"]
    ws_r.append(rhdrs)
    for c in range(1, len(rhdrs) + 1):
        cell = ws_r.cell(1, c)
        cell.fill = _HDR_FILL
        cell.font = _HDR_FONT
    for rev in store.revisions or []:
        ws_r.append([
            rev.get("sheet", ""),
            rev.get("line_no", ""),
            rev.get("anchor", ""),
            rev.get("column", ""),
            rev.get("old"),
            rev.get("value"),
            rev.get("kind", ""),
            rev.get("time", ""),
        ])
    if clean_signoff:
        ws_r.append([
            "工作簿",
            "",
            "签发说明",
            "复核说明/签发说明",
            "",
            clean_signoff,
            "签发说明",
            _dt.now().strftime("%H:%M:%S"),
        ])


def export_single_workbook(
    store,
    checks,
    out_dir,
    *,
    audit_mode: bool = False,
    template_path=None,
    draft: bool = False,
    filename: str | None = None,
    include_aux_sheets: bool = True,
    signoff_note: str = "",
):
    """按需导出单份院标提资单（标准导入版或复核溯源版），保持 13-Sheet 母版骨架零破坏。"""
    tpl = Path(template_path) if template_path else DEFAULT_TEMPLATE_PATH
    if not tpl.is_file():
        raise FileNotFoundError(f"找不到正式提资单 Excel 模板：{tpl}")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = filename or ("tizi_draft.xlsx" if draft else ("tizi_audit.xlsx" if audit_mode else "tizi_standard.xlsx"))
    dst_path = out_dir / name
    if dst_path.resolve() == tpl.resolve() or (dst_path.exists() and dst_path.samefile(tpl)):
        raise ValueError("导出目标与原始提资模板相同，请另选输出文件")

    wb = _load_template_wb(tpl)
    missing = [name for name in SHEET_ORDER if name not in wb.sheetnames]
    if missing:
        wb.close()
        raise ValueError("线路模板缺少核心业务表 " + "、".join(missing))
    unit_dv_formula = _sync_material_unit_range(wb)
    enum_sets = _load_hidden_enum_sets(wb)
    excel_row_maps: dict[str, dict[int, int]] = {}

    for sname in SHEET_ORDER:
        if sname not in wb.sheetnames:
            continue
        ws = wb[sname]
        _sanitize_data_validations(ws, unit_dv_formula=unit_dv_formula)
        schema = SHEET_SCHEMAS[sname]

        # Q16：若用户选择“仅导出已定核心四表”，清空五张实验辅助表母版示例数据并留空，保留 Sheet 标签防导入报错
        if not include_aux_sheets and sname in AUX_SHEETS:
            if schema.get("fixed_rows"):
                _clear_fixed_struct_sheet(ws)
            else:
                _clear_sample_rows(ws, schema["data_start_row"], ws.max_column)
            continue

        sd = store.get_sheet(sname)
        rows = sd.get("rows") or []
        if not rows and sname != "基本信息":
            if schema.get("fixed_rows"):
                _clear_fixed_struct_sheet(ws)
            else:
                _clear_sample_rows(ws, schema["data_start_row"], ws.max_column)
            continue

        if sname == "基本信息":
            excel_row_maps[sname] = _fill_basic_sheet_inplace(ws, sd, audit=audit_mode, enum_sets=enum_sets) or {}
        elif schema.get("fixed_rows"):
            excel_row_maps[sname] = _fill_fixed_struct_sheet(ws, schema, rows, audit=audit_mode) or {}
        elif sname == "勘测信息一览表":
            excel_row_maps[sname] = _fill_survey_sheet(ws, schema, rows, audit=audit_mode, enum_sets=enum_sets) or {}
        else:
            write_rows = _expand_tower_crossing_continuations(rows) if sname == "杆塔明细表" else rows
            excel_row_maps[sname] = _fill_dynamic_sheet(ws, schema, write_rows, audit=audit_mode, enum_sets=enum_sets) or {}
            if sname == "杆塔明细表":
                _fill_online_monitor_block(ws, sd, audit=audit_mode)

    if audit_mode:
        _append_audit_sheets(wb, store, checks, excel_row_maps=excel_row_maps, signoff_note=signoff_note)
    if draft:
        cover = wb.create_sheet("草稿说明", 0)
        cover.append(["工作草稿 · 待复核"])
        cover.append(["本文件含阶段性数据。请通过人工审核生成用于交付的标准提资单。"])
        cover.column_dimensions["A"].width = 88
        wb.active = 0
    wb.save(str(dst_path))
    wb.close()
    return str(dst_path)


def _match_generator_item_to_project(item: dict, b_rows: list[dict], kv_set: set[str], total_kv_groups: int) -> bool:
    """Q01/Q11：判断发电机转供条目是否属于当前子工程分卷，严禁 220kV 发电车串入 110kV 分卷或跨卷翻倍。"""
    line_tag = str(item.get("line") or item.get("seg") or "").strip().upper()
    if "220" in line_tag and "220KV" not in {k.upper() for k in kv_set}:
        return False
    if "110" in line_tag and "110KV" not in {k.upper() for k in kv_set}:
        return False
    # 收集子工程涵盖的回路代号（A~F）与线路段关键词
    seg_texts = " ".join(
        f"{(r.get('out') or {}).get('单项工程名称') or ''} {(r.get('out') or {}).get('线路段名称') or ''} {r.get('seg_code') or ''}"
        for r in b_rows
    ).upper()
    item_codes = set(re.findall(r"[A-F](?=回|线|\b|、|,)", line_tag))
    if item_codes:
        # 检查子工程行自身的 codes / 文本标识
        row_codes = set()
        for r in b_rows:
            for c in (r.get("codes") or []):
                row_codes.add(str(c).upper())
            for pv in (r.get("prov") or {}).values():
                ft = str((pv or {}).get("formula_trace") or "")
                for m in re.findall(r"代号\s*([A-F](?:/[A-F])*)", ft):
                    row_codes.update(m.split("/"))
            if "主干" in seg_texts and "220KV" in seg_texts and not row_codes:
                row_codes.add("A")
            elif ("Π接" in seg_texts or "π接".upper() in seg_texts) and "220KV" in seg_texts and not row_codes:
                row_codes.update(("B", "C"))
        if row_codes:
            return bool(item_codes & row_codes)
    if line_tag:
        norm_tag = re.sub(r"[~～\-－—]+", "～", line_tag)
        norm_seg = re.sub(r"[~～\-－—]+", "～", seg_texts)
        clean_tag = re.sub(r"(?:(?:送出)?(?:线路)?工程|线路|回|侧)+$", "", norm_tag).strip()
        if clean_tag and clean_tag in norm_seg:
            return True
        # 兼容“起讫站名”匹配（如 "庄乔变～龙泉山变" vs "庄乔～龙泉山"）
        clean_no_kv = re.sub(r"\d+\s*KV", "", clean_tag).replace("变电站", "").replace("变", "").strip()
        seg_no_kv = re.sub(r"\d+\s*KV", "", norm_seg).replace("变电站", "").replace("变", "")
        if len(clean_no_kv) >= 4 and clean_no_kv in seg_no_kv:
            return True
        if any(k in line_tag for k in ("A", "B", "C", "D", "E", "F")) or len(clean_no_kv) >= 4:
            return False
    # 无明确线路归属时：绝不串入 110kV（停电转供报告仅属对应电压），若同电压仍有多个子卷则不盲目复制
    if "110KV" in {k.upper() for k in kv_set} and "220KV" not in {k.upper() for k in kv_set} and total_kv_groups > 1:
        return False
    return total_kv_groups == 1


def _norm_fdn_model_key(raw: str) -> tuple[str, str]:
    s = str(raw or "").strip().replace("（", "(").replace("）", ")").upper()
    return s, (s.split("(")[0].strip() if s else "")


def compute_unassigned_struct_suggestions(store: ProjectTiziStore) -> list[dict]:
    """多单项工程分卷导出防漏算闭环：识别《结构设备材料表》中存在混编未拆分余量（unassigned_qty > 0）的行，
    并按各单项工程杆塔总重 / 基础砼量（缺省按基数/等权）输出参考分摊建议清单。"""
    projects = store.get_projects_list()
    if len(projects) <= 1:
        return []
    struct_rows = (store.get_sheet("结构设备材料表") or {}).get("rows") or []
    if not struct_rows:
        return []

    ordered_pids = [str(p.get("project_id") or "").strip() for p in projects if p.get("project_id")]
    proj_names = {
        str(p.get("project_id") or "").strip(): str(p.get("project_name") or p.get("project_id") or "").strip()
        for p in projects
        if p.get("project_id")
    }
    if len(ordered_pids) <= 1:
        return []

    tower_wt_by_pid: dict[str, float] = {pid: 0.0 for pid in ordered_pids}
    tower_cnt_by_pid: dict[str, float] = {pid: 0.0 for pid in ordered_pids}
    for tr in (store.get_sheet("杆塔明细表") or {}).get("rows") or []:
        pid = str(tr.get("project_id") or "").strip()
        if pid not in tower_wt_by_pid:
            continue
        tout = tr.get("out") or {}
        tower_cnt_by_pid[pid] += float(tout.get("基数") or 1)
        wt = tout.get("杆塔.全重(t)")
        if isinstance(wt, (int, float)) and not isinstance(wt, bool) and float(wt) > 0:
            tower_wt_by_pid[pid] += float(wt)

    fdn_conc_by_pid: dict[str, float] = {pid: 0.0 for pid in ordered_pids}
    for fr in (store.get_sheet("基础明细表") or {}).get("rows") or []:
        pid = str(fr.get("project_id") or "").strip()
        if pid not in fdn_conc_by_pid:
            continue
        fout = fr.get("out") or {}
        c_val = fout.get("基础总砼量(参考m³)")
        if isinstance(c_val, (int, float)) and not isinstance(c_val, bool) and float(c_val) > 0:
            fdn_conc_by_pid[pid] += float(c_val)

    def _pick_weights(prefer_fdn: bool) -> tuple[str, str, dict[str, float]]:
        sum_tw = sum(tower_wt_by_pid.values())
        sum_fc = sum(fdn_conc_by_pid.values())
        sum_tc = sum(tower_cnt_by_pid.values())
        if prefer_fdn:
            if sum_fc > 0:
                return "foundation_concrete", "按各单项工程基础砼量权重", {p: fdn_conc_by_pid[p] / sum_fc for p in ordered_pids}
            if sum_tw > 0:
                return "tower_weight", "按各单项工程杆塔总重权重", {p: tower_wt_by_pid[p] / sum_tw for p in ordered_pids}
        else:
            if sum_tw > 0:
                return "tower_weight", "按各单项工程杆塔总重权重", {p: tower_wt_by_pid[p] / sum_tw for p in ordered_pids}
            if sum_fc > 0:
                return "foundation_concrete", "按各单项工程基础砼量权重", {p: fdn_conc_by_pid[p] / sum_fc for p in ordered_pids}
        if sum_tc > 0:
            return "tower_count", "按各单项工程杆塔基数权重", {p: tower_cnt_by_pid[p] / sum_tc for p in ordered_pids}
        eq = 1.0 / len(ordered_pids)
        return "equal", "按各单项工程等权参考", {p: eq for p in ordered_pids}

    suggestions: list[dict] = []
    for sr in struct_rows:
        so = sr.get("out") or {}
        total_q = so.get("数量（不含损耗）")
        if not isinstance(total_q, (int, float)) or isinstance(total_q, bool) or float(total_q) <= 0:
            continue
        total_qf = float(total_q)
        by_proj = sr.get("by_project") if isinstance(sr.get("by_project"), dict) else {}
        explicit_unassigned = sr.get("unassigned_qty")
        if isinstance(explicit_unassigned, (int, float)) and not isinstance(explicit_unassigned, bool):
            unassigned = max(0.0, float(explicit_unassigned))
        elif by_proj:
            assigned_sum = sum(
                float(v.get("qty"))
                for v in by_proj.values()
                if isinstance(v, dict) and isinstance(v.get("qty"), (int, float)) and not isinstance(v.get("qty"), bool)
            )
            unassigned = max(0.0, round(total_qf - assigned_sum, 4))
        else:
            unassigned = total_qf
        if unassigned <= 1e-6:
            continue

        tr_no = int(sr.get("template_row") or 0)
        name = str(so.get("材料名称") or "").strip()
        spec = str(so.get("规格") or "").strip()
        unit = str(so.get("单位") or "").strip()
        prefer_fdn = (
            tr_no in (7, 8, 9, 11, 12, 13, 14, 15, 16, 17, 18)
            or any(k in name for k in ("钢筋", "混凝土", "排水沟", "护坡", "挡土墙", "防撞"))
        )
        basis, basis_label, ratios = _pick_weights(prefer_fdn)
        allocs = []
        for pid in ordered_pids:
            ratio = float(ratios.get(pid, 0.0))
            allocs.append({
                "project_id": pid,
                "project_name": proj_names.get(pid, pid),
                "weight_ratio": round(ratio, 4),
                "suggested_qty": round(unassigned * ratio, 3),
            })
        suggestions.append({
            "row_id": str(sr.get("row_id") or (f"R{tr_no:02d}" if tr_no else "")),
            "template_row": tr_no,
            "name": name,
            "spec": spec,
            "unit": unit,
            "total_qty": round(total_qf, 4),
            "unassigned_qty": round(unassigned, 4),
            "basis": basis,
            "basis_label": basis_label,
            "suggestions": allocs,
        })
    return suggestions


def _build_split_sub_store(
    store: ProjectTiziStore,
    b_rows: list[dict],
    *,
    total_splits: int,
    same_kv_count: int = 1,
) -> ProjectTiziStore:
    """构造无跨卷污染的独立子工作簿（Q01/Q11/Q12）。"""
    basic_sd = store.get_sheet("基本信息") or {}
    seg_set = {str((r.get("out") or {}).get("线路段名称") or "") for r in b_rows}
    seg_set.discard("")
    kv_set = {str((r.get("out") or {}).get("电压等级") or "").strip() for r in b_rows}
    kv_set.discard("")

    sub = ProjectTiziStore()
    sub_b_meta = copy.deepcopy(basic_sd.get("meta") or {})
    # 重算子卷独立亘长，不沿用全工程合册总长
    sub_lens = [
        float((r.get("out") or {}).get("线路亘长（km）"))
        for r in b_rows
        if isinstance((r.get("out") or {}).get("线路亘长（km）"), (int, float))
    ]
    if sub_lens and total_splits > 1:
        sub_b_meta["independent_total_length"] = {
            "value": round(sum(sub_lens), 3),
            "source": "子工程分段亘长小计",
        }
    # Q01 + P0#2：子卷严禁继承全工程加权 terrain_blocks；优先直接继承本单项工程独立维护的
    # meta["projects"][pid]["terrain_blocks"]（保留人工分别编辑的架线/运输/杆塔地形！），无则按 b_rows 重算
    b_pids = {str(r.get("project_id") or "").strip() for r in b_rows if r.get("project_id")}
    orig_projects = (basic_sd.get("meta") or {}).get("projects")
    orig_projects = orig_projects if isinstance(orig_projects, dict) else {}
    sole_pid = next(iter(b_pids)) if len(b_pids) == 1 else ""
    sole_proj_ent = orig_projects.get(sole_pid) if (sole_pid and isinstance(orig_projects.get(sole_pid), dict)) else None

    if sole_proj_ent is not None:
        scoped_proj = copy.deepcopy(sole_proj_ent)
        scoped_proj["row_indices"] = list(range(len(b_rows)))
        scoped_proj["segment_count"] = len(b_rows)
        if sub_lens:
            scoped_proj["total_length_km"] = round(sum(sub_lens), 3)
        sub_b_meta["projects"] = {sole_pid: scoped_proj}
    elif total_splits > 1:
        sub_b_meta.pop("projects", None)

    if total_splits > 1:
        sub_b_meta.pop("terrain_blocks", None)
        inherited_tb = None
        if isinstance(sole_proj_ent, dict) and isinstance(sole_proj_ent.get("terrain_blocks"), dict):
            p_tb = sole_proj_ent["terrain_blocks"]
            has_any_proj_t = any(
                isinstance(p_tb.get(t_type), dict)
                and any(isinstance(p_tb[t_type].get(tk), (int, float)) for tk in TERRAIN_COLS)
                for t_type in TERRAIN_TYPES
            )
            if has_any_proj_t:
                inherited_tb = copy.deepcopy(p_tb)
        if inherited_tb is not None:
            sub_b_meta["terrain_blocks"] = inherited_tb
        else:
            t_rows_with_vals = [
                (
                    float((r.get("out") or {}).get("线路亘长（km）"))
                    if isinstance((r.get("out") or {}).get("线路亘长（km）"), (int, float))
                    and float((r.get("out") or {}).get("线路亘长（km）")) > 0
                    else 1.0,
                    r.get("out") or {},
                )
                for r in b_rows
                if any(isinstance((r.get("out") or {}).get(k), (int, float)) for k in TERRAIN_COLS)
            ]
            if t_rows_with_vals:
                w_sum = sum(w for w, _ in t_rows_with_vals)
                sub_t = {}
                for k in TERRAIN_COLS:
                    acc = sum(w * float(ro[k]) for w, ro in t_rows_with_vals if isinstance(ro.get(k), (int, float)))
                    if acc > 0:
                        sub_t[k] = round(acc / w_sum, 1)
                if sub_t:
                    sub_b_meta["terrain_blocks"] = {
                        "架线地形": dict(sub_t),
                        "运输地形": dict(sub_t),
                        "杆塔地形": dict(sub_t),
                    }

    # 优先直接继承本单项工程独立维护的 meta["projects"][pid]["generator_transfer"]（绝不丢弃人工编辑或跨卷复制）
    if total_splits > 1:
        def _has_gen_entries(g_dict) -> bool:
            if not isinstance(g_dict, dict):
                return False
            return bool(g_dict.get("_edited")) or any(
                isinstance(it, dict) and (it.get("qty") not in (None, "") or it.get("price_wan") not in (None, ""))
                for it in (*(g_dict.get("vehicle_items") or []), *(g_dict.get("diesel_items") or []))
            )

        proj_gen = sole_proj_ent.get("generator_transfer") if isinstance(sole_proj_ent, dict) else None
        any_orig_proj_has_gen = any(
            isinstance(pe, dict) and _has_gen_entries(pe.get("generator_transfer"))
            for pe in orig_projects.values()
        )
        if isinstance(proj_gen, dict) and (_has_gen_entries(proj_gen) or any_orig_proj_has_gen):
            sub_b_meta["generator_transfer"] = copy.deepcopy(proj_gen)
        elif isinstance(sub_b_meta.get("generator_transfer"), dict):
            gen = sub_b_meta["generator_transfer"]
            v_filtered = [
                copy.deepcopy(it) for it in (gen.get("vehicle_items") or [])
                if _match_generator_item_to_project(it, b_rows, kv_set, same_kv_count)
            ]
            d_filtered = [
                copy.deepcopy(it) for it in (gen.get("diesel_items") or [])
                if _match_generator_item_to_project(it, b_rows, kv_set, same_kv_count)
            ]
            gen["vehicle_items"] = v_filtered
            gen["diesel_items"] = d_filtered
            gen["vehicle_total_qty"] = sum(it.get("qty") or 0 for it in v_filtered)
    sub.set_sheet("基本信息", copy.deepcopy(b_rows), meta=sub_b_meta)

    t_sd = store.get_sheet("杆塔明细表") or {}
    t_rows = [copy.deepcopy(r) for r in (t_sd.get("rows") or []) if (r.get("out") or {}).get("线路段名称") in seg_set]
    tower_ids = {str((r.get("out") or {}).get("杆塔号") or "") for r in t_rows}
    tower_ids.discard("")
    sub_t_meta = copy.deepcopy(t_sd.get("meta") or {})
    sub_t_meta.pop("online_monitors", None)
    b_pids = {str(r.get("project_id") or "").strip() for r in b_rows if r.get("project_id")}
    mon_by_proj = sub_t_meta.get("online_monitors_by_project") if isinstance(sub_t_meta.get("online_monitors_by_project"), dict) else {}
    sub_mon_from_proj = None
    if len(b_pids) == 1:
        sole_pid = next(iter(b_pids))
        if isinstance(mon_by_proj.get(sole_pid), dict):
            sub_mon_from_proj = copy.deepcopy(mon_by_proj[sole_pid])
            sub_t_meta["online_monitors"] = sub_mon_from_proj
            sub_t_meta["online_monitors_by_project"] = {sole_pid: copy.deepcopy(sub_mon_from_proj)}
    sub.set_sheet("杆塔明细表", t_rows, meta=sub_t_meta)

    f_sd = store.get_sheet("基础明细表") or {}
    f_rows = [
        copy.deepcopy(r) for r in (f_sd.get("rows") or [])
        if (r.get("out") or {}).get("线路段名称") in seg_set or str((r.get("out") or {}).get("杆塔号") or "") in tower_ids
    ]
    used_exact: set[str] = set()
    used_base: set[str] = set()
    used_variants_by_base: dict[str, set[str]] = {}
    for r in f_rows:
        ro = r.get("out") or {}
        for lg in "ABCD":
            m_norm, m_base = _norm_fdn_model_key(ro.get(f"基础型号.{lg}腿"))
            if m_norm:
                used_exact.add(m_norm)
            if m_base:
                used_base.add(m_base)
                if m_norm:
                    used_variants_by_base.setdefault(m_base, set()).add(m_norm)
    sub.set_sheet("基础明细表", f_rows, meta=copy.deepcopy(f_sd.get("meta") or {}))

    # 基础库分卷过滤：严格执行「精确括号变体优先 + base_model 回退」，并检测跨工程共用型号混凝土标号冲突
    lib_sd = store.get_sheet("基础库") or {}
    orig_lib_rows = lib_sd.get("rows") or []
    available_exact_lib = {
        _norm_fdn_model_key((r.get("out") or {}).get("基础型号"))[0]
        for r in orig_lib_rows
        if (r.get("out") or {}).get("基础型号")
    }
    lib_rows = []
    grade_conflicts: list[dict] = []
    for r in orig_lib_rows:
        m_norm, m_base = _norm_fdn_model_key((r.get("out") or {}).get("基础型号"))
        if not m_norm:
            continue
        keep = False
        if m_norm in used_exact:
            keep = True
        elif m_norm == m_base and m_base in used_base:
            variants_needed = used_variants_by_base.get(m_base) or {m_base}
            if any(v not in available_exact_lib for v in variants_needed):
                keep = True
        if not keep:
            continue
        r_copy = copy.deepcopy(r)
        r_pids = list(r_copy.get("project_ids") or [])
        g_by_p = r_copy.get("grade_by_project") if isinstance(r_copy.get("grade_by_project"), dict) else {}
        distinct_grades = {str(v).strip().upper() for v in g_by_p.values() if v not in (None, "")}
        pv_grade = (r_copy.get("prov") or {}).get("混凝土标号") or {}
        if (len(r_pids) > 1 and len(distinct_grades) > 1) or pv_grade.get("status") == "conflict":
            g_note = f"跨工程共用型号 {m_norm} 存在混凝土标号差异（{'/'.join(sorted(distinct_grades)) or '多工程冲突'}），分卷请人工核验"
            r_copy.setdefault("prov", {})["混凝土标号"] = {
                **pv_grade,
                "status": "conflict",
                "note": pv_grade.get("note") or g_note,
            }
            grade_conflicts.append({"model": m_norm, "grades": sorted(distinct_grades), "note": g_note})
        lib_rows.append(r_copy)
    sub_lib_meta = copy.deepcopy(lib_sd.get("meta") or {})
    if grade_conflicts:
        sub_lib_meta["grade_conflict_warnings"] = grade_conflicts
    sub.set_sheet("基础库", lib_rows, meta=sub_lib_meta)

    for seg_sheet in ("串型汇总表", "电气设备材料表", "光缆设备材料表"):
        ssd = store.get_sheet(seg_sheet) or {}
        srows = [
            copy.deepcopy(r) for r in (ssd.get("rows") or [])
            if (r.get("out") or {}).get("线路段名称") in seg_set
            or (sole_pid and str(r.get("project_id") or "").strip() == sole_pid)
        ]
        sub.set_sheet(seg_sheet, srows, meta=copy.deepcopy(ssd.get("meta") or {}))

    # Q12：优先保留按单项工程拆分/人工编辑后的 online_monitors_by_project，否则基于当前子卷《电气设备材料表》重聚合
    if sub_mon_from_proj is None:
        sub_elec_rows = (sub.get_sheet("电气设备材料表") or {}).get("rows") or []
        if sub_elec_rows:
            try:
                from .relation.tower_relations import apply_online_monitor_relation
                apply_online_monitor_relation(sub, sub_elec_rows)
            except Exception:  # noqa: BLE001
                pass

    surv_sd = store.get_sheet("勘测信息一览表") or {}
    surv_rows = [
        copy.deepcopy(r) for r in (surv_sd.get("rows") or [])
        if str((r.get("out") or {}).get("杆塔号") or "") in tower_ids
        or (sole_pid and str(r.get("project_id") or "").strip() == sole_pid and not tower_ids)
    ]
    sub.set_sheet("勘测信息一览表", surv_rows, meta=copy.deepcopy(surv_sd.get("meta") or {}))

    # Q01 + 20261208 升级：《结构设备材料表》在多工程分卷时：
    # - 若 row["by_project"][sole_pid] 精确拆分且 unassigned_qty == 0，直接写入该单项工程精确数量；
    # - 若存在混编未拆分项（unassigned_qty > 0 或无 by_project），置 None + pending 防翻倍，并附带权重分摊建议！
    struct_sd = store.get_sheet("结构设备材料表") or {}
    struct_rows_copy = copy.deepcopy(struct_sd.get("rows") or [])
    if total_splits > 1:
        sole_pname = str(
            (sole_proj_ent or {}).get("project_name")
            or (b_rows[0].get("out") or {}).get("单项工程名称")
            or ""
        ).strip() if b_rows else ""
        all_sugs = compute_unassigned_struct_suggestions(store)
        sug_by_tr = {int(s["template_row"]): s for s in all_sugs if s.get("template_row")}
        sug_by_ns = {(s["name"], s["spec"]): s for s in all_sugs}
        sub_struct_meta: dict = {}
        sub_unassigned_sugs: list[dict] = []

        for sr in struct_rows_copy:
            so = sr.setdefault("out", {})
            sp = sr.setdefault("prov", {})
            orig_q = so.get("数量（不含损耗）")
            if orig_q in (None, ""):
                continue
            by_proj = sr.get("by_project") if isinstance(sr.get("by_project"), dict) else {}
            explicit_un = sr.get("unassigned_qty")
            if isinstance(explicit_un, (int, float)) and not isinstance(explicit_un, bool):
                unassigned_q = max(0.0, float(explicit_un))
            elif by_proj:
                assigned_sum = sum(
                    float(v.get("qty"))
                    for v in by_proj.values()
                    if isinstance(v, dict) and isinstance(v.get("qty"), (int, float)) and not isinstance(v.get("qty"), bool)
                )
                unassigned_q = max(0.0, round(float(orig_q) - assigned_sum, 4)) if isinstance(orig_q, (int, float)) else 0.0
            else:
                unassigned_q = float(orig_q) if isinstance(orig_q, (int, float)) else 1.0

            proj_ent = None
            if sole_pid and sole_pid in by_proj and isinstance(by_proj[sole_pid], dict):
                proj_ent = by_proj[sole_pid]
            elif sole_pname:
                for bk, bv in by_proj.items():
                    if isinstance(bv, dict) and (str(bk).strip() == sole_pname or str(bv.get("project_name") or "").strip() == sole_pname):
                        proj_ent = bv
                        break

            if by_proj and unassigned_q <= 1e-6:
                if proj_ent is not None and proj_ent.get("qty") not in (None, ""):
                    pq = proj_ent["qty"]
                    so["数量（不含损耗）"] = pq
                    if proj_ent.get("supplier") in ("甲供", "乙供"):
                        so["供货方"] = proj_ent["supplier"]
                    prev_pv = sp.get("数量（不含损耗）") or {}
                    ent_st = proj_ent.get("status")
                    eff_st = (
                        ent_st if ent_st in ("pending", "conflict")
                        else (prev_pv.get("status") if prev_pv.get("status") in ("pending", "conflict") else "confirmed")
                    )
                    sp["数量（不含损耗）"] = {
                        **prev_pv,
                        "method": prev_pv.get("method") or "extract",
                        "status": eff_st,
                        "machine_value": pq,
                        "formula_trace": proj_ent.get("formula_trace") or proj_ent.get("trace") or f"单项工程 {sole_pname or sole_pid} 清册精确拆分量",
                        "evidences": proj_ent.get("evidences") or prev_pv.get("evidences") or [],
                        "note": (
                            f"按单项工程「{sole_pname or sole_pid}」权重拆分落位（全工程汇总 {orig_q}，待核对签认）"
                            if eff_st == "pending"
                            else f"按单项工程「{sole_pname or sole_pid}」精确分卷（全工程汇总 {orig_q}）"
                        ),
                    }
                else:
                    so["数量（不含损耗）"] = None
                    sp["数量（不含损耗）"] = make_prov(
                        "derive",
                        conf=0.95,
                        status="confirmed",
                        machine_value=None,
                        note=f"本单项工程清册无此项工程量（全工程汇总 {orig_q} 已全额归属其余工程）",
                    )
            else:
                so["数量（不含损耗）"] = None
                tr_no = int(sr.get("template_row") or 0)
                sug = sug_by_tr.get(tr_no) or sug_by_ns.get((str(so.get("材料名称") or "").strip(), str(so.get("规格") or "").strip()))
                sug_hint = ""
                if sug:
                    sub_unassigned_sugs.append(sug)
                    my_sug = next(
                        (x for x in (sug.get("suggestions") or []) if x.get("project_id") == sole_pid),
                        None,
                    )
                    if my_sug:
                        sug_hint = (
                            f"；建议分摊参考（{sug.get('basis_label', '参考权重')}）："
                            f"{my_sug['suggested_qty']:g} {sug.get('unit') or ''}（权重 {float(my_sug['weight_ratio']) * 100:.1f}%）"
                        )
                sp["数量（不含损耗）"] = make_prov(
                    "extract",
                    conf=0.0,
                    status="pending",
                    machine_value=None,
                    note=f"合册全工程汇总量（{orig_q}）含未拆分混编余量（{unassigned_q:g}），分卷留空待核填，严禁多卷重复计列{sug_hint}",
                )

        _tr_vals: dict[int, float] = {}
        for sr in struct_rows_copy:
            tr_no = int(sr.get("template_row") or 0)
            q = (sr.get("out") or {}).get("数量（不含损耗）")
            if tr_no and isinstance(q, (int, float)) and not isinstance(q, bool):
                _tr_vals[tr_no] = float(q)
        if 3 in _tr_vals or 4 in _tr_vals:
            sub_struct_meta["angle_tower_t"] = round(_tr_vals.get(3, 0.0) + _tr_vals.get(4, 0.0), 3)
        if 5 in _tr_vals or 6 in _tr_vals:
            sub_struct_meta["steel_pole_t"] = round(_tr_vals.get(5, 0.0) + _tr_vals.get(6, 0.0), 3)
        if 7 in _tr_vals:
            sub_struct_meta["guard_plate_t"] = round(_tr_vals[7], 3)
        if 8 in _tr_vals:
            sub_struct_meta["rebar_body_t"] = round(_tr_vals[8], 3)
        if 9 in _tr_vals:
            sub_struct_meta["rebar_wall_t"] = round(_tr_vals[9], 3)
        if 10 in _tr_vals:
            sub_struct_meta["anchor_bolt_t"] = round(_tr_vals[10], 3)
        if 11 in _tr_vals:
            sub_struct_meta["concrete_body_m3"] = round(_tr_vals[11], 3)
        if 12 in _tr_vals:
            sub_struct_meta["concrete_wall_m3"] = round(_tr_vals[12], 3)
        if sub_unassigned_sugs:
            sub_struct_meta["unassigned_struct_suggestions"] = sub_unassigned_sugs
        sub.set_sheet("结构设备材料表", struct_rows_copy, meta=sub_struct_meta)
    else:
        sub.set_sheet("结构设备材料表", struct_rows_copy, meta=copy.deepcopy(struct_sd.get("meta") or {}))
    return sub


def split_store_by_voltage(store: ProjectTiziStore) -> dict[str, ProjectTiziStore]:
    """按电压等级拆分独立子工作簿（带跨卷污染隔离防护）。"""
    basic_sd = store.get_sheet("基本信息") or {}
    basic_rows = basic_sd.get("rows") or []
    by_kv: dict[str, list[dict]] = {}
    for r in basic_rows:
        kv = str((r.get("out") or {}).get("电压等级") or "").strip()
        if kv:
            by_kv.setdefault(kv, []).append(r)
    if len(by_kv) <= 1:
        return {}
    return {
        kv: _build_split_sub_store(store, rows, total_splits=len(by_kv), same_kv_count=1)
        for kv, rows in by_kv.items()
    }


def _infer_project_group_key(row: dict, idx: int, uniform_proj_name: bool) -> str:
    """无 project_id 时的通用单项工程分组键兜底（不含任何工程专属硬编码站名）。"""
    out = row.get("out") or {}
    kv = str(out.get("电压等级") or "").strip()
    raw_proj = str(row.get("sub_project") or out.get("单项工程名称") or "").strip()
    seg_name = str(out.get("线路段名称") or "").strip()
    # 仅剥离通用多冰区后缀（如 (10mm冰区) / -15mm冰区 / ·20mm冰区），使同一单项工程多冰区子段合并
    _ice_suffix_rx = r"([（(]\s*\d+\s*mm[^）)]*[）)]|[-·]\s*\d+\s*mm(?:冰区)?)$"
    clean_proj = re.sub(_ice_suffix_rx, "", raw_proj, flags=re.IGNORECASE).strip()
    clean_seg = re.sub(_ice_suffix_rx, "", seg_name, flags=re.IGNORECASE).strip()
    if clean_proj and not uniform_proj_name:
        return f"{kv}_{clean_proj}" if kv and kv not in clean_proj else clean_proj
    if clean_seg:
        return f"{kv}_{clean_seg}" if kv and kv not in clean_seg else clean_seg
    return kv or f"工程{idx + 1}"


def split_store_by_project(store: ProjectTiziStore) -> dict[str, ProjectTiziStore]:
    """Q01 + P2#7：优先严格按 row['project_id'] 分组拆分“一线一表”子工作簿（无 project_id 时回退通用名称聚合）。"""
    basic_sd = store.get_sheet("基本信息") or {}
    basic_rows = basic_sd.get("rows") or []
    if len(basic_rows) <= 1:
        return {}
    projects_meta = (basic_sd.get("meta") or {}).get("projects")
    projects_meta = projects_meta if isinstance(projects_meta, dict) else {}

    proj_names = {
        str((r.get("out") or {}).get("单项工程名称") or "").strip()
        for r in basic_rows
        if (r.get("out") or {}).get("单项工程名称")
    }
    uniform_proj = len(proj_names) <= 1

    grouped_raw: dict[str, list[dict]] = {}
    grouped_is_pid: dict[str, bool] = {}
    for idx, r in enumerate(basic_rows):
        pid = str(r.get("project_id") or "").strip()
        if pid:
            raw_key = f"__pid__:{pid}"
            grouped_raw.setdefault(raw_key, []).append(r)
            grouped_is_pid[raw_key] = True
        else:
            gkey = _infer_project_group_key(r, idx, uniform_proj)
            grouped_raw.setdefault(gkey, []).append(r)
            grouped_is_pid.setdefault(gkey, False)
    if len(grouped_raw) <= 1:
        return {}

    # 生成人类可读且严格唯一的分卷键（保证不同 project_id 即使同名也不互相覆盖）
    grouped: dict[str, list[dict]] = {}
    for raw_key, rows in grouped_raw.items():
        if grouped_is_pid.get(raw_key):
            pid = raw_key[len("__pid__:"):]
            p_ent = projects_meta.get(pid) if isinstance(projects_meta.get(pid), dict) else {}
            pname = str(
                (p_ent or {}).get("project_name")
                or (rows[0].get("out") or {}).get("单项工程名称")
                or ""
            ).strip()
            kv = str(
                (p_ent or {}).get("voltage_kv")
                or (rows[0].get("out") or {}).get("电压等级")
                or ""
            ).strip()
            label = f"{kv}_{pname}" if (kv and pname and kv not in pname) else (pname or kv or pid)
            if label in grouped:
                label = f"{label}_{pid}"
        else:
            label = raw_key
        grouped[label] = rows

    kv_counts: dict[str, int] = {}
    for rows in grouped.values():
        kv0 = str((rows[0].get("out") or {}).get("电压等级") or "").strip()
        kv_counts[kv0] = kv_counts.get(kv0, 0) + 1
    out_stores: dict[str, ProjectTiziStore] = {}
    for gkey, rows in grouped.items():
        kv0 = str((rows[0].get("out") or {}).get("电压等级") or "").strip()
        out_stores[gkey] = _build_split_sub_store(
            store, rows, total_splits=len(grouped), same_kv_count=kv_counts.get(kv0, 1),
        )
    return out_stores


def _safe_split_filename(index: int, label: str) -> str:
    kv_m = re.search(r"(\d+kV)", label, re.IGNORECASE)
    kv_tag = kv_m.group(1) if kv_m else ""
    clean = re.sub(r"[^\w\u4e00-\u9fff]+", "", label)[:18]
    if kv_tag and kv_tag.lower() not in clean.lower():
        clean = f"{kv_tag}_{clean}" if clean else kv_tag
    return f"tizi_standard_P{index}_{clean or f'工程{index}'}.xlsx"


def export_project_split_workbooks(
    store: ProjectTiziStore,
    checks,
    out_dir,
    template_path=None,
    *,
    include_aux_sheets: bool = True,
) -> list[str]:
    """按独立单项工程“一线一表”并行导出各单项工程标准导入版（tizi_standard_P1_*.xlsx）。"""
    splits = split_store_by_project(store)
    if not splits:
        return []
    # 预热模板字节与枚举缓存，确保多线程并发导出无竞态且免重复磁盘 IO
    tpl = Path(template_path) if template_path else DEFAULT_TEMPLATE_PATH
    if tpl.is_file():
        get_cached_template_enums(tpl)

    items = list(enumerate(splits.items(), 1))

    def _export_one(item):
        idx, (proj_key, sub_store) = item
        return export_single_workbook(
            sub_store,
            checks,
            out_dir,
            audit_mode=False,
            template_path=template_path,
            filename=_safe_split_filename(idx, proj_key),
            include_aux_sheets=include_aux_sheets,
        )

    max_workers = min(4, max(1, len(items)))
    if max_workers <= 1:
        return [_export_one(items[0])]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        return list(pool.map(_export_one, items))


def export_voltage_split_workbooks(
    store: ProjectTiziStore,
    checks,
    out_dir,
    template_path=None,
    *,
    include_aux_sheets: bool = True,
) -> list[str]:
    """按电压等级导出独立标准导入版（tizi_standard_<kV>.xlsx）。"""
    splits = split_store_by_voltage(store)
    paths: list[str] = []
    for kv, sub_store in splits.items():
        safe_kv = re.sub(r"[^A-Za-z0-9]+", "", kv)
        p = export_single_workbook(
            sub_store,
            checks,
            out_dir,
            audit_mode=False,
            template_path=template_path,
            filename=f"tizi_standard_{safe_kv}.xlsx",
            include_aux_sheets=include_aux_sheets,
        )
        paths.append(p)
    return paths


def export_workbook_pair(
    store,
    checks,
    out_dir,
    template_path=None,
    *,
    include_voltage_splits: bool = False,
    split_by_project: bool = False,
    include_aux_sheets: bool = True,
    signoff_note: str = "",
):
    """生成双轨院标提资单：tizi_standard.xlsx + tizi_audit.xlsx，可选按独立单项工程或电压等级附带分卷。"""
    unassigned_suggestions = compute_unassigned_struct_suggestions(store) if (split_by_project or include_voltage_splits) else []
    if unassigned_suggestions:
        struct_sd = store.get_sheet("结构设备材料表")
        if isinstance(struct_sd, dict):
            struct_sd.setdefault("meta", {})["unassigned_struct_suggestions"] = unassigned_suggestions
        _LOG.info(
            "分卷导出提示：《结构设备材料表》存在 %d 项混编未拆分材料，已生成按权重参考分摊建议清单：%s",
            len(unassigned_suggestions),
            ", ".join(f"{s['name']}/{s['spec']}({s['unassigned_qty']}{s['unit']})" for s in unassigned_suggestions[:6]),
        )
    std_path = export_single_workbook(
        store, checks, out_dir, audit_mode=False, template_path=template_path, include_aux_sheets=include_aux_sheets,
    )
    audit_path = export_single_workbook(
        store, checks, out_dir, audit_mode=True, template_path=template_path,
        include_aux_sheets=include_aux_sheets, signoff_note=signoff_note,
    )
    split_paths: list[str] = []
    if split_by_project:
        split_paths.extend(
            export_project_split_workbooks(store, checks, out_dir, template_path=template_path, include_aux_sheets=include_aux_sheets)
        )
    if include_voltage_splits:
        for vp in export_voltage_split_workbooks(store, checks, out_dir, template_path=template_path, include_aux_sheets=include_aux_sheets):
            if vp not in split_paths:
                split_paths.append(vp)
    return {
        "standard": std_path,
        "audit": audit_path,
        "splits": split_paths,
        "names": [Path(std_path).name, Path(audit_path).name, *(Path(p).name for p in split_paths)],
        "unassigned_struct_suggestions": unassigned_suggestions,
        "split_meta": {
            "split_count": len(split_paths),
            "unassigned_struct_suggestions": unassigned_suggestions,
        },
    }
