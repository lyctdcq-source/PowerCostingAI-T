"""施工图 PDF 脱敏：删除右下角图签（单位名称与标志、工程名称、图号、签字）、出图章与签章，清除文件属性。

真正删除页面对象，而不是盖白框：盖白框的 PDF 拿掉白框（或直接提取矢量）就能看到原内容。
处理在本机完成，原文件不改动，成果写到输出文件夹，文件名加“_已脱敏”。

删除范围（同一页内取并集）：
1. 图签区：图签图层（名称含 Title / 图签 / 标题栏）上对象的外包框；没有这类图层时取页面右下角
   默认区域（--width、--height 按页面比例给出，可调）。--region 可另加区域。
2. 金曲等 CAD 写在文件“关键词”属性里的出图章、审核、批准、校核、设计位置（单位 mm）。
3. 图片对象（扫描签名、电子签章、标志）：与上述区域相交即删除；--all-images 删除整页所有图片。
4. 注释（电子签章、印章、批注）：默认全部删除，--keep-annots 保留。
5. 可检索文字中的单位名称、电话、手机号、邮箱、证件号（沿用平台 desensitize 的规则），以及 --keyword 给的词。
   CAD 出图的文字多为笔画线条，无法按文字检索，只能靠区域删除。
6. 文件属性（标题、作者、关键词、创建程序等）、书签、附件：成果为新建文档，只拷入页面。

用法：
  python tools/redact_drawings.py 输入PDF或文件夹 [-o 输出文件夹] [--preview]
  python tools/redact_drawings.py "D:\\图纸\\Z0201 场平部分" --preview --keyword 示例站
--preview 为每页另存一张标出删除区域的整页图和一张右下角放大图，请逐张核对后再外发。
"""
import argparse
import ctypes
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pypdfium2 as pdfium          # noqa: E402
import pypdfium2.raw as R           # noqa: E402

import redact_entities              # noqa: E402
from earthwork_pdf import _layer, _mul, IDENTITY  # noqa: E402

MM = 72 / 25.4
TITLE_LAYER = re.compile(r'title|图签|标题栏|签字|签名|印章|图章', re.I)
STAMP_KEY = re.compile(r'([^,;]+),\s*(-?[\d.]+),\s*(-?[\d.]+),\s*(-?[\d.]+),\s*(-?[\d.]+)')
TOL = 2.0            # 判断“在区域内”的容差（pt）
STAMP_PAD = 2 * MM   # 关键词里的签章位置略微外扩，避免切掉相邻说明文字


def bounds(obj):
    l, b, r, t = (ctypes.c_float() for _ in range(4))
    if not R.FPDFPageObj_GetBounds(obj, l, b, r, t):
        return None
    return l.value, b.value, r.value, t.value


def matrix_of(obj):
    m = R.FS_MATRIX()
    R.FPDFPageObj_GetMatrix(obj, m)
    return m.a, m.b, m.c, m.d, m.e, m.f


def transform_box(box, m):
    """把表单内部坐标的外包框换到页面坐标。"""
    if m == IDENTITY:
        return box
    l, b, r, t = box
    pts = [(m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]) for x, y in ((l, b), (l, t), (r, b), (r, t))]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def inside(box, region, tol=TOL):
    return box[0] >= region[0] - tol and box[1] >= region[1] - tol and box[2] <= region[2] + tol and box[3] <= region[3] + tol


def intersects(box, region):
    return box[0] < region[2] and box[2] > region[0] and box[1] < region[3] and box[3] > region[1]


def display_to_user(page, u, v):
    """页面显示方向上的比例坐标（u 从左、v 从上）换成 PDF 用户坐标，考虑 /Rotate。"""
    x0, y0, x1, y1 = page.get_cropbox()
    w, h = x1 - x0, y1 - y0
    rot = page.get_rotation() % 360
    if rot == 90:
        return x0 + v * w, y0 + u * h
    if rot == 180:
        return x1 - u * w, y0 + v * h
    if rot == 270:
        return x1 - v * w, y1 - u * h
    return x0 + u * w, y1 - v * h


def fraction_region(page, u0, v0, u1, v1):
    (ax, ay), (bx, by) = display_to_user(page, u0, v0), display_to_user(page, u1, v1)
    return min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)


