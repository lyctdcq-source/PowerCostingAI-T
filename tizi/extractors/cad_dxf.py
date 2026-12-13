# -*- coding: utf-8 -*-
"""Tier 0 原生 CAD DXF 矢量解析与散碎线段网格重建提取器（MIT `ezdxf` 优先 + 纯 Python ASCII DXF 高鲁棒回退）。

四大核心能力：
1. `ACAD_TABLE` 原生表格直提（含合并单元格 `rowspan`/`colspan` 与单元格坐标）；
2. 国内电力设计院散碎 `LINE`/`LWPOLYLINE` + `TEXT`/`MTEXT` 几何交点网格表重建
   （横竖线聚类合并 → 连通域分表 → 外域泛洪去杂线 → 缺壁连通还原 `rowspan`/`colspan` → 文本质心落格）；
3. `BLOCK`/`INSERT`/`ATTRIB` 图签元数据提取（工程名、图号、卷册号、阶段、比例、图名、砼标号、基础型号）；
4. `DIMENSION` 尺寸标注提取与 `mm → m` 自动换算。

输出严格对齐 `StructuredTableBlock` / `StructuredPageResult`（若 `tizi.schemas.structured_doc` 可用则实例化，
否则返回同构 dict），并附带图元句柄（handle）与图层（layer）信息用于高亮溯源。
"""
from __future__ import annotations

import html
import math
import os
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

try:
    from ..ocr_local import clean_ocr_engineering_text as _base_clean_eng_text
except Exception:  # noqa: BLE001
    _base_clean_eng_text = None

try:
    import ezdxf  # type: ignore
except ImportError:  # pragma: no cover - 无 ezdxf 环境走纯 Python 回退
    ezdxf = None

# DXF 单位枚举 ($INSUNITS)
_INSUNITS_MAP: dict[int, str] = {
    0: "unitless",
    1: "in",
    2: "ft",
    4: "mm",
    5: "cm",
    6: "m",
    7: "km",
}

_DWG_MAGICS: tuple[bytes, ...] = (
    b"AC1012",
    b"AC1014",
    b"AC1015",
    b"AC1018",
    b"AC1021",
    b"AC1024",
    b"AC1027",
    b"AC1032",
)

_UNICODE_ESC_RE = re.compile(r"\\U\+([0-9A-Fa-f]{4})")
_MTEXT_FMT_RE = re.compile(
    r"\\[AaCcFfHhQqTtWwLlOoKk][^;]*;|\\S([^;^#]+)[/^#]([^;]*);|\\[PpNn~]|[{}]"
)
_UNIT_IN_HEADER_RE = re.compile(
    r"[\(（]\s*(m³|m3|m²|m2|mm|cm|km|m|kg/km|kg|t|吨|千克|公斤|千米|米|个|套|付|串|组|根|片|块)\s*[\)）]",
    re.IGNORECASE,
)
_NUM_EXTRACT_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")

# 图签 ATTRIB 标签归一化映射（中文设计院 + 英文通用）
_TITLEBLOCK_KEY_MAP: list[tuple[str, tuple[str, ...]]] = [
    ("project_name", ("工程名称", "项目名称", "工程名", "项目名", "PROJECT_NAME", "PROJECT", "PROJ_NAME", "GCMC")),
    ("drawing_title", ("图纸名称", "图名", "图题", "DRAWING_TITLE", "DWG_TITLE", "TITLE", "DWG_NAME", "TM")),
    ("drawing_no", ("图号", "图纸编号", "图幅编号", "DRAWING_NO", "DWG_NO", "DWGNO", "TH")),
    ("revision", ("版次", "图纸版本", "修订号", "REV", "REVISION", "DWG_REV")),
    ("volume_no", ("卷册号", "卷册编号", "卷号", "册号", "卷册检索号", "VOL_NO", "VOLUME_NO", "VOLUME", "JCH")),
    ("stage", ("设计阶段", "阶段", "STAGE", "PHASE", "SJJD")),
    ("scale", ("比例", "绘图比例", "SCALE", "BL")),
    ("concrete_grade", ("混凝土标号", "砼标号", "混凝土强度等级", "CONCRETE_GRADE", "CONCRETE")),
    ("foundation_model", ("基础型号", "基础代号", "FDN_MODEL", "MODEL", "JCHX")),
    ("institute", ("设计单位", "设计院", "勘测设计院", "INSTITUTE", "COMPANY", "SJDW")),
    ("voltage", ("电压等级", "VOLTAGE", "DYDJ")),
]

_TABLE_HINT_KWS = ("明细表", "清册", "材料表", "汇总表", "统计表", "一览表", "参数表", "工程量", "钢筋表")


def _load_structured_doc_models() -> tuple[Any, Any, Any] | None:
    """按需导入 `tizi.schemas.structured_doc` 强类型契约（不可用时返回 None 走同构 dict）。"""
    try:
        from ..schemas.structured_doc import (  # type: ignore
            StructuredPageResult,
            StructuredTableBlock,
            StructuredTableCell,
        )
        return StructuredPageResult, StructuredTableBlock, StructuredTableCell
    except Exception:  # noqa: BLE001
        return None


