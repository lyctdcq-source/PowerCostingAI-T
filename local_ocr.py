"""本机离线中文 OCR 与扫描件印章检测（基于 Windows 10/11 系统自带 Windows.Media.Ocr + Pillow，纯本机无联网）。

核心能力：
1. 针对 CAD 单线笔画图纸和扫描件 PDF，按页流式输出识别进度（支持百页级勘察报告实时进度条）。
2. 自动检测扫描件页面上的红色/暗红公章、专用章、骑缝章（兼容白纸及绿/蓝/黄等彩色封面纸）。
3. 送入 OCR 前自动做“去红章增强”（将印章红色像素替换为局部纸张底色），解决公章盖在单位名称上导致漏识的问题。
"""
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

CAD_MAX_SIDE = 4000    # 大幅面 CAD 图纸单分块长边像素（左右双分块等效 ~7200px 横向分辨率，看清窄体单线说明字）
DOC_MAX_SIDE = 2200    # 普通 A4 报告/扫描页长边像素（约 200 DPI，兼顾清晰度与百页扫描速度）


_PS_STREAM_SCRIPT = r"""
param([string]$ListFile)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    ,$netTask.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language('zh-Hans-CN')))
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) {
    exit 0
}

$entries = Get-Content -LiteralPath $ListFile -Encoding UTF8
foreach ($entry in $entries) {
    if ([string]::IsNullOrWhiteSpace($entry)) { continue }
    $parts = $entry.Split([char]"`t", 2)
    if ($parts.Length -lt 2) { continue }
    $pageNo = [int]$parts[0]
    $imgPath = $parts[1]
    $bytes = [System.IO.File]::ReadAllBytes($imgPath)
    $ms = New-Object System.IO.MemoryStream(,$bytes)
    $ras = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($ms)
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($ras)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $ocr = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $w = [double]$bitmap.PixelWidth
    $h = [double]$bitmap.PixelHeight
    $lines = New-Object System.Collections.Generic.List[object]
    foreach ($line in $ocr.Lines) {
        $words = New-Object System.Collections.Generic.List[object]
        foreach ($wd in $line.Words) {
            $r = $wd.BoundingRect
            $words.Add(@{
                t = $wd.Text
                b = @(
                    [math]::Round($r.X / $w, 5),
                    [math]::Round($r.Y / $h, 5),
                    [math]::Round(($r.X + $r.Width) / $w, 5),
                    [math]::Round(($r.Y + $r.Height) / $h, 5)
                )
            })
        }
        $txt = ($words | ForEach-Object { $_.t }) -join ''
        if ($txt.Length -gt 0) {
            $lines.Add(@{ text = $txt; words = $words })
        }
    }
    $ms.Dispose()
    $row = @{ page = $pageNo; lines = $lines } | ConvertTo-Json -Depth 6 -Compress
    [Console]::Out.WriteLine($row)
    [Console]::Out.Flush()
}
"""