def walk(container_count, get, outer, depth, visit):
    """遍历页面对象（含表单内部），visit(obj, 页面坐标外包框, 所在表单或 None)。"""
    for i in range(container_count):
        obj = get(i)
        box = bounds(obj)
        if box is None:
            continue
        visit(obj, transform_box(box, outer), depth)
        if R.FPDFPageObj_GetType(obj) == R.FPDF_PAGEOBJ_FORM and depth < 6:
            inner = _mul(matrix_of(obj), outer)
            walk(R.FPDFFormObj_CountObjects(obj), lambda j, o=obj: R.FPDFFormObj_GetObject(o, j), inner, depth + 1, visit)


def title_regions(page, layer_cache):
    """图签图层上对象的外包框（只看页面下半部、且不是整页大小的对象）。"""
    x0, y0, x1, y1 = page.get_cropbox()
    w, h = x1 - x0, y1 - y0
    boxes = []

    def visit(obj, box, depth):
        if R.FPDFPageObj_GetType(obj) == R.FPDF_PAGEOBJ_FORM:
            return
        if not TITLE_LAYER.search(_layer(R, obj, layer_cache) or ''):
            return
        if box[2] - box[0] > 0.6 * w or box[3] - box[1] > 0.6 * h:
            return
        boxes.append(box)

    walk(R.FPDFPage_CountObjects(page.raw), lambda i: R.FPDFPage_GetObject(page.raw, i), IDENTITY, 0, visit)
    if not boxes:
        return []
    l, b = min(x[0] for x in boxes), min(x[1] for x in boxes)
    r, t = max(x[2] for x in boxes), max(x[3] for x in boxes)
    return [(l - 3, b - 3, r + 3, t + 3)]


def stamp_regions(page, keywords):
    """金曲 CAD 在“关键词”里记录签章位置：名称,左,下,右,上（mm，页面左下角为原点）。"""
    x0, y0, _, _ = page.get_cropbox()
    out = []
    for name, *vals in STAMP_KEY.findall(keywords or ''):
        l, b, r, t = (float(v) * MM for v in vals)
        out.append((name.strip(), (x0 + l - STAMP_PAD, y0 + b - STAMP_PAD, x0 + r + STAMP_PAD, y0 + t + STAMP_PAD)))
    return out


def text_of(obj, textpage, buf):
    n = R.FPDFTextObj_GetText(obj, textpage.raw, buf, len(buf) * 2)
    return bytes(buf)[:max(0, n - 2)].decode('utf-16-le', 'replace') if n else ''


def sensitive_text(text, keywords):
    if not text.strip():
        return False
    spans = redact_entities.classify_text_spans(text, extra_keywords=keywords)
    return any(cat in ('org', 'contact', 'keyword') for _, _, cat, _ in spans)


def redact_page(page, regions, args, keywords):
    textpage = page.get_textpage()
    buf = (ctypes.c_ushort * 4096)()
    doomed = []   # (对象, 所在表单或 None)
    stats = {'objects': 0, 'images': 0, 'texts': 0, 'annots': 0}

    def scan(count, get, outer, depth, parent):
        for i in range(count):
            obj = get(i)
            raw = bounds(obj)
            if raw is None:
                continue
            box = transform_box(raw, outer)
            kind = R.FPDFPageObj_GetType(obj)
            if any(inside(box, reg) for reg in regions):
                doomed.append((obj, parent)); stats['objects'] += 1
                continue
            if kind == R.FPDF_PAGEOBJ_IMAGE and (args.all_images or any(intersects(box, reg) for reg in regions)):
                doomed.append((obj, parent)); stats['images'] += 1
                continue
            if kind == R.FPDF_PAGEOBJ_TEXT and sensitive_text(text_of(obj, textpage, buf), keywords):
                doomed.append((obj, parent)); stats['texts'] += 1
                continue
            if kind == R.FPDF_PAGEOBJ_FORM and depth < 6:
                scan(R.FPDFFormObj_CountObjects(obj), lambda j, o=obj: R.FPDFFormObj_GetObject(o, j),
                     _mul(matrix_of(obj), outer), depth + 1, obj)

    scan(R.FPDFPage_CountObjects(page.raw), lambda i: R.FPDFPage_GetObject(page.raw, i), IDENTITY, 0, None)
    textpage.close()
    for obj, parent in doomed:
        ok = R.FPDFFormObj_RemoveObject(parent, obj) if parent else R.FPDFPage_RemoveObject(page.raw, obj)
        if ok:
            R.FPDFPageObj_Destroy(obj)
    if not args.keep_annots:
        for i in reversed(range(R.FPDFPage_GetAnnotCount(page.raw))):
            if R.FPDFPage_RemoveAnnot(page.raw, i):
                stats['annots'] += 1
    if not R.FPDFPage_GenerateContent(page.raw):
        raise RuntimeError('写回页面内容失败')
    return stats