def clean_cad_text(raw: str, *, is_mtext: bool = False) -> str:
    """清洗 CAD TEXT/MTEXT/ATTRIB 工程文本（解码 \\U+XXXX、%%c/d/p/130~132 及 MTEXT 格式码）。"""
    s = str(raw or "")
    if not s:
        return ""
    s = _UNICODE_ESC_RE.sub(lambda m: chr(int(m.group(1), 16)), s)
    if is_mtext:
        def _mtext_repl(m: re.Match) -> str:
            tok = m.group(0)
            if tok in ("\\P", "\\p", "\\N", "\\n"):
                return "\n"
            if tok == "\\~":
                return " "
            if tok.startswith("\\S") and m.group(1) is not None:
                return f"{m.group(1)}/{m.group(2)}"
            return ""
        s = _MTEXT_FMT_RE.sub(_mtext_repl, s)
    s = (
        s.replace("%%c", "Φ")
        .replace("%%C", "Φ")
        .replace("%%d", "°")
        .replace("%%D", "°")
        .replace("%%p", "±")
        .replace("%%P", "±")
        .replace("%%130", "HPB300 ")
        .replace("%%131", "HRB335 ")
        .replace("%%132", "HRB400 ")
        .replace("%%133", "HRB500 ")
    )
    if _base_clean_eng_text is not None:
        s = _base_clean_eng_text(s)
    # 合并多余空白但保留有意换行
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def _decode_dxf_bytes(data: bytes) -> str:
    head = data[:4096].decode("latin1", errors="ignore")
    ver_m = re.search(r"\$ACADVER\s+1\s+(AC\d+)", head)
    if ver_m and ver_m.group(1) >= "AC1021":
        return data.decode("utf-8", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gb18030", errors="replace")


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return default


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return default


# ============================================================================
# 纯 Python ASCII DXF 解析器（零第三方依赖回退引擎）
# ============================================================================
def _pairs_to_entity(etype: str, pairs: list[tuple[str, str]]) -> dict[str, Any]:
    """将 DXF 组码对列表解析为标准化实体字典。"""
    handle = ""
    layer = "0"
    space = 0
    for c, v in pairs:
        if c == "5" and not handle:
            handle = v.strip()
        elif c == "8":
            layer = clean_cad_text(v.strip()) or "0"
        elif c == "67":
            space = _safe_int(v, 0)

    base: dict[str, Any] = {"type": etype, "handle": handle, "layer": layer, "space": space}

    if etype == "LINE":
        g = {c: _safe_float(v) for c, v in pairs if c in ("10", "20", "11", "21")}
        base.update({
            "x1": g.get("10", 0.0),
            "y1": g.get("20", 0.0),
            "x2": g.get("11", 0.0),
            "y2": g.get("21", 0.0),
        })
        return base

    if etype == "LWPOLYLINE":
        pts: list[tuple[float, float]] = []
        flags = 0
        cur_x: float | None = None
        for c, v in pairs:
            if c == "10":
                cur_x = _safe_float(v)
            elif c == "20" and cur_x is not None:
                pts.append((cur_x, _safe_float(v)))
                cur_x = None
            elif c == "70":
                flags = _safe_int(v, 0)
        base.update({"pts": pts, "closed": bool(flags & 1)})
        return base

    if etype in ("TEXT", "ATTRIB", "ATTDEF"):
        raw_txt = ""
        tag = ""
        x = y = ax = ay = 0.0
        has_align = False
        halign = valign = 0
        height = 2.5
        angle = 0.0
        for c, v in pairs:
            if c == "1":
                raw_txt = v
            elif c == "2":
                tag = v.strip()
            elif c == "10":
                x = _safe_float(v)
            elif c == "20":
                y = _safe_float(v)
            elif c == "11":
                ax = _safe_float(v)
                has_align = True
            elif c == "21":
                ay = _safe_float(v)
            elif c == "40":
                height = max(_safe_float(v, 2.5), 0.1)
            elif c == "50":
                angle = _safe_float(v, 0.0)
            elif c == "72":
                halign = _safe_int(v, 0)
            elif c == "73":
                valign = _safe_int(v, 0)
            elif c == "74" and etype in ("ATTRIB", "ATTDEF"):
                valign = _safe_int(v, 0)
        if (halign != 0 or valign != 0) and has_align:
            x, y = ax, ay
        cleaned = clean_cad_text(raw_txt, is_mtext=False)
        base.update({
            "text": cleaned,
            "raw_text": raw_txt,
            "tag": clean_cad_text(tag),
            "x": x,
            "y": y,
            "height": height,
            "angle": angle,
            "halign": halign,
            "valign": valign,
        })
        return base

    if etype == "MTEXT":
        chunks3: list[str] = []
        chunks1: list[str] = []
        x = y = 0.0
        height = 2.5
        width = 0.0
        attach = 1
        for c, v in pairs:
            if c == "3":
                chunks3.append(v)
            elif c == "1":
                chunks1.append(v)
            elif c == "10":
                x = _safe_float(v)
            elif c == "20":
                y = _safe_float(v)
            elif c == "40":
                height = max(_safe_float(v, 2.5), 0.1)
            elif c == "41":
                width = max(_safe_float(v, 0.0), 0.0)
            elif c == "71":
                attach = _safe_int(v, 1)
        raw_txt = "".join(chunks3) + "".join(chunks1)
        cleaned = clean_cad_text(raw_txt, is_mtext=True)
        base.update({
            "text": cleaned,
            "raw_text": raw_txt,
            "x": x,
            "y": y,
            "height": height,
            "width": width,
            "attach": attach,
        })
        return base

    if etype == "INSERT":
        bname = ""
        x = y = 0.0
        sx = sy = 1.0
        rot = 0.0
        has_attribs = 0
        for c, v in pairs:
            if c == "2":
                bname = clean_cad_text(v.strip())
            elif c == "10":
                x = _safe_float(v)
            elif c == "20":
                y = _safe_float(v)
            elif c == "41":
                sx = _safe_float(v, 1.0)
            elif c == "42":
                sy = _safe_float(v, 1.0)
            elif c == "50":
                rot = _safe_float(v, 0.0)
            elif c == "66":
                has_attribs = _safe_int(v, 0)
        base.update({
            "block_name": bname,
            "x": x,
            "y": y,
            "sx": sx,
            "sy": sy,
            "rotation": rot,
            "has_attribs": bool(has_attribs),
            "attribs": [],
        })
        return base

    if etype == "DIMENSION":
        x10 = y10 = x11 = y11 = x13 = y13 = x14 = y14 = 0.0
        has_13 = has_14 = False
        measurement: float | None = None
        override_raw = ""
        dimtype = 0
        block_ref = ""
        for c, v in pairs:
            if c == "1":
                override_raw = v
            elif c == "2":
                block_ref = v.strip()
            elif c == "10":
                x10 = _safe_float(v)
            elif c == "20":
                y10 = _safe_float(v)
            elif c == "11":
                x11 = _safe_float(v)
            elif c == "21":
                y11 = _safe_float(v)
            elif c == "13":
                x13 = _safe_float(v)
                has_13 = True
            elif c == "23":
                y13 = _safe_float(v)
            elif c == "14":
                x14 = _safe_float(v)
                has_14 = True
            elif c == "24":
                y14 = _safe_float(v)
            elif c == "42":
                measurement = _safe_float(v)
            elif c == "70":
                dimtype = _safe_int(v, 0)
        if measurement is None or measurement <= 0:
            if has_13 and has_14:
                measurement = math.hypot(x14 - x13, y14 - y13)
            else:
                measurement = 0.0
        base.update({
            "measurement": measurement,
            "override_raw": override_raw,
            "override_text": clean_cad_text(override_raw, is_mtext=True),
            "dimtype": dimtype & 0x1F,
            "block_ref": block_ref,
            "x10": x10,
            "y10": y10,
            "x11": x11,
            "y11": y11,
            "x13": x13,
            "y13": y13,
            "x14": x14,
            "y14": y14,
        })
        return base

    if etype == "ACAD_TABLE":
        x = y = 0.0
        n_rows = n_cols = 0
        row_heights: list[float] = []
        col_widths: list[float] = []
        block_ref = ""
        cells_stream: list[dict[str, Any]] = []
        cur_cell: dict[str, Any] | None = None
        for c, v in pairs:
            if c == "2" and not block_ref:
                block_ref = v.strip()
            elif c == "10" and cur_cell is None:
                x = _safe_float(v)
            elif c == "20" and cur_cell is None:
                y = _safe_float(v)
            elif c == "91" and n_rows == 0:
                n_rows = _safe_int(v, 0)
            elif c == "92" and n_cols == 0:
                n_cols = _safe_int(v, 0)
            elif c == "141" and cur_cell is None:
                row_heights.append(max(_safe_float(v, 10.0), 1.0))
            elif c == "142" and cur_cell is None:
                col_widths.append(max(_safe_float(v, 30.0), 1.0))
            elif c == "171":
                if cur_cell is not None:
                    cells_stream.append(cur_cell)
                cur_cell = {
                    "cell_type": _safe_int(v, 1),
                    "merged": False,
                    "rowspan": 1,
                    "colspan": 1,
                    "chunks": [],
                }
            elif cur_cell is not None:
                if c == "173":
                    cur_cell["merged"] = bool(_safe_int(v, 0))
                elif c == "175":
                    # 兼容部分生成器/夹具使用的 rowspan/merge 扩展码
                    sp = _safe_int(v, 1)
                    if sp >= 1:
                        cur_cell["rowspan"] = sp
                elif c == "176":
                    sp = _safe_int(v, 1)
                    if sp >= 1:
                        cur_cell["colspan"] = sp
                elif c in ("1", "3", "302", "303"):
                    cur_cell["chunks"].append(v)
        if cur_cell is not None:
            cells_stream.append(cur_cell)
        base.update({
            "x": x,
            "y": y,
            "n_rows": n_rows,
            "n_cols": n_cols,
            "row_heights": row_heights,
            "col_widths": col_widths,
            "block_ref": block_ref,
            "cells_stream": cells_stream,
        })
        return base

    return base


def _parse_ascii_dxf(dxf_path: str | os.PathLike) -> dict[str, Any]:
    """纯 Python 解析 ASCII DXF 的 HEADER / BLOCKS / ENTITIES 段。"""
    with open(dxf_path, "rb") as fh:
        data = fh.read()
    if data[:22].startswith(b"AutoCAD Binary DXF"):
        raise ValueError("检测到二进制 DXF，当前环境未安装 ezdxf；请在 CAD 中另存为 ASCII DXF 或安装 ezdxf。")
    if data[:6] in _DWG_MAGICS:
        raise ValueError("检测到 DWG 二进制文件，请先调用 cad_oda.convert_dwg_to_dxf 转码为 DXF。")

    raw_lines = _decode_dxf_bytes(data).splitlines()
    # 组织为 (code, value) 对
    pairs: list[tuple[str, str]] = []
    idx = 0
    total = len(raw_lines)
    while idx + 1 < total:
        pairs.append((raw_lines[idx].strip(), raw_lines[idx + 1]))
        idx += 2

    header: dict[str, Any] = {
        "acadver": "",
        "insunits": 0,
        "extmin": None,
        "extmax": None,
        "codepage": "",
    }
    blocks: dict[str, dict[str, Any]] = {}
    entities: list[dict[str, Any]] = []

    p_i = 0
    n_pairs = len(pairs)

    def _collect_entity_pairs(start_idx: int) -> tuple[list[tuple[str, str]], int]:
        ep: list[tuple[str, str]] = []
        k = start_idx
        while k < n_pairs and pairs[k][0] != "0":
            ep.append(pairs[k])
            k += 1
        return ep, k

    def _parse_entity_stream(start_idx: int, stop_tokens: set[str]) -> tuple[list[dict[str, Any]], int]:
        out: list[dict[str, Any]] = []
        k = start_idx
        pending_poly: dict[str, Any] | None = None
        pending_insert: dict[str, Any] | None = None
        while k < n_pairs:
            code, val = pairs[k]
            v_up = val.strip().upper()
            if code != "0":
                k += 1
                continue
            if v_up in stop_tokens:
                break
            k += 1
            ep, k = _collect_entity_pairs(k)

            if v_up == "POLYLINE":
                flags = 0
                layer = "0"
                handle = ""
                for c, v in ep:
                    if c == "70":
                        flags = _safe_int(v, 0)
                    elif c == "8":
                        layer = clean_cad_text(v.strip()) or "0"
                    elif c == "5":
                        handle = v.strip()
                pending_poly = {
                    "type": "LWPOLYLINE",
                    "handle": handle,
                    "layer": layer,
                    "space": 0,
                    "pts": [],
                    "closed": bool(flags & 1),
                }
                continue
            if v_up == "VERTEX" and pending_poly is not None:
                vx = vy = 0.0
                for c, v in ep:
                    if c == "10":
                        vx = _safe_float(v)
                    elif c == "20":
                        vy = _safe_float(v)
                pending_poly["pts"].append((vx, vy))
                continue
            if v_up == "SEQEND":
                if pending_poly is not None:
                    if len(pending_poly["pts"]) >= 2:
                        out.append(pending_poly)
                    pending_poly = None
                if pending_insert is not None:
                    pending_insert = None
                continue
            if v_up == "ATTRIB" and pending_insert is not None:
                attr_ent = _pairs_to_entity("ATTRIB", ep)
                pending_insert["attribs"].append(attr_ent)
                continue

            if v_up in ("LINE", "LWPOLYLINE", "TEXT", "MTEXT", "INSERT", "ATTRIB", "ATTDEF", "ACAD_TABLE", "DIMENSION"):
                ent = _pairs_to_entity(v_up, ep)
                out.append(ent)
                if v_up == "INSERT" and ent.get("has_attribs"):
                    pending_insert = ent
                else:
                    pending_insert = None
            else:
                pending_insert = None
        return out, k

    while p_i < n_pairs:
        c, v = pairs[p_i]
        if c == "0" and v.strip().upper() == "SECTION":
            p_i += 1
            if p_i < n_pairs and pairs[p_i][0] == "2":
                sec_name = pairs[p_i][1].strip().upper()
                p_i += 1
                if sec_name == "HEADER":
                    cur_var = ""
                    ext_pt = [0.0, 0.0]
                    while p_i < n_pairs:
                        hc, hv = pairs[p_i]
                        if hc == "0" and hv.strip().upper() == "ENDSEC":
                            p_i += 1
                            break
                        if hc == "9":
                            cur_var = hv.strip().upper()
                        elif cur_var == "$ACADVER" and hc == "1":
                            header["acadver"] = hv.strip()
                        elif cur_var == "$DWGCODEPAGE" and hc == "3":
                            header["codepage"] = hv.strip()
                        elif cur_var == "$INSUNITS" and hc == "70":
                            header["insunits"] = _safe_int(hv, 0)
                        elif cur_var == "$EXTMIN":
                            if hc == "10":
                                ext_pt = [_safe_float(hv), ext_pt[1]]
                            elif hc == "20":
                                header["extmin"] = (ext_pt[0], _safe_float(hv))
                        elif cur_var == "$EXTMAX":
                            if hc == "10":
                                ext_pt = [_safe_float(hv), ext_pt[1]]
                            elif hc == "20":
                                header["extmax"] = (ext_pt[0], _safe_float(hv))
                        p_i += 1
                elif sec_name == "BLOCKS":
                    while p_i < n_pairs:
                        bc, bv = pairs[p_i]
                        b_up = bv.strip().upper()
                        if bc == "0" and b_up == "ENDSEC":
                            p_i += 1
                            break
                        if bc == "0" and b_up == "BLOCK":
                            p_i += 1
                            b_pairs, p_i = _collect_entity_pairs(p_i)
                            bname = ""
                            bx = by = 0.0
                            for k_c, k_v in b_pairs:
                                if k_c == "2":
                                    bname = clean_cad_text(k_v.strip())
                                elif k_c == "10":
                                    bx = _safe_float(k_v)
                                elif k_c == "20":
                                    by = _safe_float(k_v)
                            b_ents, p_i = _parse_entity_stream(p_i, {"ENDBLK", "ENDSEC"})
                            if p_i < n_pairs and pairs[p_i][0] == "0" and pairs[p_i][1].strip().upper() == "ENDBLK":
                                p_i += 1
                                _, p_i = _collect_entity_pairs(p_i)
                            if bname:
                                blocks[bname] = {"name": bname, "base": (bx, by), "entities": b_ents}
                        else:
                            p_i += 1
                elif sec_name == "ENTITIES":
                    sec_ents, p_i = _parse_entity_stream(p_i, {"ENDSEC"})
                    entities.extend(sec_ents)
                    if p_i < n_pairs and pairs[p_i][0] == "0" and pairs[p_i][1].strip().upper() == "ENDSEC":
                        p_i += 1
                else:
                    while p_i < n_pairs:
                        sc, sv = pairs[p_i]
                        p_i += 1
                        if sc == "0" and sv.strip().upper() == "ENDSEC":
                            break
            continue
        p_i += 1

    return {
        "backend": "pure_python_ascii",
        "header": header,
        "blocks": blocks,
        "entities": entities,
    }


def _parse_with_ezdxf(dxf_path: str | os.PathLike) -> dict[str, Any]:
    """使用 `ezdxf`（MIT）解析 R12~R2018 ASCII/二进制 DXF，输出与纯 Python 回退器完全同构的 IR。"""
    doc = ezdxf.readfile(str(dxf_path))  # type: ignore[union-attr]
    hdr_raw = doc.header
    header = {
        "acadver": str(hdr_raw.get("$ACADVER", "") or ""),
        "insunits": _safe_int(hdr_raw.get("$INSUNITS", 0), 0),
        "extmin": None,
        "extmax": None,
        "codepage": str(hdr_raw.get("$DWGCODEPAGE", "") or ""),
    }
    try:
        emin = hdr_raw.get("$EXTMIN")
        emax = hdr_raw.get("$EXTMAX")
        if emin is not None:
            header["extmin"] = (float(emin[0]), float(emin[1]))
        if emax is not None:
            header["extmax"] = (float(emax[0]), float(emax[1]))
    except Exception:  # noqa: BLE001
        pass

    def _convert_ez_entity(e: Any, space_flag: int = 0) -> dict[str, Any] | None:
        et = e.dxftype().upper()
        handle = str(getattr(e.dxf, "handle", "") or "")
        layer = clean_cad_text(str(getattr(e.dxf, "layer", "0") or "0")) or "0"
        base: dict[str, Any] = {"type": et, "handle": handle, "layer": layer, "space": space_flag}
        if et == "LINE":
            s = e.dxf.start
            t = e.dxf.end
            base.update({"x1": float(s.x), "y1": float(s.y), "x2": float(t.x), "y2": float(t.y)})
            return base
        if et == "LWPOLYLINE":
            pts = [(float(p[0]), float(p[1])) for p in e.get_points("xy")]
            base.update({"pts": pts, "closed": bool(e.closed)})
            return base
        if et == "POLYLINE":
            pts = [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in e.vertices]
            base.update({"type": "LWPOLYLINE", "pts": pts, "closed": bool(e.is_closed)})
            return base
        if et in ("TEXT", "ATTRIB", "ATTDEF"):
            raw_t = str(getattr(e.dxf, "text", "") or "")
            pos = e.get_placement()[1] if hasattr(e, "get_placement") else e.dxf.insert
            base.update({
                "text": clean_cad_text(raw_t, is_mtext=False),
                "raw_text": raw_t,
                "tag": clean_cad_text(str(getattr(e.dxf, "tag", "") or "")),
                "x": float(pos.x),
                "y": float(pos.y),
                "height": max(float(getattr(e.dxf, "height", 2.5) or 2.5), 0.1),
                "angle": float(getattr(e.dxf, "rotation", 0.0) or 0.0),
                "halign": int(getattr(e.dxf, "halign", 0) or 0),
                "valign": int(getattr(e.dxf, "valign", 0) or 0),
            })
            return base
        if et == "MTEXT":
            raw_t = str(e.text or "")
            ins = e.dxf.insert
            base.update({
                "text": clean_cad_text(raw_t, is_mtext=True),
                "raw_text": raw_t,
                "x": float(ins.x),
                "y": float(ins.y),
                "height": max(float(getattr(e.dxf, "char_height", 2.5) or 2.5), 0.1),
                "width": max(float(getattr(e.dxf, "width", 0.0) or 0.0), 0.0),
                "attach": int(getattr(e.dxf, "attachment_point", 1) or 1),
            })
            return base
        if et == "INSERT":
            ins = e.dxf.insert
            attribs = []
            for att in getattr(e, "attribs", []):
                a_conv = _convert_ez_entity(att, space_flag)
                if a_conv:
                    attribs.append(a_conv)
            base.update({
                "block_name": clean_cad_text(str(getattr(e.dxf, "name", "") or "")),
                "x": float(ins.x),
                "y": float(ins.y),
                "sx": float(getattr(e.dxf, "xscale", 1.0) or 1.0),
                "sy": float(getattr(e.dxf, "yscale", 1.0) or 1.0),
                "rotation": float(getattr(e.dxf, "rotation", 0.0) or 0.0),
                "has_attribs": bool(attribs),
                "attribs": attribs,
            })
            return base
        if et == "DIMENSION":
            meas = getattr(e.dxf, "actual_measurement", None)
            def2 = getattr(e.dxf, "defpoint2", None)
            def3 = getattr(e.dxf, "defpoint3", None)
            if (meas is None or meas <= 0) and def2 is not None and def3 is not None:
                meas = math.hypot(float(def3.x) - float(def2.x), float(def3.y) - float(def2.y))
            raw_ov = str(getattr(e.dxf, "text", "") or "")
            tm = getattr(e.dxf, "text_midpoint", None)
            dp = getattr(e.dxf, "defpoint", None)
            base.update({
                "measurement": float(meas or 0.0),
                "override_raw": raw_ov,
                "override_text": clean_cad_text(raw_ov, is_mtext=True),
                "dimtype": int(getattr(e.dxf, "dimtype", 0) or 0) & 0x1F,
                "block_ref": str(getattr(e.dxf, "geometry", "") or ""),
                "x10": float(dp.x) if dp is not None else 0.0,
                "y10": float(dp.y) if dp is not None else 0.0,
                "x11": float(tm.x) if tm is not None else 0.0,
                "y11": float(tm.y) if tm is not None else 0.0,
                "x13": float(def2.x) if def2 is not None else 0.0,
                "y13": float(def2.y) if def2 is not None else 0.0,
                "x14": float(def3.x) if def3 is not None else 0.0,
                "y14": float(def3.y) if def3 is not None else 0.0,
            })
            return base
        if et == "ACAD_TABLE":
            # 直接从 ezdxf 原始 tag 流转交通用解析，避免不同 ezdxf 版本 API 差异
            try:
                raw_pairs = [(str(tag.code), str(tag.value)) for tag in e.tags]
                return _pairs_to_entity("ACAD_TABLE", raw_pairs)
            except Exception:  # noqa: BLE001
                return None
        return None

    blocks: dict[str, dict[str, Any]] = {}
    for blk in doc.blocks:
        bname = clean_cad_text(str(blk.name or ""))
        if not bname or bname.upper() in ("*MODEL_SPACE", "*PAPER_SPACE"):
            continue
        bp = blk.base_point
        b_ents = []
        for e in blk:
            ce = _convert_ez_entity(e, 0)
            if ce:
                b_ents.append(ce)
        blocks[bname] = {"name": bname, "base": (float(bp.x), float(bp.y)), "entities": b_ents}

    entities: list[dict[str, Any]] = []
    for e in doc.modelspace():
        ce = _convert_ez_entity(e, 0)
        if ce:
            entities.append(ce)
    try:
        for e in doc.paperspace():
            ce = _convert_ez_entity(e, 1)
            if ce:
                entities.append(ce)
    except Exception:  # noqa: BLE001
        pass

    return {
        "backend": "ezdxf",
        "header": header,
        "blocks": blocks,
        "entities": entities,
    }


def _parse_dxf_ir(dxf_path: str | os.PathLike, *, prefer_ezdxf: bool = True) -> dict[str, Any]:
    if prefer_ezdxf and ezdxf is not None:
        try:
            return _parse_with_ezdxf(dxf_path)
        except Exception:  # noqa: BLE001
            # ezdxf 异常时尝试纯 Python ASCII 回退
            return _parse_ascii_dxf(dxf_path)
    return _parse_ascii_dxf(dxf_path)


# ============================================================================
# 坐标归一化与表格 HTML/表头构造辅助
# ============================================================================
def _compute_wcs_extent(
    segments: list[tuple[float, float, float, float, str, str]],
    texts: list[dict[str, Any]],
    header: dict[str, Any],
) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for x1, y1, x2, y2, _, _ in segments:
        xs.extend((x1, x2))
        ys.extend((y1, y2))
    for t in texts:
        xs.append(float(t.get("x", 0.0)))
        ys.append(float(t.get("y", 0.0)))
    if not xs or not ys:
        emin = header.get("extmin")
        emax = header.get("extmax")
        if emin and emax and emax[0] > emin[0] and emax[1] > emin[1]:
            return (float(emin[0]), float(emin[1]), float(emax[0]), float(emax[1]))
        return (0.0, 0.0, 1000.0, 700.0)
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    if x1 - x0 < 1e-3:
        x1 = x0 + 100.0
    if y1 - y0 < 1e-3:
        y1 = y0 + 100.0
    return (x0, y0, x1, y1)


class _WcsToPdfMapper:
    """将 CAD WCS（Y 向上）等比映射至标准 72dpi PDF 页面坐标系（Y 向下，A3 842x595pt 框内）。"""

    def __init__(self, extent: tuple[float, float, float, float], max_w: float = 842.0, max_h: float = 595.0):
        x0, y0, x1, y1 = extent
        self.x0 = x0
        self.y0 = y0
        self.x1 = x1
        self.y1 = y1
        w = max(x1 - x0, 1.0)
        h = max(y1 - y0, 1.0)
        pad = 12.0
        scale = min((max_w - 2 * pad) / w, (max_h - 2 * pad) / h)
        self.scale = scale
        self.pad = pad
        self.width_pt = round(w * scale + 2 * pad, 1)
        self.height_pt = round(h * scale + 2 * pad, 1)

    def map_point(self, wx: float, wy: float) -> tuple[float, float]:
        px = self.pad + (wx - self.x0) * self.scale
        py = self.pad + (self.y1 - wy) * self.scale
        return round(px, 1), round(py, 1)

    def map_bbox(self, wx0: float, wy0: float, wx1: float, wy1: float) -> list[float]:
        lx, ty = self.map_point(min(wx0, wx1), max(wy0, wy1))
        rx, by = self.map_point(max(wx0, wx1), min(wy0, wy1))
        if rx <= lx:
            rx = round(lx + 1.0, 1)
        if by <= ty:
            by = round(ty + 1.0, 1)
        return [lx, ty, rx, by]


def _extract_unit_from_text(text: str) -> str:
    m = _UNIT_IN_HEADER_RE.search(str(text or ""))
    if m:
        return m.group(1)
    return ""


def _build_pred_html(cells: list[dict[str, Any]], n_rows: int, n_cols: int) -> str:
    """将含 `rowspan`/`colspan` 的单元格集合序列化为标准 HTML 表格。"""
    by_row: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for c in cells:
        by_row[int(c["row"])].append(c)
    parts = ["<table>"]
    for r in range(n_rows):
        row_cells = sorted(by_row.get(r, []), key=lambda item: int(item["col"]))
        if not row_cells:
            continue
        parts.append("<tr>")
        for cell in row_cells:
            attrs = []
            rs = int(cell.get("rowspan") or 1)
            cs = int(cell.get("colspan") or 1)
            if rs > 1:
                attrs.append(f'rowspan="{rs}"')
            if cs > 1:
                attrs.append(f'colspan="{cs}"')
            attr_s = (" " + " ".join(attrs)) if attrs else ""
            txt = html.escape(str(cell.get("text") or "")).replace("\n", "<br/>")
            parts.append(f"<td{attr_s}>{txt}</td>")
        parts.append("</tr>")
    parts.append("</table>")
    return "".join(parts)


def _infer_headers_and_paths(
    cells: list[dict[str, Any]],
    n_rows: int,
    n_cols: int,
) -> tuple[list[list[str]], dict[int, list[str]]]:
    """推断多级合并表头行并生成每列的 `header_path`（例如 `['基础钢筋量(kg)', 'HRB400']`）。"""
    if n_rows <= 0 or n_cols <= 0:
        return [], {}

    # 展开网格矩阵以便观察每行内容
    grid: list[list[str]] = [["" for _ in range(n_cols)] for _ in range(n_rows)]
    row_has_multi_colspan: list[bool] = [False] * n_rows
    for cell in cells:
        r0 = int(cell["row"])
        c0 = int(cell["col"])
        rs = int(cell.get("rowspan") or 1)
        cs = int(cell.get("colspan") or 1)
        txt = str(cell.get("text") or "").strip()
        if cs > 1 and r0 < n_rows:
            row_has_multi_colspan[r0] = True
        for rr in range(r0, min(r0 + rs, n_rows)):
            for cc in range(c0, min(c0 + cs, n_cols)):
                grid[rr][cc] = txt

    def _is_numeric_like(s: str) -> bool:
        t = re.sub(r"[\s,，]", "", s)
        return bool(t and re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", t))

    # 判断前几行（最多 3 行）是否属于表头
    header_row_count = 1
    max_hdr_scan = min(3, max(1, n_rows - 1))
    for r in range(max_hdr_scan):
        vals = [v for v in grid[r] if v]
        if not vals:
            continue
        num_ratio = sum(1 for v in vals if _is_numeric_like(v)) / len(vals)
        if r == 0:
            header_row_count = 1
        elif num_ratio < 0.25 and (row_has_multi_colspan[r - 1] or any(
            kw in " ".join(vals) for kw in ("HRB", "HPB", "型号", "名称", "规格", "单位", "数量", "m³", "kg", "mm")
        )):
            header_row_count = r + 1
        else:
            break

    headers = [grid[r][:] for r in range(header_row_count)]
    col_paths: dict[int, list[str]] = {}
    for c in range(n_cols):
        path: list[str] = []
        for r in range(header_row_count):
            val = grid[r][c]
            if val and (not path or path[-1] != val):
                path.append(val)
        col_paths[c] = path
    return headers, col_paths


# ============================================================================
# 1) 散碎 LINE / LWPOLYLINE + TEXT / MTEXT 网格表重建核心算法
# ============================================================================
def _cluster_coords(values: list[float], tol: float) -> list[float]:
    if not values:
        return []
    sv = sorted(values)
    clusters: list[list[float]] = [[sv[0]]]
    for v in sv[1:]:
        if v - clusters[-1][-1] <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def _merge_collinear_segments(
    segs: list[tuple[float, float, float, str, str]],
    coord_tol: float,
    gap_tol: float,
) -> list[dict[str, Any]]:
    """按固定轴坐标聚类并合并共线重叠/微缝碎线段。

    输入每条线段为 `(fixed_coord, start, end, layer, handle)`（保证 start <= end）。
    """
    if not segs:
        return []
    ordered = sorted(segs, key=lambda item: (item[0], item[1]))
    groups: list[list[tuple[float, float, float, str, str]]] = [[ordered[0]]]
    for s in ordered[1:]:
        if abs(s[0] - groups[-1][-1][0]) <= coord_tol:
            groups[-1].append(s)
        else:
            groups.append([s])

    merged: list[dict[str, Any]] = []
    for grp in groups:
        avg_coord = sum(item[0] for item in grp) / len(grp)
        grp.sort(key=lambda item: item[1])
        cur_a, cur_b = grp[0][1], grp[0][2]
        layers = {grp[0][3]}
        handles = [grp[0][4]] if grp[0][4] else []
        for _, a, b, lay, hdl in grp[1:]:
            if a <= cur_b + gap_tol:
                cur_b = max(cur_b, b)
                layers.add(lay)
                if hdl:
                    handles.append(hdl)
            else:
                merged.append({
                    "coord": avg_coord,
                    "a": cur_a,
                    "b": cur_b,
                    "layers": layers,
                    "handles": handles,
                })
                cur_a, cur_b = a, b
                layers = {lay}
                handles = [hdl] if hdl else []
        merged.append({
            "coord": avg_coord,
            "a": cur_a,
            "b": cur_b,
            "layers": layers,
            "handles": handles,
        })
    return merged


def _reconstruct_grid_tables(
    segments: list[tuple[float, float, float, float, str, str]],
    texts: list[dict[str, Any]],
    mapper: _WcsToPdfMapper,
    *,
    engine_id: str = "cad_dxf",
    start_table_idx: int = 1,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[int]]:
    """从散碎 LINE/LWPOLYLINE 重建网格表（含合并单元格还原与文本质心落格）。"""
    t0 = time.perf_counter()
    if len(segments) < 4:
        return [], [], set()

    # 自适应几何容差（适配 mm 级与 m 级图纸）
    extent_span = max(mapper.x1 - mapper.x0, mapper.y1 - mapper.y0, 1.0)
    coord_tol = max(0.02, min(1.5, extent_span * 0.0015))
    gap_tol = max(0.05, min(2.5, extent_span * 0.0025))
    min_seg_len = max(0.05, extent_span * 0.001)

    raw_h: list[tuple[float, float, float, str, str]] = []
    raw_v: list[tuple[float, float, float, str, str]] = []
    for x1, y1, x2, y2, lay, hdl in segments:
        dx = abs(x2 - x1)
        dy = abs(y2 - y1)
        if dx >= min_seg_len and dy <= coord_tol:
            raw_h.append(((y1 + y2) * 0.5, min(x1, x2), max(x1, x2), lay, hdl))
        elif dy >= min_seg_len and dx <= coord_tol:
            raw_v.append(((x1 + x2) * 0.5, min(y1, y2), max(y1, y2), lay, hdl))

    h_segs = _merge_collinear_segments(raw_h, coord_tol, gap_tol)
    v_segs = _merge_collinear_segments(raw_v, coord_tol, gap_tol)
    if len(h_segs) < 2 or len(v_segs) < 2:
        return [], [], set()

    # 二分图连通域分解：每个相交横竖线簇代表一张候选表框
    n_h = len(h_segs)
    n_v = len(v_segs)
    h_adj: list[list[int]] = [[] for _ in range(n_h)]
    v_adj: list[list[int]] = [[] for _ in range(n_v)]
    for hi, hs in enumerate(h_segs):
        hy, ha, hb = hs["coord"], hs["a"], hs["b"]
        for vi, vs in enumerate(v_segs):
            vx, va, vb = vs["coord"], vs["a"], vs["b"]
            if (ha - gap_tol <= vx <= hb + gap_tol) and (va - gap_tol <= hy <= vb + gap_tol):
                h_adj[hi].append(vi)
                v_adj[vi].append(hi)

    vis_h = [False] * n_h
    vis_v = [False] * n_v
    components: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
    for hi in range(n_h):
        if vis_h[hi] or not h_adj[hi]:
            continue
        q: deque[tuple[str, int]] = deque([("h", hi)])
        vis_h[hi] = True
        comp_h: list[dict[str, Any]] = []
        comp_v: list[dict[str, Any]] = []
        while q:
            kind, idx_n = q.popleft()
            if kind == "h":
                comp_h.append(h_segs[idx_n])
                for vi in h_adj[idx_n]:
                    if not vis_v[vi]:
                        vis_v[vi] = True
                        q.append(("v", vi))
            else:
                comp_v.append(v_segs[idx_n])
                for n_hi in v_adj[idx_n]:
                    if not vis_h[n_hi]:
                        vis_h[n_hi] = True
                        q.append(("h", n_hi))
        if len(comp_h) >= 2 and len(comp_v) >= 2:
            components.append((comp_h, comp_v))

    tables_out: list[dict[str, Any]] = []
    regions_out: list[dict[str, Any]] = []
    used_text_indices: set[int] = set()
    t_counter = start_table_idx

    # 按自上而下、自左而右稳定排序各表框
    components.sort(key=lambda pair: (-max(s["coord"] for s in pair[0]), min(s["coord"] for s in pair[1])))

    for comp_h, comp_v in components:
        xs = _cluster_coords([s["coord"] for s in comp_v], coord_tol)
        ys_asc = _cluster_coords([s["coord"] for s in comp_h], coord_tol)
        ys = list(reversed(ys_asc))  # CAD Y 向上，行 0 在顶部（最大 Y）
        n_rows = len(ys) - 1
        n_cols = len(xs) - 1
        if n_rows < 1 or n_cols < 1 or (n_rows == 1 and n_cols == 1):
            continue
        if n_rows > 300 or n_cols > 80:
            continue

        # 覆盖判定：检查某一水平/竖直网格边是否被线段覆盖 >= 60%
        def _has_h_wall(row_line_idx: int, col_idx: int) -> bool:
            target_y = ys[row_line_idx]
            x_left, x_right = xs[col_idx], xs[col_idx + 1]
            span = max(x_right - x_left, 1e-6)
            covered = 0.0
            for hs in comp_h:
                if abs(hs["coord"] - target_y) <= coord_tol * 1.5:
                    ov = min(hs["b"] + gap_tol, x_right) - max(hs["a"] - gap_tol, x_left)
                    if ov > 0:
                        covered += ov
            return covered >= span * 0.60

        def _has_v_wall(col_line_idx: int, row_idx: int) -> bool:
            target_x = xs[col_line_idx]
            y_bot, y_top = ys[row_idx + 1], ys[row_idx]
            span = max(y_top - y_bot, 1e-6)
            covered = 0.0
            for vs in comp_v:
                if abs(vs["coord"] - target_x) <= coord_tol * 1.5:
                    ov = min(vs["b"] + gap_tol, y_top) - max(vs["a"] - gap_tol, y_bot)
                    if ov > 0:
                        covered += ov
            return covered >= span * 0.60

        # h_walls[r_line][c]: r_line in 0..n_rows, c in 0..n_cols-1
        h_walls = [[_has_h_wall(rl, c) for c in range(n_cols)] for rl in range(n_rows + 1)]
        # v_walls[r][c_line]: r in 0..n_rows-1, c_line in 0..n_cols
        v_walls = [[_has_v_wall(cl, r) for cl in range(n_cols + 1)] for r in range(n_rows)]

        # 从外围一圈做泛洪，识别并剔除表框外伸出的杂散网格单元
        outside = [[False] * (n_cols + 2) for _ in range(n_rows + 2)]
        fq: deque[tuple[int, int]] = deque([(0, 0)])
        outside[0][0] = True
        while fq:
            pr, pc = fq.popleft()
            # 四个方向：(dr, dc)
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nr, nc = pr + dr, pc + dc
                if not (0 <= nr < n_rows + 2 and 0 <= nc < n_cols + 2) or outside[nr][nc]:
                    continue
                blocked = False
                if dr == 1:
                    # 穿过 pr 行底部（即表格行线 pr）
                    rl = pr
                    c_grid = pc - 1
                    if 0 <= rl <= n_rows and 0 <= c_grid < n_cols:
                        blocked = h_walls[rl][c_grid]
                elif dr == -1:
                    rl = nr
                    c_grid = pc - 1
                    if 0 <= rl <= n_rows and 0 <= c_grid < n_cols:
                        blocked = h_walls[rl][c_grid]
                elif dc == 1:
                    cl = pc
                    r_grid = pr - 1
                    if 0 <= cl <= n_cols and 0 <= r_grid < n_rows:
                        blocked = v_walls[r_grid][cl]
                elif dc == -1:
                    cl = nc
                    r_grid = pr - 1
                    if 0 <= cl <= n_cols and 0 <= r_grid < n_rows:
                        blocked = v_walls[r_grid][cl]
                if not blocked:
                    outside[nr][nc] = True
                    fq.append((nr, nc))

        interior = [[not outside[r + 1][c + 1] for c in range(n_cols)] for r in range(n_rows)]
        interior_coords = [(r, c) for r in range(n_rows) for c in range(n_cols) if interior[r][c]]
        if len(interior_coords) < 2:
            continue

        # 裁剪外围空行/空列（防止延伸标线引入空行列）
        r_min = min(r for r, _ in interior_coords)
        r_max = max(r for r, _ in interior_coords)
        c_min = min(c for _, c in interior_coords)
        c_max = max(c for _, c in interior_coords)
        eff_rows = r_max - r_min + 1
        eff_cols = c_max - c_min + 1
        if eff_rows < 1 or eff_cols < 1 or (eff_rows == 1 and eff_cols == 1):
            continue

        # 内部缺壁连通域 -> 精确还原 rowspan / colspan 合并单元格
        visited_cell = [[False] * n_cols for _ in range(n_rows)]
        merged_regions: list[dict[str, Any]] = []
        for r in range(r_min, r_max + 1):
            for c in range(c_min, c_max + 1):
                if not interior[r][c] or visited_cell[r][c]:
                    continue
                cq: deque[tuple[int, int]] = deque([(r, c)])
                visited_cell[r][c] = True
                members: list[tuple[int, int]] = []
                while cq:
                    cr, cc = cq.popleft()
                    members.append((cr, cc))
                    # 向右合并（无右壁）
                    if cc + 1 <= c_max and interior[cr][cc + 1] and not visited_cell[cr][cc + 1]:
                        if not v_walls[cr][cc + 1]:
                            visited_cell[cr][cc + 1] = True
                            cq.append((cr, cc + 1))
                    # 向左合并
                    if cc - 1 >= c_min and interior[cr][cc - 1] and not visited_cell[cr][cc - 1]:
                        if not v_walls[cr][cc]:
                            visited_cell[cr][cc - 1] = True
                            cq.append((cr, cc - 1))
                    # 向下合并（无下壁）
                    if cr + 1 <= r_max and interior[cr + 1][cc] and not visited_cell[cr + 1][cc]:
                        if not h_walls[cr + 1][cc]:
                            visited_cell[cr + 1][cc] = True
                            cq.append((cr + 1, cc))
                    # 向上合并
                    if cr - 1 >= r_min and interior[cr - 1][cc] and not visited_cell[cr - 1][cc]:
                        if not h_walls[cr][cc]:
                            visited_cell[cr - 1][cc] = True
                            cq.append((cr - 1, cc))

                mr0 = min(rr for rr, _ in members)
                mr1 = max(rr for rr, _ in members)
                mc0 = min(cc for _, cc in members)
                mc1 = max(cc for _, cc in members)
                wx0, wx1 = xs[mc0], xs[mc1 + 1]
                wy0, wy1 = ys[mr1 + 1], ys[mr0]
                merged_regions.append({
                    "row": mr0 - r_min,
                    "col": mc0 - c_min,
                    "rowspan": mr1 - mr0 + 1,
                    "colspan": mc1 - mc0 + 1,
                    "wcs_bbox": [round(wx0, 3), round(wy0, 3), round(wx1, 3), round(wy1, 3)],
                    "texts": [],
                })

        if len(merged_regions) < 2:
            continue

        tbl_wx0, tbl_wx1 = xs[c_min], xs[c_max + 1]
        tbl_wy0, tbl_wy1 = ys[r_max + 1], ys[r_min]
        pad = coord_tol * 2.0

        # 文本质心落格
        matched_here: list[int] = []
        for t_idx, t_ent in enumerate(texts):
            if t_idx in used_text_indices:
                continue
            tx = float(t_ent.get("x", 0.0))
            ty = float(t_ent.get("y", 0.0))
            if not (tbl_wx0 - pad <= tx <= tbl_wx1 + pad and tbl_wy0 - pad <= ty <= tbl_wy1 + pad):
                continue
            # 找包含该点（或最近中心）的合并格
            best_reg = None
            best_dist = float("inf")
            for reg in merged_regions:
                bx0, by0, bx1, by1 = reg["wcs_bbox"]
                if bx0 - coord_tol <= tx <= bx1 + coord_tol and by0 - coord_tol <= ty <= by1 + coord_tol:
                    # 若落在共享边界上，取质心更近的格
                    cx = (bx0 + bx1) * 0.5
                    cy = (by0 + by1) * 0.5
                    d = math.hypot(tx - cx, ty - cy)
                    if d < best_dist:
                        best_dist = d
                        best_reg = reg
            if best_reg is not None:
                best_reg["texts"].append(t_ent)
                matched_here.append(t_idx)

        # 过滤纯几何图框（无任何文字且格子极少，避免把图框边框误判为表格）
        if not matched_here and len(merged_regions) < 4:
            continue
        if not matched_here:
            continue

        used_text_indices.update(matched_here)
        merged_regions.sort(key=lambda item: (item["row"], item["col"]))

        raw_cells: list[dict[str, Any]] = []
        cell_handles: dict[str, list[str]] = {}
        for reg in merged_regions:
            t_list = sorted(reg["texts"], key=lambda it: (-round(float(it["y"]) / max(coord_tol, 0.5)), float(it["x"])))
            cell_txt = "\n".join(str(it["text"]) for it in t_list if str(it.get("text") or "").strip()).strip()
            raw_txt = "\n".join(str(it.get("raw_text") or it.get("text") or "") for it in t_list).strip()
            hdls = [str(it["handle"]) for it in t_list if it.get("handle")]
            if hdls:
                cell_handles[f"{reg['row']},{reg['col']}"] = hdls
            wx0, wy0, wx1, wy1 = reg["wcs_bbox"]
            raw_cells.append({
                "row": reg["row"],
                "col": reg["col"],
                "rowspan": reg["rowspan"],
                "colspan": reg["colspan"],
                "header_path": [],
                "unit": "",
                "text": cell_txt,
                "raw_text": raw_txt or cell_txt,
                "bbox_pdf": mapper.map_bbox(wx0, wy0, wx1, wy1),
                "bbox_px": [wx0, wy0, wx1, wy1],
                "confidence": 1.0,
                "engine": engine_id,
                "stamp_cleaned": False,
                "reconciled_with": None,
            })

        headers, col_paths = _infer_headers_and_paths(raw_cells, eff_rows, eff_cols)
        for c_dict in raw_cells:
            hp = col_paths.get(int(c_dict["col"]), [])
            c_dict["header_path"] = hp
            u = _extract_unit_from_text(" ".join(hp)) or _extract_unit_from_text(c_dict["text"])
            c_dict["unit"] = u

        pred_html = _build_pred_html(raw_cells, eff_rows, eff_cols)
        tbl_id = f"dxf_grid_{t_counter}"
        t_counter += 1
        tbl_bbox_pdf = mapper.map_bbox(tbl_wx0, tbl_wy0, tbl_wx1, tbl_wy1)
        tbl_handles = sorted({h for s in comp_h + comp_v for h in s.get("handles", []) if h})
        tbl_layers = sorted({lay for s in comp_h + comp_v for lay in s.get("layers", set()) if lay})

        tables_out.append({
            "table_id": tbl_id,
            "page": 1,
            "bbox_pdf": tbl_bbox_pdf,
            "table_kind": "dxf_grid",
            "pred_html": pred_html,
            "headers": headers,
            "row_count": eff_rows,
            "col_count": eff_cols,
            "cells": raw_cells,
            "engine": engine_id,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        })
        regions_out.append({
            "kind": "table",
            "table_id": tbl_id,
            "table_kind": "dxf_grid",
            "bbox_pdf": tbl_bbox_pdf,
            "bbox_wcs": [round(tbl_wx0, 3), round(tbl_wy0, 3), round(tbl_wx1, 3), round(tbl_wy1, 3)],
            "conf": 1.0,
            "layers": tbl_layers,
            "handles": tbl_handles[:64],
            "cell_handles": cell_handles,
        })

    return tables_out, regions_out, used_text_indices


# ============================================================================
# 2) 原生 ACAD_TABLE 提取器
# ============================================================================
def _extract_acad_tables(
    entities: list[dict[str, Any]],
    blocks: dict[str, dict[str, Any]],
    mapper: _WcsToPdfMapper,
    *,
    engine_id: str = "cad_dxf",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    tables_out: list[dict[str, Any]] = []
    regions_out: list[dict[str, Any]] = []
    t_idx = 1

    for ent in entities:
        if ent.get("type") != "ACAD_TABLE":
            continue
        t0 = time.perf_counter()
        n_rows = int(ent.get("n_rows") or 0)
        n_cols = int(ent.get("n_cols") or 0)
        stream = ent.get("cells_stream") or []

        # 若直接单元格流为空但关联了匿名块 *T...，回退重建匿名块内几何表格
        if (n_rows <= 0 or n_cols <= 0 or not stream) and ent.get("block_ref") in blocks:
            blk = blocks[ent["block_ref"]]
            bx, by = blk.get("base", (0.0, 0.0))
            ox = float(ent.get("x", 0.0)) - bx
            oy = float(ent.get("y", 0.0)) - by
            b_segs: list[tuple[float, float, float, float, str, str]] = []
            b_txts: list[dict[str, Any]] = []
            for be in blk.get("entities", []):
                if be["type"] == "LINE":
                    b_segs.append((be["x1"] + ox, be["y1"] + oy, be["x2"] + ox, be["y2"] + oy, be["layer"], be["handle"]))
                elif be["type"] == "LWPOLYLINE":
                    pts = be.get("pts") or []
                    for i in range(len(pts) - 1):
                        b_segs.append((pts[i][0] + ox, pts[i][1] + oy, pts[i + 1][0] + ox, pts[i + 1][1] + oy, be["layer"], be["handle"]))
                    if be.get("closed") and len(pts) >= 3:
                        b_segs.append((pts[-1][0] + ox, pts[-1][1] + oy, pts[0][0] + ox, pts[0][1] + oy, be["layer"], be["handle"]))
                elif be["type"] in ("TEXT", "MTEXT"):
                    t_copy = dict(be)
                    t_copy["x"] = float(be["x"]) + ox
                    t_copy["y"] = float(be["y"]) + oy
                    b_txts.append(t_copy)
            sub_tbls, sub_regs, _ = _reconstruct_grid_tables(b_segs, b_txts, mapper, engine_id=engine_id, start_table_idx=t_idx)
            for st in sub_tbls:
                st["table_kind"] = "acad_table"
                st["table_id"] = f"acad_table_{t_idx}"
                t_idx += 1
            tables_out.extend(sub_tbls)
            regions_out.extend(sub_regs)
            continue

        if n_rows <= 0 or n_cols <= 0:
            continue

        row_h = list(ent.get("row_heights") or [])
        col_w = list(ent.get("col_widths") or [])
        while len(row_h) < n_rows:
            row_h.append(row_h[-1] if row_h else 10.0)
        while len(col_w) < n_cols:
            col_w.append(col_w[-1] if col_w else 30.0)

        x_start = float(ent.get("x", 0.0))
        y_top = float(ent.get("y", 0.0))
        col_xs = [x_start]
        for w in col_w[:n_cols]:
            col_xs.append(col_xs[-1] + w)
        row_ys = [y_top]
        for h in row_h[:n_rows]:
            row_ys.append(row_ys[-1] - h)

        covered = [[False] * n_cols for _ in range(n_rows)]
        raw_cells: list[dict[str, Any]] = []
        cell_i = 0
        for r in range(n_rows):
            for c in range(n_cols):
                if cell_i >= len(stream):
                    break
                c_raw = stream[cell_i]
                cell_i += 1
                if covered[r][c]:
                    continue
                raw_text = "".join(c_raw.get("chunks") or [])
                clean_txt = clean_cad_text(raw_text, is_mtext=True)
                rs = max(1, min(int(c_raw.get("rowspan") or 1), n_rows - r))
                cs = max(1, min(int(c_raw.get("colspan") or 1), n_cols - c))
                # 若标注了 merged=True 且未给出显式 span，向下/向右吸收空合并占位格
                if c_raw.get("merged") and rs == 1 and cs == 1 and clean_txt:
                    # 检查右侧连续空 merged 格
                    cc_scan = c + 1
                    while cc_scan < n_cols:
                        idx_next = r * n_cols + cc_scan
                        if idx_next < len(stream):
                            nxt = stream[idx_next]
                            nxt_txt = clean_cad_text("".join(nxt.get("chunks") or []), is_mtext=True)
                            if nxt.get("merged") and not nxt_txt:
                                cs += 1
                                cc_scan += 1
                                continue
                        break
                for rr in range(r, r + rs):
                    for cc in range(c, c + cs):
                        covered[rr][cc] = True
                wx0, wx1 = col_xs[c], col_xs[c + cs]
                wy1, wy0 = row_ys[r], row_ys[r + rs]
                raw_cells.append({
                    "row": r,
                    "col": c,
                    "rowspan": rs,
                    "colspan": cs,
                    "header_path": [],
                    "unit": "",
                    "text": clean_txt,
                    "raw_text": raw_text or clean_txt,
                    "bbox_pdf": mapper.map_bbox(wx0, wy0, wx1, wy1),
                    "bbox_px": [round(wx0, 3), round(wy0, 3), round(wx1, 3), round(wy1, 3)],
                    "confidence": 1.0,
                    "engine": engine_id,
                    "stamp_cleaned": False,
                    "reconciled_with": None,
                })

        headers, col_paths = _infer_headers_and_paths(raw_cells, n_rows, n_cols)
        for c_dict in raw_cells:
            hp = col_paths.get(int(c_dict["col"]), [])
            c_dict["header_path"] = hp
            c_dict["unit"] = _extract_unit_from_text(" ".join(hp)) or _extract_unit_from_text(c_dict["text"])

        pred_html = _build_pred_html(raw_cells, n_rows, n_cols)
        tbl_id = f"acad_table_{t_idx}"
        t_idx += 1
        tbl_bbox_pdf = mapper.map_bbox(col_xs[0], row_ys[-1], col_xs[-1], row_ys[0])
        tables_out.append({
            "table_id": tbl_id,
            "page": 1,
            "bbox_pdf": tbl_bbox_pdf,
            "table_kind": "acad_table",
            "pred_html": pred_html,
            "headers": headers,
            "row_count": n_rows,
            "col_count": n_cols,
            "cells": raw_cells,
            "engine": engine_id,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        })
        regions_out.append({
            "kind": "table",
            "table_id": tbl_id,
            "table_kind": "acad_table",
            "bbox_pdf": tbl_bbox_pdf,
            "bbox_wcs": [round(col_xs[0], 3), round(row_ys[-1], 3), round(col_xs[-1], 3), round(row_ys[0], 3)],
            "conf": 1.0,
            "layers": [ent.get("layer", "0")],
            "handles": [ent["handle"]] if ent.get("handle") else [],
        })

    return tables_out, regions_out


# ============================================================================
# 3) BLOCK / INSERT / ATTRIB 图签元数据提取
# ============================================================================
def _normalize_titleblock_key(tag: str) -> str:
    norm = re.sub(r"[\s_\-:：（）()]+", "", str(tag or "")).upper()
    if not norm:
        return ""
    for canon, aliases in _TITLEBLOCK_KEY_MAP:
        for alias in aliases:
            a_norm = re.sub(r"[\s_\-:：（）()]+", "", alias).upper()
            if norm == a_norm or (len(a_norm) >= 2 and a_norm in norm):
                return canon
    return ""


def _extract_titleblock_metadata(
    entities: list[dict[str, Any]],
    blocks: dict[str, dict[str, Any]],
    mapper: _WcsToPdfMapper,
) -> tuple[dict[str, str], list[dict[str, Any]], list[dict[str, Any]]]:
    """提取 INSERT/ATTRIB 图签属性并归一为标准元数据字段。"""
    titleblock: dict[str, str] = {}
    raw_attrs: list[dict[str, Any]] = []
    tb_regions: list[dict[str, Any]] = []

    for ent in entities:
        if ent.get("type") != "INSERT":
            continue
        bname = str(ent.get("block_name") or "")
        attribs = ent.get("attribs") or []
        if not attribs:
            # 检查块内是否存在 ATTDEF 默认值（无覆写 ATTRIB 时兜底）
            blk = blocks.get(bname)
            if blk:
                attribs = [be for be in blk.get("entities", []) if be.get("type") == "ATTDEF" and be.get("text")]
        if not attribs:
            continue

        xs: list[float] = []
        ys: list[float] = []
        block_meta: dict[str, str] = {}
        for att in attribs:
            tag = str(att.get("tag") or "").strip()
            val = str(att.get("text") or "").strip()
            if not tag and not val:
                continue
            ax = float(att.get("x", ent.get("x", 0.0)))
            ay = float(att.get("y", ent.get("y", 0.0)))
            xs.append(ax)
            ys.append(ay)
            canon = _normalize_titleblock_key(tag)
            raw_attrs.append({
                "block_name": bname,
                "tag": tag,
                "canonical_key": canon,
                "value": val,
                "handle": att.get("handle", ""),
                "insert_handle": ent.get("handle", ""),
                "layer": att.get("layer", ent.get("layer", "0")),
                "wcs_pos": [round(ax, 3), round(ay, 3)],
            })
            if canon and val and canon not in titleblock:
                titleblock[canon] = val
            if canon and val:
                block_meta[canon] = val

        if block_meta:
            x0, x1 = (min(xs), max(xs)) if xs else (float(ent.get("x", 0.0)), float(ent.get("x", 0.0)) + 10.0)
            y0, y1 = (min(ys), max(ys)) if ys else (float(ent.get("y", 0.0)), float(ent.get("y", 0.0)) + 10.0)
            tb_regions.append({
                "kind": "titleblock",
                "block_name": bname,
                "handle": ent.get("handle", ""),
                "layer": ent.get("layer", "0"),
                "bbox_pdf": mapper.map_bbox(x0, y0, x1, y1),
                "conf": 1.0,
                "metadata": block_meta,
            })

    return titleblock, raw_attrs, tb_regions


# ============================================================================
# 4) DIMENSION 尺寸标注提取与 mm -> m 换算
# ============================================================================
def _extract_dimensions(
    entities: list[dict[str, Any]],
    header: dict[str, Any],
    mapper: _WcsToPdfMapper,
) -> list[dict[str, Any]]:
    insunits = int(header.get("insunits") or 0)
    unit_name = _INSUNITS_MAP.get(insunits, "unitless")
    dims_out: list[dict[str, Any]] = []

    for ent in entities:
        if ent.get("type") != "DIMENSION":
            continue
        meas = float(ent.get("measurement") or 0.0)
        ov_txt = str(ent.get("override_text") or "").strip()
        dimtype = int(ent.get("dimtype") or 0)

        # 替换 <> 占位符
        if "<>" in ov_txt:
            disp_text = ov_txt.replace("<>", f"{meas:g}")
        elif ov_txt:
            disp_text = ov_txt
        else:
            disp_text = f"{meas:g}"

        is_diam = (dimtype == 3) or ("Φ" in disp_text) or ("%%c" in str(ent.get("override_raw") or "").lower())
        dim_kind = "diameter" if is_diam else ("radius" if dimtype == 4 else "linear")

        # 确定数值（覆写文本含显式数字时优先取覆写数字，否则取实测值）
        val_raw = meas
        if ov_txt and "<>" not in ov_txt:
            nm = _NUM_EXTRACT_RE.search(disp_text)
            if nm:
                val_raw = _safe_float(nm.group(0), meas)

        # 判定原始单位与 mm -> m 换算
        low_disp = disp_text.lower()
        if re.search(r"\d\s*mm\b", low_disp):
            src_unit = "mm"
        elif re.search(r"\d\s*cm\b", low_disp):
            src_unit = "cm"
        elif re.search(r"\d\s*m\b", low_disp) and not re.search(r"\d\s*mm\b", low_disp):
            src_unit = "m"
        elif unit_name in ("mm", "cm", "m"):
            src_unit = unit_name
        else:
            # 中国电力结构施工图默认标注单位为 mm（除非实测值极小 < 20 疑似米制）
            src_unit = "mm" if val_raw >= 20.0 else "m"

        if src_unit == "mm":
            value_mm = round(val_raw, 3)
            value_m = round(val_raw / 1000.0, 4)
        elif src_unit == "cm":
            value_mm = round(val_raw * 10.0, 3)
            value_m = round(val_raw / 100.0, 4)
        else:
            value_m = round(val_raw, 4)
            value_mm = round(val_raw * 1000.0, 3)

        px = float(ent.get("x11") or ent.get("x10") or ent.get("x13") or 0.0)
        py = float(ent.get("y11") or ent.get("y10") or ent.get("y13") or 0.0)
        xs = [float(ent.get(k, px)) for k in ("x10", "x11", "x13", "x14") if ent.get(k) is not None]
        ys = [float(ent.get(k, py)) for k in ("y10", "y11", "y13", "y14") if ent.get(k) is not None]
        bx0, bx1 = (min(xs), max(xs)) if xs else (px, px + 1.0)
        by0, by1 = (min(ys), max(ys)) if ys else (py, py + 1.0)

        dims_out.append({
            "kind": "dimension",
            "dim_kind": dim_kind,
            "text": disp_text,
            "value_raw": round(val_raw, 4),
            "unit_raw": src_unit,
            "value_mm": value_mm,
            "value_m": value_m,
            "handle": ent.get("handle", ""),
            "layer": ent.get("layer", "0"),
            "bbox_pdf": mapper.map_bbox(bx0, by0, bx1, by1),
            "bbox_px": [round(bx0, 3), round(by0, 3), round(bx1, 3), round(by1, 3)],
            "conf": 1.0,
        })

    return dims_out


# ============================================================================
# 对外提取器类与快捷函数
# ============================================================================
class CadDxfExtractor:
    """原生 CAD DXF 矢量解析器（支持 `ezdxf` 优先 + 纯 Python ASCII DXF 离线回退）。"""

    def __init__(self, *, prefer_ezdxf: bool = True, engine_id: str = "cad_dxf") -> None:
        self.prefer_ezdxf = prefer_ezdxf
        self.engine_id = engine_id

    def extract_bundle(self, dxf_path: str | os.PathLike, *, doc_id: str = "") -> dict[str, Any]:
        """执行四阶段 DXF 确定性提取，返回完整解析包（含标准 `StructuredPageResult` 及图签/尺寸元数据）。"""
        t0 = time.perf_counter()
        p = Path(dxf_path)
        ir = _parse_dxf_ir(p, prefer_ezdxf=self.prefer_ezdxf)
        header = ir["header"]
        blocks = ir["blocks"]
        entities = ir["entities"]
        backend = ir["backend"]

        # 收集所有线段与独立文字（含非匿名、非图签块的几何展开）
        segments: list[tuple[float, float, float, float, str, str]] = []
        texts: list[dict[str, Any]] = []
        layers_seen: set[str] = set()
        handles_seen: list[str] = []

        def _ingest_geom(ent_list: list[dict[str, Any]], ox: float = 0.0, oy: float = 0.0, sx: float = 1.0, sy: float = 1.0, rot_deg: float = 0.0, parent_handle: str = "") -> None:
            rad = math.radians(rot_deg)
            cos_r, sin_r = math.cos(rad), math.sin(rad)

            def _xf(px: float, py: float) -> tuple[float, float]:
                rx = px * sx
                ry = py * sy
                if rot_deg:
                    rx, ry = rx * cos_r - ry * sin_r, rx * sin_r + ry * cos_r
                return rx + ox, ry + oy

            for e in ent_list:
                et = e.get("type")
                lay = str(e.get("layer") or "0")
                hdl = str(e.get("handle") or parent_handle or "")
                layers_seen.add(lay)
                if hdl:
                    handles_seen.append(hdl)

                if et == "LINE":
                    x1, y1 = _xf(float(e["x1"]), float(e["y1"]))
                    x2, y2 = _xf(float(e["x2"]), float(e["y2"]))
                    segments.append((x1, y1, x2, y2, lay, hdl))
                elif et == "LWPOLYLINE":
                    pts = [_xf(float(px), float(py)) for px, py in (e.get("pts") or [])]
                    for i in range(len(pts) - 1):
                        segments.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], lay, hdl))
                    if e.get("closed") and len(pts) >= 3:
                        segments.append((pts[-1][0], pts[-1][1], pts[0][0], pts[0][1], lay, hdl))
                elif et in ("TEXT", "MTEXT") and str(e.get("text") or "").strip():
                    tx, ty = _xf(float(e["x"]), float(e["y"]))
                    t_item = dict(e)
                    t_item["x"] = tx
                    t_item["y"] = ty
                    t_item["handle"] = hdl
                    texts.append(t_item)
                elif et == "INSERT" and not e.get("attribs"):
                    bname = str(e.get("block_name") or "")
                    if bname and not bname.startswith("*") and bname in blocks:
                        blk = blocks[bname]
                        bx, by = blk.get("base", (0.0, 0.0))
                        # 仅展开一层非属性几何块，避免递归死循环
                        if ox == 0.0 and oy == 0.0 and rot_deg == 0.0:
                            _ingest_geom(
                                blk.get("entities", []),
                                ox=float(e["x"]) - bx * float(e.get("sx", 1.0)),
                                oy=float(e["y"]) - by * float(e.get("sy", 1.0)),
                                sx=float(e.get("sx", 1.0)),
                                sy=float(e.get("sy", 1.0)),
                                rot_deg=float(e.get("rotation", 0.0)),
                                parent_handle=hdl,
                            )

        _ingest_geom(entities)

        # 计入 ACAD_TABLE 与 DIMENSION 的坐标以保证整图外框完整
        extra_pts: list[dict[str, Any]] = list(texts)
        for e in entities:
            if e.get("type") == "ACAD_TABLE":
                extra_pts.append({"x": float(e.get("x", 0.0)), "y": float(e.get("y", 0.0))})
                w_sum = sum(e.get("col_widths") or [30.0])
                h_sum = sum(e.get("row_heights") or [10.0])
                extra_pts.append({"x": float(e.get("x", 0.0)) + w_sum, "y": float(e.get("y", 0.0)) - h_sum})
            elif e.get("type") == "DIMENSION":
                extra_pts.append({"x": float(e.get("x13", 0.0)), "y": float(e.get("y13", 0.0))})
                extra_pts.append({"x": float(e.get("x14", 0.0)), "y": float(e.get("y14", 0.0))})

        extent = _compute_wcs_extent(segments, extra_pts, header)
        mapper = _WcsToPdfMapper(extent)

        # 阶段 1：图签与块属性提取
        titleblock, raw_attrs, tb_regions = _extract_titleblock_metadata(entities, blocks, mapper)

        # 阶段 2：原生 ACAD_TABLE 直提
        acad_tables, acad_regions = _extract_acad_tables(entities, blocks, mapper, engine_id=self.engine_id)

        # 阶段 3：散碎线段网格表重建
        grid_tables, grid_regions, used_txt_idxs = _reconstruct_grid_tables(
            segments,
            texts,
            mapper,
            engine_id=self.engine_id,
            start_table_idx=len(acad_tables) + 1,
        )

        # 阶段 4：DIMENSION 尺寸标注提取
        dimensions = _extract_dimensions(entities, header, mapper)

        all_tables = acad_tables + grid_tables
        all_regions = tb_regions + acad_regions + grid_regions

        # 非表格正文 + 图签摘要 + 尺寸标注统一收入 text_blocks
        text_blocks: list[dict[str, Any]] = []
        for idx_t, t_ent in enumerate(texts):
            if idx_t in used_txt_idxs:
                continue
            tx, ty = float(t_ent["x"]), float(t_ent["y"])
            th = max(float(t_ent.get("height", 2.5)), 0.5)
            tw = max(th * len(str(t_ent.get("text") or "")) * 0.6, th)
            text_blocks.append({
                "kind": "text",
                "text": str(t_ent["text"]),
                "bbox_pdf": mapper.map_bbox(tx, ty, tx + tw, ty + th),
                "conf": 1.0,
                "layer": str(t_ent.get("layer") or "0"),
                "handle": str(t_ent.get("handle") or ""),
            })
        for attr in raw_attrs:
            wx, wy = attr["wcs_pos"]
            text_blocks.append({
                "kind": "titleblock_attrib",
                "tag": attr["tag"],
                "canonical_key": attr["canonical_key"],
                "text": f"{attr['tag']}: {attr['value']}",
                "value": attr["value"],
                "bbox_pdf": mapper.map_bbox(wx, wy, wx + 10.0, wy + 5.0),
                "conf": 1.0,
                "layer": attr["layer"],
                "handle": attr["handle"],
            })
        for dim in dimensions:
            text_blocks.append(dim)

        warnings: list[str] = []
        if backend == "pure_python_ascii":
            warnings.append("ezdxf 未安装，已自动使用纯 Python ASCII DXF 离线回退解析器。")

        page_dict: dict[str, Any] = {
            "doc_id": doc_id or p.stem,
            "file_path": p.name,
            "page": 1,
            "width_pt": mapper.width_pt,
            "height_pt": mapper.height_pt,
            "dpi": 72,
            "carrier_tier": "tier0_cad",
            "engine": self.engine_id,
            "stamp_cleaned": False,
            "tables": all_tables,
            "regions": all_regions,
            "text_blocks": text_blocks,
            "warnings": warnings,
        }

        models = _load_structured_doc_models()
        if models is not None:
            PageCls, TableCls, CellCls = models
            table_objs = [
                TableCls(
                    **{
                        **tbl,
                        "cells": [CellCls(**c) for c in tbl["cells"]],
                    }
                )
                for tbl in all_tables
            ]
            page_result: Any = PageCls(**{**page_dict, "tables": table_objs})
        else:
            page_result = page_dict

        return {
            "page_result": page_result,
            "titleblock": titleblock,
            "attributes": raw_attrs,
            "dimensions": dimensions,
            "layers": sorted(layers_seen),
            "entity_handles": handles_seen,
            "header": header,
            "backend": backend,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        }

    def extract(self, dxf_path: str | os.PathLike, *, doc_id: str = "") -> Any:
        """返回标准 `StructuredPageResult`（可用时为 Pydantic 模型，否则同构 dict）。"""
        return self.extract_bundle(dxf_path, doc_id=doc_id)["page_result"]