def detect_and_clean_stamps(pil_img, sensitive=False):
    """在页面图像上检测扫描版红章/公章，并返回 (stamps_uv_list, 去红章后的图像副本或原图)。

    sensitive=True 用于用户显式下达“把第X页公章去掉”时的二次高灵敏度补检（降低淡红印章阈值）。
    """
    rgb = pil_img.convert('RGB')
    w0, h0 = rgb.size
    thumb_scale = min(1.0, 680.0 / max(1, max(w0, h0)))
    tw, th = max(32, int(round(w0 * thumb_scale))), max(32, int(round(h0 * thumb_scale)))
    small = rgb.resize((tw, th), Image.Resampling.BILINEAR)
    raw = small.tobytes()

    min_rg = 8 if sensitive else 11
    min_rb = 6 if sensitive else 9
    # 网格聚类定位印章核心
    cell = max(5, min(tw, th) // 72)
    counts = {}
    for y in range(th):
        row_off = y * tw * 3
        gy = y // cell
        for x in range(tw):
            idx = row_off + x * 3
            r, g, b = raw[idx], raw[idx + 1], raw[idx + 2]
            if r >= 88 and g <= 232 and (r - g) >= min_rg and (r - b) >= min_rb:
                key = (x // cell, gy)
                counts[key] = counts.get(key, 0) + 1

    active = {k for k, n in counts.items() if n >= 2}
    if not active:
        return [], rgb

    # 邻域连通域合并（仅容许 1 格间隙，避免相邻的出图专用章和底部圆形公章粘连成超宽大框被过滤掉）
    visited = set()
    stamps = []
    for start in active:
        if start in visited:
            continue
        comp = []
        stack = [start]
        visited.add(start)
        while stack:
            cx, cy = stack.pop()
            comp.append((cx, cy))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    nb = (cx + dx, cy + dy)
                    if nb in active and nb not in visited:
                        visited.add(nb)
                        stack.append(nb)
        total_px = sum(counts[c] for c in comp)
        if total_px < (12 if sensitive else 16):
            continue
        gx0 = min(c[0] for c in comp) * cell
        gy0 = min(c[1] for c in comp) * cell
        gx1 = min(tw, (max(c[0] for c in comp) + 1) * cell)
        gy1 = min(th, (max(c[1] for c in comp) + 1) * cell)

        # 在核心周围小幅生长补齐偏淡印章外圈（不跨远距离以免吞并邻章）
        pad = max(cell * 2, int(0.022 * min(tw, th)))
        sx0, sy0 = max(0, gx0 - pad), max(0, gy0 - pad)
        sx1, sy1 = min(tw - 1, gx1 + pad), min(th - 1, gy1 + pad)
        rx0, ry0, rx1, ry1 = gx0, gy0, gx1, gy1
        for yy in range(sy0, sy1 + 1):
            roff = yy * tw * 3
            for xx in range(sx0, sx1 + 1):
                i = roff + xx * 3
                r, g, b = raw[i], raw[i + 1], raw[i + 2]
                if r >= 82 and g <= 235 and (r - g) >= 6 and (r - b) >= 5:
                    if xx < rx0:
                        rx0 = xx
                    if xx > rx1:
                        rx1 = xx
                    if yy < ry0:
                        ry0 = yy
                    if yy > ry1:
                        ry1 = yy

        u0, v0, u1, v1 = rx0 / tw, ry0 / th, rx1 / tw, ry1 / th
        bw, bh = u1 - u0, v1 - v0
        real_w_px = bw * w0
        real_h_px = bh * h0
        # 支持圆形公章、执业印章及较宽的矩形“出图专用章”（A4 页宽占比可达 60%+）
        if 0.03 <= bw <= 0.75 and 0.022 <= bh <= 0.55:
            # 仅对宽度适中的圆形公章在彩色封皮上半圈偏淡时做近似圆形高度补齐（宽矩形专用章不拉高）
            if bw <= 0.34 and 0.45 * real_w_px <= real_h_px < 0.85 * real_w_px:
                need_h = (real_w_px / max(1, h0)) * 0.96
                vc = (v0 + v1) * 0.5
                v0 = max(0.0, vc - need_h * 0.52)
                v1 = min(1.0, vc + need_h * 0.48)
                bh = v1 - v0
            aspect = (bw * w0) / max(1.0, bh * h0)
            if 0.35 <= aspect <= 4.8:
                stamps.append([
                    round(max(0.0, u0 - 0.006), 4),
                    round(max(0.0, v0 - 0.006), 4),
                    round(min(1.0, u1 + 0.006), 4),
                    round(min(1.0, v1 + 0.006), 4),
                ])

    if not stamps:
        return [], rgb

    # 仅合并互相高度嵌套（>=45% 面积包含，如公章外环包住中心五角星）的框，不把上下相邻的两个不同印章合并
    merged = True
    while merged:
        merged = False
        next_stamps = []
        for b in stamps:
            hit = False
            b_area = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
            for m in next_stamps:
                m_area = max(1e-6, (m[2] - m[0]) * (m[3] - m[1]))
                ix = max(0.0, min(b[2], m[2]) - max(b[0], m[0]))
                iy = max(0.0, min(b[3], m[3]) - max(b[1], m[1]))
                inter = ix * iy
                if inter / min(b_area, m_area) >= 0.45:
                    m[0], m[1] = min(m[0], b[0]), min(m[1], b[1])
                    m[2], m[3] = max(m[2], b[2]), max(m[3], b[3])
                    hit = True
                    merged = True
                    break
            if not hit:
                next_stamps.append(list(b))
        stamps = next_stamps

    # 为 OCR 生成去红章副本：仅在检测到的印章区域内将偏红印章像素替换为周边纸张亮色，让被盖住的黑字清晰浮现
    cleaned = rgb.copy()
    px = cleaned.load()
    for u0, v0, u1, v1 in stamps:
        x0, y0 = max(0, int(u0 * w0)), max(0, int(v0 * h0))
        x1, y1 = min(w0 - 1, int(u1 * w0)), min(h0 - 1, int(v1 * h0))
        border = []
        step_x = max(1, (x1 - x0) // 16)
        for xx in range(x0, x1 + 1, step_x):
            border.append(px[xx, y0])
            border.append(px[xx, y1])
        border.sort(key=lambda p: p[0] + p[1] + p[2], reverse=True)
        bg = border[len(border) // 4] if border else (255, 255, 255)
        bg_rg = bg[0] - bg[1]
        for yy in range(y0, y1 + 1):
            for xx in range(x0, x1 + 1):
                r, g, b = px[xx, yy]
                if r >= 80 and ((r - g) >= 8 or (bg_rg < -12 and (r - g) - bg_rg >= 24 and r > 95)):
                    px[xx, yy] = bg
    return stamps, cleaned


def is_stamp_image(pil_img):
    """判断单张独立嵌入图片（或裁切图）是否为红色公章/专用章/执业章（不受整页占比上限 0.75 限制）。"""
    rgb = pil_img.convert('RGB')
    w0, h0 = rgb.size
    if w0 < 16 or h0 < 16:
        return False
    # 缩放到最大边 160px 以毫秒级完成红章色彩与非实心块检测
    sc = min(1.0, 160.0 / max(1, max(w0, h0)))
    tw, th = max(16, int(round(w0 * sc))), max(16, int(round(h0 * sc)))
    small = rgb.resize((tw, th), Image.Resampling.BILINEAR)
    raw = small.tobytes()
    total = tw * th
    red_px = 0
    bright_bg = 0
    min_x, min_y, max_x, max_y = tw, th, -1, -1
    for y in range(th):
        off = y * tw * 3
        for x in range(tw):
            i = off + x * 3
            r, g, b = raw[i], raw[i + 1], raw[i + 2]
            if r >= 110 and g <= 185 and b <= 185 and (r - g) >= 35 and (r - b) >= 30:
                red_px += 1
                if x < min_x: min_x = x
                if x > max_x: max_x = x
                if y < min_y: min_y = y
                if y > max_y: max_y = y
            elif r >= 215 and g >= 215 and b >= 215:
                bright_bg += 1
    if red_px < 18:
        return False
    red_ratio = red_px / max(1, total)
    # 真实公章是镂空红环/红字/五角星：红色像素占比通常在 1.5% ~ 58% 之间，而非整张实心纯红装饰条（>70%）
    if not (0.015 <= red_ratio <= 0.65):
        return False
    span_w = (max_x - min_x + 1) / max(1, tw)
    span_h = (max_y - min_y + 1) / max(1, th)
    if span_w < 0.15 or span_h < 0.15:
        return False
    # 存在足够浅色背景或非红像素（确保不是纯红警告色块）
    if (bright_bg / max(1, total)) >= 0.12 or red_ratio <= 0.45:
        return True
    return False


def is_qr_code_image(pil_img):
    """毫秒级判断独立嵌入图片是否为二维码或半透明二维码水印（纯 PIL，无外网/额外依赖）。"""
    rgb = pil_img.convert('RGB')
    w0, h0 = rgb.size
    if w0 < 24 or h0 < 24:
        return False
    aspect = w0 / max(1.0, float(h0))
    if not (0.78 <= aspect <= 1.28):
        return False

    # 1. 低色彩饱和度校验：二维码（含灰白半透明水印）几乎为无彩色
    sz = 84
    small = rgb.resize((sz, sz), Image.Resampling.BILINEAR)
    raw = small.tobytes()
    total = sz * sz
    chroma_sum = 0
    grays = bytearray(total)
    min_g = 255
    max_g = 0
    for idx in range(total):
        i = idx * 3
        r, g, b = raw[i], raw[i + 1], raw[i + 2]
        chroma_sum += abs(r - g) + abs(g - b)
        gv = (r * 77 + g * 150 + b * 29) >> 8
        grays[idx] = gv
        if gv < min_g:
            min_g = gv
        if gv > max_g:
            max_g = gv
    if (chroma_sum / total) > 26.0:
        return False
    if (max_g - min_g) < 16:
        return False

    # 2. 动态阈值二值化（兼容低对比度半透明灰色二维码水印）
    thr = (min_g + max_g) // 2
    dark = [1 if g <= thr else 0 for g in grays]

    # 3. 剥离四周空白静区，锁定二维码主体外接框
    min_x, min_y, max_x, max_y = sz, sz, -1, -1
    for y in range(sz):
        row_off = y * sz
        for x in range(sz):
            if dark[row_off + x]:
                if x < min_x: min_x = x
                if x > max_x: max_x = x
                if y < min_y: min_y = y
                if y > max_y: max_y = y
    if max_x <= min_x or max_y <= min_y:
        return False
    bw = max_x - min_x + 1
    bh = max_y - min_y + 1
    if bw < 20 or bh < 20:
        return False
    b_aspect = bw / max(1.0, float(bh))
    if not (0.78 <= b_aspect <= 1.28):
        return False

    # 4. 主体暗像素占比与高密度黑白跳变检验
    area = bw * bh
    dark_cnt = 0
    row_trans = 0
    for y in range(min_y, max_y + 1):
        row_off = y * sz
        prev = dark[row_off + min_x]
        dark_cnt += prev
        for x in range(min_x + 1, max_x + 1):
            cur = dark[row_off + x]
            dark_cnt += cur
            if cur != prev:
                row_trans += 1
                prev = cur
    dark_ratio = dark_cnt / max(1, area)
    if not (0.20 <= dark_ratio <= 0.80):
        return False

    col_trans = 0
    for x in range(min_x, max_x + 1):
        prev = dark[min_y * sz + x]
        for y in range(min_y + 1, max_y + 1):
            cur = dark[y * sz + x]
            if cur != prev:
                col_trans += 1
                prev = cur

    avg_row_trans = row_trans / max(1.0, float(bh))
    avg_col_trans = col_trans / max(1.0, float(bw))
    if avg_row_trans < 5.5 or avg_col_trans < 5.5:
        return False

    # 5. QR 码三定位角（左上、右上、左下）均应有显著暗像素与中心黑块
    cw = max(4, int(bw * 0.28))
    ch = max(4, int(bh * 0.28))
    corners = [
        (min_x, min_y),
        (max_x - cw + 1, min_y),
        (min_x, max_y - ch + 1),
    ]
    for cx0, cy0 in corners:
        c_dark = 0
        for y in range(cy0, cy0 + ch):
            off = y * sz
            for x in range(cx0, cx0 + cw):
                c_dark += dark[off + x]
        c_ratio = c_dark / max(1, cw * ch)
        if not (0.25 <= c_ratio <= 0.88):
            return False
    return True


def scan_stamps_on_pages(pdf_path, page_numbers, sensitive=True):
    """对指定页面单独做高灵敏度红章/专用章图像补检，返回 {page_no: [[u0, v0, u1, v1], ...]}。"""
    if not page_numbers:
        return {}
    out = {}
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        for pno in page_numbers:
            if not (1 <= pno <= len(doc)):
                continue
            page = doc[pno - 1]
            try:
                w, h = page.get_size()
                scale = min(2.5, 1600.0 / max(1.0, max(w, h)))
                pil_img = page.render(scale=scale).to_pil()
                stamps, _ = detect_and_clean_stamps(pil_img, sensitive=sensitive)
                if stamps:
                    out[pno] = stamps
            finally:
                page.close()
    finally:
        doc.close()
    return out


def ocr_pdf_pages(pdf_path, page_numbers, on_progress=None):
    """批量对指定页码（1-based）渲染、检测扫描公章并流式执行本机离线 OCR。

    返回 (ocr_lines_by_page, raster_stamps_by_page)：
      ocr_lines_by_page: {page_no: [{'text', 'box', 'words'}, ...]}
      raster_stamps_by_page: {page_no: [[u0, v0, u1, v1], ...]}
    """
    if not page_numbers:
        return {}, {}
    tmp_dir = Path(tempfile.mkdtemp(prefix='pca-ocr-'))
    stamps_map = {}
    out = {}
    total = len(page_numbers)
    try:
        tasks = []   # [{'id': key, 'page': pno, 'path': ..., 'u_off': 0.0, 'u_span': 1.0}]
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            for idx, pno in enumerate(page_numbers, 1):
                if not (1 <= pno <= len(doc)):
                    continue
                page = doc[pno - 1]
                try:
                    w, h = page.get_size()
                    is_cad = max(w, h) >= 1000 and w > h
                    if is_cad and len(page_numbers) <= 20:
                        # 大幅面横向 CAD 图纸：用更高倍率渲染并拆成左右两块重叠切片送 OCR，使右侧“说明”细窄笔画字高翻倍
                        scale = min(5.5, (CAD_MAX_SIDE * 1.65) / max(1.0, w))
                        full_img = page.render(scale=scale).to_pil()
                        stamps, ocr_img = detect_and_clean_stamps(full_img)
                        if stamps:
                            stamps_map[pno] = stamps
                        fw, fh = ocr_img.size
                        for tile_id, (u0, u1) in enumerate(((0.0, 0.54), (0.46, 1.0))):
                            crop = ocr_img.crop((int(fw * u0), 0, int(fw * u1), fh))
                            # 确保切片不超过 Windows OCR 4096 上限
                            cw_t, ch_t = crop.size
                            if max(cw_t, ch_t) > 4000:
                                r_sc = 4000.0 / max(cw_t, ch_t)
                                crop = crop.resize((int(cw_t * r_sc), int(ch_t * r_sc)), Image.Resampling.BILINEAR)
                            png = tmp_dir / f'p{pno}_{tile_id}.png'
                            crop.save(png)
                            tasks.append({'key': f'{pno}_{tile_id}', 'page': pno, 'path': str(png), 'u0': u0, 'uspan': u1 - u0})
                    else:
                        max_side = CAD_MAX_SIDE if is_cad else DOC_MAX_SIDE
                        scale = min(4.0, max_side / max(1.0, max(w, h)))
                        pil_img = page.render(scale=scale).to_pil()
                        stamps, ocr_img = detect_and_clean_stamps(pil_img)
                        if stamps:
                            stamps_map[pno] = stamps
                        png = tmp_dir / f'p{pno}.png'
                        ocr_img.save(png)
                        tasks.append({'key': str(pno), 'page': pno, 'path': str(png), 'u0': 0.0, 'uspan': 1.0})
                finally:
                    page.close()
                if on_progress:
                    on_progress('render', idx, total, pno)
        finally:
            doc.close()

        if not tasks:
            return {}, stamps_map

        if sys.platform != 'win32':
            # 与提资复用离线 ONNX 依赖，保持 WinRT 的归一化坐标约定。
            try:
                from rapidocr_onnxruntime import RapidOCR
                from PIL import Image as RasterImage
            except ImportError:
                return {}, stamps_map
            engine = RapidOCR()
            for index, task in enumerate(tasks, 1):
                number = task['page']
                rows, _ = engine(task['path'], use_cls=False)
                with RasterImage.open(task['path']) as img:
                    w, h = img.size
                lines = out.setdefault(number, [])
                for polygon, text, _ in rows or []:
                    xs = [task['u0'] + task['uspan'] * x / w for x, y in polygon]
                    ys = [y / h for x, y in polygon]
                    box = [min(xs), min(ys), max(xs), max(ys)]
                    if any(l['text']==text and abs(l['box'][0]-box[0])<.015
                           and abs(l['box'][1]-box[1])<.008 for l in lines):
                        continue
                    lines.append({'text':text, 'box':box, 'words':[{'t':text,'b':box}]})
                if on_progress:
                    on_progress('ocr',index,len(tasks),number)
            return out, stamps_map

        task_by_id = {i + 1: t for i, t in enumerate(tasks)}
        list_file = tmp_dir / 'tasks.tsv'
        list_file.write_text('\n'.join(f"{tid}\t{t['path']}" for tid, t in task_by_id.items()), encoding='utf-8')
        runner = tmp_dir / 'run_ocr.ps1'
        runner.write_text(_PS_STREAM_SCRIPT, encoding='utf-8-sig')
        flags = 0x08000000 if sys.platform == 'win32' else 0
        proc = subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', str(runner), str(list_file)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', errors='replace', creationflags=flags,
        )
        done = 0
        try:
            for raw_line in proc.stdout:
                s = raw_line.strip()
                if not s or not s.startswith('{'):
                    continue
                try:
                    row = json.loads(s)
                except ValueError:
                    continue
                tid = int(row.get('page') or 0)
                tmeta = task_by_id.get(tid)
                if not tmeta:
                    continue
                pno = tmeta['page']
                u_off, u_span = tmeta['u0'], tmeta['uspan']
                page_lines = out.setdefault(pno, [])
                for ln in (row.get('lines') or []):
                    raw_words = ln.get('words') or []
                    if not raw_words:
                        continue
                    words = []
                    for w in raw_words:
                        wb = w['b']
                        words.append({
                            't': w['t'],
                            'b': [
                                round(u_off + wb[0] * u_span, 5),
                                wb[1],
                                round(u_off + wb[2] * u_span, 5),
                                wb[3],
                            ],
                        })
                    u0 = min(w['b'][0] for w in words)
                    v0 = min(w['b'][1] for w in words)
                    u1 = max(w['b'][2] for w in words)
                    v1 = max(w['b'][3] for w in words)
                    txt = ln.get('text') or ''
                    # 去重左右重叠带里的重复行
                    if any(ex['text'] == txt and abs(ex['box'][1] - v0) < 0.008 and abs(ex['box'][0] - u0) < 0.015 for ex in page_lines):
                        continue
                    page_lines.append({'text': txt, 'box': [u0, v0, u1, v1], 'words': words})
                done += 1
                if on_progress:
                    on_progress('ocr', done, len(tasks), pno)
            proc.wait(timeout=30)
        finally:
            if proc.stdout:
                proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
        return out, stamps_map
    except Exception:
        return out, stamps_map
    finally:
        for f in tmp_dir.glob('*'):
            f.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass


def _char_boxes(line):
    """将行内 words 展开为逐字符坐标列表 [(char, [u0, v0, u1, v1]), ...]。"""
    chars = []
    for wd in line.get('words') or []:
        t = wd.get('t') or ''
        b = wd.get('b') or [0, 0, 0, 0]
        if not t:
            continue
        if len(t) == 1:
            chars.append((t, b))
        else:
            step = (b[2] - b[0]) / len(t)
            for idx, ch in enumerate(t):
                chars.append((ch, [b[0] + idx * step, b[1], b[0] + (idx + 1) * step, b[3]]))
    return chars


def _pad_box(box, pad_x=0.0004, pad_y=0.0008):
    return [
        round(max(0.0, box[0] - pad_x), 4),
        round(max(0.0, box[1] - pad_y), 4),
        round(min(1.0, box[2] + pad_x), 4),
        round(min(1.0, box[3] + pad_y), 4),
    ]


def find_substring_boxes(ocr_lines, target, allow_fuzzy=True):
    """在 OCR 行结果中定位子串 target 的精确字符级边界框列表 [(matched_text, box), ...]。"""
    kw = ''.join(str(target or '').split())
    if not kw:
        return []
    hits = []
    for line in ocr_lines or []:
        chars = [(ch, b) for ch, b in _char_boxes(line) if not ch.isspace()]
        if len(chars) < len(kw):
            continue
        full = ''.join(ch for ch, _ in chars)
        start = 0
        found_in_line = False
        while True:
            pos = full.find(kw, start)
            if pos < 0:
                break
            seg = chars[pos:pos + len(kw)]
            box = [min(x[1][0] for x in seg), min(x[1][1] for x in seg),
                   max(x[1][2] for x in seg), max(x[1][3] for x in seg)]
            hits.append((''.join(x[0] for x in seg), _pad_box(box)))
            found_in_line = True
            start = pos + len(kw)

        if not found_in_line and allow_fuzzy and len(kw) >= 3:
            n = len(kw)
            # 3 字词（如三字县区名）容许单字因 CAD 笔画粘连被认偏（3 中 2 同序同位命中）
            need = 2 if n == 3 else max(3, math.ceil(n * 0.75))
            best = None
            for i in range(len(chars) - n + 1):
                window = ''.join(chars[i + k][0] for k in range(n))
                same = sum(1 for a, b in zip(window, kw) if a == b)
                if same >= need and (best is None or same > best[0]):
                    best = (same, i, window)
            if best is not None:
                _, pos, window = best
                seg = chars[pos:pos + n]
                box = [min(x[1][0] for x in seg), min(x[1][1] for x in seg),
                       max(x[1][2] for x in seg), max(x[1][3] for x in seg)]
                hits.append((window, _pad_box(box)))
    return hits


def ocr_pil_images(img_map):
    """对内存中的一批 PIL 图像 {key: PIL.Image} 执行本机离线 OCR，返回 {key: [line_text, ...]}。
    常用于快速体检 PDF 封面品牌背景图、嵌入单位 Logo 图片中是否含有中英文单位名称。
    """
    if sys.platform != 'win32' or not img_map:
        return {}
    tmp_dir = Path(tempfile.mkdtemp(prefix='pca-img-ocr-'))
    out = {}
    try:
        key_by_id = {}
        tsv_lines = []
        for idx, (k, pil_img) in enumerate(img_map.items(), 1):
            if pil_img is None:
                continue
            im = pil_img.convert('RGB')
            w, h = im.size
            if w < 16 or h < 16:
                continue
            # 适度缩放以提高 OCR 识别率与速度
            if max(w, h) < 400:
                sc = min(3.0, 600.0 / max(1, max(w, h)))
                im = im.resize((int(w * sc), int(h * sc)), Image.Resampling.BILINEAR)
            elif max(w, h) > 2000:
                sc = 2000.0 / max(w, h)
                im = im.resize((int(w * sc), int(h * sc)), Image.Resampling.BILINEAR)
            png = tmp_dir / f'img_{idx}.png'
            im.save(png)
            key_by_id[idx] = k
            tsv_lines.append(f'{idx}\t{png}')
        if not tsv_lines:
            return {}
        list_file = tmp_dir / 'tasks.tsv'
        list_file.write_text('\n'.join(tsv_lines), encoding='utf-8')
        runner = tmp_dir / 'run_ocr.ps1'
        runner.write_text(_PS_STREAM_SCRIPT, encoding='utf-8-sig')
        flags = 0x08000000 if sys.platform == 'win32' else 0
        proc = subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', str(runner), str(list_file)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', errors='replace', creationflags=flags,
        )
        try:
            for raw_line in proc.stdout:
                s = raw_line.strip()
                if not s or not s.startswith('{'):
                    continue
                try:
                    row = json.loads(s)
                except ValueError:
                    continue
                tid = int(row.get('page') or 0)
                k = key_by_id.get(tid)
                if k is None:
                    continue
                lines_txt = []
                for ln in (row.get('lines') or []):
                    words = ln.get('words') or []
                    # 英文单词间补空格（如 CHINA SOUTHERN POWER GRID），中文紧凑拼接
                    joined_en = ' '.join(str(w.get('t') or '') for w in words if w.get('t'))
                    raw_t = str(ln.get('text') or '')
                    if raw_t:
                        lines_txt.append(raw_t)
                    if joined_en and joined_en != raw_t:
                        lines_txt.append(joined_en)
                out[k] = lines_txt
            proc.wait(timeout=30)
        finally:
            if proc.stdout:
                proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
        return out
    except Exception:
        return out
    finally:
        for f in tmp_dir.glob('*'):
            f.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass
