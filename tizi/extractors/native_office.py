# -*- coding: utf-8 -*-
"""原生电子载体（.xlsx / .xls / .docx）P00 级零 OCR 误差直读提取器（carrier='N0_NATIVE'）。

核心原则：
1. 目录下存在原生设计院 Excel/Word 清册、杆塔明细表或勘察表时，赋予最高载体优先级 `N0_NATIVE`；
2. `.xlsx`/`.xlsm` 使用 `openpyxl(data_only=True)` 精确展开合并单元格直读原始数值与文本（零 OCR 误识）；
3. `.docx` 使用纯标准库 `zipfile + ElementTree` 解析全部表格与段落（零新增三方依赖）；
4. `.xls` 在环境安装 `xlrd` 时自动兼容直读，未安装时优雅跳过不报错；
5. 当目录无原生电子表时 100% 透明回退既有 PDF 链路，零回归风险。
"""
from __future__ import annotations

import hashlib
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from ..provenance import make_evidence, make_prov

NATIVE_OFFICE_EXTS = (".xlsx", ".xlsm", ".xls", ".docx")
_HEADER_KWS = (
    "杆塔号", "塔号", "杆号", "杆塔型号", "塔型", "呼称高", "呼高",
    "基础型号", "材料名称", "设备名称", "规格", "型号", "单位", "数量",
    "土质", "岩土", "地层", "电阻率", "线路段", "回路",
)
_TOWER_ID_RE = re.compile(r"^N?[A-Z]{1,2}\d+[A-Z]?$", re.IGNORECASE)


def _file_sha256_short(path: str) -> str:
    h = hashlib.sha256()
    st = os.stat(path)
    h.update(f"{st.st_size}:{st.st_mtime_ns}:".encode("ascii"))
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:24]


def _cell_str(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v).strip()


def _detect_header_row_idx(raw_rows: list[list[Any]], max_scan: int = 12) -> int:
    best_idx = 0
    best_hits = -1
    for i, row in enumerate(raw_rows[:max_scan]):
        joined = " ".join(_cell_str(c) for c in row if c not in (None, ""))
        if not joined:
            continue
        hits = sum(1 for k in _HEADER_KWS if k in joined)
        if hits > best_hits:
            best_hits = hits
            best_idx = i
    return best_idx if best_hits >= 1 else 0


def read_native_excel_tables(path: str) -> list[dict[str, Any]]:
    """零 OCR 误差读取 `.xlsx`/`.xlsm`/`.xls` 各工作表结构化表格（自动展开合并单元格）。"""
    ext = Path(path).suffix.lower()
    tables: list[dict[str, Any]] = []
    if ext in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(path, data_only=True)
        try:
            for ws in wb.worksheets:
                if getattr(ws, "sheet_state", "visible") != "visible":
                    continue
                max_r = min(ws.max_row or 0, 5000)
                max_c = min(ws.max_column or 0, 80)
                if max_r < 2 or max_c < 2:
                    continue
                # 预建立合并单元格左上角值索引，避免纵向/横向合并造成数据缺失
                merge_val: dict[tuple[int, int], Any] = {}
                for mr in ws.merged_cells.ranges:
                    top_v = ws.cell(mr.min_row, mr.min_col).value
                    if top_v in (None, ""):
                        continue
                    if (mr.max_row - mr.min_row) <= 200 and (mr.max_col - mr.min_col) <= 20:
                        for rr in range(mr.min_row, min(mr.max_row, max_r) + 1):
                            for cc in range(mr.min_col, min(mr.max_col, max_c) + 1):
                                merge_val[(rr, cc)] = top_v

                raw_rows: list[list[Any]] = []
                for rr in range(1, max_r + 1):
                    rvals = []
                    for cc in range(1, max_c + 1):
                        v = ws.cell(rr, cc).value
                        if v is None and (rr, cc) in merge_val:
                            v = merge_val[(rr, cc)]
                        rvals.append(v)
                    if any(x not in (None, "") for x in rvals):
                        raw_rows.append(rvals)
                if not raw_rows:
                    continue
                hdr_idx = _detect_header_row_idx(raw_rows)
                headers = [_cell_str(c) or f"col_{ci + 1}" for ci, c in enumerate(raw_rows[hdr_idx])]
                dict_rows: list[dict[str, Any]] = []
                for rvals in raw_rows[hdr_idx + 1 :]:
                    rec = {headers[ci]: rvals[ci] for ci in range(min(len(headers), len(rvals)))}
                    if any(v not in (None, "") for v in rec.values()):
                        dict_rows.append(rec)
                tables.append({
                    "sheet": ws.title,
                    "headers": headers,
                    "rows": dict_rows,
                    "n_rows": len(dict_rows),
                })
        finally:
            wb.close()
    elif ext == ".xls":
        try:
            import xlrd  # type: ignore
        except ImportError:
            return []
        wb = xlrd.open_workbook(path)
        for sh in wb.sheets():
            raw_rows = [
                [sh.cell_value(r, c) for c in range(min(sh.ncols, 80))]
                for r in range(min(sh.nrows, 5000))
            ]
            raw_rows = [r for r in raw_rows if any(_cell_str(x) for x in r)]
            if not raw_rows:
                continue
            hdr_idx = _detect_header_row_idx(raw_rows)
            headers = [_cell_str(c) or f"col_{ci + 1}" for ci, c in enumerate(raw_rows[hdr_idx])]
            dict_rows = [
                {headers[ci]: rvals[ci] for ci in range(min(len(headers), len(rvals)))}
                for rvals in raw_rows[hdr_idx + 1 :]
                if any(_cell_str(x) for x in rvals)
            ]
            tables.append({
                "sheet": sh.name,
                "headers": headers,
                "rows": dict_rows,
                "n_rows": len(dict_rows),
            })
    return tables


