# -*- coding: utf-8 -*-
"""本机离线局部 OCR 辅助器（严禁联网、不调在线视觉模型）。

仅用于图纸框选无文字层区域（如非标基础详图材料表）时，返回候选文本供人工核对确认（status="pending"）。
优先尝试本机已安装的 rapidocr_onnxruntime / pytesseract；不可用时使用 Windows 常驻 WinRT OcrEngine worker（消除 PowerShell 冷启动）；
均不可用时优雅降级返回 available=False，绝不抛 500 错误阻塞手工录入。
"""
import atexit
import os
import re
import subprocess
import tempfile
import threading

try:
    import pymupdf
except ImportError:  # PyMuPDF < 1.24 兼容
    import fitz as pymupdf  # type: ignore[no-redef]

_CAD_REBAR_GLYPHS = {
    "\ue000": "Φ",
    "\ue001": "Φ",
    "\ue002": "Φ",
    "%%130": "HPB300 ",
    "%%131": "HRB335 ",
    "%%132": "HRB400 ",
    "%%133": "HRB500 ",
    "%%c": "Φ",
    "%%C": "Φ",
    "%%d": "°",
    "%%D": "°",
    "%%p": "±",
    "%%P": "±",
    "∅": "Φ",
    "Ø": "Φ",
    "ø": "Φ",
    "φ": "Φ",
}

_REBAR_DIA_PATTERN = r"(?:6|8|10|12|14|16|18|20|22|25|28|32|36|40)"
_REBAR_HINT_KEYWORDS = ("钢筋", "直径", "主筋", "箍筋", "配筋", "分布筋", "rebar", "dia")


def clean_ocr_engineering_text(raw: str, *, col_hint: str = "") -> str:
    """修正 CAD 转曲图纸在离线 OCR 下的常见工程符号（严禁将千分位逗号误改为小数点或误伤合法电力型号）。

    支持：
    - `Φ`/`Ø`/`∅`/`%%c`/`%%d`/`%%p` 与 `%%130/131/132/133` CAD 钢筋符号归一化；
    - `HPB300`/`HRB335`/`HRB400`/`HRB500` 字母数字误识修复；
    - 标准千分位逗号剥离（`1,234.56 -> 1234.56`）；
    - 上下文规则纠偏 `018@200 -> Φ18@200`、`HRB400 018 -> HRB400 Φ18` 及钢筋/直径列下 `018 -> Φ18`；
    - 严禁篡改合法电力器材型号与钢号（如 `DX-016`、`JLB20A-010`、`2N-1U2-012`、`Q25`、`0.18`、`2018`）。
    """
    s = str(raw or "")
    for k, v in _CAD_REBAR_GLYPHS.items():
        s = s.replace(k, v)
    # 剥离标准千分位逗号（如 1,234.56 -> 1234.56），不把逗号硬替为小数点
    s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", s)
    s = re.sub(r"(?<=\d)\s*[·．]\s*(?=\d)", ".", s)
    s = re.sub(r"\bHPB[3J][0O]{2}\b", "HPB300", s, flags=re.IGNORECASE)
    s = re.sub(r"\bHRB33[5S]\b", "HRB335", s, flags=re.IGNORECASE)
    s = re.sub(r"\bHRB4[0O]{2}\b", "HRB400", s, flags=re.IGNORECASE)
    s = re.sub(r"\bHRB5[0O]{2}\b", "HRB500", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(HPB300|HRB335|HRB400|HRB500) {2,}", r"\1 ", s)
    # 典型配筋间距模式：O16@200 / 014@150 / 018@200 -> Φ16@200 / Φ14@150 / Φ18@200（排除前置 - / _）
    s = re.sub(
        rf"(?<![\dA-Za-z.\-/_])[0OoQ]({_REBAR_DIA_PATTERN})(?=\s*@\s*\d)",
        r"Φ\1",
        s,
    )
    # 紧跟钢筋牌号后的直径误识：HRB400 018 / HPB300 O10 -> HRB400 Φ18 / HPB300 Φ10
    s = re.sub(
        rf"\b(HPB300|HRB335|HRB400|HRB500)(\s*)[0OoQ]({_REBAR_DIA_PATTERN})(?![\d.])",
        r"\1\2Φ\3",
        s,
    )
    # 若列语义明确命中钢筋/直径/主筋等（不含宽泛“规格”），仅对 [0Oo] 纠偏（严禁误改 Q25 钢号或 DX-016 型号）
    hint_low = str(col_hint or "").lower()
    if hint_low and any(k in hint_low for k in _REBAR_HINT_KEYWORDS):
        s = re.sub(
            rf"(?<![\dA-Za-z.\-/_])[0Oo]({_REBAR_DIA_PATTERN})(?![\d.])",
            r"Φ\1",
            s,
        )
    return s

_RAPID_OCR = None
_RAPID_CHECKED = False


class _WinRtOcrWorker:
    """Windows 常驻轻量 WinRT OcrEngine 子进程池，避免每次框选 1~2s PowerShell 冷启动（修复 D-11）。"""

    def __init__(self):
        self._lock = threading.RLock()
        self._proc = None

    def _ensure_started(self):
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        ps_loop = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $m = $asTaskGeneric.MakeGenericMethod($type); $t = $m.Invoke($null, @($op)); $t.Wait(); $t.Result }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { exit 2 }
while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ($line -eq '__EXIT__') { break }
    try {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($line)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $stream.Dispose()
        Write-Output $res.Text
    } catch {
        Write-Output ''
    }
    Write-Output '<<<TIZI_OCR_END>>>'
}
"""
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-Command", ps_loop],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="ignore",
            bufsize=1,
        )
        return self._proc

    def recognize_file(self, img_path: str) -> str | None:
        with self._lock:
            try:
                proc = self._ensure_started()
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(img_path + "\n")
                proc.stdin.flush()
                lines = []
                while True:
                    ln = proc.stdout.readline()
                    if not ln:
                        self.close()
                        return None
                    s = ln.rstrip("\r\n")
                    if s == "<<<TIZI_OCR_END>>>":
                        break
                    lines.append(s)
                return "\n".join(lines).strip()
            except Exception:  # noqa: BLE001
                self.close()
                return None

    def close(self):
        with self._lock:
            if self._proc is not None:
                try:
                    if self._proc.poll() is None:
                        self._proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
                self._proc = None


_WINRT_WORKER = _WinRtOcrWorker()
atexit.register(_WINRT_WORKER.close)


def ocr_pdf_region(
    path: str,
    page: int,
    bbox: list,
    dpi: int = 260,
    *,
    use_router: bool = False,
    mcp_bridge=None,
    clean_stamp: bool = False,
    col_hint: str = "",
):
    """对 PDF 指定区域做本机离线 OCR，返回 {"available", "engine", "text", "lines", "reason"}（可选含 "words"）。"""
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        raise ValueError("bbox 必须为 4 个数值")

    clip_list = [float(v) for v in bbox]
    # 0) 若显式启用 StructuredOcrRouter 或传入 MCP 侧车桥接，优先走 RapidONNX / 侧车结构化通道
    if use_router or mcp_bridge is not None:
        try:
            from .ocr_structured import StructuredOcrRouter

            router = StructuredOcrRouter(mcp_bridge=mcp_bridge)
            sres = router.parse_pdf_page(
                path,
                page_index=int(page),
                clip_bbox_pdf=clip_list,
                dpi=max(150, min(int(dpi), 400)),
                clean_stamp=clean_stamp,
                prefer_vector=False,
            )
            if sres.carrier_tier in ("tier2_onnx", "tier3_sidecar") and (sres.text_blocks or sres.tables):
                words = [
                    {
                        "text": clean_ocr_engineering_text(str(tb.get("text") or ""), col_hint=col_hint),
                        "bbox_pdf": tb.get("bbox_pdf"),
                        "conf": float(tb.get("conf", 0.9)),
                    }
                    for tb in sres.text_blocks
                    if str(tb.get("text") or "").strip()
                ]
                lines = [w["text"] for w in words]
                if not lines and sres.tables:
                    lines = [
                        clean_ocr_engineering_text(c.text, col_hint=col_hint)
                        for tbl in sres.tables
                        for c in tbl.cells
                        if c.text.strip()
                    ]
                return {
                    "available": True,
                    "engine": sres.engine,
                    "text": "\n".join(lines),
                    "lines": lines,
                    "words": words,
                    "reason": "" if lines else "侧车 OCR 未识别出文字，请人工照图录入",
                }
        except Exception:  # noqa: BLE001
            pass

    doc = pymupdf.open(path)
    try:
        if page < 0 or page >= len(doc):
            raise IndexError("页码超出范围")
        pg = doc[int(page)]
        page_w_pt, page_h_pt = float(pg.rect.width), float(pg.rect.height)
        clip = pymupdf.Rect(*clip_list)
        if clip.is_empty:
            return {"available": True, "engine": "none", "text": "", "lines": [], "words": [], "reason": "选区为空"}
        eff_dpi = max(150, min(int(dpi), 320))
        scale = eff_dpi / 72.0
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False)
        if clean_stamp:
            try:
                import io
                from PIL import Image
                from .ocr_preprocess import clean_engineering_stamp

                im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                im, _ = clean_engineering_stamp(im)
                buf = io.BytesIO()
                im.save(buf, format="PNG")
                png_bytes = buf.getvalue()
            except Exception:  # noqa: BLE001
                png_bytes = pix.tobytes("png")
        else:
            png_bytes = pix.tobytes("png")
    finally:
        doc.close()

    # 1) 优先尝试 rapidocr / rapidocr_onnxruntime（跨平台且纯离线）
    global _RAPID_OCR, _RAPID_CHECKED
    if not _RAPID_CHECKED:
        _RAPID_CHECKED = True
        for mod_name in ("rapidocr", "rapidocr_onnxruntime"):
            try:
                mod = __import__(mod_name)
                cls = getattr(mod, "RapidOCR", None)
                if cls is not None:
                    _RAPID_OCR = cls()
                    break
            except Exception:  # noqa: BLE001
                _RAPID_OCR = None
    if _RAPID_OCR is not None:
        try:
            from .ocr_structured import pixel_bbox_to_pdf_bbox

            res_raw = _RAPID_OCR(png_bytes)
            res = res_raw[0] if isinstance(res_raw, tuple) else res_raw
            lines = []
            words = []
            for item in (res or []):
                if not isinstance(item, (list, tuple)) or len(item) < 2:
                    continue
                txt = clean_ocr_engineering_text(str(item[1]).strip(), col_hint=col_hint)
                if not txt:
                    continue
                lines.append(txt)
                bpdf = None
                try:
                    if item[0]:
                        bpdf = pixel_bbox_to_pdf_bbox(
                            item[0], eff_dpi, page_w_pt, page_h_pt, (clip_list[0], clip_list[1])
                        )
                except Exception:  # noqa: BLE001
                    bpdf = None
                words.append({
                    "text": txt,
                    "bbox_pdf": bpdf,
                    "conf": float(item[2]) if len(item) >= 3 else 0.9,
                })
            return {
                "available": True, "engine": "rapidocr",
                "text": "\n".join(lines), "lines": lines, "words": words,
                "reason": "" if lines else "RapidOCR 未识别出文字，请人工照图录入",
            }
        except Exception:  # noqa: BLE001
            pass

    # 2) 其次尝试 pytesseract（若用户本机已装）
    try:
        import io
        import pytesseract
        from PIL import Image
        img = Image.open(io.BytesIO(png_bytes))
        txt = clean_ocr_engineering_text((pytesseract.image_to_string(img, lang="chi_sim+eng") or "").strip(), col_hint=col_hint)
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        return {
            "available": True, "engine": "tesseract",
            "text": "\n".join(lines), "lines": lines,
            "reason": "" if lines else "离线 OCR 未识别出文字，请人工照图录入",
        }
    except Exception:  # noqa: BLE001
        pass

    # 3) Windows 本机常驻 WinRT OcrEngine worker（完全离线，低延迟复用）
    if os.name == "nt":
        tmp_png = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tf.write(png_bytes)
                tmp_png = tf.name
            txt = _WINRT_WORKER.recognize_file(tmp_png)
            if txt is not None:
                txt = clean_ocr_engineering_text(txt, col_hint=col_hint)
                lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                return {
                    "available": True, "engine": "windows_ocr",
                    "text": "\n".join(lines), "lines": lines,
                    "reason": "" if lines else "Windows 离线 OCR 未识别出文字，请人工照图录入",
                }
        except Exception:  # noqa: BLE001
            pass
        finally:
            if tmp_png:
                try:
                    os.unlink(tmp_png)
                except OSError:
                    pass

    return {
        "available": False,
        "engine": "unavailable",
        "text": "",
        "lines": [],
        "reason": "本机未检测到离线 OCR 引擎（未安装 Tesseract 且 WinRT OCR 不可用），请直接照图手工录入。",
    }
