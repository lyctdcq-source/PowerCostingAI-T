# -*- coding: utf-8 -*-
"""独立离线 OCR + CAD 侧车 MCP Server（JSON-RPC 2.0 over stdio）。

职责与约束：
1. 与主包 `build_secure.py` (`EXCLUDES = ['pandas', 'numpy', 'matplotlib', 'scipy']`) 物理隔离，
   在独立预编译进程 `PowerCostOcrCadWorker.exe` 中按需懒加载 `rapidocr`/`rapid_table`/
   `wired_table_rec`/`rapid_layout`/`ezdxf`；
2. 进程启动即注入纯 CPU 线程上限（`OMP_NUM_THREADS=4`、`ORT_INTRA_OP_NUM_THREADS=4`）与离线环境变量
   （`HF_HUB_OFFLINE=1`、`PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True`、`RAPIDOCR_OFFLINE=1`）；
3. 任意可选库缺失时绝不崩溃，返回结构化能力降级提示（`available=False`, `degraded=True`）；
4. 全部暴露工具均为只读无副作用（`readOnlyHint=True`, `destructiveHint=False`, `openWorldHint=False`）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional

# 启动前先注入离线守卫与纯 CPU 线程控制环境变量（防止底层 ONNX/OpenMP 抢满办公本 CPU）
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")
os.environ.setdefault("ORT_INTRA_OP_NUM_THREADS", "4")
os.environ.setdefault("ORT_INTER_OP_NUM_THREADS", "1")
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
os.environ["RAPIDOCR_OFFLINE"] = "1"

SERVER_NAME = "powercosting-ocr-cad-sidecar"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2025-11-25"

_READONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "ocr_parse_page",
        "description": "对单页扫描图或转曲工程图执行版面检测、表格结构还原与文本识别（含像素级 cell_bboxes）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "本地 PNG/JPG/TIF 图像绝对路径"},
                "table_mode": {"type": "string", "enum": ["auto", "wired", "wireless"], "default": "auto"},
                "dpi": {"type": "integer", "default": 300},
            },
            "required": ["image_path"],
        },
        "annotations": dict(_READONLY_ANNOTATIONS),
    },
    {
        "name": "ocr_parse_table_region",
        "description": "对裁切后的表格局部图执行有线/无线合并单元格还原与逐格文字识别。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "局部表格裁切图路径"},
                "table_mode": {"type": "string", "enum": ["auto", "wired", "wireless"], "default": "wired"},
                "dpi": {"type": "integer", "default": 320},
            },
            "required": ["image_path"],
        },
        "annotations": dict(_READONLY_ANNOTATIONS),
    },
    {
        "name": "layout_detect_regions",
        "description": "检测工程图纸中的表格区、图签栏与附图区域坐标（RapidLayout ONNX）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "整页渲染图路径"},
            },
            "required": ["image_path"],
        },
        "annotations": dict(_READONLY_ANNOTATIONS),
    },
    {
        "name": "cad_parse_dxf",
        "description": "只读解析原生 DXF 施工图中的图层、文字实体、图签块属性与原生表格（ezdxf）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dxf_path": {"type": "string", "description": "本地 .dxf 文件路径"},
            },
            "required": ["dxf_path"],
        },
        "annotations": dict(_READONLY_ANNOTATIONS),
    },
    {
        "name": "sidecar_health",
        "description": "探测 OCR/CAD 侧车各可选依赖库加载态、线程配置与离线环境变量。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
        "annotations": dict(_READONLY_ANNOTATIONS),
    },
]


def verify_models(root: Path) -> dict[str, Any]:
    """在加载任一 OCR 后端前验证增强包，缺少增强包时允许独立库运行。"""
    manifest = root / "models_manifest.json"
    if not root.exists():
        return {"status": "not_installed", "verified": 0}
    try:
        entries = json.loads(manifest.read_text(encoding="utf-8"))["files"]
        if not isinstance(entries, list) or not entries:
            raise ValueError("模型清单为空")
        checked = set()
        for entry in entries:
            file = (root / entry["path"]).resolve()
            if not file.is_relative_to(root.resolve()) or file in checked or file.stat().st_size != entry["size"]:
                raise ValueError("模型路径或长度无效")
            with file.open("rb") as fh:
                if hashlib.file_digest(fh, "sha256").hexdigest() != entry["sha256"]:
                    raise ValueError("模型文件摘要不匹配")
            checked.add(file)
        actual = {f.resolve() for f in root.rglob("*") if f.is_file() and f != manifest}
        if checked != actual:
            raise ValueError("存在清单外文件")
        return {"status": "verified", "verified": len(checked)}
    except (OSError, TypeError, KeyError, ValueError):
        return {"status": "invalid", "verified": 0}


class _LazyRuntime:
    """按需懒加载各 ONNX / CAD 库，缓存实例并容忍部分库缺失。"""

    def __init__(self) -> None:
        root = Path(os.environ.get("POWER_COST_OCR_MODELS_DIR") or
                    Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "models")
        self.manifest = verify_models(root)
        self._cache: dict[str, Any] = {}
        self._errors: dict[str, str] = {}

    def _probe(self, key: str, loader) -> Any:
        if key != "ezdxf" and self.manifest["status"] == "invalid":
            self._errors[key] = "模型清单校验失败"
            return None
        if key in self._cache:
            return self._cache[key]
        if key in self._errors:
            return None
        try:
            inst = loader()
            self._cache[key] = inst
            return inst
        except Exception as exc:  # noqa: BLE001
            self._errors[key] = str(exc)
            return None

    def get_rapidocr(self) -> Any:
        def _load():
            for mod_name in ("rapidocr", "rapidocr_onnxruntime"):
                try:
                    mod = __import__(mod_name)
                    cls = getattr(mod, "RapidOCR", None)
                    if cls is not None:
                        return cls()
                except Exception:  # noqa: BLE001
                    continue
            raise ImportError("未安装 rapidocr 或 rapidocr_onnxruntime")

        return self._probe("rapidocr", _load)

    def get_wired_table(self) -> Any:
        def _load():
            from wired_table_rec import WiredTableRecognition  # type: ignore[import-not-found]

            return WiredTableRecognition()

        return self._probe("wired_table_rec", _load)

    def get_rapid_table(self) -> Any:
        def _load():
            from rapid_table import RapidTable  # type: ignore[import-not-found]

            return RapidTable()

        return self._probe("rapid_table", _load)

    def get_rapid_layout(self) -> Any:
        def _load():
            from rapid_layout import RapidLayout  # type: ignore[import-not-found]

            return RapidLayout()

        return self._probe("rapid_layout", _load)

    def get_ezdxf(self) -> Any:
        def _load():
            import ezdxf  # type: ignore[import-not-found]

            return ezdxf

        return self._probe("ezdxf", _load)

    def capabilities(self) -> dict[str, bool]:
        mods = {
            "rapidocr": ("rapidocr", "rapidocr_onnxruntime"),
            "wired_table_rec": ("wired_table_rec",),
            "rapid_table": ("rapid_table",),
            "rapid_layout": ("rapid_layout",),
            "ezdxf": ("ezdxf",),
        }
        out: dict[str, bool] = {}
        for k, candidates in mods.items():
            ok = False
            for cname in candidates:
                try:
                    __import__(cname)
                    ok = True
                    break
                except Exception:  # noqa: BLE001
                    continue
            out[k] = ok
        return out


_RUNTIME = _LazyRuntime()


def _normalize_box_to_xyxy(box: Any) -> Optional[list[float]]:
    if hasattr(box, "tolist"):
        box = box.tolist()
    if not box:
        return None
    if isinstance(box, (list, tuple)):
        if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
            return [round(float(v), 2) for v in box]
        if isinstance(box[0], (list, tuple)):
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            return [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]
        if len(box) == 8 and all(isinstance(v, (int, float)) for v in box):
            xs = [float(box[i]) for i in (0, 2, 4, 6)]
            ys = [float(box[i]) for i in (1, 3, 5, 7)]
            return [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]
    return None


def _tool_sidecar_health(_args: dict[str, Any]) -> dict[str, Any]:
    caps = _RUNTIME.capabilities()
    missing = [k for k, v in caps.items() if not v]
    return {
        "ok": True,
        "server": SERVER_NAME,
        "version": SERVER_VERSION,
        "pid": os.getpid(),
        "capabilities": caps,
        "missing_libraries": missing,
        "model_pack": _RUNTIME.manifest,
        "initialized_engines": sorted(_RUNTIME._cache),
        "failed_engines": sorted(_RUNTIME._errors),
        "degraded": bool(missing or _RUNTIME._errors or _RUNTIME.manifest["status"] == "invalid"),
        "env": {
            "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS", ""),
            "ORT_INTRA_OP_NUM_THREADS": os.environ.get("ORT_INTRA_OP_NUM_THREADS", ""),
            "HF_HUB_OFFLINE": os.environ.get("HF_HUB_OFFLINE", ""),
            "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": os.environ.get("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", ""),
            "RAPIDOCR_OFFLINE": os.environ.get("RAPIDOCR_OFFLINE", ""),
        },
    }


def _tool_layout_detect_regions(args: dict[str, Any]) -> dict[str, Any]:
    img_path = str(args.get("image_path") or "")
    if not img_path or not os.path.isfile(img_path):
        return {"ok": False, "available": False, "error": f"图像文件不存在：{img_path}", "regions": []}
    rl = _RUNTIME.get_rapid_layout()
    if rl is None:
        return {
            "ok": True,
            "available": False,
            "degraded": True,
            "missing_libraries": ["rapid_layout"],
            "reason": "未安装 rapid_layout，请回退现网 OpenCV/矢量框线切分",
            "regions": [],
        }
    t0 = time.perf_counter()
    boxes, scores, class_names, _ = rl(img_path)
    regions = []
    for box, score, cname in zip(boxes or [], scores or [], class_names or []):
        xyxy = _normalize_box_to_xyxy(list(box) if not isinstance(box, list) else box)
        if xyxy:
            regions.append({"kind": str(cname).lower(), "bbox_px": xyxy, "conf": round(float(score), 4)})
    return {
        "ok": True,
        "available": True,
        "degraded": False,
        "engine": "rapid_layout",
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        "regions": regions,
    }


def _run_table_and_ocr(img_path: str, table_mode: str = "auto") -> dict[str, Any]:
    if not img_path or not os.path.isfile(img_path):
        return {"ok": False, "available": False, "error": f"图像文件不存在：{img_path}"}
    t0 = time.perf_counter()
    rapid_ocr = _RUNTIME.get_rapidocr()
    table_eng = None
    engine_name = "rapid_onnx"
    if table_mode == "wireless":
        table_eng = _RUNTIME.get_rapid_table() or _RUNTIME.get_wired_table()
        engine_name = "rapid_onnx_slanet" if _RUNTIME.get_rapid_table() is not None else "rapid_onnx_wired"
    else:
        table_eng = _RUNTIME.get_wired_table() or _RUNTIME.get_rapid_table()
        engine_name = "rapid_onnx_wired" if _RUNTIME.get_wired_table() is not None else "rapid_onnx_slanet"

    if rapid_ocr is None and table_eng is None:
        return {
            "ok": True,
            "available": False,
            "degraded": True,
            "missing_libraries": ["rapidocr", "wired_table_rec", "rapid_table"],
            "reason": "当前侧车环境未安装 RapidOCR/表格识别 ONNX 库，宿主应平滑降级至 WinRT",
            "tables": [],
            "text_blocks": [],
        }

    tables: list[dict[str, Any]] = []
    text_blocks: list[dict[str, Any]] = []
    warnings: list[str] = []

    if table_eng is not None:
        try:
            table_input = img_path
            if type(table_eng).__module__.split(".")[0] in ("rapid_table", "wired_table_rec"):
                import numpy as np
                from PIL import Image
                with Image.open(img_path) as source:
                    table_input = np.ascontiguousarray(np.asarray(source.convert("RGB"))[:, :, ::-1])
            res = table_eng(table_input)
            pred_html = ""
            cboxes: list[Any] = []
            if isinstance(res, tuple) and res:
                pred_html = str(res[0] or "")
                if len(res) >= 3 and (isinstance(res[2], (list, tuple)) or hasattr(res[2], "tolist")):
                    cboxes = list(res[2])
            elif hasattr(res, "pred_html"):
                pred_html = str(getattr(res, "pred_html") or "")
                cboxes = list(res.cell_bboxes) if getattr(res, "cell_bboxes", None) is not None else []
            norm_boxes = [_normalize_box_to_xyxy(b) for b in cboxes]
            if pred_html:
                tables.append({
                    "pred_html": pred_html,
                    "cell_bboxes": norm_boxes,  # 与 HTML 单元格一一对应，缺框也保留占位
                    "confidence": 0.92,
                })
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"表格结构推理异常：{exc}")
    else:
        warnings.append("表格结构库未安装，仅返回 OCR 行文本")

    if rapid_ocr is not None:
        try:
            ocr_out = rapid_ocr(img_path)
            items = ocr_out[0] if isinstance(ocr_out, tuple) else ocr_out
            if getattr(ocr_out, "txts", None) is not None:
                items = list(zip(ocr_out.boxes, ocr_out.txts, ocr_out.scores))
            for it in items or []:
                if not isinstance(it, (list, tuple)) or len(it) < 2:
                    continue
                xyxy = _normalize_box_to_xyxy(it[0])
                txt = str(it[1] or "").strip()
                conf = float(it[2]) if len(it) >= 3 else 0.9
                if txt:
                    text_blocks.append({"text": txt, "bbox_px": xyxy, "conf": round(conf, 4)})
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"RapidOCR 推理异常：{exc}")

    return {
        "ok": True,
        "available": bool(tables or text_blocks),
        "degraded": bool(warnings or not tables or not text_blocks),
        "engine": engine_name,
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        "tables": tables,
        "text_blocks": text_blocks,
        "warnings": warnings,
    }


def _tool_ocr_parse_page(args: dict[str, Any]) -> dict[str, Any]:
    img_path = str(args.get("image_path") or "")
    table_mode = str(args.get("table_mode") or "auto")
    res = _run_table_and_ocr(img_path, table_mode=table_mode)
    if res.get("available"):
        layout = _tool_layout_detect_regions({"image_path": img_path})
        res["regions"] = layout.get("regions") or []
    return res


def _tool_ocr_parse_table_region(args: dict[str, Any]) -> dict[str, Any]:
    img_path = str(args.get("image_path") or "")
    table_mode = str(args.get("table_mode") or "wired")
    return _run_table_and_ocr(img_path, table_mode=table_mode)


def _tool_cad_parse_dxf(args: dict[str, Any]) -> dict[str, Any]:
    dxf_path = str(args.get("dxf_path") or "")
    if not dxf_path or not os.path.isfile(dxf_path):
        return {"ok": False, "available": False, "error": f"DXF 文件不存在：{dxf_path}"}
    ezdxf = _RUNTIME.get_ezdxf()
    if ezdxf is None:
        return {
            "ok": True,
            "available": False,
            "degraded": True,
            "missing_libraries": ["ezdxf"],
            "reason": "当前侧车环境未安装 ezdxf，宿主可回退纯 Python DXF 解析器",
            "layers": [],
            "texts": [],
            "attribs": [],
        }
    t0 = time.perf_counter()
    doc = ezdxf.readfile(dxf_path)
    msp = doc.modelspace()
    layers = sorted({layer.dxf.name for layer in doc.layers})
    texts: list[dict[str, Any]] = []
    attribs: list[dict[str, Any]] = []
    for ent in msp:
        etype = ent.dxftype()
        if etype == "TEXT":
            ins = ent.dxf.insert
            texts.append({
                "text": str(ent.dxf.text or ""),
                "x": round(float(ins.x), 2),
                "y": round(float(ins.y), 2),
                "layer": str(ent.dxf.layer or ""),
            })
        elif etype == "MTEXT":
            ins = ent.dxf.insert
            texts.append({
                "text": str(ent.plain_text() or ""),
                "x": round(float(ins.x), 2),
                "y": round(float(ins.y), 2),
                "layer": str(ent.dxf.layer or ""),
            })
        elif etype == "INSERT":
            for att in getattr(ent, "attribs", ()) or ():
                attribs.append({
                    "block": str(ent.dxf.name or ""),
                    "tag": str(att.dxf.tag or ""),
                    "value": str(att.dxf.text or ""),
                    "layer": str(att.dxf.layer or ""),
                })
    return {
        "ok": True,
        "available": True,
        "degraded": False,
        "engine": "cad_dxf",
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        "layers": layers,
        "texts": texts,
        "attribs": attribs,
    }


_DISPATCH = {
    "ocr_parse_page": _tool_ocr_parse_page,
    "ocr_parse_table_region": _tool_ocr_parse_table_region,
    "layout_detect_regions": _tool_layout_detect_regions,
    "cad_parse_dxf": _tool_cad_parse_dxf,
    "sidecar_health": _tool_sidecar_health,
}


def handle_jsonrpc_request(req: dict[str, Any]) -> Optional[dict[str, Any]]:
    """处理单条 JSON-RPC 2.0 请求；通知类消息（无 id）返回 None。"""
    if not isinstance(req, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    req_id = req.get("id")
    method = str(req.get("method") or "")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    # 通知消息不返回响应
    if method.startswith("notifications/") or (req_id is None and method in ("initialized",)):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"ok": True}}
    if method == "shutdown":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"ok": True}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        fn = _DISPATCH.get(name)
        if fn is None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        try:
            payload = fn(arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                    "structuredContent": payload,
                    "isError": not bool(payload.get("ok", True)),
                },
            }
        except Exception as exc:  # noqa: BLE001
            err_payload = {"ok": False, "available": False, "error": str(exc)}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err_payload, ensure_ascii=False)}],
                    "structuredContent": err_payload,
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> None:
    """运行基于换行分帧的 JSON-RPC 2.0 stdio 主循环。"""
    stdin = sys.stdin
    stdout = sys.stdout
    for raw_line in stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError as exc:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()
            continue
        resp = handle_jsonrpc_request(req)
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()
        if isinstance(req, dict) and req.get("method") == "shutdown":
            break


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PowerCostingAI OCR/CAD MCP Sidecar Worker")
    parser.add_argument("--mcp-stdio", action="store_true", help="以 JSON-RPC 2.0 stdio 模式运行")
    parser.add_argument("--threads", type=int, default=4, help="限制 ONNX/OpenMP 最大 CPU 线程数")
    parser.add_argument("--health", action="store_true", help="输出健康自检 JSON 后立即退出")
    args = parser.parse_args(argv)

    t_cnt = str(max(1, min(int(args.threads), 8)))
    os.environ["OMP_NUM_THREADS"] = t_cnt
    os.environ["MKL_NUM_THREADS"] = t_cnt
    os.environ["ORT_INTRA_OP_NUM_THREADS"] = t_cnt

    if args.health:
        sys.stdout.write(json.dumps(_tool_sidecar_health({}), ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 0

    serve_stdio()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