def read_native_docx_tables(path: str) -> dict[str, Any]:
    """纯标准库直读 `.docx` 表格与段落（零 OCR 误差、零外部依赖）。"""
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return {"tables": [], "paragraphs": []}
            root = ET.fromstring(zf.read("word/document.xml"))
    except (OSError, zipfile.BadZipFile, ET.ParseError):
        return {"tables": [], "paragraphs": []}

    paragraphs: list[str] = []
    for p in root.findall(f".//{w_ns}p"):
        txt = "".join(t.text for t in p.findall(f".//{w_ns}t") if t.text).strip()
        if txt:
            paragraphs.append(txt)

    tables: list[dict[str, Any]] = []
    for ti, tbl in enumerate(root.findall(f".//{w_ns}tbl")):
        raw_rows: list[list[str]] = []
        for tr in tbl.findall(f"./{w_ns}tr"):
            cells = [
                "".join(t.text for t in tc.findall(f".//{w_ns}t") if t.text).strip()
                for tc in tr.findall(f"./{w_ns}tc")
            ]
            if any(cells):
                raw_rows.append(cells)
        if len(raw_rows) < 2:
            continue
        hdr_idx = _detect_header_row_idx(raw_rows)
        headers = [c or f"col_{ci + 1}" for ci, c in enumerate(raw_rows[hdr_idx])]
        dict_rows = [
            {headers[ci]: rvals[ci] for ci in range(min(len(headers), len(rvals)))}
            for rvals in raw_rows[hdr_idx + 1 :]
            if any(rvals)
        ]
        tables.append({
            "table_index": ti,
            "headers": headers,
            "rows": dict_rows,
            "n_rows": len(dict_rows),
        })
    return {"tables": tables, "paragraphs": paragraphs}


def infer_native_role(name: str, headers: list[str]) -> str:
    """根据文件名与原生表头识别电子载体业务角色。"""
    n = str(name or "")
    h = " ".join(headers or [])
    if any(k in n for k in ("勘察", "岩土", "地质", "勘测")) or ("土质" in h and ("塔号" in h or "杆塔" in h)):
        return "survey"
    if any(k in n for k in ("材料清册", "材料表", "设备材料", "清册")) or ("材料名称" in h and ("数量" in h or "设计用量" in h)):
        return "materials"
    if any(k in n for k in ("杆塔明细", "塔位明细", "配置明细")) or (("杆塔号" in h or "塔号" in h) and ("塔型" in h or "杆塔型号" in h)):
        return "elec_tower" if "电气" in n else "struct_tower"
    if any(k in n for k in ("基础明细", "基础库")) or "基础型号" in h:
        return "foundation"
    if any(k in n for k in ("电阻率",)):
        return "rho"
    if any(k in n for k in ("说明书", "总说明", "设计说明")):
        return "manual"
    return "native_other"


def probe_native_office(path: str) -> dict[str, Any]:
    """探查单个原生 `.xlsx/.xls/.docx` 载体，返回 `carrier='N0_NATIVE'` 高优先级目录记录。"""
    ext = Path(path).suffix.lower()
    rec: dict[str, Any] = {
        "path": path,
        "name": os.path.basename(path),
        "format": ext.lstrip("."),
        "size": os.path.getsize(path) if os.path.exists(path) else 0,
        "carrier": "N0_NATIVE",
        "priority": 100,
        "stage_rank": 60,
        "kind": "table" if ext in (".xlsx", ".xlsm", ".xls") else "doc",
        "confidence": 0.99,
        "pages": 0,
        "tables": 0,
        "headers": [],
        "native_role": "native_other",
        "content_fp": "",
        "evidence": ["原生电子文档直读（N0_NATIVE 零 OCR 误差最高优先级）"],
        "error": None,
    }
    try:
        rec["content_fp"] = _file_sha256_short(path)
        all_headers: list[str] = []
        if ext in (".xlsx", ".xlsm", ".xls"):
            tbls = read_native_excel_tables(path)
            rec["tables"] = len(tbls)
            rec["pages"] = len(tbls)
            for t in tbls[:4]:
                all_headers.extend(t.get("headers") or [])
        elif ext == ".docx":
            dx = read_native_docx_tables(path)
            tbls = dx.get("tables") or []
            rec["tables"] = len(tbls)
            rec["pages"] = max(1, len(tbls))
            if tbls:
                rec["kind"] = "table"
                for t in tbls[:4]:
                    all_headers.extend(t.get("headers") or [])
        rec["headers"] = all_headers[:30]
        rec["native_role"] = infer_native_role(rec["name"], all_headers)
    except Exception as exc:  # noqa: BLE001
        rec["error"] = type(exc).__name__
    return rec


def _to_float_native(v: Any) -> float | None:
    """兼容 Excel 数值与 Word `.docx` 表格数字字符串（剥离千分位逗号与尾部常见单位）。"""
    if v in (None, ""):
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[,\s]", "", str(v))
    s = re.sub(r"(?:kg|t|m|mm|km|吨|公斤|米)$", "", s, flags=re.IGNORECASE)
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _is_substation_gantry(tid: str, ttype: str) -> bool:
    t_up = str(tid or "").strip().upper()
    m_up = str(ttype or "").strip().upper()
    return bool(re.match(r"^(?:AN\d+|GJ)", t_up) or "GJ-" in m_up or "构架" in m_up)