def leftovers(page, regions):
    """复核：区域内还剩多少对象（应为 0；跨出区域的长线如图框不算）。"""
    left = 0

    def visit(obj, box, depth):
        nonlocal left
        if R.FPDFPageObj_GetType(obj) != R.FPDF_PAGEOBJ_FORM and any(inside(box, reg) for reg in regions):
            left += 1

    walk(R.FPDFPage_CountObjects(page.raw), lambda i: R.FPDFPage_GetObject(page.raw, i), IDENTITY, 0, visit)
    return left


def page_regions(page, args, keywords_meta, layer_cache):
    regions, notes = [], []
    found = title_regions(page, layer_cache) if not args.no_auto else []
    if found:
        regions += found; notes.append('图签图层')
    if not found or args.always_default:
        regions.append(fraction_region(page, 1 - args.width, 1 - args.height, 1, 1)); notes.append(f'右下角 {args.width:.0%}×{args.height:.0%}')
    stamps = stamp_regions(page, keywords_meta)
    if stamps:
        regions += [box for _, box in stamps]; notes.append('签章位置（' + '、'.join(n for n, _ in stamps) + '）')
    for text in args.region or []:
        u0, v0, u1, v1 = (float(v) for v in text.split(','))
        regions.append(fraction_region(page, u0, v0, u1, v1)); notes.append(f'自定义 {text}')
    return regions, notes


def save_preview(doc_page, regions, path_full, path_zoom):
    from PIL import ImageDraw
    w, h = doc_page.get_size()
    scale = 1800 / max(w, h)
    image = doc_page.render(scale=scale, draw_annots=True).to_pil().convert('RGB')
    x0, y0, x1, y1 = doc_page.get_cropbox()
    rot = doc_page.get_rotation() % 360

    def to_px(x, y):
        u, v = (x - x0) / (x1 - x0), (y1 - y) / (y1 - y0)
        if rot == 90:
            u, v = (y - y0) / (y1 - y0), (x - x0) / (x1 - x0)
        elif rot == 180:
            u, v = (x1 - x) / (x1 - x0), (y - y0) / (y1 - y0)
        elif rot == 270:
            u, v = (y1 - y) / (y1 - y0), (x1 - x) / (x1 - x0)
        return u * image.width, v * image.height

    draw = ImageDraw.Draw(image)
    for l, b, r, t in regions:
        (ax, ay), (bx, by) = to_px(l, b), to_px(r, t)
        draw.rectangle([min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)], outline=(220, 30, 30), width=3)
    image.save(path_full)
    image.crop((int(image.width * 0.45), int(image.height * 0.7), image.width, image.height)).resize(
        (int(image.width * 0.55 * 2), int(image.height * 0.3 * 2))).save(path_zoom)


def redact_file(src, dst, args, keywords):
    source = pdfium.PdfDocument(str(src))
    meta = source.get_metadata_dict()
    out = pdfium.PdfDocument.new()
    out.import_pages(source)         # 新文档只含页面：文件属性、书签、附件、脚本都不带过来
    layer_cache = ((ctypes.c_ubyte * 512)(), 512)
    dst.parent.mkdir(parents=True, exist_ok=True)
    report = []
    for index in range(len(out)):
        page = out[index]
        regions, notes = page_regions(page, args, meta.get('Keywords', ''), layer_cache)
        stats = redact_page(page, regions, args, keywords)
        left = leftovers(page, regions)
        report.append((index + 1, notes, stats, left))
        if args.preview:
            stem = dst.with_suffix('')
            save_preview(page, regions, f'{stem}_第{index + 1}页_核对.png', f'{stem}_第{index + 1}页_右下角.png')
        page.close()
    out.save(str(dst))
    out.close(); source.close()
    # 复核成果文件：原文件敏感属性已清空（忽略 PDFium 写入的 Creator/Producer/CreationDate）、可检索文字里没有敏感词
    check = pdfium.PdfDocument(str(dst))
    leaked_meta = {k: v for k, v in check.get_metadata_dict().items()
                   if v and k not in ('Creator', 'Producer', 'CreationDate')}
    leaked_text = []
    for index in range(len(check)):
        tp = check[index].get_textpage()
        text = tp.get_text_bounded()
        tp.close()
        leaked_text += [snip for _, _, cat, snip in redact_entities.classify_text_spans(text, extra_keywords=keywords) if cat in ('org', 'keyword')]
    check.close()
    return report, leaked_meta, leaked_text


