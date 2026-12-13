# -*- coding: utf-8 -*-
"""四层结构化文档与表格解析路由器（Tier 1 矢量 PDF -> Tier 2 RapidONNX -> Tier 3 PP-StructureV3 -> WinRT 兜底）。

核心职责：
1. 离线环境变量强守卫 `ensure_offline_ocr_env()`，杜绝静默外联 HuggingFace / ModelScope / PaddleHub；
2. 模型清单 SHA-256 完整性校验 `verify_models_manifest(models_dir)`；
3. 像素坐标到 PDF 72pt 精确反算 `pixel_bbox_to_pdf_bbox()`（P95 偏差 <= 3.0pt）；
4. 四层路由 + Tier 3 单并发锁 `threading.Semaphore(1)` + 无侧车/缺 ONNX 时 100% 优雅降级 WinRT；
5. 提供跨模块状态探针 `get_ocr_engines_status() -> dict` 供 API 路由查询。
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import tempfile
import threading
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional

try:
    import pymupdf
except ImportError:  # PyMuPDF < 1.24 兼容
    import fitz as pymupdf  # type: ignore[no-redef]
from PIL import Image

from . import ocr_layout
from .ocr_preprocess import clean_engineering_stamp, enhance_shx_strokes, tile_large_drawing
from .schemas.structured_doc import (
    ConfidenceTier,
    EngineId,
    StructuredPageResult,
    StructuredTableBlock,
    StructuredTableCell,
)

# Tier 3 PP-StructureV3 全局单并发锁（纯 CPU 防 OOM 与 WebView2 卡顿）
_PP_STRUCTURE_SEMAPHORE = threading.Semaphore(1)

_OFFLINE_ENV_DEFAULTS = {
    "HF_HUB_OFFLINE": "1",
    "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True",
    "RAPIDOCR_OFFLINE": "1",
}

_UNIT_IN_HEADER_RE = re.compile(
    r"[（(]\s*(m³|m3|m2|m²|kg|t|km|mm|cm|m|组|套|片|串|基|根|处|次|个|台|万元|元)\s*[)）]",
    re.IGNORECASE,
)


def ensure_offline_ocr_env() -> dict[str, str]:
    """强制注入离线 OCR/模型环境变量，防止第三方库在客户内网静默发起外网请求。"""
    applied: dict[str, str] = {}
    for k, v in _OFFLINE_ENV_DEFAULTS.items():
        os.environ[k] = v
        applied[k] = v
    # 纯 CPU 线程控制默认值（保护 WebView2 主界面流畅度）
    os.environ.setdefault("OMP_NUM_THREADS", "4")
    os.environ.setdefault("MKL_NUM_THREADS", "4")
    os.environ.setdefault("ORT_INTRA_OP_NUM_THREADS", "4")
    os.environ.setdefault("ORT_INTER_OP_NUM_THREADS", "1")
    return applied


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_models_manifest(models_dir: str | Path) -> dict[str, Any]:
    """校验 `models_dir/models_manifest.json` 中声明的所有离线模型文件 SHA-256 完整性。"""
    root = Path(models_dir)
    manifest_path = root / "models_manifest.json"
    if not root.is_dir():
        return {
            "ok": False,
            "manifest_found": False,
            "models_dir": str(root),
            "checked": 0,
            "missing": [],
            "mismatched": [],
            "reason": "模型目录不存在",
        }
    if not manifest_path.is_file():
        return {
            "ok": False,
            "manifest_found": False,
            "models_dir": str(root),
            "checked": 0,
            "missing": [],
            "mismatched": [],
            "reason": "缺少 models_manifest.json 清单文件",
        }

    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "manifest_found": True,
            "models_dir": str(root),
            "checked": 0,
            "missing": [],
            "mismatched": [],
            "reason": f"models_manifest.json 解析失败：{exc}",
        }

    entries: list[tuple[str, str]] = []
    if isinstance(data, dict):
        raw_list = data.get("files") or data.get("models")
        if isinstance(raw_list, list):
            for item in raw_list:
                if isinstance(item, dict) and item.get("path") and item.get("sha256"):
                    entries.append((str(item["path"]), str(item["sha256"]).strip().lower()))
        elif isinstance(raw_list, dict):
            for k, v in raw_list.items():
                if isinstance(v, str):
                    entries.append((str(k), v.strip().lower()))
                elif isinstance(v, dict) and v.get("sha256"):
                    entries.append((str(k), str(v["sha256"]).strip().lower()))
        else:
            for k, v in data.items():
                if k in ("version", "schema", "$schema", "updated_at", "description"):
                    continue
                if isinstance(v, str) and len(v.strip()) == 64:
                    entries.append((str(k), v.strip().lower()))
                elif isinstance(v, dict) and v.get("sha256"):
                    entries.append((str(k), str(v["sha256"]).strip().lower()))

    root_resolved = root.resolve()
    missing: list[str] = []
    mismatched: list[dict[str, str]] = []
    checked = 0

    for rel_path, expected_sha in entries:
        target = (root / rel_path).resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError:
            mismatched.append({
                "path": rel_path,
                "expected": expected_sha,
                "actual": "PATH_TRAVERSAL_BLOCKED",
            })
            continue
        if not target.is_file():
            missing.append(rel_path)
            continue
        actual_sha = _sha256_file(target)
        checked += 1
        if actual_sha != expected_sha:
            mismatched.append({
                "path": rel_path,
                "expected": expected_sha,
                "actual": actual_sha,
            })

    ok = (len(missing) == 0 and len(mismatched) == 0)
    reason = ""
    if missing:
        reason = f"缺失模型文件 {len(missing)} 个：{', '.join(missing[:3])}"
    elif mismatched:
        reason = f"SHA-256 校验失败 {len(mismatched)} 个：{mismatched[0]['path']}"
    return {
        "ok": ok,
        "manifest_found": True,
        "models_dir": str(root),
        "checked": checked,
        "total_declared": len(entries),
        "missing": missing,
        "mismatched": mismatched,
        "reason": reason,
    }


def pixel_bbox_to_pdf_bbox(
    px_bbox: list[Any] | tuple[Any, ...],
    dpi: float,
    page_w_pt: float,
    page_h_pt: float,
    crop_offset_pt: tuple[float, float] = (0.0, 0.0),
    *,
    stretch: tuple[float, float] = (1.0, 1.0),
    pad_px: tuple[float, float] = (0.0, 0.0),
) -> list[float]:
    """将光栅像素坐标（[x0,y0,x1,y1] 或 4 点多边形）精确反算至 PDF 72pt 坐标系。"""
    if not px_bbox:
        return [0.0, 0.0, 0.0, 0.0]
    # 兼容 4 点多边形 [[x0,y0], [x1,y1], [x2,y2], [x3,y3]] 或 8 坐标扁平数组
    if isinstance(px_bbox[0], (list, tuple)):
        xs = [float(pt[0]) for pt in px_bbox]
        ys = [float(pt[1]) for pt in px_bbox]
        rx0, ry0, rx1, ry1 = min(xs), min(ys), max(xs), max(ys)
    elif len(px_bbox) == 8:
        xs = [float(px_bbox[i]) for i in (0, 2, 4, 6)]
        ys = [float(px_bbox[i]) for i in (1, 3, 5, 7)]
        rx0, ry0, rx1, ry1 = min(xs), min(ys), max(xs), max(ys)
    elif len(px_bbox) == 4:
        rx0, ry0, rx1, ry1 = (float(v) for v in px_bbox)
    else:
        raise ValueError(f"不支持的 px_bbox 格式：{px_bbox!r}")

    scale = max(1e-6, float(dpi) / 72.0)
    sx = max(1e-6, float(stretch[0]))
    sy = max(1e-6, float(stretch[1]))
    pad_x, pad_y = float(pad_px[0]), float(pad_px[1])
    ox, oy = float(crop_offset_pt[0]), float(crop_offset_pt[1])

    x0 = ox + (rx0 - pad_x) / (scale * sx)
    y0 = oy + (ry0 - pad_y) / (scale * sy)
    x1 = ox + (rx1 - pad_x) / (scale * sx)
    y1 = oy + (ry1 - pad_y) / (scale * sy)

    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0

    pw = max(1.0, float(page_w_pt))
    ph = max(1.0, float(page_h_pt))
    x0 = max(0.0, min(pw, x0))
    x1 = max(0.0, min(pw, x1))
    y0 = max(0.0, min(ph, y0))
    y1 = max(0.0, min(ph, y1))
    return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]


class _HtmlTableParser(HTMLParser):
    """解析含 rowspan/colspan 的预测表格 HTML，产出结构化单元格布局列表。"""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[dict[str, Any]]] = []
        self._in_cell = False
        self._cur_cell: Optional[dict[str, Any]] = None
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t == "tr":
            self.rows.append([])
        elif t in ("td", "th"):
            if not self.rows:
                self.rows.append([])
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            try:
                rs = max(1, int(attr_map.get("rowspan") or 1))
            except ValueError:
                rs = 1
            try:
                cs = max(1, int(attr_map.get("colspan") or 1))
            except ValueError:
                cs = 1
            self._in_cell = True
            self._buf = []
            self._cur_cell = {
                "is_header": (t == "th"),
                "rowspan": rs,
                "colspan": cs,
                "text": "",
            }

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell and self._cur_cell is not None:
            self._cur_cell["text"] = "".join(self._buf).strip()
            self.rows[-1].append(self._cur_cell)
            self._in_cell = False
            self._cur_cell = None
            self._buf = []


def _extract_unit_from_text(text: str) -> str:
    m = _UNIT_IN_HEADER_RE.search(str(text or ""))
    return m.group(1) if m else ""


def html_and_bboxes_to_table_block(
    pred_html: str,
    cell_bboxes_pdf: Optional[list[Optional[list[float]]]] = None,
    *,
    cell_bboxes_px: Optional[list[Optional[list[float]]]] = None,
    cell_confidences: Optional[list[float]] = None,
    table_id: str = "tbl_0",
    page_index: int = 0,
    table_bbox_pdf: Optional[list[float]] = None,
    engine: EngineId = "rapid_onnx_wired",
    table_kind: str = "wired",
    stamp_cleaned: bool = False,
    confidence: float = 0.92,
    elapsed_ms: int = 0,
    clean_text_fn: Any = None,
) -> StructuredTableBlock:
    """将预测 HTML（含 rowspan/colspan）与单元格坐标列表统一组装为 `StructuredTableBlock`。"""
    parser = _HtmlTableParser()
    parser.feed(pred_html or "")
    parser.close()

    occupied: set[tuple[int, int]] = set()
    placed: list[tuple[int, int, dict[str, Any]]] = []
    max_cols = 0

    for r_idx, row_cells in enumerate(parser.rows):
        c_idx = 0
        for cell_info in row_cells:
            while (r_idx, c_idx) in occupied:
                c_idx += 1
            rs = int(cell_info["rowspan"])
            cs = int(cell_info["colspan"])
            for dr in range(rs):
                for dc in range(cs):
                    occupied.add((r_idx + dr, c_idx + dc))
            placed.append((r_idx, c_idx, cell_info))
            max_cols = max(max_cols, c_idx + cs)
            c_idx += cs

    n_rows = max((r + int(info["rowspan"]) for r, _, info in placed), default=0)

    # 识别表头行（优先 th 行，否则首行含跨列/表头特征的行）
    header_row_limit = 0
    for r_idx, row_cells in enumerate(parser.rows[:3]):
        if any(c.get("is_header") for c in row_cells):
            header_row_limit = r_idx + 1
        elif r_idx == 0 and n_rows >= 2:
            header_row_limit = 1
        elif r_idx == 1 and header_row_limit == 1 and any(
            int(info["colspan"]) > 1 for r, _, info in placed if r == 0
        ):
            header_row_limit = 2

    # 按列构建 header_path 与 unit
    col_headers: dict[int, list[str]] = {c: [] for c in range(max_cols)}
    for r, c, info in placed:
        if r < header_row_limit:
            txt = str(info["text"] or "").strip()
            if txt:
                for dc in range(int(info["colspan"])):
                    col_list = col_headers.setdefault(c + dc, [])
                    if txt not in col_list:
                        col_list.append(txt)

    def aligned(items, idx, row, col):
        if not items:
            return None
        if len(items) == len(placed):
            return items[idx]
        if len(items) == n_rows * max_cols:
            return items[row * max_cols + col]
        # 丢占位后无法可靠判断缺的是哪一格，禁止顺序错配。
        return None

    cells: list[StructuredTableCell] = []
    for idx, (r, c, info) in enumerate(placed):
        raw_txt = str(info["text"] or "").strip()
        hpath = list(col_headers.get(c) or [])
        col_hint = " ".join(hpath)
        if callable(clean_text_fn):
            try:
                clean_txt = clean_text_fn(raw_txt, col_hint=col_hint)
            except TypeError:
                clean_txt = clean_text_fn(raw_txt)
        else:
            clean_txt = raw_txt
        unit = _extract_unit_from_text(col_hint) or _extract_unit_from_text(clean_txt)
        bp_pdf = aligned(cell_bboxes_pdf, idx, r, c) or None
        bp_px = aligned(cell_bboxes_px, idx, r, c) or None
        score = aligned(cell_confidences, idx, r, c)
        if bp_pdf and (bp_pdf[2] <= bp_pdf[0] or bp_pdf[3] <= bp_pdf[1]):
            bp_pdf = None
        cells.append(
            StructuredTableCell(
                row=r,
                col=c,
                rowspan=int(info["rowspan"]),
                colspan=int(info["colspan"]),
                header_path=hpath if r >= header_row_limit else [],
                unit=unit,
                text=clean_txt,
                raw_text=raw_txt,
                bbox_pdf=bp_pdf,
                bbox_px=bp_px,
                confidence=min(1.0, max(0.0, float(score if score is not None else confidence))) if bp_pdf else 0.0,
                engine=engine,
                stamp_cleaned=stamp_cleaned,
            )
        )

    eff_table_bbox = table_bbox_pdf
    if not eff_table_bbox:
        valid_boxes = [c.bbox_pdf for c in cells if c.bbox_pdf is not None]
        if valid_boxes:
            eff_table_bbox = [
                min(b[0] for b in valid_boxes),
                min(b[1] for b in valid_boxes),
                max(b[2] for b in valid_boxes),
                max(b[3] for b in valid_boxes),
            ]
        else:
            eff_table_bbox = [0.0, 0.0, 0.0, 0.0]

    headers_rows: list[list[str]] = []
    if header_row_limit > 0 and max_cols > 0:
        for hr in range(header_row_limit):
            row_vals = [""] * max_cols
            for r, c, info in placed:
                if r == hr:
                    for dc in range(int(info["colspan"])):
                        if c + dc < max_cols:
                            row_vals[c + dc] = str(info["text"] or "").strip()
            headers_rows.append(row_vals)

    blk = StructuredTableBlock(
        table_id=table_id,
        page_index=page_index,
        bbox_pdf=eff_table_bbox,
        rows=n_rows,
        cols=max_cols,
        cells=cells,
        html=pred_html or "",
        engine=engine,
        confidence=float(confidence),
        table_kind=table_kind if table_kind in ("wired", "wireless", "dxf_grid", "acad_table", "vector_grid") else "wired",
        headers=headers_rows,
        elapsed_ms=int(elapsed_ms),
    )
    if not blk.html:
        blk.html = blk.to_html(rebuild=True)
    blk.markdown = blk.to_markdown(rebuild=True)
    return blk


def _probe_import(module_name: str) -> tuple[bool, str]:
    try:
        mod = __import__(module_name)
        ver = str(getattr(mod, "__version__", "") or "installed")
        return True, ver
    except Exception:  # noqa: BLE001
        return False, ""


def _default_models_dir() -> Path:
    env_dir = os.environ.get("POWERCOST_MODELS_DIR") or os.environ.get("PCA_MODELS_DIR")
    if env_dir:
        return Path(env_dir)
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        cand = Path(local_app) / "PowerCostAgent" / "models" / "rapid_onnx"
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent.parent / "runtime" / "models" / "rapid_onnx"


def _get_lazy_mcp_bridge(explicit_bridge: Any = None) -> Any:
    if explicit_bridge is not None:
        return explicit_bridge
    try:
        from .mcp import get_mcp_bridge  # type: ignore[import-not-found]

        return get_mcp_bridge()
    except Exception:  # noqa: BLE001
        return None


def _call_bridge_tool(bridge: Any, server_id: str, tool_name: str, arguments: dict[str, Any]) -> tuple[bool, Any, str]:
    """兼容两种 McpBridgeManager.call_tool 签名，统一返回 (ok, data, error_msg)。"""
    if bridge is None or not hasattr(bridge, "call_tool"):
        return False, None, "MCP bridge unavailable"
    fn = bridge.call_tool
    try:
        sig = inspect.signature(fn)
        kwargs = {}
        image_path = arguments.get("image_path") or arguments.get("input")
        if image_path:
            path = Path(image_path)
            if not path.is_file() or path.is_symlink() or ".." in path.parts:
                return False, None, "无效裁片路径"
            if "allowed_roots" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                # 文件本身是允许根，绝不向侧车开放整个系统临时目录。
                kwargs["allowed_roots"] = [str(path.resolve())]
        pos_params = [
            p for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if len(pos_params) >= 3 and pos_params[0].name in ("server_id", "server"):
            res = fn(server_id, tool_name, arguments, **kwargs)
        else:
            qualified = f"mcp__{server_id}__{tool_name}"
            res = fn(qualified, arguments, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return False, None, str(exc)

    if res is None:
        return False, None, "empty bridge response"
    if hasattr(res, "ok"):
        if bool(getattr(res, "ok")):
            return True, getattr(res, "data", None), ""
        return False, getattr(res, "data", None), str(getattr(res, "summary", "") or getattr(res, "code", "error"))
    if isinstance(res, dict):
        if res.get("ok") is False or res.get("error"):
            return False, res, str(res.get("error") or res.get("summary") or "mcp_error")
        return True, res.get("data", res), ""
    return True, res, ""


def _bridge_server_available(bridge: Any, candidate_ids: tuple[str, ...]) -> Optional[str]:
    if bridge is None:
        return None
    servers = []
    for meth in ("list_servers", "health_snapshot"):
        if hasattr(bridge, meth):
            try:
                servers = getattr(bridge, meth)() or []
                break
            except Exception:  # noqa: BLE001
                servers = []
    if not isinstance(servers, list):
        return None
    for s in servers:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("id") or s.get("server_id") or "")
        if sid in candidate_ids and s.get("enabled", True):
            cstate = str(s.get("circuit_state") or "closed").lower()
            if cstate != "open":
                return sid
    return None


def _text_garble_ratio(text: str) -> float:
    s = (text or "").strip()
    if not s:
        return 1.0
    bad = sum(1 for ch in s if ch == "\ufffd" or (0xE000 <= ord(ch) <= 0xF8FF))
    return bad / max(1, len(s))


def _load_integrations_cfg(rules_cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """安全加载 `rules.aux_20261208.yaml` 中的 `integrations:` 特性开关段（异常兜底空字典）。"""
    if isinstance(rules_cfg, dict):
        integ = rules_cfg.get("integrations")
        if isinstance(integ, dict):
            return integ
        if any(k in rules_cfg for k in ("enable_rapid_onnx", "enable_pp_structure_v3", "ocr", "cad", "mcp")):
            return rules_cfg
        return {}
    try:
        from .aux_rules import load_aux_rules

        cfg = load_aux_rules() or {}
        integ = cfg.get("integrations")
        return integ if isinstance(integ, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _normalize_engine_pref(raw: Optional[str]) -> str:
    val = str(raw or "auto").strip().lower()
    if val in ("winrt_only", "winrt", "winrt_ocr", "windows_ocr"):
        return "winrt_ocr"
    if val in ("pp_structure_v3", "pp-structure-v3", "ppv3"):
        return "pp_structure_v3"
    if val in ("rapid_onnx", "rapid_onnx_wired", "rapid_onnx_slanet", "onnx"):
        return "rapid_onnx"
    if val in ("pdf_plumber", "pdfplumber"):
        return "pdf_plumber"
    if val in ("pdf_vector_grid", "pymupdf"):
        return "pdf_vector_grid"
    return "auto"


class StructuredOcrRouter:
    """四层结构化文档与表格解析路由器（矢量 PDF → RapidONNX → PP-StructureV3 → WinRT 兜底）。"""

    PP_STRUCTURE_LOCK = _PP_STRUCTURE_SEMAPHORE

    def __init__(
        self,
        mcp_bridge: Any = None,
        *,
        preferred_engine: Optional[str] = None,
        models_dir: Optional[str] = None,
        enable_pdfplumber: bool = True,
        rules_cfg: Optional[dict[str, Any]] = None,
    ) -> None:
        ensure_offline_ocr_env()
        integ = _load_integrations_cfg(rules_cfg)
        ocr_cfg = integ.get("ocr") if isinstance(integ.get("ocr"), dict) else {}

        self.mcp_bridge = mcp_bridge
        self.enable_rapid_onnx = bool(integ.get("enable_rapid_onnx", True))
        self.enable_pp_structure_v3 = bool(integ.get("enable_pp_structure_v3", False))
        self.default_clean_red_stamp = bool(ocr_cfg.get("clean_red_stamp", True))
        self.default_shx_target_dpi = int(ocr_cfg.get("shx_target_dpi", 350) or 350)
        self.default_max_tile_side_px = int(ocr_cfg.get("max_tile_side_px", 1500) or 1500)

        raw_pref = preferred_engine if preferred_engine is not None else ocr_cfg.get("engine", "auto")
        self.preferred_engine = _normalize_engine_pref(raw_pref)
        if not self.enable_rapid_onnx and self.preferred_engine in ("rapid_onnx",):
            self.preferred_engine = "winrt_ocr"

        self.models_dir = Path(models_dir) if models_dir else _default_models_dir()
        self.enable_pdfplumber = bool(enable_pdfplumber)
        self._inproc_rapid_ocr: Any = None
        self._inproc_rapid_checked = False
        self._inproc_table_engine: Any = None
        self._inproc_table_checked = False

    def _get_bridge(self) -> Any:
        return _get_lazy_mcp_bridge(self.mcp_bridge)

    def foundation_grid_recognizer(self):
        """仅本机 RapidOCR 支持逐格读数，保留已配置侧车的优先权。"""
        if not self.enable_rapid_onnx or self.preferred_engine not in ("auto", "rapid_onnx"):
            return None
        if _bridge_server_available(self._get_bridge(), ("rapid_onnx_ocr", "ocr_cad_sidecar", "ocr-cad-sidecar")):
            return None
        return getattr(self._get_inproc_rapid_ocr(), "text_recognizer", None)

    def has_structured_engine(self, *, require_tables=False) -> bool:
        """零渲染开销探测当前是否有可用的 Tier 2 (RapidONNX/侧车) 或 Tier 3 (PP-StructureV3) 引擎。"""
        if self.preferred_engine == "winrt_ocr":
            return False
        bridge = self._get_bridge()
        if (
            self.enable_pp_structure_v3
            and self.preferred_engine == "pp_structure_v3"
            and _bridge_server_available(bridge, ("pp_structure_v3", "pp-structure-v3", "paddleocr_mcp"))
        ):
            return True
        if not self.enable_rapid_onnx:
            return False
        if _bridge_server_available(bridge, ("rapid_onnx_ocr", "ocr_cad_sidecar", "ocr-cad-sidecar")):
            return True
        if not require_tables and self._get_inproc_rapid_ocr() is not None:
            return True
        tbl_eng, _ = self._get_inproc_table_engine()
        return tbl_eng is not None

    def _get_inproc_rapid_ocr(self) -> Any:
        if not self._inproc_rapid_checked:
            self._inproc_rapid_checked = True
            for mod_name in ("rapidocr", "rapidocr_onnxruntime"):
                try:
                    mod = __import__(mod_name)
                    cls = getattr(mod, "RapidOCR", None)
                    if cls is not None:
                        self._inproc_rapid_ocr = cls()
                        break
                except Exception:  # noqa: BLE001
                    continue
        return self._inproc_rapid_ocr

    def _get_inproc_table_engine(self) -> tuple[Any, EngineId]:
        if not self._inproc_table_checked:
            self._inproc_table_checked = True
            for mod_name, cls_name, eng_id in (
                ("wired_table_rec", "WiredTableRecognition", "rapid_onnx_wired"),
                ("rapid_table", "RapidTable", "rapid_onnx_slanet"),
            ):
                try:
                    mod = __import__(mod_name)
                    cls = getattr(mod, cls_name, None)
                    if cls is not None:
                        self._inproc_table_engine = (cls(), eng_id)
                        break
                except Exception:  # noqa: BLE001
                    continue
        if self._inproc_table_engine is not None:
            return self._inproc_table_engine
        return None, "rapid_onnx_wired"

    # ------------------------------------------------------------------
    # Tier 1: 原生数字 PDF 表格提取（PyMuPDF + 可选 pdfplumber）
    # ------------------------------------------------------------------
    def _try_tier1_vector(
        self,
        pdf_path: str,
        page_index: int,
        *,
        doc_id: str,
        clip_bbox_pdf: Optional[list[float]],
        width_pt: float,
        height_pt: float,
        t0: float,
    ) -> Optional[StructuredPageResult]:
        from .ocr_local import clean_ocr_engineering_text

        try:
            with pymupdf.open(pdf_path) as doc:
                pg = doc[page_index]
                clip_rect = pymupdf.Rect(*clip_bbox_pdf) if clip_bbox_pdf else None
                raw_txt = pg.get_text("text", clip=clip_rect) or ""
                if len(raw_txt.strip()) < 6 or _text_garble_ratio(raw_txt) >= 0.25:
                    return None
                words = pg.get_text("words", clip=clip_rect) or []
        except Exception:  # noqa: BLE001
            return None

        tables: list[StructuredTableBlock] = []
        engine_used: EngineId = "pdf_vector_grid"

        # 1a) 可选 pdfplumber 提取精确矢量单元格框
        if self.enable_pdfplumber and self.preferred_engine in ("auto", "pdf_plumber"):
            try:
                import pdfplumber  # type: ignore[import-not-found]

                with pdfplumber.open(pdf_path) as pdoc:
                    ppg = pdoc.pages[page_index]
                    if clip_bbox_pdf:
                        ppg = ppg.crop(tuple(clip_bbox_pdf))
                    found_tables = ppg.find_tables() or []
                    for ti, ft in enumerate(found_tables):
                        extracted = ft.extract() or []
                        if not extracted:
                            continue
                        tb = [round(float(v), 2) for v in ft.bbox]
                        row_objs = getattr(ft, "rows", None) or []
                        cells: list[StructuredTableCell] = []
                        n_rows = len(extracted)
                        n_cols = max((len(r) for r in extracted), default=0)
                        for ri, row_vals in enumerate(extracted):
                            r_cells_bbox = row_objs[ri].cells if ri < len(row_objs) else []
                            for ci, val in enumerate(row_vals):
                                raw_s = str(val or "").strip()
                                clean_s = clean_ocr_engineering_text(raw_s)
                                cb = None
                                if ci < len(r_cells_bbox) and r_cells_bbox[ci] is not None:
                                    cb = [round(float(x), 2) for x in r_cells_bbox[ci]]
                                cells.append(
                                    StructuredTableCell(
                                        row=ri,
                                        col=ci,
                                        text=clean_s,
                                        raw_text=raw_s,
                                        bbox_pdf=cb,
                                        confidence=0.99,
                                        engine="pdf_plumber",
                                    )
                                )
                        blk = StructuredTableBlock(
                            table_id=f"p{page_index + 1}_plumber_{ti}",
                            page_index=page_index,
                            bbox_pdf=tb,
                            rows=n_rows,
                            cols=n_cols,
                            cells=cells,
                            engine="pdf_plumber",
                            confidence=0.99,
                            table_kind="vector_grid",
                        )
                        blk.html = blk.to_html(rebuild=True)
                        blk.markdown = blk.to_markdown(rebuild=True)
                        tables.append(blk)
                    if tables:
                        engine_used = "pdf_plumber"
            except Exception:  # noqa: BLE001
                tables = []

        # 1b) 若 pdfplumber 未启用或未命中，则回退 PyMuPDF + GridCellExtractor
        if not tables:
            try:
                from .grid_parser import GridCellExtractor

                grid = GridCellExtractor.extract_page(pdf_path, page_index)
                row_items = [r for r in (grid.get("rows") or []) if r.get("kind", "row") == "row"]
                if row_items:
                    cells = []
                    max_c = 0
                    for ri, r_obj in enumerate(row_items):
                        for c_obj in r_obj.get("cells") or []:
                            ci = int(c_obj.get("col_idx", 0))
                            cspan = int(c_obj.get("col_span", 1))
                            if cspan <= 0:
                                continue
                            raw_s = str(c_obj.get("text") or "").strip()
                            cb = c_obj.get("bbox")
                            if clip_bbox_pdf and cb:
                                cx = (cb[0] + cb[2]) / 2.0
                                cy = (cb[1] + cb[3]) / 2.0
                                if not (
                                    clip_bbox_pdf[0] - 2 <= cx <= clip_bbox_pdf[2] + 2
                                    and clip_bbox_pdf[1] - 2 <= cy <= clip_bbox_pdf[3] + 2
                                ):
                                    continue
                            cells.append(
                                StructuredTableCell(
                                    row=ri,
                                    col=ci,
                                    colspan=max(1, cspan),
                                    text=clean_ocr_engineering_text(raw_s),
                                    raw_text=raw_s,
                                    bbox_pdf=cb,
                                    confidence=0.98,
                                    engine="pdf_vector_grid",
                                )
                            )
                            max_c = max(max_c, ci + max(1, cspan))
                    if cells:
                        valid_boxes = [c.bbox_pdf for c in cells if c.bbox_pdf]
                        tb = (
                            [
                                min(b[0] for b in valid_boxes),
                                min(b[1] for b in valid_boxes),
                                max(b[2] for b in valid_boxes),
                                max(b[3] for b in valid_boxes),
                            ]
                            if valid_boxes
                            else (clip_bbox_pdf or [0.0, 0.0, width_pt, height_pt])
                        )
                        blk = StructuredTableBlock(
                            table_id=f"p{page_index + 1}_vgrid_0",
                            page_index=page_index,
                            bbox_pdf=tb,
                            rows=len(row_items),
                            cols=max_c,
                            cells=cells,
                            engine="pdf_vector_grid",
                            confidence=0.98,
                            table_kind="vector_grid",
                        )
                        blk.html = blk.to_html(rebuild=True)
                        blk.markdown = blk.to_markdown(rebuild=True)
                        tables.append(blk)
            except Exception:  # noqa: BLE001
                pass

        text_blocks = [
            {
                "text": clean_ocr_engineering_text(str(w[4])),
                "bbox_pdf": [round(float(w[0]), 2), round(float(w[1]), 2), round(float(w[2]), 2), round(float(w[3]), 2)],
                "conf": 0.99,
            }
            for w in words
            if str(w[4]).strip()
        ]
        res = StructuredPageResult(
            source_file=str(pdf_path),
            doc_id=doc_id,
            page_index=page_index,
            width_pt=width_pt,
            height_pt=height_pt,
            dpi=72,
            carrier_tier="tier1_vector",
            engine=engine_used,
            confidence_tier="direct_extract",
            tables=tables,
            text_blocks=text_blocks,
            stamp_cleaned=False,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
        )
        res.markdown = res.to_markdown(rebuild=True)
        return res

    # ------------------------------------------------------------------
    # Tier 3: PP-StructureV3 可选高精 Sidecar（全局单并发锁）
    # ------------------------------------------------------------------
    def _try_tier3_pp_structure(
        self,
        img_path: str,
        *,
        source_file: str,
        doc_id: str,
        page_index: int,
        dpi: int,
        width_pt: float,
        height_pt: float,
        crop_offset_pt: tuple[float, float],
        stamp_cleaned: bool,
        t0: float,
    ) -> Optional[StructuredPageResult]:
        from .ocr_local import clean_ocr_engineering_text

        bridge = self._get_bridge()
        srv_id = _bridge_server_available(bridge, ("pp_structure_v3", "pp-structure-v3", "paddleocr_mcp"))
        if not srv_id:
            return None

        acquired = self.PP_STRUCTURE_LOCK.acquire(timeout=30.0)
        if not acquired:
            return None
        try:
            ok, data, _err = _call_bridge_tool(bridge, srv_id, "PP-StructureV3", {"input": img_path})
            if not ok or not isinstance(data, dict):
                return None
            tables: list[StructuredTableBlock] = []
            raw_tables = data.get("table_res_list") or data.get("tables") or []
            for ti, rt in enumerate(raw_tables):
                if not isinstance(rt, dict):
                    continue
                pred_html = str(rt.get("pred_html") or rt.get("html") or "")
                raw_cboxes = rt.get("cell_box_list") or rt.get("cell_bboxes") or []
                pdf_cboxes = [
                    pixel_bbox_to_pdf_bbox(cb, dpi, width_pt, height_pt, crop_offset_pt) if cb else None
                    for cb in raw_cboxes
                ]
                tbox_raw = rt.get("bbox")
                tbox_pdf = (
                    pixel_bbox_to_pdf_bbox(tbox_raw, dpi, width_pt, height_pt, crop_offset_pt)
                    if tbox_raw
                    else None
                )
                blk = html_and_bboxes_to_table_block(
                    pred_html,
                    pdf_cboxes,
                    cell_confidences=rt.get("cell_confidences"),
                    table_id=f"p{page_index + 1}_ppv3_{ti}",
                    page_index=page_index,
                    table_bbox_pdf=tbox_pdf,
                    engine="pp_structure_v3",
                    table_kind="wired",
                    stamp_cleaned=stamp_cleaned,
                    confidence=0.95,
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    clean_text_fn=clean_ocr_engineering_text,
                )
                tables.append(blk)

            text_blocks = []
            for tb in data.get("text_blocks") or data.get("parsing_res_list") or []:
                if not isinstance(tb, dict):
                    continue
                txt = clean_ocr_engineering_text(str(tb.get("text") or tb.get("block_content") or "").strip())
                if not txt:
                    continue
                braw = tb.get("bbox") or tb.get("block_bbox")
                bpdf = pixel_bbox_to_pdf_bbox(braw, dpi, width_pt, height_pt, crop_offset_pt) if braw else None
                text_blocks.append({"text": txt, "bbox_pdf": bpdf, "conf": float(tb.get("conf", 0.94))})

            res = StructuredPageResult(
                source_file=source_file,
                doc_id=doc_id,
                page_index=page_index,
                width_pt=width_pt,
                height_pt=height_pt,
                dpi=dpi,
                carrier_tier="tier3_sidecar",
                engine="pp_structure_v3",
                confidence_tier="ai_multi_step",
                tables=tables,
                text_blocks=text_blocks,
                stamp_cleaned=stamp_cleaned,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )
            res.markdown = res.to_markdown(rebuild=True)
            return res
        except Exception:  # noqa: BLE001
            return None
        finally:
            self.PP_STRUCTURE_LOCK.release()

    # ------------------------------------------------------------------
    # Tier 2: RapidONNX（进程内 ONNX 或 ocr_cad_sidecar MCP）
    # ------------------------------------------------------------------
    def _try_tier2_rapid_onnx(
        self,
        img: Image.Image,
        img_path: str,
        *,
        source_file: str,
        doc_id: str,
        page_index: int,
        dpi: int,
        width_pt: float,
        height_pt: float,
        crop_offset_pt: tuple[float, float],
        stamp_cleaned: bool,
        table_mode: str,
        t0: float,
    ) -> Optional[StructuredPageResult]:
        from .ocr_local import clean_ocr_engineering_text

        # 2a) 优先走 MCP Sidecar（内存与 numpy 隔离）
        bridge = self._get_bridge()
        srv_id = _bridge_server_available(bridge, ("rapid_onnx_ocr", "ocr_cad_sidecar", "ocr-cad-sidecar"))
        if srv_id:
            tool_name = "ocr_parse_table_region" if table_mode in ("wired", "wireless") else "ocr_parse_page"
            ok, data, _err = _call_bridge_tool(
                bridge,
                srv_id,
                tool_name,
                {"image_path": img_path, "table_mode": table_mode, "dpi": dpi},
            )
            if ok and isinstance(data, dict) and data.get("available", True):
                eng_raw = str(data.get("engine") or "rapid_onnx_wired")
                eng: EngineId = (
                    eng_raw
                    if eng_raw in ("rapid_onnx", "rapid_onnx_wired", "rapid_onnx_slanet", "rapid_onnx_slaneXt")
                    else "rapid_onnx_wired"
                )
                tables: list[StructuredTableBlock] = []
                for ti, rt in enumerate(data.get("tables") or []):
                    if not isinstance(rt, dict):
                        continue
                    pred_html = str(rt.get("pred_html") or rt.get("html") or "")
                    raw_cboxes = rt.get("cell_bboxes") or rt.get("cell_box_list") or []
                    pdf_cboxes = [
                        pixel_bbox_to_pdf_bbox(cb, dpi, width_pt, height_pt, crop_offset_pt) if cb else None
                        for cb in raw_cboxes
                    ]
                    tbox_raw = rt.get("bbox_px") or rt.get("bbox")
                    tbox_pdf = (
                        pixel_bbox_to_pdf_bbox(tbox_raw, dpi, width_pt, height_pt, crop_offset_pt)
                        if tbox_raw
                        else None
                    )
                    blk = html_and_bboxes_to_table_block(
                        pred_html,
                        pdf_cboxes,
                        cell_confidences=rt.get("cell_confidences"),
                        table_id=f"p{page_index + 1}_onnx_{ti}",
                        page_index=page_index,
                        table_bbox_pdf=tbox_pdf,
                        engine=eng,
                        table_kind="wireless" if table_mode == "wireless" else "wired",
                        stamp_cleaned=stamp_cleaned,
                        confidence=float(rt.get("confidence", 0.92)),
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                        clean_text_fn=clean_ocr_engineering_text,
                    )
                    tables.append(blk)

                text_blocks = []
                for tb in data.get("text_blocks") or data.get("lines") or []:
                    if not isinstance(tb, dict):
                        continue
                    txt = clean_ocr_engineering_text(str(tb.get("text") or "").strip())
                    if not txt:
                        continue
                    braw = tb.get("bbox_px") or tb.get("bbox")
                    bpdf = pixel_bbox_to_pdf_bbox(braw, dpi, width_pt, height_pt, crop_offset_pt) if braw else None
                    text_blocks.append({"text": txt, "bbox_pdf": bpdf, "conf": float(tb.get("conf", 0.9))})

                regions = []
                for rg in data.get("regions") or []:
                    if not isinstance(rg, dict):
                        continue
                    braw = rg.get("bbox_px") or rg.get("bbox")
                    if braw:
                        regions.append({
                            "kind": str(rg.get("kind") or "table"),
                            "bbox_pdf": pixel_bbox_to_pdf_bbox(braw, dpi, width_pt, height_pt, crop_offset_pt),
                            "conf": float(rg.get("conf", 0.9)),
                        })

                if tables or text_blocks or regions:
                    res = StructuredPageResult(
                        source_file=source_file,
                        doc_id=doc_id,
                        page_index=page_index,
                        width_pt=width_pt,
                        height_pt=height_pt,
                        dpi=dpi,
                        carrier_tier="tier2_onnx",
                        engine=eng,
                        confidence_tier="direct_extract" if tables else "ai_multi_step",
                        tables=tables,
                        text_blocks=text_blocks,
                        regions=regions,
                        stamp_cleaned=stamp_cleaned,
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    )
                    res.markdown = res.to_markdown(rebuild=True)
                    return res

        # 2b) 进程内 RapidOCR / wired_table_rec / RapidTable（若当前 Python 环境已安装）
        rapid_ocr = self._get_inproc_rapid_ocr()
        tbl_eng, tbl_eng_id = self._get_inproc_table_engine()
        if rapid_ocr is None and tbl_eng is None:
            return None

        tables = []
        text_blocks = []
        tiles = tile_large_drawing(img, max_side=self.default_max_tile_side_px, overlap=80)
        for tile in tiles:
            ox_px, oy_px = int(tile["offset_x"]), int(tile["offset_y"])
            tile_im: Image.Image = tile["image"]
            # RapidTable 0.x 直接读取 shape，RapidOCR 1.x 也需要 BGR ndarray。
            # 仅在加载这些可选引擎后引入 numpy，保留纯 Pillow 回退。
            tile_input = tile_im
            if any(type(engine).__module__.split(".")[0] in ("rapidocr_onnxruntime", "rapid_table", "wired_table_rec", "rapidocr")
                   for engine in (tbl_eng, rapid_ocr) if engine is not None):
                import numpy as np
                tile_input = np.ascontiguousarray(np.asarray(tile_im.convert("RGB"))[:, :, ::-1])
            if tbl_eng is not None:
                try:
                    t_res = tbl_eng(tile_input)
                    pred_html = ""
                    cell_boxes_raw: list[Any] = []
                    if isinstance(t_res, tuple) and len(t_res) >= 1:
                        pred_html = str(t_res[0] or "")
                        if len(t_res) >= 3 and (isinstance(t_res[2], (list, tuple)) or hasattr(t_res[2], "tolist")):
                            cell_boxes_raw = list(t_res[2])
                    elif hasattr(t_res, "pred_html"):
                        pred_html = str(getattr(t_res, "pred_html") or "")
                        cell_boxes_raw = list(t_res.cell_bboxes) if getattr(t_res, "cell_bboxes", None) is not None else []
                    if pred_html:
                        shifted_pdf = []
                        for cb in cell_boxes_raw:
                            if hasattr(cb, "tolist"):
                                cb = cb.tolist()
                            if not cb:
                                shifted_pdf.append(None)
                                continue
                            if len(cb) == 8:
                                cb = list(zip(cb[::2], cb[1::2]))
                            if isinstance(cb[0], (list, tuple)):
                                shifted = [[float(p[0]) + ox_px, float(p[1]) + oy_px] for p in cb]
                            else:
                                shifted = [
                                    float(cb[0]) + ox_px,
                                    float(cb[1]) + oy_px,
                                    float(cb[2]) + ox_px,
                                    float(cb[3]) + oy_px,
                                ]
                            shifted_pdf.append(
                                pixel_bbox_to_pdf_bbox(shifted, dpi, width_pt, height_pt, crop_offset_pt)
                            )
                        tables.append(
                            html_and_bboxes_to_table_block(
                                pred_html,
                                shifted_pdf,
                                table_id=f"p{page_index + 1}_inproc_{tile['tile_id']}",
                                page_index=page_index,
                                engine=tbl_eng_id,
                                table_kind="wireless" if table_mode == "wireless" else "wired",
                                stamp_cleaned=stamp_cleaned,
                                clean_text_fn=clean_ocr_engineering_text,
                            )
                        )
                except Exception:  # noqa: BLE001
                    pass

            if rapid_ocr is not None:
                try:
                    ocr_out = rapid_ocr(tile_input)
                    items = ocr_out[0] if isinstance(ocr_out, tuple) else ocr_out
                    if getattr(ocr_out, "txts", None) is not None:
                        items = zip(ocr_out.boxes, ocr_out.txts, ocr_out.scores)
                    for it in items or []:
                        if not isinstance(it, (list, tuple)) or len(it) < 2:
                            continue
                        box_raw, txt_raw = it[0], it[1]
                        if hasattr(box_raw, "tolist"):
                            box_raw = box_raw.tolist()
                        conf = float(it[2]) if len(it) >= 3 else 0.9
                        txt = clean_ocr_engineering_text(str(txt_raw or "").strip())
                        if not txt:
                            continue
                        if isinstance(box_raw, (list, tuple)) and box_raw:
                            if isinstance(box_raw[0], (list, tuple)):
                                shifted = [[float(p[0]) + ox_px, float(p[1]) + oy_px] for p in box_raw]
                            else:
                                shifted = [
                                    float(box_raw[0]) + ox_px,
                                    float(box_raw[1]) + oy_px,
                                    float(box_raw[2]) + ox_px,
                                    float(box_raw[3]) + oy_px,
                                ]
                            bpdf = pixel_bbox_to_pdf_bbox(shifted, dpi, width_pt, height_pt, crop_offset_pt)
                        else:
                            bpdf = None
                        text_blocks.append({"text": txt, "bbox_pdf": bpdf, "conf": round(conf, 4)})
                except Exception:  # noqa: BLE001
                    pass

        if not tables and not text_blocks:
            return None
        res = StructuredPageResult(
            source_file=source_file,
            doc_id=doc_id,
            page_index=page_index,
            width_pt=width_pt,
            height_pt=height_pt,
            dpi=dpi,
            carrier_tier="tier2_onnx",
            engine=tbl_eng_id if tables else "rapid_onnx",
            confidence_tier="direct_extract" if tables else "ai_multi_step",
            tables=tables,
            text_blocks=text_blocks,
            stamp_cleaned=stamp_cleaned,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
        )
        res.markdown = res.to_markdown(rebuild=True)
        return res

    # ------------------------------------------------------------------
    # 兜底: 现有 WinRT (tizi/ocr_layout.py) 100% 平滑降级
    # ------------------------------------------------------------------
    def _fallback_winrt_pdf(
        self,
        pdf_path: str,
        page_index: int,
        *,
        doc_id: str,
        clip_bbox_pdf: Optional[list[float]],
        dpi: int,
        width_pt: float,
        height_pt: float,
        stamp_cleaned: bool,
        warnings: list[str],
        t0: float,
    ) -> StructuredPageResult:
        from .ocr_local import clean_ocr_engineering_text

        lines: list[dict[str, Any]] = []
        try:
            if ocr_layout.available():
                if clip_bbox_pdf:
                    rect = (
                        float(clip_bbox_pdf[0]),
                        float(clip_bbox_pdf[1]),
                        float(clip_bbox_pdf[2]),
                        float(clip_bbox_pdf[3]),
                    )
                    res_list = ocr_layout.ocr_pdf_regions(pdf_path, [(page_index, rect)], dpi=min(dpi, 400))
                    lines = list((res_list[0] if res_list else None) or [])
                else:
                    res_map = ocr_layout.ocr_pdf_pages(pdf_path, [page_index], dpi=min(dpi, 300))
                    lines = list(res_map.get(page_index) or [])
            else:
                warnings.append("WinRT OCR 在当前平台不可用，返回空文本兜底")
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"WinRT 降级识别异常（已吞并防 500）：{exc}")

        text_blocks = []
        for ln in lines:
            txt = clean_ocr_engineering_text(str(ln.get("text") or "").strip())
            if not txt:
                continue
            bpdf = [
                round(float(ln.get("x0", 0.0)), 2),
                round(float(ln.get("y0", 0.0)), 2),
                round(float(ln.get("x1", 0.0)), 2),
                round(float(ln.get("y1", 0.0)), 2),
            ]
            text_blocks.append({"text": txt, "bbox_pdf": bpdf, "conf": 0.78})

        res = StructuredPageResult(
            source_file=str(pdf_path),
            doc_id=doc_id,
            page_index=page_index,
            width_pt=width_pt,
            height_pt=height_pt,
            dpi=dpi,
            carrier_tier="fallback_winrt",
            engine="winrt_ocr",
            confidence_tier="fallback_unpreset",
            tables=[],
            text_blocks=text_blocks,
            stamp_cleaned=stamp_cleaned,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            warnings=warnings,
        )
        res.markdown = res.to_markdown(rebuild=True)
        return res

    # ------------------------------------------------------------------
    # 对外主入口：PDF 页解析 & 独立图像解析
    # ------------------------------------------------------------------
    def parse_pdf_page(
        self,
        pdf_path: str,
        page: int = 1,
        *,
        page_index: Optional[int] = None,
        doc_id: str = "",
        clip_bbox_pdf: Optional[list[float]] = None,
        dpi: Optional[int] = None,
        clean_stamp: Optional[bool] = None,
        enable_hsv_boost: bool = False,
        enhance_shx: bool = False,
        table_mode: str = "auto",
        prefer_vector: bool = True,
    ) -> StructuredPageResult:
        """按 Tier 1 -> Tier 3(若开关启用且显式指定) -> Tier 2(RapidONNX) -> WinRT 兜底解析 PDF 单页。"""
        ensure_offline_ocr_env()
        t0 = time.perf_counter()
        eff_page_idx = int(page_index) if page_index is not None else max(0, int(page) - 1)
        eff_clean_stamp = self.default_clean_red_stamp if clean_stamp is None else bool(clean_stamp)
        raw_dpi = (self.default_shx_target_dpi if enhance_shx else 300) if dpi is None else int(dpi)
        warnings: list[str] = []

        width_pt, height_pt = 842.0, 595.0
        try:
            with pymupdf.open(pdf_path) as doc:
                if not (0 <= eff_page_idx < len(doc)):
                    raise IndexError(f"页码超出范围：{eff_page_idx}")
                pg = doc[eff_page_idx]
                width_pt = max(1.0, float(pg.rect.width))
                height_pt = max(1.0, float(pg.rect.height))
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"打开 PDF 失败：{exc}")
            return StructuredPageResult(
                source_file=str(pdf_path),
                doc_id=doc_id,
                page_index=eff_page_idx,
                width_pt=width_pt,
                height_pt=height_pt,
                dpi=max(72, raw_dpi),
                carrier_tier="fallback_winrt",
                engine="winrt_ocr",
                confidence_tier="fallback_unpreset",
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                warnings=warnings,
            )

        # Tier 1: 原生矢量 PDF 极速层
        if prefer_vector and self.preferred_engine in ("auto", "pdf_vector_grid", "pdf_plumber"):
            t1_res = self._try_tier1_vector(
                pdf_path,
                eff_page_idx,
                doc_id=doc_id,
                clip_bbox_pdf=clip_bbox_pdf,
                width_pt=width_pt,
                height_pt=height_pt,
                t0=t0,
            )
            if t1_res is not None:
                return t1_res

        # 若既无 Tier 2 也无 Tier 3 引擎可用（或开关关闭/显式 winrt_only），跳过无谓的高 DPI 渲染直接平滑降级 WinRT
        eff_dpi = max(72, min(raw_dpi, 600))
        if self.preferred_engine == "winrt_ocr" or not self.has_structured_engine():
            if self.preferred_engine == "winrt_ocr":
                warnings.append("特性开关已锁定 WinRT OCR（winrt_only），跳过 Tier 2/3")
            elif not self.enable_rapid_onnx:
                warnings.append("特性开关已关闭 RapidONNX（enable_rapid_onnx=false），平滑降级至 WinRT OCR")
            else:
                warnings.append("RapidONNX/侧车引擎未就绪，已跳过光栅重渲染并平滑降级至 WinRT OCR")
            return self._fallback_winrt_pdf(
                pdf_path,
                eff_page_idx,
                doc_id=doc_id,
                clip_bbox_pdf=clip_bbox_pdf,
                dpi=eff_dpi,
                width_pt=width_pt,
                height_pt=height_pt,
                stamp_cleaned=False,
                warnings=warnings,
                t0=t0,
            )

        # 渲染光栅图 + 红章去章 + 可选 SHX 增强（供 Tier 3 / Tier 2 使用）
        crop_offset_pt = (float(clip_bbox_pdf[0]), float(clip_bbox_pdf[1])) if clip_bbox_pdf else (0.0, 0.0)
        stamp_cleaned = False
        tmp_png: Optional[str] = None
        pil_img: Optional[Image.Image] = None

        try:
            with pymupdf.open(pdf_path) as doc:
                pg = doc[eff_page_idx]
                clip_rect = pymupdf.Rect(*clip_bbox_pdf) if clip_bbox_pdf else None
                pix = pg.get_pixmap(dpi=eff_dpi, clip=clip_rect, alpha=False)
                pil_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            if eff_clean_stamp and pil_img is not None:
                pil_img, stamp_cleaned = clean_engineering_stamp(
                    pil_img, enable_hsv_boost=enable_hsv_boost
                )
            if enhance_shx and pil_img is not None:
                pil_img = enhance_shx_strokes(
                    pil_img, target_dpi=self.default_shx_target_dpi, white_border_px=0
                )
            if pil_img is not None:
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                    tmp_png = tf.name
                pil_img.save(tmp_png)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"光栅渲染或预处理异常：{exc}")

        try:
            # Tier 3: 仅当开关 enable_pp_structure_v3=True 且指定 pp_structure_v3 时启用
            if tmp_png and self.preferred_engine == "pp_structure_v3":
                if self.enable_pp_structure_v3:
                    t3_res = self._try_tier3_pp_structure(
                        tmp_png,
                        source_file=str(pdf_path),
                        doc_id=doc_id,
                        page_index=eff_page_idx,
                        dpi=eff_dpi,
                        width_pt=width_pt,
                        height_pt=height_pt,
                        crop_offset_pt=crop_offset_pt,
                        stamp_cleaned=stamp_cleaned,
                        t0=t0,
                    )
                    if t3_res is not None:
                        return t3_res
                    warnings.append("PP-StructureV3 侧车不可用，已平滑降级至 RapidONNX/WinRT")
                else:
                    warnings.append("特性开关已关闭 PP-StructureV3（enable_pp_structure_v3=false），跳过 Tier 3")

            # Tier 2: RapidONNX 主力层（受 enable_rapid_onnx 与 ocr.engine 开关控制）
            if tmp_png and pil_img is not None and self.enable_rapid_onnx and self.preferred_engine != "winrt_ocr":
                t2_res = self._try_tier2_rapid_onnx(
                    pil_img,
                    tmp_png,
                    source_file=str(pdf_path),
                    doc_id=doc_id,
                    page_index=eff_page_idx,
                    dpi=eff_dpi,
                    width_pt=width_pt,
                    height_pt=height_pt,
                    crop_offset_pt=crop_offset_pt,
                    stamp_cleaned=stamp_cleaned,
                    table_mode=table_mode,
                    t0=t0,
                )
                if t2_res is not None:
                    t2_res.warnings.extend(warnings)
                    return t2_res
                warnings.append("RapidONNX 引擎/侧车未就绪，自动平滑降级至 WinRT OCR")
        finally:
            if tmp_png:
                try:
                    os.unlink(tmp_png)
                except OSError:
                    pass

        # 最终兜底：100% 平滑降级 WinRT
        return self._fallback_winrt_pdf(
            pdf_path,
            eff_page_idx,
            doc_id=doc_id,
            clip_bbox_pdf=clip_bbox_pdf,
            dpi=eff_dpi,
            width_pt=width_pt,
            height_pt=height_pt,
            stamp_cleaned=stamp_cleaned,
            warnings=warnings,
            t0=t0,
        )

    def parse_image(
        self,
        img_or_path: str | Path | Image.Image,
        *,
        source_file: str = "",
        doc_id: str = "",
        page_index: int = 0,
        dpi: int = 300,
        clean_stamp: Optional[bool] = None,
        enable_hsv_boost: bool = False,
        table_mode: str = "auto",
    ) -> StructuredPageResult:
        """解析独立扫描图像（.png/.jpg/.tif），支持红章清理与多引擎降级。"""
        ensure_offline_ocr_env()
        t0 = time.perf_counter()
        eff_clean_stamp = self.default_clean_red_stamp if clean_stamp is None else bool(clean_stamp)
        warnings: list[str] = []
        if isinstance(img_or_path, (str, Path)):
            src = source_file or str(img_or_path)
            pil_img = Image.open(img_or_path).convert("RGB")
        else:
            src = source_file or "<memory_image>"
            pil_img = img_or_path.convert("RGB")

        eff_dpi = max(72, int(dpi))
        width_pt = max(1.0, round(pil_img.width * 72.0 / eff_dpi, 2))
        height_pt = max(1.0, round(pil_img.height * 72.0 / eff_dpi, 2))
        stamp_cleaned = False
        if eff_clean_stamp:
            pil_img, stamp_cleaned = clean_engineering_stamp(pil_img, enable_hsv_boost=enable_hsv_boost)

        tmp_png = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tmp_png = tf.name
            pil_img.save(tmp_png)

            if self.preferred_engine == "pp_structure_v3":
                if self.enable_pp_structure_v3:
                    t3 = self._try_tier3_pp_structure(
                        tmp_png,
                        source_file=src,
                        doc_id=doc_id,
                        page_index=page_index,
                        dpi=eff_dpi,
                        width_pt=width_pt,
                        height_pt=height_pt,
                        crop_offset_pt=(0.0, 0.0),
                        stamp_cleaned=stamp_cleaned,
                        t0=t0,
                    )
                    if t3 is not None:
                        return t3
                    warnings.append("PP-StructureV3 不可用，降级 RapidONNX/WinRT")
                else:
                    warnings.append("特性开关已关闭 PP-StructureV3，跳过 Tier 3")

            if self.enable_rapid_onnx and self.preferred_engine != "winrt_ocr":
                t2 = self._try_tier2_rapid_onnx(
                    pil_img,
                    tmp_png,
                    source_file=src,
                    doc_id=doc_id,
                    page_index=page_index,
                    dpi=eff_dpi,
                    width_pt=width_pt,
                    height_pt=height_pt,
                    crop_offset_pt=(0.0, 0.0),
                    stamp_cleaned=stamp_cleaned,
                    table_mode=table_mode,
                    t0=t0,
                )
                if t2 is not None:
                    t2.warnings.extend(warnings)
                    return t2
                warnings.append("RapidONNX 未就绪，降级本地兜底")

            # WinRT 单图兜底
            text_blocks = []
            try:
                from .ocr_local import _WINRT_WORKER, clean_ocr_engineering_text

                if os.name == "nt":
                    txt = _WINRT_WORKER.recognize_file(tmp_png)
                    if txt:
                        for ln in clean_ocr_engineering_text(txt).splitlines():
                            if ln.strip():
                                text_blocks.append({"text": ln.strip(), "bbox_pdf": None, "conf": 0.75})
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"WinRT 图像降级异常：{exc}")

            res = StructuredPageResult(
                source_file=src,
                doc_id=doc_id,
                page_index=page_index,
                width_pt=width_pt,
                height_pt=height_pt,
                dpi=eff_dpi,
                carrier_tier="fallback_winrt",
                engine="winrt_ocr",
                confidence_tier="fallback_unpreset",
                tables=[],
                text_blocks=text_blocks,
                stamp_cleaned=stamp_cleaned,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                warnings=warnings,
            )
            res.markdown = res.to_markdown(rebuild=True)
            return res
        finally:
            if tmp_png:
                try:
                    os.unlink(tmp_png)
                except OSError:
                    pass

    def detect_layout_regions(
        self,
        pdf_path: str,
        page_index: int,
        *,
        dpi: int = 180,
    ) -> list[dict[str, Any]]:
        """尝试使用 RapidLayout（侧车或进程内）检测页面 table/title_block/figure 区域，失败返回空列表。"""
        ensure_offline_ocr_env()
        bridge = self._get_bridge()
        srv_id = _bridge_server_available(bridge, ("rapid_onnx_ocr", "ocr_cad_sidecar", "ocr-cad-sidecar"))
        if not srv_id:
            # 检查进程内 rapid_layout
            ok_rl, _ = _probe_import("rapid_layout")
            if not ok_rl:
                return []

        tmp_png = None
        try:
            with pymupdf.open(pdf_path) as doc:
                if not (0 <= page_index < len(doc)):
                    return []
                pg = doc[page_index]
                w_pt, h_pt = float(pg.rect.width), float(pg.rect.height)
                pix = pg.get_pixmap(dpi=dpi, alpha=False)
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                    tmp_png = tf.name
                pix.save(tmp_png)

            if srv_id:
                ok, data, _ = _call_bridge_tool(bridge, srv_id, "layout_detect_regions", {"image_path": tmp_png})
                if ok and isinstance(data, dict):
                    out = []
                    for rg in data.get("regions") or []:
                        braw = rg.get("bbox_px") or rg.get("bbox")
                        if not braw:
                            continue
                        out.append({
                            "kind": str(rg.get("kind") or "table"),
                            "bbox": pixel_bbox_to_pdf_bbox(braw, dpi, w_pt, h_pt),
                            "conf": float(rg.get("conf", 0.85)),
                            "engine": "rapid_layout",
                        })
                    return out

            try:
                from rapid_layout import RapidLayout  # type: ignore[import-not-found]

                rl = RapidLayout()
                boxes, scores, class_names, _ = rl(tmp_png)
                out = []
                for box, score, cname in zip(boxes or [], scores or [], class_names or []):
                    out.append({
                        "kind": str(cname).lower(),
                        "bbox": pixel_bbox_to_pdf_bbox(list(box), dpi, w_pt, h_pt),
                        "conf": float(score),
                        "engine": "rapid_layout",
                    })
                return out
            except Exception:  # noqa: BLE001
                return []
        except Exception:  # noqa: BLE001
            return []
        finally:
            if tmp_png:
                try:
                    os.unlink(tmp_png)
                except OSError:
                    pass


def get_ocr_engines_status(
    *,
    mcp_bridge: Any = None,
    models_dir: Optional[str | Path] = None,
    rules_cfg: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """跨模块标准状态探针：返回各 Tier 引擎可用状态、特性开关态、模型清单完整性与当前活跃引擎。"""
    offline_env = ensure_offline_ocr_env()
    integ = _load_integrations_cfg(rules_cfg)
    ocr_cfg = integ.get("ocr") if isinstance(integ.get("ocr"), dict) else {}
    cad_cfg = integ.get("cad") if isinstance(integ.get("cad"), dict) else {}

    flag_rapid_onnx = bool(integ.get("enable_rapid_onnx", True))
    flag_pp_v3 = bool(integ.get("enable_pp_structure_v3", False))
    flag_cad_dxf = bool(integ.get("enable_cad_dxf", True)) and bool(cad_cfg.get("enabled", True))
    pref_engine = _normalize_engine_pref(ocr_cfg.get("engine", "auto"))

    bridge = _get_lazy_mcp_bridge(mcp_bridge)

    pymupdf_ok, pymupdf_ver = _probe_import("pymupdf")
    if not pymupdf_ok:
        pymupdf_ok, pymupdf_ver = _probe_import("fitz")
        if pymupdf_ok and not pymupdf_ver:
            pymupdf_ver = "fitz"
    plumber_ok, plumber_ver = _probe_import("pdfplumber")
    ezdxf_ok, ezdxf_ver = _probe_import("ezdxf")
    rapid_inproc_ok, rapid_ver = _probe_import("rapidocr")
    if not rapid_inproc_ok:
        rapid_inproc_ok, rapid_ver = _probe_import("rapidocr_onnxruntime")
    wired_ok, _ = _probe_import("wired_table_rec")
    rtable_ok, _ = _probe_import("rapid_table")

    sidecar_rapid = _bridge_server_available(bridge, ("rapid_onnx_ocr", "ocr_cad_sidecar", "ocr-cad-sidecar"))
    sidecar_ppv3 = _bridge_server_available(bridge, ("pp_structure_v3", "pp-structure-v3", "paddleocr_mcp"))

    rapid_disabled = (not flag_rapid_onnx) or (pref_engine == "winrt_ocr")
    ppv3_disabled = (not flag_pp_v3) or (pref_engine == "winrt_ocr")
    cad_disabled = not flag_cad_dxf

    rapid_avail = (not rapid_disabled) and bool(rapid_inproc_ok or sidecar_rapid)
    ppv3_avail = (not ppv3_disabled) and bool(sidecar_ppv3)
    cad_avail = (not cad_disabled) and bool(ezdxf_ok or sidecar_rapid)

    rapid_mode = (
        "disabled_by_flag"
        if rapid_disabled
        else ("sidecar" if sidecar_rapid else ("inproc" if rapid_inproc_ok else "unavailable"))
    )
    winrt_ok = bool(ocr_layout.available())

    mdir = Path(models_dir) if models_dir else _default_models_dir()
    manifest_status = verify_models_manifest(mdir)

    if pref_engine == "winrt_ocr":
        active_engine = "winrt_ocr" if winrt_ok else "pdf_vector_grid"
    elif ppv3_avail and pref_engine == "pp_structure_v3":
        active_engine = "pp_structure_v3"
    elif rapid_avail:
        active_engine = "rapid_onnx_wired" if (wired_ok or sidecar_rapid) else "rapid_onnx_slanet"
    elif winrt_ok:
        active_engine = "winrt_ocr"
    else:
        active_engine = "pdf_vector_grid"

    engines = [
        {
            "id": "cad_dxf",
            "display_name": "Tier 0 · CAD DXF/DWG 矢量解析",
            "tier": "tier0_cad",
            "available": cad_avail,
            "builtin_fallback_ready": (not cad_disabled),
            "disabled_by_flag": cad_disabled,
            "version": ezdxf_ver or ("sidecar" if sidecar_rapid else "pure_python_fallback"),
            "mode": "disabled_by_flag" if cad_disabled else ("inproc" if ezdxf_ok else ("sidecar" if sidecar_rapid else "fallback")),
            "status_label": (
                "开关已关闭"
                if cad_disabled
                else ("已就绪(ezdxf)" if ezdxf_ok else ("已就绪(侧车)" if sidecar_rapid else "内置纯Python可用"))
            ),
            "status_tone": "muted" if cad_disabled else ("good" if cad_avail else "warn"),
            "reason": (
                "已在 rules.aux_20261208.yaml 中关闭 enable_cad_dxf"
                if cad_disabled
                else (
                    "已加载 MIT ezdxf / 侧车，支持完整二进制与 ASCII DXF 解析"
                    if cad_avail
                    else "未安装可选库 ezdxf（当前自动使用内置纯 Python 解析器，ASCII DXF 离线可用；二进制 DXF 需安装 ezdxf 或离线增强包）"
                )
            ),
            "install_hint": "可选安装：pip install ezdxf（或导入标准离线增强包 PowerCost-OcrCad-Pack.zip）；DWG 需用户自行安装免费 ODA File Converter",
            "latency_ms": None,
            "fallback": "pdf_vector_grid",
        },
        {
            "id": "pdf_vector_grid",
            "display_name": "Tier 1 · PyMuPDF 矢量文字与框线网格",
            "tier": "tier1_vector",
            "available": pymupdf_ok,
            "version": pymupdf_ver,
            "mode": "inproc",
            "status_label": "已就绪" if pymupdf_ok else "未安装",
            "status_tone": "good" if pymupdf_ok else "danger",
            "reason": "主包内置核心矢量 PDF 引擎，直接提取文字流与矢量框线（<0.1s/页）" if pymupdf_ok else "缺少核心依赖 PyMuPDF",
            "install_hint": "主安装包默认内置，无需额外安装",
            "latency_ms": None,
            "fallback": "winrt_ocr",
        },
        {
            "id": "pdf_plumber",
            "display_name": "Tier 1 · pdfplumber 复杂矢量表增强",
            "tier": "tier1_vector",
            "available": plumber_ok,
            "version": plumber_ver,
            "mode": "inproc" if plumber_ok else "unavailable",
            "status_label": "已就绪" if plumber_ok else "可选未安装",
            "status_tone": "good" if plumber_ok else "muted",
            "reason": "已加载纯 Python 矢量表格辅助校验器" if plumber_ok else "本机 Python 环境尚未安装可选库 pdfplumber（未安装时完全由 PyMuPDF 矢量引擎兜底，不影响正常使用）",
            "install_hint": "可选安装：pip install pdfplumber（MIT 纯 Python，约 3 MB）",
            "latency_ms": None,
            "fallback": "pdf_vector_grid",
        },
        {
            "id": "rapid_onnx",
            "display_name": "Tier 2 · RapidONNX 离线表格/版面主力",
            "tier": "tier2_onnx",
            "available": rapid_avail,
            "disabled_by_flag": rapid_disabled,
            "version": rapid_ver or ("sidecar" if sidecar_rapid else ""),
            "mode": rapid_mode,
            "status_label": (
                "开关已关闭"
                if rapid_disabled
                else ("已就绪(侧车)" if sidecar_rapid else ("已就绪(进程内)" if rapid_inproc_ok else "待装离线增强包"))
            ),
            "status_tone": "muted" if rapid_disabled else ("good" if rapid_avail else "warn"),
            "reason": (
                "已通过特性开关关闭或强制锁定 winrt_only"
                if rapid_disabled
                else (
                    "RapidOCR + RapidLayout + 表格结构还原引擎已就绪（纯 CPU 离线）"
                    if rapid_avail
                    else "为主包保持零 numpy 轻量化，RapidONNX（180~260 MB）采用独立侧车包解耦分发；当前未部署增强包，扫描件自动无感降级至 Windows WinRT OCR"
                )
            ),
            "install_hint": "使用 python build_sidecar_ocr_cad.py 构建或导入 PowerCost-OcrCad-Pack.zip 至 runtime/mcp_plugins/ocr_cad_sidecar/",
            "wired_table_rec": wired_ok,
            "rapid_table": rtable_ok,
            "latency_ms": None,
            "fallback": "winrt_ocr",
        },
        {
            "id": "pp_structure_v3",
            "display_name": "Tier 3 · PP-StructureV3 高难表重型侧车",
            "tier": "tier3_sidecar",
            "available": ppv3_avail,
            "disabled_by_flag": ppv3_disabled,
            "version": "sidecar" if sidecar_ppv3 else "",
            "mode": "disabled_by_flag" if ppv3_disabled else ("sidecar" if sidecar_ppv3 else "unavailable"),
            "status_label": (
                "默认关闭(按需侧车)"
                if ppv3_disabled
                else ("已就绪(侧车)" if ppv3_avail else "未安装重型侧车")
            ),
            "status_tone": "good" if ppv3_avail else "muted",
            "reason": (
                "因 PaddlePaddle 3.x 体积达 1.2~1.8 GB 且占用 2~4 GB 内存，默认关闭；仅推荐 ≥16 GB 内存高配机针对极难老旧扫描表按需开启"
                if ppv3_disabled
                else (
                    "PP-StructureV3 独立侧车已就绪（全局单并发锁保护）"
                    if ppv3_avail
                    else "开关已开但未检测到 paddleocr-mcp 侧车服务，已自动回落 Tier 2 / WinRT"
                )
            ),
            "install_hint": "高配机按需安装 PP-StructureV3 独立侧车至 %LOCALAPPDATA%\\PowerCostAgent\\plugins\\，并在 rules.aux_20261208.yaml 开启 enable_pp_structure_v3",
            "max_concurrency": 1,
            "latency_ms": None,
            "fallback": "rapid_onnx",
        },
        {
            "id": "winrt_ocr",
            "display_name": "Fallback · Windows 原生 WinRT OCR",
            "tier": "fallback_winrt",
            "available": winrt_ok,
            "version": ocr_layout.OCR_LAYOUT_VERSION,
            "mode": "subprocess" if winrt_ok else "unavailable",
            "status_label": "已就绪(兜底)" if winrt_ok else "不可用",
            "status_tone": "good" if winrt_ok else "danger",
            "reason": "Windows 系统内置零依赖离线 OCR，当未装 RapidONNX 侧车或侧车熔断时自动无缝兜底" if winrt_ok else "非 Windows 环境或未安装中文 OCR 语言包",
            "install_hint": "Windows 10/11 系统自带，无需额外安装",
            "latency_ms": None,
            "fallback": None,
        },
    ]

    return {
        "ok": True,
        "active_engine": pref_engine if pref_engine == "winrt_ocr" else active_engine,
        "configured_engine": pref_engine,
        "available_engine": active_engine,
        "actual_engine": None,  # 探针不推断工程运行记录，实际调用以页级结果为准
        "preferred_engine": pref_engine,
        "offline_env": offline_env,
        "models_manifest": manifest_status,
        "feature_flags": {
            "enable_rapid_onnx": flag_rapid_onnx,
            "enable_pp_structure_v3": flag_pp_v3,
            "enable_cad_dxf": flag_cad_dxf,
            "ocr_engine": pref_engine,
            "clean_red_stamp": bool(ocr_cfg.get("clean_red_stamp", True)),
            "shx_target_dpi": int(ocr_cfg.get("shx_target_dpi", 350) or 350),
            "max_tile_side_px": int(ocr_cfg.get("max_tile_side_px", 1500) or 1500),
            "small_font_reconcile_px": float(ocr_cfg.get("small_font_reconcile_px", 18.0) or 18.0),
        },
        "engines": engines,
        "tiers": {
            "tier0_cad": cad_avail,
            "tier1_vector": bool(pymupdf_ok),
            "tier2_onnx": rapid_avail,
            "tier3_sidecar": ppv3_avail,
            "fallback_winrt": winrt_ok,
        },
    }


__all__ = [
    "ensure_offline_ocr_env",
    "verify_models_manifest",
    "pixel_bbox_to_pdf_bbox",
    "html_and_bboxes_to_table_block",
    "StructuredOcrRouter",
    "get_ocr_engines_status",
]


def _header_key(name):
    """仅消除表头分隔符和显式单位，保留牌号与字段作用域。"""
    text = _UNIT_IN_HEADER_RE.sub("", str(name))
    return re.sub(r"[.\s。]", "", text).upper()


def _inside_box(inner, outer):
    if not inner or not outer:
        return False
    x, y = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] <= x <= outer[2] and outer[1] <= y <= outer[3]


def _field_cells(result, identity, key, bbox):
    """逐表按实体、项目、线路段及列头定位，合并主键仅覆盖其真实 rowspan。"""
    matches = []
    for table in result.tables:
        if table.page_index != result.page_index:
            continue
        by_row = {}
        for cell in table.cells:
            if cell.header_path:
                for r in range(cell.row, cell.row + cell.rowspan):
                    by_row.setdefault(r, []).append(cell)
        for cells in by_row.values():
            fields = {}
            for cell in cells:
                name = _header_key("".join(cell.header_path))
                fields.setdefault(name, []).append(cell)
            if any(len(fields.get(_header_key(k), [])) != 1 or
                   fields[_header_key(k)][0].text.strip().upper() != str(v).strip().upper()
                   for k, v in identity.items() if v not in (None, "")):
                continue
            keys = {_header_key(key)}
            if key.startswith(("杆塔.全重", "杆塔.全高")):
                keys.add(_header_key(key.split(".", 1)[1]))
            for header in keys:
                for cell in fields.get(header, []):
                    if not cell.text.strip() or cell.colspan != 1 or cell.rowspan != 1:
                        continue
                    if cell.bbox_pdf and bbox and not (_inside_box(cell.bbox_pdf, bbox) or _inside_box(bbox, cell.bbox_pdf)):
                        continue
                    matches.append((table, cell))
    return matches


class VisualPageEvidence:
    """一个文档页的独立读数。整行只作引文，重裁与初始解析共享一次重试上限。"""

    def __init__(self, path, page, cache_dir=None, *, allow_recrop=True):
        self.path, self.page = path, page
        self.router = None
        self.result = self.retry = None
        self.allow_recrop = allow_recrop
        self.attempted = False
        self.lines = []
        self.error = ""
        try:
            self.router = StructuredOcrRouter()
            if self.router.has_structured_engine():
                self.result = self.router.parse_pdf_page(path, page_index=page, dpi=300, prefer_vector=False)
            if self.result:
                self.lines = [str(b.get("text") or "") for b in self.result.text_blocks]
            if not self.lines and ocr_layout.available():
                rows = ocr_layout.ocr_pdf_pages(path, [page], cache_dir=cache_dir) or {}
                self.lines = [str(b.get("text") or "") for b in rows.get(page, [])]
        except Exception as exc:  # OCR 缺失不影响单源提议
            self.error = str(exc)[:120]

    def lookup(self, identity, key, bbox, scale):
        result = self.result
        candidates = _field_cells(result, identity, key, bbox) if result else []
        recropped = False
        if not candidates and result and self.allow_recrop and bbox:
            if not self.attempted:
                self.attempted = True
                try:
                    self.retry = self.router.parse_pdf_page(
                        self.path, page_index=self.page, dpi=480, clip_bbox_pdf=bbox, prefer_vector=False,
                    )
                except Exception as exc:
                    self.error = str(exc)[:120]
            if self.retry:
                result = self.retry
                candidates = _field_cells(result, identity, key, bbox)
                recropped = bool(candidates)
        if len(candidates) != 1 or not candidates[0][1].bbox_pdf:
            name = str(next(iter(identity.values()))).strip().upper()
            quote = next((s for s in self.lines if s.split() and s.split()[0].upper() == name), "")
            return {
                "value": None, "raw_text": quote[:160], "reason": (
                    "同一实体及列有多个候选，无法定位" if len(candidates) > 1 else
                    "OCR 单元格缺框" if candidates else "缺少可定位的 OCR 同列读数"
                ),
                "candidates": [{"table_id": t.table_id, "row": c.row, "col": c.col, "text": c.text,
                                "bbox_pdf": c.bbox_pdf, "unit": c.unit} for t, c in candidates],
                "engine": result.engine if result else "", "ocr_error": self.error,
            }
        table, cell = candidates[0]
        # 必须是文字检测框，而非整带或单元格网格框。按网关压缩后的真实投影高度比较。
        words = [b for b in result.text_blocks if _inside_box(b.get("bbox_pdf"), cell.bbox_pdf)
                 and str(b.get("text") or "").strip() == cell.text.strip()]
        height = None
        if len(words) == 1 and scale:
            box = words[0]["bbox_pdf"]
            height = (box[3] - box[1]) * min(scale, result.dpi / 72.0)
        return {
            "value": cell.text, "raw_value": cell.raw_text or cell.text,
            "raw_unit": cell.unit or _extract_unit_from_text(" ".join(cell.header_path)),
            "engine": table.engine, "bbox_pdf": cell.bbox_pdf,
            "conf": words[0].get("conf") if len(words) == 1 else cell.confidence,
            "cell_height_px": height, "recropped": recropped,
            "cell_ref": {"table_id": table.table_id, "row": cell.row, "col": cell.col,
                         "rowspan": cell.rowspan, "colspan": cell.colspan, "header_path": cell.header_path},
        }