def extract_native_tower_rows(path: str, rel_path: str = "") -> list[dict[str, Any]]:
    """直接从原生 `.xlsx/.xls/.docx` 杆塔明细表零误差提取标准杆塔行列表（自动剔除变电站构架并按表头单位 kg→t 换算）。"""
    ext = Path(path).suffix.lower()
    tables = read_native_excel_tables(path) if ext in (".xlsx", ".xlsm", ".xls") else (read_native_docx_tables(path).get("tables") or [])
    rel = (rel_path or os.path.basename(path)).replace("\\", "/")
    out_rows: list[dict[str, Any]] = []

    def _pick_kv(row: dict[str, Any], kws: tuple[str, ...], *, exclude: tuple[str, ...] = ()) -> tuple[str, Any]:
        for k, v in row.items():
            ks = str(k)
            if exclude and any(ex in ks for ex in exclude):
                continue
            if any(kw in ks for kw in kws) and v not in (None, ""):
                return ks, v
        return "", None

    for tbl in tables:
        sh = str(tbl.get("sheet") or f"table_{tbl.get('table_index', 0)}")
        for r_i, row in enumerate(tbl.get("rows") or [], 1):
            _, tid_val = _pick_kv(row, ("杆塔号", "塔号", "杆号"))
            tid_raw = _cell_str(tid_val)
            if not tid_raw or not _TOWER_ID_RE.match(tid_raw):
                continue
            tid = tid_raw.upper()
            _, ttype_val = _pick_kv(row, ("杆塔型号", "塔型", "杆塔型式"))
            ttype = _cell_str(ttype_val)
            # 沟通 4.1 铁律：剔除变电站门型构架（AN0 / GJ-*），不计入有效线路杆塔
            if _is_substation_gantry(tid, ttype):
                continue

            _, call_h_raw = _pick_kv(row, ("呼称高", "呼高"))
            _, full_h_raw = _pick_kv(row, ("全高",), exclude=("基础", "护壁"))
            wt_hdr, wt_raw = _pick_kv(
                row,
                ("全重", "塔重", "单基重", "重量"),
                exclude=("螺栓", "接地", "挂件", "基础", "金具", "绝缘子", "导地线"),
            )

            call_h_v = _to_float_native(call_h_raw)
            full_h_v = _to_float_native(full_h_raw)
            wt_v = _to_float_native(wt_raw)
            wt_trace = ""
            if wt_v is not None:
                raw_wt_str = str(wt_raw or "").strip().lower()
                hdr_low = wt_hdr.lower()
                if "kg" in hdr_low or "公斤" in wt_hdr or raw_wt_str.endswith(("kg", "公斤")):
                    wt_orig = wt_v
                    wt_v = round(wt_v / 1000.0, 4)
                    wt_trace = f"{wt_hdr}={wt_orig:g} kg ÷ 1000 = {wt_v:g} t"
                else:
                    wt_v = round(wt_v, 4)
                    wt_trace = f"{wt_hdr}={wt_v:g} t"

            ev = make_evidence(f"原生电子表({sh})·第{r_i}行", rel, page=1, bbox=None, raw_text=f"{tid} | {ttype} | 呼高={call_h_raw}")
            out = {
                "杆塔号": tid,
                "杆塔型号": ttype or None,
                "呼称高": call_h_v,
                "杆塔.全高（m）": full_h_v,
                "杆塔.全重(t)": wt_v,
            }
            prov = {
                k: make_prov(
                    "native_office_extract", conf=1.0 if v is not None else 0.0,
                    status="confirmed" if v is not None else "empty",
                    machine_value=v,
                    note="原生电子表直读（N0_NATIVE 零 OCR 误差）",
                    formula_trace=wt_trace if k == "杆塔.全重(t)" else "",
                    evidences=[ev],
                )
                for k, v in out.items()
            }
            out_rows.append({"row_id": tid, "carrier": "N0_NATIVE", "out": out, "prov": prov})
    return out_rows


def extract_native_material_rows(path: str, rel_path: str = "") -> dict[str, Any]:
    """直接从原生 `.xlsx/.xls/.docx` 设备材料清册零误差提取物资明细行。"""
    ext = Path(path).suffix.lower()
    tables = read_native_excel_tables(path) if ext in (".xlsx", ".xlsm", ".xls") else (read_native_docx_tables(path).get("tables") or [])
    rel = (rel_path or os.path.basename(path)).replace("\\", "/")
    items: list[dict[str, Any]] = []

    def _pick(row: dict[str, Any], *kws: str) -> Any:
        for k, v in row.items():
            if any(kw in str(k) for kw in kws) and v not in (None, ""):
                return v
        return None

    for tbl in tables:
        sh = str(tbl.get("sheet") or f"table_{tbl.get('table_index', 0)}")
        for r_i, row in enumerate(tbl.get("rows") or [], 1):
            nm = _cell_str(_pick(row, "材料名称", "设备名称", "名称"))
            if not nm or nm in ("小计", "合计", "总计"):
                continue
            sp = _cell_str(_pick(row, "规格型号", "规格", "型号"))
            unit = _cell_str(_pick(row, "单位"))
            qty = _pick(row, "设计用量", "数量", "用量")
            qty_v = _to_float_native(qty)
            if qty_v is None and not unit:
                continue
            ev = make_evidence(f"原生电子清册({sh})·第{r_i}行", rel, page=1, bbox=None, raw_text=f"{nm} | {sp} | {qty_v} {unit}")
            items.append({
                "sheet": sh,
                "name": nm,
                "spec": sp,
                "unit": unit,
                "qty": qty_v,
                "carrier": "N0_NATIVE",
                "ev": ev,
            })
    return {"items": items, "count": len(items), "source_files": [rel], "carrier": "N0_NATIVE"}