def probe_dxf(dxf_path: str | os.PathLike) -> dict[str, Any]:
    """轻量级 DXF 载体探查（供 `tizi/carrier.py` 与 `tizi/discover.py` 快速分类与图签读取）。"""
    p = Path(dxf_path)
    info: dict[str, Any] = {
        "path": str(p),
        "name": p.name,
        "format": "dxf",
        "cad_format": "dxf",
        "is_cad": True,
        "pages": 1,
        "size": p.stat().st_size if p.is_file() else 0,
        "binary_dxf": False,
        "ezdxf_available": ezdxf is not None,
        "tables": 0,
        "dimensions": 0,
        "titleblock": {},
        "kind": "drawing",
        "error": None,
    }
    if not p.is_file():
        info["error"] = "FileNotFoundError"
        return info

    try:
        with open(p, "rb") as fh:
            head = fh.read(64)
        if head.startswith(b"AutoCAD Binary DXF"):
            info["binary_dxf"] = True
            if ezdxf is None:
                info["error"] = "BinaryDxfRequiresEzdxf"
                return info
        bundle = CadDxfExtractor().extract_bundle(p)
        pr = bundle["page_result"]
        tbls = pr.tables if hasattr(pr, "tables") else pr.get("tables", [])
        tb = bundle.get("titleblock") or {}
        info["tables"] = len(tbls)
        info["dimensions"] = len(bundle.get("dimensions") or [])
        info["titleblock"] = tb
        info["backend"] = bundle.get("backend", "")
        title_str = f"{p.name} {tb.get('drawing_title', '')} {tb.get('volume_no', '')}"
        if tbls or any(kw in title_str for kw in _TABLE_HINT_KWS):
            info["kind"] = "table"
        else:
            info["kind"] = "drawing"
    except Exception as exc:  # noqa: BLE001
        info["error"] = type(exc).__name__
    return info


def extract_cad_dxf(dxf_path: str | os.PathLike, *, doc_id: str = "", prefer_ezdxf: bool = True) -> dict[str, Any]:
    """便捷入口：提取 DXF 完整解析包。"""
    return CadDxfExtractor(prefer_ezdxf=prefer_ezdxf).extract_bundle(dxf_path, doc_id=doc_id)