def main():
    ap = argparse.ArgumentParser(description='施工图 PDF 脱敏：删除图签、签字、签章和单位名称，清除文件属性。')
    ap.add_argument('input', help='PDF 文件或文件夹（含子文件夹）')
    ap.add_argument('-o', '--output', help='输出文件夹，默认在输入旁边建“已脱敏”文件夹')
    ap.add_argument('--width', type=float, default=0.32, help='找不到图签图层时，右下角删除区域的宽度占页宽比例（默认 0.32）')
    ap.add_argument('--height', type=float, default=0.13, help='同上，高度占页高比例（默认 0.13）')
    ap.add_argument('--always-default', action='store_true', help='即使找到图签图层，也同时删除右下角默认区域')
    ap.add_argument('--no-auto', action='store_true', help='不按图签图层识别，只用默认区域和自定义区域')
    ap.add_argument('--region', action='append', help='另加删除区域，页面比例坐标 左,上,右,下（如 0.8,0.75,1,0.88），可重复')
    ap.add_argument('--keyword', action='append', default=[], help='额外删除含这些词的可检索文字（如工程名、站名），可重复')
    ap.add_argument('--all-images', action='store_true', help='删除整页所有图片对象（签名、印章是图片时更稳妥）')
    ap.add_argument('--keep-annots', action='store_true', help='保留注释（默认全部删除，电子签章常是注释）')
    ap.add_argument('--preview', action='store_true', help='每页输出标出删除区域的核对图')
    args = ap.parse_args()

    src = Path(args.input)
    if not src.exists():
        sys.exit(f'找不到：{src}')
    files = sorted(src.rglob('*.pdf')) if src.is_dir() else [src]
    files = [f for f in files if '_已脱敏' not in f.stem]
    base = src if src.is_dir() else src.parent
    out_dir = Path(args.output) if args.output else (base.parent / (base.name + '_已脱敏') if src.is_dir() else base / '已脱敏')
    if not files:
        sys.exit('没有找到 PDF 文件')
    problems = 0
    for f in files:
        rel = f.relative_to(base) if src.is_dir() else Path(f.name)
        dst = out_dir / rel.parent / (rel.stem + '_已脱敏.pdf')
        try:
            report, leaked_meta, leaked_text = redact_file(f, dst, args, args.keyword)
        except Exception as exc:  # 单个文件失败不影响其余
            problems += 1
            print(f'✗ {rel}：处理失败（{exc}）')
            continue
        print(f'✓ {rel} → {dst}')
        for page_no, notes, stats, left in report:
            flag = '' if left == 0 else f'  ⚠ 区域内仍有 {left} 个对象，请看核对图'
            print(f'   第{page_no}页  区域：{"；".join(notes)}  删除对象 {stats["objects"]}、图片 {stats["images"]}、'
                  f'敏感文字 {stats["texts"]}、注释 {stats["annots"]}{flag}')
            problems += left > 0
        if leaked_meta:
            problems += 1; print(f'   ⚠ 文件属性未清空：{list(leaked_meta)}')
        if leaked_text:
            problems += 1; print(f'   ⚠ 可检索文字中仍有：{sorted(set(leaked_text))}')
    print(f'\n共 {len(files)} 个文件，输出在 {out_dir}' + (f'；{problems} 处需要人工核对' if problems else ''))
    print('提醒：图纸正文（说明、图名、标注）里可能还有工程名或站名，本脚本不改动图签以外的线条文字，外发前请再看一遍核对图。')


if __name__ == '__main__':
    main()
