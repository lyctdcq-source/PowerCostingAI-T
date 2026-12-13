"""本地全格式文档真脱敏引擎（PDF / Excel / Word）：深度实体识别、别名自动传播、内容流级物理擦除与二次脱敏。

核心架构（v3.0）：
1. 100% 本机离线运行：PDF（.pdf）、Excel（.xlsx / .xls）、Word（.docx）扫描、脱敏、预览与校验均在本机完成；
   自然语言二次脱敏仅允许连接本机模型（127.0.0.1 / localhost）或内置本机规则，敏感数据零外发。
2. 跨格式实体注册与“全称 → 简称”自动传播（Entity Alias Propagation）：
   自动从封面、正文、水印、文档属性及文件名提取机构全称并派生同源简称（如“中国南方电网有限责任公司”→“南方电网公司”），
   工程与变电站名严格执行“只删地名/站点专名，保留 220kV输变电工程 等通用词”，并在整批文档与文件名中一致擦除。
3. PDF 内容流级外科手术脱敏（零误伤表格）：
   - 斜向旋转水印（|θ| >= 8°）按对象变换矩阵与 Form XObject 流前置隔离剥离，绝不拉巨型 AABB 框、绝不误删底层水平表格文字；
   - 水平敏感词基于 PyMuPDF 内容流字符级局部切片（graphics=NONE, images=NONE, garbage=4），单对象整行文字只切敏感词不伤邻字与表格线；
   - 混合页嵌入印章/Logo 小图自动红章体检，纯扫描页采用局部纸张底色像素级烧录。
"""
import ctypes
import io
import json
import math
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import urlparse

import pymupdf
import pypdfium2 as pdfium
import pypdfium2.raw as R

import local_llm_runtime
import local_ocr
import redact_entities
import redact_office
from earthwork_pdf import _layer, _mul, IDENTITY

ENGINE_VERSION = '3.3'
SUPPORTED_EXTS = {'.pdf', '.xlsx', '.xls', '.docx'}

MM = 72 / 25.4
TOL = 2.0
STAMP_PAD = 2 * MM
PDF_LOCK = threading.Lock()

TITLE_LAYER = re.compile(r'title|图签|标题栏|签字|签名|印章|图章', re.I)
STAMP_KEY = re.compile(r'([^,;]+),\s*(-?[\d.]+),\s*(-?[\d.]+),\s*(-?[\d.]+),\s*(-?[\d.]+)')
TERRAIN_LAYERS = {'DGX', 'GCD', 'DX-地形离散点', 'DMTZ'}

# 向后兼容导出的正则与常量
ORG_RE = redact_entities.ORG_RE
GOV_ORG_RE = redact_entities.GOV_ORG_RE
CODE_RE = redact_entities.CODE_RE
CERT_CODE_RE = redact_entities.CERT_CODE_RE
CREDIT_CODE_RE = redact_entities.CREDIT_CODE_RE
ROLE_PERSON_RE = redact_entities.ROLE_PERSON_RE
SPACED_ROLE_PERSON_RE = redact_entities.SPACED_ROLE_PERSON_RE

CATEGORIES = {
    'title_block': '图签区域',
    'stamp_meta': '签章位置',
    'org': '单位名称',
    'project': '工程/站名',
    'person': '人名/签字',
    'contact': '联系方式/证件',
    'code': '图号/编号',
    'header_footer': '页眉/页脚',
    'red_stamp': '红色印章',
    'image': '图片/签章图',
    'annot': '注释/电子签章',
    'metadata': '文档隐藏属性',
    'keyword': '自定义关键词',
    'manual': '手动/指令框选',
}

LOCAL_HOSTS = {'127.0.0.1', 'localhost', '::1'}


def is_supported_file(path):
    p = Path(str(path or ''))
    return p.suffix.lower() in SUPPORTED_EXTS and not p.name.startswith(('~$', '.'))


def file_format_of(path):
    ext = Path(str(path or '')).suffix.lower()
    if ext == '.pdf':
        return 'pdf'
    if ext in ('.xlsx', '.xls'):
        return 'excel'
    if ext == '.docx':
        return 'docx'
    return ''


def _bounds(obj):
    l, b, r, t = (ctypes.c_float() for _ in range(4))
    if not R.FPDFPageObj_GetBounds(obj, l, b, r, t):
        return None
    return l.value, b.value, r.value, t.value


def _matrix_of(obj):
    m = R.FS_MATRIX()
    R.FPDFPageObj_GetMatrix(obj, m)
    return m.a, m.b, m.c, m.d, m.e, m.f


def _matrix_tilt_deg(m):
    """计算仿射矩阵 m=(a,b,c,d,e,f) 相对于水平/180°轴的倾斜角度（0~90 度）。"""
    if abs(m[0]) < 1e-6 and abs(m[1]) < 1e-6:
        return 0.0
    ang = abs(math.degrees(math.atan2(m[1], m[0]))) % 180.0
    return min(ang, 180.0 - ang)


def _transform_box(box, m):
    if m == IDENTITY:
        return box
    l, b, r, t = box
    pts = [(m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]) for x, y in ((l, b), (l, t), (r, b), (r, t))]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _inside(box, region, tol=TOL):
    return box[0] >= region[0] - tol and box[1] >= region[1] - tol and box[2] <= region[2] + tol and box[3] <= region[3] + tol


def _intersects(box, region):
    return box[0] < region[2] and box[2] > region[0] and box[1] < region[3] and box[3] > region[1]


def _clamp01(v):
    return max(0.0, min(1.0, float(v)))


def user_to_display_box(page, box):
    """PDF 用户坐标 (l, b, r, t) 转换为页面显示比例坐标 [u0, v0, u1, v1]（左上角原点）。"""
    x0, y0, x1, y1 = page.get_cropbox()
    w, h = max(1e-6, x1 - x0), max(1e-6, y1 - y0)
    rot = page.get_rotation() % 360
    l, b, r, t = box

    def pt(x, y):
        if rot == 90:
            return (y - y0) / h, (x - x0) / w
        if rot == 180:
            return (x1 - x) / w, (y - y0) / h
        if rot == 270:
            return (y1 - y) / h, (x1 - x) / w
        return (x - x0) / w, (y1 - y) / h

    pts = [pt(x, y) for x, y in ((l, b), (l, t), (r, b), (r, t))]
    us, vs = [p[0] for p in pts], [p[1] for p in pts]
    return [round(_clamp01(min(us)), 4), round(_clamp01(min(vs)), 4),
            round(_clamp01(max(us)), 4), round(_clamp01(max(vs)), 4)]


def display_to_user_box(page, uv):
    """页面显示比例坐标 [u0, v0, u1, v1] 转换为 PDF 用户坐标 (l, b, r, t)。"""
    x0, y0, x1, y1 = page.get_cropbox()
    w, h = x1 - x0, y1 - y0
    rot = page.get_rotation() % 360
    u0, v0, u1, v1 = (float(x) for x in uv)

    def pt(u, v):
        if rot == 90:
            return x0 + v * w, y0 + u * h
        if rot == 180:
            return x1 - u * w, y0 + v * h
        if rot == 270:
            return x1 - v * w, y1 - u * h
        return x0 + u * w, y1 - v * h

    pts = [pt(u, v) for u, v in ((u0, v0), (u0, v1), (u1, v0), (u1, v1))]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _walk_objects(count, get, outer, depth, visit):
    for i in range(count):
        obj = get(i)
        box = _bounds(obj)
        if box is None:
            continue
        cur_m = _mul(_matrix_of(obj), outer)
        visit(obj, _transform_box(box, outer), cur_m, depth)
        if R.FPDFPageObj_GetType(obj) == R.FPDF_PAGEOBJ_FORM and depth < 6:
            _walk_objects(R.FPDFFormObj_CountObjects(obj), lambda j, o=obj: R.FPDFFormObj_GetObject(o, j), cur_m, depth + 1, visit)


def _classify_text_spans(t, extra_keywords, in_spec_context=False):
    """统一委托 redact_entities 识别敏感文本区间。"""
    return redact_entities.classify_text_spans(t, extra_keywords=extra_keywords, in_spec_context=in_spec_context)


def _classify_text(text, extra_keywords, in_spec_context=False):
    """返回 [(category, matched_snippet), ...]（保持原签名兼容所有测试与调用）。"""
    t = str(text or '').strip()
    if not t:
        return []
    return [(cat, snip) for _, _, cat, snip in _classify_text_spans(t, extra_keywords, in_spec_context=in_spec_context)]


def _detect_pdf_table_protected_columns(line_records, page, textpage, raw_text):
    """在 PDF 表格页检测‘规格型号’与‘单位/单价/数量’列的横向 UV 区间，用于豁免设备型号图号误报与保护纯数值。"""
    spec_bands = []
    num_bands = []
    n_chars = len(raw_text)
    for rec in line_records[:25]:
        txt = rec['text']
        if not (re.search(r'名称|设备|材料|物资', txt) and re.search(r'规格|型号|单位|单价|含税价|数量', txt)):
            continue
        s_i, e_i = rec['range']
        sub = raw_text[s_i:e_i]
        for m in re.finditer(r'(规格型号|型号规格|型号及规范|技术规范|定额编号)|(单位|数量|单价|含税价|除税价|金额|合价)', sub):
            cboxes = []
            for k in range(s_i + m.start(), min(n_chars, s_i + m.end())):
                if not raw_text[k].isspace():
                    cb = textpage.get_charbox(k)
                    if (cb[2] - cb[0]) > 0.05 and (cb[3] - cb[1]) > 0.05:
                        cboxes.append(cb)
            if not cboxes:
                continue
            uv = user_to_display_box(page, (min(b[0] for b in cboxes), min(b[1] for b in cboxes),
                                            max(b[2] for b in cboxes), max(b[3] for b in cboxes)))
            # 列宽略向两侧扩展以覆盖该列单元格主体
            band = (max(0.0, uv[0] - 0.04), min(1.0, uv[2] + 0.06), uv[3])
            if m.group(1):
                spec_bands.append(band)
            else:
                num_bands.append(band)
        if spec_bands or num_bands:
            break
    return spec_bands, num_bands


def _extract_textpage_analysis(page, textpage, extra_kw, rotated_text_boxes=None):
    """基于 PDFium textpage 逐字符坐标重组物理行与跨行连续文本，并自动区分【斜向旋转水印】与【水平正文/表格】。

    返回 (line_records, sensitive_hits, cjk_total, full_raw_text)：
      line_records: [{'text': str, 'ubox': (l,b,r,t), 'uv': [u0,v0,u1,v1], 'rotated': bool}, ...]
      sensitive_hits: [{
          'cat': str, 'snippet': str, 'ctx': str,
          'ubox': (l,b,r,t), 'uv': [u0,v0,u1,v1],
          'rotated': bool, 'sub_uvs': [[u0,v0,u1,v1], ...] (仅旋转水印存在)
      }, ...]
    """
    n_chars = textpage.count_chars()
    if n_chars <= 0:
        return [], [], 0, ''
    cx0, cy0, cx1, cy1 = page.get_cropbox()
    cw_page = max(1.0, cx1 - cx0)
    raw_text = textpage.get_text_range(0, n_chars)
    str_len = len(raw_text)
    if str_len <= 0:
        return [], [], 0, ''
    box_limit = min(n_chars, str_len)
    cjk_total = len(re.findall(r'[\u4e00-\u9fff]', raw_text))
    rot_boxes = rotated_text_boxes or []

    def _valid_cbox(idx):
        if idx < 0 or idx >= box_limit or raw_text[idx].isspace():
            return None
        cb = textpage.get_charbox(idx)
        # PDFium 在 Linux 上有时把 CJK 字体中的 ASCII 墨迹框压缩至 0.01 pt。
        if (cb[2] - cb[0]) <= 0.05 or (cb[3] - cb[1]) <= 0.05:
            cb = textpage.get_charbox(idx, loose=True)
        if (cb[2] - cb[0]) <= 0.05 or (cb[3] - cb[1]) <= 0.05:
            return None
        return cb

    def _is_diagonal_sequence(cboxes):
        """判断同一逻辑串（无换行符）的字符框序列是否为斜向排布（如 30°~60° 斜向水印）。"""
        if len(cboxes) >= 3:
            yc = [(b[1] + b[3]) * 0.5 for b in cboxes]
            xc = [(b[0] + b[2]) * 0.5 for b in cboxes]
            avg_h = sum(max(1.0, b[3] - b[1]) for b in cboxes) / len(cboxes)
            dy_steps = [abs(yc[k + 1] - yc[k]) for k in range(len(yc) - 1)]
            monotonic_y = (all(yc[k + 1] >= yc[k] - 1.5 for k in range(len(yc) - 1))
                           or all(yc[k + 1] <= yc[k] + 1.5 for k in range(len(yc) - 1)))
            if abs(yc[-1] - yc[0]) > max(10.0, 0.75 * avg_h) and sum(d > 1.8 for d in dy_steps) >= len(dy_steps) * 0.6 and monotonic_y:
                if abs(xc[-1] - xc[0]) > 6.0:
                    return True
        if rot_boxes and cboxes:
            # 核对字符质心是否落入已知旋转文本对象且字高与旋转对象相符
            u_all = (min(b[0] for b in cboxes), min(b[1] for b in cboxes),
                     max(b[2] for b in cboxes), max(b[3] for b in cboxes))
            for rtxt, rbox in rot_boxes:
                if _inside(u_all, rbox, tol=6.0) and len(cboxes) >= 2:
                    if abs((cboxes[-1][1] + cboxes[-1][3]) * 0.5 - (cboxes[0][1] + cboxes[0][3]) * 0.5) > 3.5:
                        return True
        return False

    # 1. 提取物理行（标记是否为斜向水印行，防止页眉页脚或二次语义指令把斜向水印整行大框当成普通行框）
    line_records = []
    for m_ln in re.finditer(r'[^\r\n]+', raw_text):
        s_i, e_i = m_ln.start(), m_ln.end()
        txt_ln = m_ln.group(0).strip()
        if not txt_ln:
            continue
        cboxes = [b for k in range(s_i, e_i) if (b := _valid_cbox(k)) is not None]
        if not cboxes:
            continue
        is_rot_ln = _is_diagonal_sequence(cboxes)
        ubox = (min(b[0] for b in cboxes), min(b[1] for b in cboxes),
                max(b[2] for b in cboxes), max(b[3] for b in cboxes))
        line_records.append({
            'text': txt_ln,
            'ubox': ubox,
            'uv': user_to_display_box(page, cboxes[0] if is_rot_ln else ubox),
            'range': (s_i, e_i),
            'rotated': is_rot_ln,
        })

    spec_bands, _ = _detect_pdf_table_protected_columns(line_records, page, textpage, raw_text)

    # 2. 构造软折行拼接文本（放宽行距上限至 42pt，完美覆盖 GB/T 9704 国标公文 28.9pt 大行距跨行折断词）
    joined_chars = []
    idx_map = []
    i = 0
    while i < str_len:
        ch = raw_text[i]
        if ch in '\r\n':
            j = i
            while j < str_len and raw_text[j] in '\r\n':
                j += 1
            newline_breaks = raw_text[i:j].count('\n') or raw_text[i:j].count('\r')
            prev_c = joined_chars[-1] if joined_chars else ''
            next_c = raw_text[j] if j < str_len else ''
            is_soft_wrap = (
                newline_breaks == 1
                and prev_c and prev_c not in '。；;！!？?：:\n'
                and next_c and re.match(r'[\u4e00-\u9fff）)]', next_c)
                and re.match(r'[\u4e00-\u9fffA-Za-z0-9（(《]', prev_c)
            )
            if is_soft_wrap:
                prev_b = _valid_cbox(idx_map[-1]) if idx_map else None
                next_b = _valid_cbox(j)
                if (prev_b and next_b
                        and prev_b[2] >= cx0 + 0.65 * cw_page
                        and next_b[0] <= cx0 + 0.30 * cw_page
                        and 4.0 <= abs(prev_b[1] - next_b[1]) <= 42.0):
                    i = j
                    continue
            joined_chars.append('\n')
            idx_map.append(-1)
            i = j
            continue
        joined_chars.append(ch)
        idx_map.append(i)
        i += 1

    joined_str = ''.join(joined_chars)
    sensitive_hits = []
    for s, e, cat, snippet in _classify_text_spans(joined_str, extra_kw):
        orig_idxs = [idx_map[k] for k in range(s, e) if idx_map[k] >= 0 and not raw_text[idx_map[k]].isspace()]
        if not orig_idxs:
            continue
        ctx = joined_str[max(0, s - 8):min(len(joined_str), e + 8)].replace('\n', ' ').strip()
        clean_snip = re.sub(r'\s+', ' ', snippet).strip()
        if cat == 'contact' and ' ' in clean_snip:
            # 保留标签用于展示，但实际文本匹配值取空格后号码
            pass

        has_any_nl = '\n' in raw_text[orig_idxs[0]:orig_idxs[-1] + 1] or '\r' in raw_text[orig_idxs[0]:orig_idxs[-1] + 1]
        all_cboxes = [b for k in orig_idxs if (b := _valid_cbox(k)) is not None]
        if not all_cboxes:
            continue

        # A) 斜向旋转水印：绝不拉跨表格大 AABB 框，封装为单条 watermark_text + 逐字紧凑 sub_uvs
        if not has_any_nl and _is_diagonal_sequence(all_cboxes):
            sub_uvs = [user_to_display_box(page, cb) for cb in all_cboxes]
            anchor_cb = all_cboxes[len(all_cboxes) // 2]
            sensitive_hits.append({
                'cat': cat,
                'snippet': clean_snip,
                'ctx': f'[斜向水印] {ctx}',
                'ubox': anchor_cb,
                'uv': user_to_display_box(page, anchor_cb),
                'rotated': True,
                'sub_uvs': sub_uvs,
            })
            continue

        # B) 水平排版文本：按物理换行或竖向行跳变拆分为每行各自的紧凑水平字符框
        runs = [[orig_idxs[0]]]
        for prev_k, cur_k in zip(orig_idxs, orig_idxs[1:]):
            pb, cb = _valid_cbox(prev_k), _valid_cbox(cur_k)
            has_nl = '\n' in raw_text[prev_k:cur_k] or '\r' in raw_text[prev_k:cur_k]
            y_jump = (pb and cb and abs((pb[1] + pb[3]) * 0.5 - (cb[1] + cb[3]) * 0.5) > 6.5)
            if has_nl or y_jump:
                runs.append([cur_k])
            else:
                runs[-1].append(cur_k)

        for run in runs:
            rboxes = [b for k in run if (b := _valid_cbox(k)) is not None]
            if not rboxes:
                continue
            ubox = (min(b[0] for b in rboxes) - 0.5, min(b[1] for b in rboxes) - 0.5,
                    max(b[2] for b in rboxes) + 0.5, max(b[3] for b in rboxes) + 0.5)
            uv = user_to_display_box(page, ubox)
            # 表格“规格型号”列内自动豁免泛化图号 CODE_RE，避免误删设备材料型号
            if cat == 'code' and spec_bands:
                uc = (uv[0] + uv[2]) * 0.5
                if any(b0 <= uc <= b1 and uv[1] >= header_v for b0, b1, header_v in spec_bands):
                    continue
            sensitive_hits.append({
                'cat': cat,
                'snippet': clean_snip,
                'ctx': ctx,
                'ubox': ubox,
                'uv': uv,
                'rotated': False,
                'sub_uvs': None,
            })

    return line_records, sensitive_hits, cjk_total, raw_text


def _text_of(obj, textpage, buf):
    n = R.FPDFTextObj_GetText(obj, textpage.raw, buf, len(buf) * 2)
    return bytes(buf)[:max(0, n - 2)].decode('utf-16-le', 'replace') if n else ''


def _is_red_path(obj):
    fill, stroke = ctypes.c_int(), ctypes.c_int()
    R.FPDFPath_GetDrawMode(obj, fill, stroke)
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    for fn, active in ((R.FPDFPageObj_GetStrokeColor, stroke.value), (R.FPDFPageObj_GetFillColor, fill.value)):
        if active and fn(obj, r, g, b, a):
            if r.value >= 165 and g.value <= 95 and b.value <= 95 and (r.value - max(g.value, b.value)) >= 75:
                return True
    return False


def _cluster_boxes(boxes, pad=10.0):
    """把空间上邻近的红色矢量路径聚合成印章候选框。"""
    clusters = []
    for box in boxes:
        merged = False
        for c in clusters:
            if (box[0] <= c[2] + pad and box[2] >= c[0] - pad and
                    box[1] <= c[3] + pad and box[3] >= c[1] - pad):
                c[0] = min(c[0], box[0]); c[1] = min(c[1], box[1])
                c[2] = max(c[2], box[2]); c[3] = max(c[3], box[3])
                c[4] += 1
                merged = True
                break
        if not merged:
            clusters.append([box[0], box[1], box[2], box[3], 1])
    changed = True
    while changed:
        changed = False
        out = []
        for c in clusters:
            hit = False
            for o in out:
                if (c[0] <= o[2] + pad and c[2] >= o[0] - pad and
                        c[1] <= o[3] + pad and c[3] >= o[1] - pad):
                    o[0] = min(o[0], c[0]); o[1] = min(o[1], c[1])
                    o[2] = max(o[2], c[2]); o[3] = max(o[3], c[3])
                    o[4] += c[4]
                    hit = True; changed = True
                    break
            if not hit:
                out.append(c)
        clusters = out
    return clusters


def build_entity_clusters(items):
    """将散装敏感项按 (类别, 归一化实体词) 聚合为词簇列表，支持前端一键勾选/排除整类词簇（Cluster HITL）。"""
    groups = {}
    for it in items or []:
        cat = it.get('category') or 'keyword'
        snip = str(it.get('snippet') or '').strip()
        if not snip:
            lbl = str(it.get('label') or '')
            snip = lbl.split('：', 1)[1].strip() if '：' in lbl else lbl.strip()
        key = f'{cat}::{snip}'
        g = groups.get(key)
        if g is None:
            g = {
                'key': key,
                'category': cat,
                'category_name': CATEGORIES.get(cat, cat),
                'text': snip[:36],
                'count': 0,
                'enabled_count': 0,
                'pages': set(),
            }
            groups[key] = g
        g['count'] += 1
        if it.get('enabled', True):
            g['enabled_count'] += 1
        if it.get('page'):
            g['pages'].add(int(it['page']))

    out = []
    for g in groups.values():
        pages_sorted = sorted(g['pages'])
        out.append({
            'key': g['key'],
            'category': g['category'],
            'category_name': g['category_name'],
            'text': g['text'],
            'count': g['count'],
            'enabled_count': g['enabled_count'],
            'enabled': g['enabled_count'] > 0,
            'first_page': pages_sorted[0] if pages_sorted else 1,
            'page_span': len(pages_sorted),
        })
    return sorted(out, key=lambda x: (-x['count'], x['category'], x['text']))


def verify_output(path, relative_path, keywords, include_ocr=False):
    """重新打开脱敏成果件（支持 PDF / Excel / Word），仅记录命中位置和类别，不保存命中原文。"""
    p = Path(path)
    if redact_office.is_office_file(p):
        return redact_office.verify_office_output(p, relative_path, keywords)

    findings = []
    sparse_pages = []

    def inspect(location, lines, in_spec=False):
        kinds = {CATEGORIES[k] for line in lines for k, _ in _classify_text(line, keywords, in_spec_context=in_spec)}
        if kinds:
            findings.append(f'{location}：{"、".join(sorted(kinds))}')

    inspect('成果路径', Path(relative_path).parts)
    with PDF_LOCK, pdfium.PdfDocument(str(p)) as doc:
        for key, value in doc.get_metadata_dict().items():
            if value:
                if key in ('Author', 'Title', 'Subject', 'Keywords'):
                    findings.append(f'文档属性：{key} 有内容')
                elif key not in ('Creator', 'Producer', 'CreationDate', 'ModDate'):
                    inspect(f'文档属性 {key}', [value])
        page_count = len(doc)
        if not page_count:
            raise ValueError('PDF 没有页面')
        # Pass 1: 同样提取残余机构派生简称，确保残存简称也能被校验检出
        sample_texts = []
        for i in range(min(15, page_count)):
            with closing(doc[i]) as sp, closing(sp.get_textpage()) as stp:
                sample_texts.append(stp.get_text_bounded())
        eff_verify_kws = list(dict.fromkeys(list(keywords or []) + redact_entities.extract_document_aliases(sample_texts)))

        def inspect_eff(location, lines, in_spec=False):
            kinds = {CATEGORIES[k] for line in lines for k, _ in _classify_text(line, eff_verify_kws, in_spec_context=in_spec)}
            if kinds:
                findings.append(f'{location}：{"、".join(sorted(kinds))}')

        for i in range(page_count):
            with closing(doc[i]) as page, closing(page.get_textpage()) as tp:
                content = tp.get_text_bounded()
                if len(''.join(content.split())) < 12:
                    sparse_pages.append(i + 1)
                is_table_page = bool(re.search(r'规格型号|型号及规范', content) and re.search(r'单价|含税价|数量', content))
                inspect_eff(f'第 {i + 1} 页', content.splitlines(), in_spec=is_table_page)
                if R.FPDFPage_GetAnnotCount(page.raw) > 0:
                    findings.append(f'第 {i + 1} 页：注释/电子签章待核对')
    unread_pages = []
    if include_ocr:
        for first in range(1, page_count + 1, 4):
            page_numbers = range(first, min(first + 4, page_count + 1))
            with PDF_LOCK:
                lines, stamps = local_ocr.ocr_pdf_pages(p, page_numbers)
            for pno in page_numbers:
                if stamps.get(pno):
                    findings.append(f'第 {pno} 页图面：疑似印章')
                if lines.get(pno):
                    inspect(f'第 {pno} 页图面', (line['text'] for line in lines[pno]))
                else:
                    unread_pages.append(pno)
    return {'pages': page_count, 'findings': findings, 'sparse_pages': sparse_pages,
            'ocr_unread_pages': unread_pages}


def verify_batch_outputs(batch, on_progress=None, include_ocr=False, should_stop=None):
    root = Path(batch['output_dir'])
    if batch.get('mode') == 'file':
        paths = [Path(batch['files'][0]['dst'])]
    else:
        paths = sorted(p for p in root.rglob('*') if p.is_file() and is_supported_file(p))
    if not paths or not root.is_dir():
        raise ValueError('尚未找到可校验的成果文档')
    result = {'total': len(paths), 'checked': 0, 'pages': 0, 'flagged': 0, 'sparse': 0,
              'include_ocr': include_ocr, 'ocr_unread': 0, 'errors': 0, 'details': []}
    for n, path in enumerate(paths, 1):
        if should_stop and should_stop():
            break
        relative = str(path.relative_to(root)) if root in path.parents else path.name
        if on_progress:
            on_progress(n, len(paths))
        try:
            row = verify_output(path, relative, batch.get('shared_keywords') or [], include_ocr and path.suffix.lower() == '.pdf')
        except Exception as exc:
            result['errors'] += 1
            row = {'error': str(exc)}
        else:
            result['pages'] += row['pages']
            result['flagged'] += bool(row['findings'])
            result['sparse'] += len(row['sparse_pages'])
            result['ocr_unread'] += len(row['ocr_unread_pages'])
        result['checked'] += 1
        if row.get('findings') or row.get('sparse_pages') or row.get('ocr_unread_pages') or row.get('error'):
            result['details'].append({'path': relative, **row})
    return result


def scan_file(path, keywords=None, on_progress=None):
    """统一扫描入口：自动识别 PDF / Excel (.xlsx/.xls) / Word (.docx)。"""
    src = Path(path)
    if not src.is_file() or not is_supported_file(src):
        raise ValueError('请选择有效的 PDF、Excel (.xlsx/.xls) 或 Word (.docx) 文件')
    ext = src.suffix.lower()
    if ext in ('.xlsx', '.xls'):
        res = redact_office.scan_excel(src, keywords=keywords, on_progress=on_progress)
        res['engine_version'] = ENGINE_VERSION
        res['clusters'] = build_entity_clusters(res.get('items'))
        return res
    if ext == '.docx':
        res = redact_office.scan_docx(src, keywords=keywords, on_progress=on_progress)
        res['engine_version'] = ENGINE_VERSION
        res['clusters'] = build_entity_clusters(res.get('items'))
        return res
    return scan_pdf(src, keywords=keywords, on_progress=on_progress)


def _extract_pdfium_image_pil(obj):
    """直接提取 PDFium 图像对象的原始位图转为 PIL.Image（毫秒级，不渲染整页，兼容半透明/居中二维码水印）。"""
    from PIL import Image
    bmp = R.FPDFImageObj_GetBitmap(obj)
    if not bmp:
        return None
    try:
        bw = int(R.FPDFBitmap_GetWidth(bmp))
        bh = int(R.FPDFBitmap_GetHeight(bmp))
        stride = int(R.FPDFBitmap_GetStride(bmp))
        fmt = int(R.FPDFBitmap_GetFormat(bmp))
        buf_ptr = R.FPDFBitmap_GetBuffer(bmp)
        if not buf_ptr or bw <= 0 or bh <= 0 or stride <= 0:
            return None
        raw = ctypes.string_at(buf_ptr, stride * bh)
        if fmt == R.FPDFBitmap_Gray:
            return Image.frombytes('L', (bw, bh), raw, 'raw', 'L', stride, 1).convert('RGB')
        if fmt == R.FPDFBitmap_BGR:
            return Image.frombytes('RGB', (bw, bh), raw, 'raw', 'BGR', stride, 1)
        if fmt in (R.FPDFBitmap_BGRx, R.FPDFBitmap_BGRA):
            rgba = Image.frombytes('RGBA', (bw, bh), raw, 'raw', 'BGRA', stride, 1)
            bg = Image.new('RGB', (bw, bh), (255, 255, 255))
            if fmt == R.FPDFBitmap_BGRA:
                bg.paste(rgba, mask=rgba.split()[3])
            else:
                bg.paste(rgba)
            return bg
        return None
    except Exception:
        return None
    finally:
        R.FPDFBitmap_Destroy(bmp)


def _fuzzy_match_brand_in_ocr(ocr_text, brand_candidates):
    """对企业 LOGO 艺术变形字体导致的 OCR 轻度认偏（如“中国南方电网”→“宁国南市电网”）做同序字符容错匹配。"""
    compact = re.sub(r'\s+', '', str(ocr_text or ''))
    if len(compact) < 3:
        return ''
    for brand in sorted({b for b in (brand_candidates or []) if 3 <= len(b) <= 16}, key=len, reverse=True):
        b_len = len(brand)
        need = max(3, math.ceil(b_len * 0.65))
        if len(compact) < b_len:
            continue
        for i in range(len(compact) - b_len + 1):
            win = compact[i:i + b_len]
            same = sum(1 for a, b in zip(win, brand) if a == b)
            if same >= need:
                return brand
    return ''


def scan_pdf(path, keywords=None, on_progress=None):
    """扫描整份 PDF（兼容转发 Excel/Word），返回页信息、文件属性、敏感项及实体词簇。"""
    src = Path(path)
    if src.is_file() and redact_office.is_office_file(src):
        return scan_file(src, keywords=keywords, on_progress=on_progress)
    if not src.is_file() or src.suffix.lower() != '.pdf':
        raise ValueError('请选择有效的 PDF、Excel 或 Word 文件')
    extra_kw = [k.strip() for k in (keywords or []) if str(k).strip()]
    items = []
    pages_info = []
    header_footer_texts = []   # [(page_no, 'header'|'footer', text, uv)]

    def add_item(page_no, category, label, detail, box_uv, enabled=True, source='auto', kind='region', snippet='', sub_boxes=None):
        entry = {
            'id': uuid.uuid4().hex[:10],
            'page': page_no,
            'category': category,
            'category_name': CATEGORIES.get(category, category),
            'label': label,
            'detail': detail[:140],
            'snippet': (snippet or label.split('：', 1)[-1])[:60],
            'box': box_uv,
            'enabled': bool(enabled),
            'source': source,
            'kind': kind,   # 'region' | 'image' | 'annot' | 'text' | 'watermark_text' | 'ocr_text'
        }
        if sub_boxes:
            entry['sub_boxes'] = sub_boxes
        items.append(entry)

    # Pass 1: 毫秒级预读封面、前 20 页、末尾页及抽样页，自动提取文档内机构全称并派生同源简称词簇（Entity Alias Propagation）
    pre_texts = [src.stem]
    try:
        with pymupdf.open(str(src)) as fdoc:
            total_p = len(fdoc)
            sample_idxs = sorted(set(
                list(range(min(20, total_p)))
                + list(range(max(0, total_p - 4), total_p))
                + (list(range(20, total_p, max(1, total_p // 20))) if total_p > 20 else [])
            ))
            for pidx in sample_idxs:
                pre_texts.append(fdoc[pidx].get_text('text'))
            fmeta = fdoc.metadata or {}
            for mv in fmeta.values():
                if mv:
                    pre_texts.append(str(mv))
    except Exception:
        pass
    derived_aliases = redact_entities.extract_document_aliases(pre_texts)
    eff_kw = list(dict.fromkeys(extra_kw + derived_aliases))

    with PDF_LOCK:
        doc = pdfium.PdfDocument(str(src))
        try:
            meta = {k: v for k, v in doc.get_metadata_dict().items() if v}
            keywords_meta = meta.get('Keywords', '')
            layer_cache = ((ctypes.c_ubyte * 512)(), 512)
            page_count = len(doc)
            qr_sig_cache = {}
            stamp_sig_cache = {}

            for idx in range(page_count):
                page_no = idx + 1
                page = doc[idx]
                try:
                    w, h = page.get_size()
                    x0, y0, x1, y1 = page.get_cropbox()
                    cw, ch = max(1e-6, x1 - x0), max(1e-6, y1 - y0)
                    is_large_drawing = max(w, h) >= 1000 and w > h
                    textpage = page.get_textpage()
                    buf = (ctypes.c_ushort * 4096)()

                    title_boxes = []
                    red_boxes = []
                    text_objs = []        # (text, user_box, uv_box, tilt_deg)
                    rotated_text_objs = []
                    image_objs = []       # (user_box, uv_box, is_qr, is_stamp_fast)

                    def visit(obj, box, cur_m, depth):
                        kind = R.FPDFPageObj_GetType(obj)
                        if kind == R.FPDF_PAGEOBJ_FORM:
                            return
                        lay = _layer(R, obj, layer_cache) or ''
                        bw, bh = box[2] - box[0], box[3] - box[1]
                        if TITLE_LAYER.search(lay) and bw <= 0.65 * cw and bh <= 0.65 * ch:
                            title_boxes.append(box)
                        if kind == R.FPDF_PAGEOBJ_TEXT:
                            txt = _text_of(obj, textpage, buf).strip()
                            if txt:
                                uv = user_to_display_box(page, box)
                                tilt = _matrix_tilt_deg(cur_m)
                                text_objs.append((txt, box, uv, tilt))
                                if tilt >= 8.0:
                                    rotated_text_objs.append((txt, box))
                        elif kind == R.FPDF_PAGEOBJ_IMAGE:
                            if bw > 4 and bh > 4 and (bw < 0.85 * cw or bh < 0.85 * ch):
                                uv = user_to_display_box(page, box)
                                iw_u, ih_u = uv[2] - uv[0], uv[3] - uv[1]
                                is_qr_hit = False
                                is_stamp_hit = False
                                px_w_c, px_h_c = ctypes.c_uint(0), ctypes.c_uint(0)
                                R.FPDFImageObj_GetImagePixelSize(obj, ctypes.byref(px_w_c), ctypes.byref(px_h_c))
                                px_w, px_h = int(px_w_c.value), int(px_h_c.value)
                                # 文档级签名缓存：837 页重复出现的右上角二维码/居中大二维码水印仅首见检测 1 次
                                aspect_box = bw / max(1e-6, bh)
                                aspect_px = (px_w / max(1.0, float(px_h))) if (px_w > 0 and px_h > 0) else aspect_box
                                sig = (px_w, px_h, round(uv[0], 2), round(uv[1], 2), round(uv[2], 2), round(uv[3], 2))
                                if 0.78 <= aspect_box <= 1.28 and 0.78 <= aspect_px <= 1.28 and iw_u <= 0.75 and ih_u <= 0.75:
                                    if sig in qr_sig_cache:
                                        is_qr_hit = qr_sig_cache[sig]
                                    else:
                                        raw_im = _extract_pdfium_image_pil(obj)
                                        if raw_im is not None:
                                            is_qr_hit = local_ocr.is_qr_code_image(raw_im)
                                            if not is_qr_hit and 0.02 <= iw_u <= 0.65 and 0.02 <= ih_u <= 0.65:
                                                is_stamp_hit = local_ocr.is_stamp_image(raw_im)
                                                stamp_sig_cache[sig] = is_stamp_hit
                                        qr_sig_cache[sig] = is_qr_hit
                                if not is_qr_hit and not is_stamp_hit and sig in stamp_sig_cache:
                                    is_stamp_hit = stamp_sig_cache[sig]
                                image_objs.append((box, uv, is_qr_hit, is_stamp_hit))
                        elif kind == R.FPDF_PAGEOBJ_PATH:
                            if bw < 0.25 * cw and bh < 0.25 * ch and _is_red_path(obj):
                                red_boxes.append(box)

                    _walk_objects(R.FPDFPage_CountObjects(page.raw),
                                  lambda i: R.FPDFPage_GetObject(page.raw, i), IDENTITY, 0, visit)
                    line_records, tp_hits, tp_cjk, page_raw_text = _extract_textpage_analysis(
                        page, textpage, eff_kw, rotated_text_boxes=rotated_text_objs
                    )
                    textpage.close()

                    page_title_regions = []
                    # 1. 图签图层
                    if title_boxes:
                        l, b = min(x[0] for x in title_boxes) - 3, min(x[1] for x in title_boxes) - 3
                        r, t = max(x[2] for x in title_boxes) + 3, max(x[3] for x in title_boxes) + 3
                        uv = user_to_display_box(page, (l, b, r, t))
                        page_title_regions.append((l, b, r, t))
                        add_item(page_no, 'title_block', '图签图层区域',
                                 f'检测到 CAD 图签图层（{len(title_boxes)} 个对象）', uv, enabled=True, snippet='CAD图签图层')
                    elif is_large_drawing:
                        uv = [0.68, 0.87, 1.0, 1.0]
                        page_title_regions.append(display_to_user_box(page, uv))
                        add_item(page_no, 'title_block', '右下角图签区（图纸默认）',
                                 '大幅面图纸未检测到图签图层，建议核对右下角区域', uv, enabled=True, snippet='右下角默认图签')

                    # 2. CAD 关键词里的签章坐标
                    for name, *vals in STAMP_KEY.findall(keywords_meta):
                        l, b, r, t = (float(v) * MM for v in vals)
                        ubox = (x0 + l - STAMP_PAD, y0 + b - STAMP_PAD, x0 + r + STAMP_PAD, y0 + t + STAMP_PAD)
                        if ubox[0] < x1 and ubox[2] > x0 and ubox[1] < y1 and ubox[3] > y0:
                            uv = user_to_display_box(page, ubox)
                            page_title_regions.append(ubox)
                            add_item(page_no, 'stamp_meta', f'签章位置：{name.strip()}',
                                     '来自 CAD 文件属性中的签章定位坐标', uv, enabled=True, snippet=name.strip())

                    # 3. 红色印章矢量聚类
                    if len(red_boxes) >= 8:
                        for c in _cluster_boxes(red_boxes, pad=12.0):
                            cw_c, ch_c = c[2] - c[0], c[3] - c[1]
                            if c[4] >= 8 and 18 <= cw_c <= 260 and 18 <= ch_c <= 260:
                                ubox = (c[0] - 4, c[1] - 4, c[2] + 4, c[3] + 4)
                                uv = user_to_display_box(page, ubox)
                                add_item(page_no, 'red_stamp', '疑似红色印章',
                                         f'红色矢量聚类（{c[4]} 个笔画，约 {round(cw_c/MM)}×{round(ch_c/MM)} mm）',
                                         uv, enabled=True, snippet='矢量红色印章')

                    # 4. 整页可检索文字识别（严格区分斜向旋转水印与水平正文，杜绝巨型 AABB 毁表框）
                    seen_text_keys = set()
                    for ln_rec in line_records:
                        if ln_rec.get('rotated'):
                            continue
                        if any(_inside(ln_rec['ubox'], reg) for reg in page_title_regions):
                            continue
                        luv = ln_rec['uv']
                        ltxt = ln_rec['text']
                        if page_count >= 2 and (luv[3] <= 0.09 or luv[1] >= 0.91) and len(ltxt) >= 2:
                            pos = 'header' if luv[3] <= 0.09 else 'footer'
                            header_footer_texts.append((page_no, pos, ltxt, luv))

                    for hit in tp_hits:
                        cat, snippet, ctx_txt, ubox, uv = hit['cat'], hit['snippet'], hit['ctx'], hit['ubox'], hit['uv']
                        is_rot = hit['rotated']
                        if not is_rot and any(_inside(ubox, reg) for reg in page_title_regions):
                            continue
                        key = (cat, 'rot' if is_rot else 'horz', round(uv[0], 3), round(uv[1], 3), snippet)
                        if key not in seen_text_keys:
                            seen_text_keys.add(key)
                            if is_rot:
                                add_item(
                                    page_no, cat, f'{CATEGORIES[cat]}（斜水印）：{snippet[:22]}',
                                    ctx_txt, uv, enabled=True, kind='watermark_text',
                                    snippet=snippet, sub_boxes=hit.get('sub_uvs'),
                                )
                            else:
                                pad_uv = [_clamp01(uv[0] - 0.0008), _clamp01(uv[1] - 0.0008),
                                          _clamp01(uv[2] + 0.0008), _clamp01(uv[3] + 0.0008)]
                                add_item(
                                    page_no, cat, f'{CATEGORIES[cat]}：{snippet[:24]}',
                                    ctx_txt, pad_uv, enabled=True, kind='text', snippet=snippet,
                                )

                    # 5. 图片对象（含图文混合页嵌入小图的红章色彩快检）
                    is_sign_page = (
                        not is_large_drawing and page_no <= 8 and tp_cjk < 320
                        and len(re.findall(r'批准|审定|审核|校核|编写|编制|法人代表|法定代表人|总工程师|主任工程师|项目负责', page_raw_text)) >= 2
                    )
                    small_img_checked = 0
                    rendered_thumb = None
                    for idx_img, (ubox, uv, is_qr_hit, is_stamp_fast) in enumerate(image_objs, 1):
                        iw_u, ih_u = uv[2] - uv[0], uv[3] - uv[1]
                        if is_qr_hit:
                            qr_kind_lbl = '居中二维码水印' if (iw_u >= 0.18 or ih_u >= 0.18) else '二维码'
                            add_item(
                                page_no, 'image', f'{qr_kind_lbl} #{idx_img}',
                                f'检出二维码图像 ({uv[0]:.0%},{uv[1]:.0%})–({uv[2]:.0%},{uv[3]:.0%})，将物理删除且不影响底层表格',
                                uv, enabled=True, kind='image', snippet=qr_kind_lbl,
                            )
                            continue
                        is_cover_logo = (not is_large_drawing and page_no == 1 and uv[3] <= 0.22 and iw_u <= 0.50 and ih_u <= 0.16)
                        is_sign_img = (is_sign_page and iw_u <= 0.85 and ih_u <= 0.35)
                        has_img_stamp = bool(is_stamp_fast)
                        # 对混合电子页上的嵌入图片（覆盖横向 A4 页大圆形公章、宽幅专用章与执业章）做快速红章像素体检
                        if not has_img_stamp and tp_cjk >= 12 and small_img_checked < 8 and 0.02 <= iw_u <= 0.65 and 0.02 <= ih_u <= 0.65:
                            small_img_checked += 1
                            try:
                                if rendered_thumb is None:
                                    sc_t = min(1.5, 640.0 / max(1.0, max(w, h)))
                                    rendered_thumb = page.render(scale=sc_t).to_pil()
                                pw_i, ph_i = rendered_thumb.size
                                crop_im = rendered_thumb.crop((int(uv[0] * pw_i), int(uv[1] * ph_i),
                                                               max(int(uv[0] * pw_i) + 2, int(uv[2] * pw_i)),
                                                               max(int(uv[1] * ph_i) + 2, int(uv[3] * ph_i))))
                                has_img_stamp = local_ocr.is_stamp_image(crop_im)
                            except Exception:
                                has_img_stamp = False

                        in_sensitive_zone = (
                            any(_intersects(ubox, reg) for reg in page_title_regions)
                            or uv[3] <= 0.11 or uv[1] >= 0.85
                            or is_cover_logo or is_sign_img or has_img_stamp
                        )
                        if has_img_stamp:
                            add_item(
                                page_no, 'red_stamp', f'公章/印章图片 #{idx_img}',
                                f'嵌入图像检出红色印章特征 ({uv[0]:.0%},{uv[1]:.0%})–({uv[2]:.0%},{uv[3]:.0%})',
                                uv, enabled=True, kind='image', snippet='公章图片',
                            )
                        else:
                            zone_tag = '（封面标志/签章图）' if (is_cover_logo or is_sign_img) else ('（图签/边角区）' if in_sensitive_zone else '（正文区）')
                            add_item(
                                page_no, 'image',
                                f'图片 #{idx_img}{zone_tag}',
                                f'位置 ({uv[0]:.0%},{uv[1]:.0%})–({uv[2]:.0%},{uv[3]:.0%})，常见为公章、签字或单位标志',
                                uv, enabled=in_sensitive_zone, kind='image', snippet=f'图片{zone_tag}',
                            )

                    # 6. PDF 注释（电子签章）
                    annot_count = R.FPDFPage_GetAnnotCount(page.raw)
                    if annot_count > 0:
                        add_item(page_no, 'annot', f'PDF 注释 / 电子签章（{annot_count} 项）',
                                 '包含电子签章、印章或批注注释，建议删除',
                                 [0.0, 0.0, 1.0, 1.0], enabled=True, kind='annot', snippet='PDF电子签章注释')

                    cjk_chars = max(tp_cjk, sum(len(re.findall(r'[\u4e00-\u9fff]', txt)) for txt, _, _, _ in text_objs))
                    snippets = [
                        {'text': rec['text'][:100], 'box': rec['uv'], 'src': 'pdf', 'rotated': rec.get('rotated', False)}
                        for rec in line_records[:160]
                    ]
                    pages_info.append({
                        'page': page_no,
                        'width': round(w, 1),
                        'height': round(h, 1),
                        'is_large_drawing': is_large_drawing,
                        'text_count': len(text_objs),
                        'cjk_chars': cjk_chars,
                        'image_count': len(image_objs),
                        'annot_count': annot_count,
                        'title_uvs': [user_to_display_box(page, reg) for reg in page_title_regions],
                        'snippets': snippets,
                        'ocr_lines': [],
                    })
                finally:
                    page.close()
                if on_progress:
                    on_progress('parse', page_no, page_count, f'正在解析页面结构 {page_no} / {page_count} 页…')

            # 7. 多页文档的重复页眉/页脚检测（仅当含敏感实体，或对纯西文/编号页眉跨 >=2 页且非页码/常规单位说明）
            if page_count >= 2 and header_footer_texts:
                freq = Counter((pos, txt) for _, pos, txt, _ in header_footer_texts)
                for page_no, pos, txt, uv in header_footer_texts:
                    if freq[(pos, txt)] < 2:
                        continue
                    if re.fullmatch(r'[\d\s\-—/第页共IVXivx.]+', txt):
                        continue
                    if re.fullmatch(r'金额单位[：:].{1,8}|单位[：:].{1,8}', txt.strip()):
                        continue
                    # 若页眉页脚中含有已识别出的敏感子串（如表头“南方电网公司2022年第四季度...信息价”），
                    # 只删其中的敏感子串（已在步骤 4 中生成紧凑子串框），绝不把整行非敏感表名全当页眉删光！
                    sub_hits = _classify_text_spans(txt, eff_kw)
                    if sub_hits:
                        continue
                    # 无中文通用业务表头特征、却跨页重复出现的标识性页眉页脚（如 CONFIDENTIAL-HEADER-DEMO 或设计院简称页眉）
                    if re.search(r'信息价|估算表|概算表|预算表|清册|目录|编制说明|工程量清单', txt):
                        continue
                    if not any(it['page'] == page_no and it['detail'] == txt[:140] for it in items):
                        add_item(page_no, 'header_footer',
                                 f'重复{"页眉" if pos == "header" else "页脚"}：{txt[:20]}',
                                 txt, uv, enabled=True, kind='text', snippet=txt[:30])
        finally:
            doc.close()

    # 8. CAD 笔画文字与扫描件本机离线 OCR + 扫描版红章识别
    ocr_pages = [p['page'] for p in pages_info if p.get('cjk_chars', 0) < 30]
    if ocr_pages:
        def _ocr_prog(stage, done, total, pno):
            if not on_progress:
                return
            if stage == 'render':
                on_progress('ocr_render', done, total, f'正在检测扫描印章与渲染页面 {done} / {total}（第 {pno} 页）…')
            else:
                on_progress('ocr_run', done, total, f'正在离线 OCR 识别文字 {done} / {total}（第 {pno} 页）…')

        ocr_map, stamps_map = local_ocr.ocr_pdf_pages(src, ocr_pages, on_progress=_ocr_prog)
        # 从 OCR 识别出的封面/扫描文本中二次补充派生机构简称
        ocr_corpus = [ln['text'] for p_lns in ocr_map.values() for ln in p_lns]
        new_ocr_aliases = [a for a in redact_entities.extract_document_aliases(ocr_corpus) if a not in eff_kw]
        if new_ocr_aliases:
            eff_kw.extend(new_ocr_aliases)

        for p in pages_info:
            page_no = p['page']
            lines = ocr_map.get(page_no) or []
            p['ocr_lines'] = lines
            title_uvs = p.get('title_uvs') or []
            for s_idx, sbox in enumerate(stamps_map.get(page_no) or [], 1):
                if any(sbox[0] >= tu[0] - 0.01 and sbox[1] >= tu[1] - 0.01 and sbox[2] <= tu[2] + 0.01 and sbox[3] <= tu[3] + 0.01 for tu in title_uvs):
                    continue
                add_item(page_no, 'red_stamp', f'扫描版公章/印章 #{s_idx}',
                         f'扫描图像印章检测 ({sbox[0]:.0%},{sbox[1]:.0%})–({sbox[2]:.0%},{sbox[3]:.0%})',
                         sbox, enabled=True, kind='ocr_text', snippet='扫描版公章')
            seen_ocr = set()
            cjk_lines = [ln for ln in lines if re.search(r'[\u4e00-\u9fff]{2,}', ln['text'])]
            other_lines = [ln for ln in lines if not re.search(r'[\u4e00-\u9fff]{2,}', ln['text'])]
            for ln in cjk_lines + other_lines:
                lbox = ln['box']
                if any(lbox[0] >= tu[0] - 0.01 and lbox[1] >= tu[1] - 0.01 and lbox[2] <= tu[2] + 0.01 and lbox[3] <= tu[3] + 0.01 for tu in title_uvs):
                    continue
                if len(ln['text']) >= 4 and len(p['snippets']) < 120:
                    p['snippets'].append({'text': ln['text'][:80], 'box': lbox, 'src': 'ocr'})
                for cat, snippet in _classify_text(ln['text'], eff_kw):
                    target_sub = snippet.split(' ', 1)[1] if cat == 'contact' and ' ' in snippet else snippet
                    sub_boxes = local_ocr.find_substring_boxes([ln], target_sub, allow_fuzzy=False)
                    for _, sbox in (sub_boxes or [(target_sub, lbox)]):
                        if cat == 'person' and SPACED_ROLE_PERSON_RE.match(ln['text']):
                            sbox = [sbox[0], max(0.0, sbox[1] - 0.004), round(min(0.92, max(lbox[2], sbox[2] + 0.16)), 4), min(1.0, sbox[3] + 0.004)]
                        key = (cat, round(sbox[0], 3), round(sbox[1], 3), target_sub)
                        if key not in seen_ocr:
                            seen_ocr.add(key)
                            clean_lbl = ''.join(target_sub.split())
                            add_item(page_no, cat, f'{CATEGORIES[cat]}：{clean_lbl[:24]}',
                                     f'图纸/扫描文字：{ln["text"][:80]}', sbox, enabled=True, kind='ocr_text', snippet=clean_lbl)
            p.pop('title_uvs', None)
    else:
        for p in pages_info:
            p.pop('title_uvs', None)

    # 9. 封面/扉页及页眉嵌入图片离线 OCR 体检：自动检出印有中英文单位 LOGO/品牌字样的封面背景图与标志图并默认勾选删除
    page_cjk_map = {p['page']: (p.get('cjk_chars', 0), p.get('is_large_drawing', False)) for p in pages_info}
    cand_img_items = [
        it for it in items
        if it.get('kind') == 'image' and not it.get('enabled')
        and (
            (it['page'] <= 2 and not page_cjk_map.get(it['page'], (0, False))[1] and page_cjk_map.get(it['page'], (0, False))[0] >= 12)
            or (it['box'][3] <= 0.16)
        )
    ][:8]
    if cand_img_items:
        try:
            from PIL import Image as _PILImage
            pil_map = {}
            with pymupdf.open(str(src)) as fdoc_img:
                for it in cand_img_items:
                    pno = it['page']
                    if not (1 <= pno <= len(fdoc_img)):
                        continue
                    fp = fdoc_img[pno - 1]
                    cb = fp.cropbox
                    pw, ph = max(1.0, cb.width), max(1.0, cb.height)
                    iu0, iv0, iu1, iv1 = it['box']
                    best_xref = None
                    best_iou = 0.0
                    for im_info in fp.get_images(full=True):
                        xref = im_info[0]
                        for r in fp.get_image_rects(xref):
                            ru0, rv0 = _clamp01((r.x0 - cb.x0) / pw), _clamp01((r.y0 - cb.y0) / ph)
                            ru1, rv1 = _clamp01((r.x1 - cb.x0) / pw), _clamp01((r.y1 - cb.y0) / ph)
                            ix = max(0.0, min(iu1, ru1) - max(iu0, ru0))
                            iy = max(0.0, min(iv1, rv1) - max(iv0, rv0))
                            inter = ix * iy
                            union = max(1e-6, (iu1 - iu0) * (iv1 - iv0) + (ru1 - ru0) * (rv1 - rv0) - inter)
                            iou = inter / union
                            if iou > best_iou:
                                best_iou = iou
                                best_xref = xref
                    if best_xref and best_iou >= 0.30:
                        extracted = fdoc_img.extract_image(best_xref)
                        if extracted and extracted.get('image'):
                            pil_map[it['id']] = _PILImage.open(io.BytesIO(extracted['image'])).convert('RGB')
            if pil_map:
                img_ocr_res = local_ocr.ocr_pil_images(pil_map)
                for it in cand_img_items:
                    ocr_lines_txt = img_ocr_res.get(it['id']) or []
                    if not ocr_lines_txt:
                        continue
                    joined_ocr = ' '.join(ocr_lines_txt)
                    img_hits = _classify_text(joined_ocr, eff_kw)
                    hit_txt = img_hits[0][1] if img_hits else ''
                    if not hit_txt:
                        brand_pool = list(eff_kw) + list(redact_entities.KNOWN_POWER_ORGS)
                        for ln_t in ocr_lines_txt:
                            hit_txt = _fuzzy_match_brand_in_ocr(ln_t, brand_pool)
                            if hit_txt:
                                break
                    if hit_txt:
                        it['enabled'] = True
                        it['category'] = 'org'
                        it['category_name'] = CATEGORIES['org']
                        it['label'] = f'封面/标志图片（含：{hit_txt[:18]}）'
                        it['snippet'] = hit_txt[:40]
                        it['detail'] = f'图片离线 OCR 检出单位/品牌字样（{hit_txt[:40]}），已自动勾选删除'
                    elif it['page'] == 1 and it['box'][1] <= 0.12 and it['box'][3] <= 0.65:
                        # 封面顶部品牌抬头/装饰背景图（正文文字在独立文本层，删除背景图不伤封面标题）
                        it['enabled'] = True
                        it['label'] = '封面顶部品牌/装饰背景图'
                        it['snippet'] = '封面顶部品牌背景图'
                        it['detail'] = '第 1 页封面顶部品牌抬头背景图（常含单位标志与英文名称），已自动勾选删除'
        except Exception:
            pass

    return {
        'engine_version': ENGINE_VERSION,
        'format': 'pdf',
        'file': str(src),
        'name': src.name,
        'page_count': len(pages_info),
        'metadata': meta,
        'pages': pages_info,
        'items': items,
        'clusters': build_entity_clusters(items),
        'keywords': extra_kw,
        'derived_aliases': derived_aliases,
    }


def _burn_scanned_page(doc, page, uv_boxes):
    """对整页扫描图片页进行像素级彻底抹除：取局部纸张底色填掉敏感区后重写入新图像流，防止提取原图恢复。"""
    from PIL import ImageDraw
    w, h = page.get_size()
    scale = min(3.0, 2200.0 / max(1.0, max(w, h)))
    pil_img = page.render(scale=scale).to_pil().convert('RGB')
    iw, ih = pil_img.size
    px = pil_img.load()
    draw = ImageDraw.Draw(pil_img)
    for u0, v0, u1, v1 in uv_boxes:
        x0, y0 = max(0, int(u0 * iw)), max(0, int(v0 * ih))
        x1, y1 = min(iw - 1, int(math.ceil(u1 * iw))), min(ih - 1, int(math.ceil(v1 * ih)))
        if x1 <= x0 or y1 <= y0:
            continue
        sy_top, sy_bot = max(0, y0 - 4), min(ih - 1, y1 + 4)
        samples = []
        step = max(1, (x1 - x0) // 12)
        for xx in range(x0, x1 + 1, step):
            samples.append(px[xx, sy_top])
            samples.append(px[xx, sy_bot])
        samples.sort(key=lambda p: p[0] + p[1] + p[2], reverse=True)
        bg = samples[len(samples) // 4] if samples else (255, 255, 255)
        draw.rectangle([x0, y0, x1, y1], fill=bg)

    for i in reversed(range(R.FPDFPage_CountObjects(page.raw))):
        obj = R.FPDFPage_GetObject(page.raw, i)
        if R.FPDFPage_RemoveObject(page.raw, obj):
            R.FPDFPageObj_Destroy(obj)
    if page.get_rotation() % 360 != 0:
        page.set_rotation(0)
        page.set_mediabox(0, 0, w, h)
        page.set_cropbox(0, 0, w, h)
    cx0, cy0, cx1, cy1 = page.get_cropbox()
    bio = io.BytesIO()
    pil_img.save(bio, format='JPEG', quality=92)
    bio.seek(0)
    pdf_img = pdfium.PdfImage.new(doc)
    pdf_img.load_jpeg(bio)
    pdf_img.set_matrix(pdfium.PdfMatrix().scale(cx1 - cx0, cy1 - cy0).translate(cx0, cy0))
    page.insert_obj(pdf_img)


_ROTATED_BT_ET_RE = re.compile(rb'BT\b.*?ET\b', re.S)
_TM_OP_RE = re.compile(
    rb'(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+-?\d+(?:\.\d+)?\s+-?\d+(?:\.\d+)?\s+Tm\b'
)


def _strip_rotated_text_from_xobjects(fdoc, fp):
    """穿透页面关联的所有 Form XObject 内容流，安全剥离旋转角 >= 8° 的斜向水印 BT...ET 文本块，不伤水平表格。"""
    stripped = 0
    visited = set()

    def _clean_xobj_list(xobjs):
        nonlocal stripped
        for xinfo in xobjs or ():
            xref = xinfo[0]
            if not xref or xref in visited:
                continue
            visited.add(xref)
            try:
                stream = fdoc.xref_stream(xref)
            except Exception:
                continue
            if not stream or b'BT' not in stream:
                continue

            def _repl_bt(m):
                nonlocal stripped
                blk = m.group(0)
                for tm in _TM_OP_RE.finditer(blk):
                    a, b = float(tm.group(1)), float(tm.group(2))
                    if abs(a) > 1e-6 or abs(b) > 1e-6:
                        ang = abs(math.degrees(math.atan2(b, a))) % 180.0
                        if min(ang, 180.0 - ang) >= 8.0:
                            stripped += 1
                            return b''
                return blk

            new_stream = _ROTATED_BT_ET_RE.sub(_repl_bt, stream)
            if new_stream != stream:
                fdoc.update_stream(xref, new_stream)

    try:
        _clean_xobj_list(fp.get_xobjects())
    except Exception:
        pass
    return stripped


def parse_page_spec(spec, page_count):
    """解析用户输入的页码/范围表达式（如 '1, 2-4, 10、12' 或 '第1到3页'），返回排序去重的 1-based 页码列表。"""
    max_p = max(1, int(page_count or 1))
    if isinstance(spec, (list, tuple, set)):
        return sorted({int(x) for x in spec if str(x).strip().isdigit() and 1 <= int(x) <= max_p})
    s = str(spec or '').strip()
    if not s:
        return []
    out = set()
    # 兼容中文范围：“第1到3页”“1至5页”“1~3”
    norm = re.sub(r'[第页\s]+', '', s)
    norm = re.sub(r'[到至~～—–]+', '-', norm)
    for token in re.split(r'[,，、;；]+', norm):
        token = token.strip()
        if not token:
            continue
        m_rng = re.fullmatch(r'(\d+)-(\d+)', token)
        if m_rng:
            a, b = int(m_rng.group(1)), int(m_rng.group(2))
            if a > b:
                a, b = b, a
            for p in range(max(1, a), min(max_p, b) + 1):
                out.add(p)
        elif token.isdigit():
            p = int(token)
            if 1 <= p <= max_p:
                out.add(p)
    return sorted(out)


def apply_redaction(src_path, dst_path, items, extra_keywords=None, on_progress=None, deleted_pages=None):
    """根据勾选的敏感项执行原格式物理真脱敏（PDF 内容流手术 / Excel 无损原位 / Word 跨 Run 原位），支持 PDF 物理删除指定页。"""
    src = Path(src_path)
    dst = Path(dst_path)
    if redact_office.is_office_file(src):
        ext = src.suffix.lower()
        if ext in ('.xlsx', '.xls'):
            return redact_office.apply_excel_redaction(src, dst, items, extra_keywords=extra_keywords, on_progress=on_progress)
        return redact_office.apply_docx_redaction(src, dst, items, extra_keywords=extra_keywords, on_progress=on_progress)

    extra_kw = [k.strip() for k in (extra_keywords or []) if str(k).strip()]
    enabled_items = [it for it in (items or []) if it.get('enabled', True)]
    del_set = {int(p) for p in (deleted_pages or []) if str(p).strip().isdigit() and int(p) >= 1}

    by_page = {}
    for it in enabled_items:
        by_page.setdefault(int(it['page']), []).append(it)

    page_reports = []
    # Stage 1: PDFium 对象级处理（斜向旋转水印对象隔离移除、图签/手动框选区域、独立图片、CAD 单线笔画、注释与扫描页烧录）
    stage1_bytes = None
    horz_uvs_by_page = {}   # page_no -> [[u0, v0, u1, v1], ...] 交由 Stage 2 PyMuPDF 做内容流字符级局部切片
    has_wm_by_page = {}

    with PDF_LOCK:
        source = pdfium.PdfDocument(str(src))
        out = pdfium.PdfDocument.new()
        try:
            out.import_pages(source)
            layer_cache = ((ctypes.c_ubyte * 512)(), 512)
            total_pages = len(out)
            valid_del = sorted(p for p in del_set if 1 <= p <= total_pages)
            if len(valid_del) >= total_pages and total_pages > 0:
                raise ValueError('PDF 至少需保留 1 页，不能删除全部页面')
            del_set = set(valid_del)
            for idx in range(total_pages):
                page_no = idx + 1
                if page_no in del_set:
                    page_reports.append({'page': page_no, 'objects': 0, 'images': 0, 'texts': 0, 'annots': 0, 'deleted': True})
                    continue
                page = out[idx]
                try:
                    x0, y0, x1, y1 = page.get_cropbox()
                    cw, ch = max(1e-6, x1 - x0), max(1e-6, y1 - y0)
                    p_items = by_page.get(page_no, [])

                    region_boxes = [display_to_user_box(page, it['box']) for it in p_items if it.get('kind') == 'region']
                    glyph_boxes = [display_to_user_box(page, it['box']) for it in p_items
                                   if it.get('kind') == 'ocr_text' or (it.get('kind') == 'region' and it.get('category') == 'manual')]
                    image_boxes = [display_to_user_box(page, it['box']) for it in p_items if it.get('kind') == 'image']
                    drop_annots = any(it.get('kind') == 'annot' for it in p_items)

                    wm_items = [it for it in p_items if it.get('kind') == 'watermark_text']
                    has_wm_by_page[page_no] = bool(wm_items)
                    wm_char_uboxes = []
                    wm_snippets = set()
                    for wit in wm_items:
                        if wit.get('snippet'):
                            wm_snippets.add(wit['snippet'])
                        for suv in (wit.get('sub_boxes') or [wit['box']]):
                            wm_char_uboxes.append(display_to_user_box(page, suv))

                    horz_uvs = [it['box'] for it in p_items if it.get('kind') == 'text']
                    # ocr_text 若页面存在可检索旋转/水平文本对象层（双层扫描 PDF），也同步清理对应底层文本
                    ocr_text_uboxes = [display_to_user_box(page, it['box']) for it in p_items if it.get('kind') == 'ocr_text']

                    textpage = page.get_textpage()
                    if extra_kw:
                        _, kw_tp_hits, _, _ = _extract_textpage_analysis(page, textpage, extra_kw)
                        for kh in kw_tp_hits:
                            if kh['cat'] == 'keyword':
                                if kh['rotated']:
                                    has_wm_by_page[page_no] = True
                                    wm_snippets.add(kh['snippet'])
                                    for suv in (kh.get('sub_uvs') or [kh['uv']]):
                                        wm_char_uboxes.append(display_to_user_box(page, suv))
                                else:
                                    horz_uvs.append(kh['uv'])
                    horz_uvs_by_page[page_no] = horz_uvs

                    buf = (ctypes.c_ushort * 4096)()
                    doomed = []
                    doomed_seen = set()
                    bg_images = []
                    stats = {'objects': 0, 'images': 0, 'texts': 0, 'annots': 0}

                    def _mark_doomed(target_obj, stat_key):
                        ptr = ctypes.addressof(target_obj.contents) if hasattr(target_obj, 'contents') else int(ctypes.cast(target_obj, ctypes.c_void_p).value or 0)
                        if ptr and ptr not in doomed_seen:
                            doomed_seen.add(ptr)
                            doomed.append(target_obj)
                            stats[stat_key] += 1

                    def _stroke_hit(box, reg):
                        cx, cy = (box[0] + box[2]) * 0.5, (box[1] + box[3]) * 0.5
                        if reg[0] <= cx <= reg[2] and reg[1] - 0.6 <= cy <= reg[3] + 0.6:
                            return True
                        ix = max(0.0, min(box[2], reg[2]) - max(box[0], reg[0]))
                        iy = max(0.0, min(box[3], reg[3]) - max(box[1], reg[1]))
                        area = max(1e-4, (box[2] - box[0]) * (box[3] - box[1]))
                        return (ix * iy) / area >= 0.55

                    def scan_remove(count, get, outer, depth, top_obj, top_box):
                        for i in range(count):
                            obj = get(i)
                            raw = _bounds(obj)
                            if raw is None:
                                continue
                            cur_m = _mul(_matrix_of(obj), outer)
                            box = _transform_box(raw, outer)
                            root_obj = obj if depth == 0 else top_obj
                            root_box = box if depth == 0 else top_box
                            can_drop_root = (depth == 0) or ((root_box[2] - root_box[0]) * (root_box[3] - root_box[1]) <= 0.30 * cw * ch)
                            kind = R.FPDFPageObj_GetType(obj)

                            if kind == R.FPDF_PAGEOBJ_IMAGE:
                                if any(_intersects(box, reg) for reg in image_boxes) or any(_inside(box, reg, tol=4.0) for reg in region_boxes):
                                    if can_drop_root:
                                        _mark_doomed(root_obj, 'images')
                                    else:
                                        bg_images.append(box)
                                    continue
                                if (box[2] - box[0]) * (box[3] - box[1]) >= 0.20 * cw * ch:
                                    bg_images.append(box)

                            if any(_inside(box, reg, tol=2.5) for reg in region_boxes):
                                if can_drop_root:
                                    _mark_doomed(root_obj, 'texts' if kind == R.FPDF_PAGEOBJ_TEXT else 'objects')
                                continue

                            if kind == R.FPDF_PAGEOBJ_PATH and glyph_boxes:
                                bw, bh = box[2] - box[0], box[3] - box[1]
                                if bw <= 0.04 * cw and bh <= 0.04 * ch and (_layer(R, obj, layer_cache) or '') not in TERRAIN_LAYERS:
                                    if any(_stroke_hit(box, reg) for reg in glyph_boxes) and can_drop_root:
                                        _mark_doomed(root_obj, 'objects')
                                        continue

                            if kind == R.FPDF_PAGEOBJ_TEXT:
                                tilt = _matrix_tilt_deg(cur_m)
                                # 关键隔离铁律：斜向旋转文本对象（tilt >= 8°）与水平表格/正文严格按旋转角分道处理！
                                if tilt >= 8.0:
                                    if wm_char_uboxes or wm_snippets or extra_kw:
                                        txt = _text_of(obj, textpage, buf)
                                        hit_wm = (
                                            any(_intersects(box, wb) for wb in wm_char_uboxes)
                                            or any(ws in txt or txt.strip() in ws for ws in wm_snippets if txt.strip())
                                            or any(kw in txt for kw in extra_kw)
                                        )
                                        if hit_wm and depth == 0:
                                            _mark_doomed(obj, 'texts')
                                            continue
                                elif ocr_text_uboxes and depth == 0:
                                    # 仅针对双层扫描件隐藏 OCR 文字层
                                    bw = max(1e-4, box[2] - box[0])
                                    for ob in ocr_text_uboxes:
                                        if bw <= (ob[2] - ob[0]) * 1.25 + 4.0 and _inside(box, ob, tol=3.0):
                                            _mark_doomed(obj, 'texts')
                                            break

                            if kind == R.FPDF_PAGEOBJ_FORM and depth < 6:
                                scan_remove(
                                    R.FPDFFormObj_CountObjects(obj),
                                    lambda j, o=obj: R.FPDFFormObj_GetObject(o, j),
                                    cur_m, depth + 1, root_obj, root_box
                                )

                    scan_remove(R.FPDFPage_CountObjects(page.raw),
                                lambda i: R.FPDFPage_GetObject(page.raw, i), IDENTITY, 0, None, None)
                    textpage.close()

                    for obj in doomed:
                        if R.FPDFPage_RemoveObject(page.raw, obj):
                            R.FPDFPageObj_Destroy(obj)

                    if drop_annots:
                        for i in reversed(range(R.FPDFPage_GetAnnotCount(page.raw))):
                            if R.FPDFPage_RemoveAnnot(page.raw, i):
                                stats['annots'] += 1

                    burn_uvs = [it['box'] for it in p_items
                                if it.get('kind') in ('ocr_text', 'region', 'image')
                                and any(_intersects(bg, display_to_user_box(page, it['box'])) for bg in bg_images)]
                    if bg_images and burn_uvs:
                        _burn_scanned_page(out, page, burn_uvs)
                        stats['images'] += len(burn_uvs)

                    if not R.FPDFPage_GenerateContent(page.raw):
                        raise RuntimeError(f'第 {page_no} 页写回内容失败')
                    page_reports.append({'page': page_no, **stats})
                finally:
                    page.close()
                if on_progress:
                    on_progress('redact', page_no, total_pages * 2, f'正在清理图层与水印 {page_no} / {total_pages}…')

            bio = io.BytesIO()
            out.save(bio)
            stage1_bytes = bio.getvalue()
        finally:
            out.close()
            source.close()

        # Stage 2: PyMuPDF 内容流级水平文本局部切片（不伤邻字、不伤表格边框线、穿透 Form XObject）+ garbage=4 彻底清流与清空 XMP 元数据
        fdoc = pymupdf.open(stream=stage1_bytes, filetype='pdf')
        try:
            total_f = len(fdoc)
            for idx in range(total_f):
                page_no = idx + 1
                if page_no in del_set:
                    continue
                fp = fdoc[idx]
                if has_wm_by_page.get(page_no):
                    stripped_xo = _strip_rotated_text_from_xobjects(fdoc, fp)
                    if stripped_xo:
                        page_reports[idx]['texts'] += stripped_xo

                uv_list = horz_uvs_by_page.get(page_no) or []
                if uv_list:
                    cb = fp.cropbox
                    pw, ph = max(1.0, cb.width), max(1.0, cb.height)
                    added_annots = 0
                    for u0, v0, u1, v1 in uv_list:
                        rx0 = cb.x0 + u0 * pw
                        ry0 = cb.y0 + v0 * ph
                        rx1 = cb.x0 + u1 * pw
                        ry1 = cb.y0 + v1 * ph
                        rh = max(1e-3, ry1 - ry0)
                        rw = max(1e-3, rx1 - rx0)
                        # 内缩边框以严格锁定本行目标字形，绝不误碰上下相邻表格行文字或表格边框线
                        pad_y = min(1.6, rh * 0.16)
                        pad_x = min(0.5, rw * 0.04)
                        tight = pymupdf.Rect(rx0 + pad_x, ry0 + pad_y, rx1 - pad_x, ry1 - pad_y)
                        if tight.width <= 0.5 or tight.height <= 0.5:
                            tight = pymupdf.Rect(rx0, ry0, rx1, ry1)
                        fp.add_redact_annot(tight, fill=False)
                        added_annots += 1
                    if added_annots > 0:
                        fp.apply_redactions(
                            images=pymupdf.PDF_REDACT_IMAGE_NONE,
                            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                        )
                        page_reports[idx]['texts'] += added_annots

                if on_progress:
                    on_progress('redact', total_f + page_no, total_f * 2, f'正在生成脱敏页面 {page_no} / {total_f}…')

            # 物理删除用户指定的页面（从后往前按 0-based 索引移除）
            if del_set:
                del_indices = [p - 1 for p in sorted(del_set, reverse=True) if 1 <= p <= total_f]
                if del_indices:
                    fdoc.delete_pages(del_indices)

            fdoc.set_metadata({})
            try:
                fdoc.del_xml_metadata()
            except Exception:
                pass
            dst.parent.mkdir(parents=True, exist_ok=True)
            fdoc.save(str(dst), garbage=4, deflate=True, clean=True)
        finally:
            fdoc.close()

        # 复核成果文件
        check = pdfium.PdfDocument(str(dst))
        try:
            leaked_meta = {k: v for k, v in check.get_metadata_dict().items()
                           if v and k not in ('Creator', 'Producer', 'CreationDate', 'ModDate')}
            leaked_text = []
            for idx in range(len(check)):
                tp = check[idx].get_textpage()
                txt = tp.get_text_bounded()
                tp.close()
                for kw in extra_kw:
                    if kw in txt:
                        leaked_text.append(kw)
        finally:
            check.close()

    return {
        'output': str(dst),
        'format': 'pdf',
        'pages': page_reports,
        'deleted_pages': sorted(del_set),
        'totals': {k: sum(p[k] for p in page_reports) for k in ('objects', 'images', 'texts', 'annots')},
        'leaked_meta': leaked_meta,
        'leaked_text': sorted(set(leaked_text)),
        'time': time.strftime('%H:%M:%S'),
    }


# ---------- 本地小参数 LLM（仅限本机 127.0.0.1 / localhost）与内置中文规则解析 ----------
def validate_local_llm_url(base_url):
    url = str(base_url or '').strip().rstrip('/')
    if not url:
        return ''
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or parsed.hostname not in LOCAL_HOSTS:
        raise ValueError('为确保敏感文档不离开本机，本地脱敏工具仅允许连接本机模型（127.0.0.1 / localhost，如 Ollama、LM Studio）')
    return url


def test_local_llm(base_url, model=''):
    """检测本机小模型服务是否在线并拉取可用模型列表。"""
    url = validate_local_llm_url(base_url)
    if not url:
        raise ValueError('请填写本机模型服务地址（例如 http://127.0.0.1:11434/v1）')
    models = []
    endpoints = [url + '/models'] if url.endswith('/v1') else [url + '/v1/models', url + '/models']
    last_err = None
    for ep in endpoints:
        try:
            req = urllib.request.Request(ep, headers={'Accept': 'application/json'})
            with urllib.request.urlopen(req, timeout=4) as resp:
                data = json.loads(resp.read().decode('utf-8', 'replace'))
                models = [m.get('id') for m in (data.get('data') or []) if isinstance(m, dict) and m.get('id')]
                break
        except Exception as exc:
            last_err = exc
    if not models:
        parsed = urlparse(url)
        ollama_tags = f'{parsed.scheme}://{parsed.netloc}/api/tags'
        try:
            with urllib.request.urlopen(ollama_tags, timeout=4) as resp:
                data = json.loads(resp.read().decode('utf-8', 'replace'))
                models = [m.get('name') for m in (data.get('models') or []) if isinstance(m, dict) and m.get('name')]
        except Exception as exc:
            if last_err is None:
                last_err = exc
    if not models and last_err is not None:
        raise ValueError(f'无法连接本机模型服务（{last_err}）。请确认 Ollama 或 LM Studio 已启动。')
    chosen = model if (model and (not models or model in models)) else (models[0] if models else model)
    return {'ok': True, 'url': url, 'models': models, 'model': chosen}


NL_SYSTEM_PROMPT = """你是本地文档脱敏助手，只把用户的中文脱敏要求转换成 JSON 动作数组，不输出其他说明。
页面坐标用显示比例 [u0, v0, u1, v1]，其中 (0,0) 是左上角，(1,1) 是右下角。
支持的动作 op：
1. {"op":"add_keyword","keywords":["具体词1"],"pages":"all"}  // 按具体文字内容删除；严禁把“公司名称”“工程名称”“地名”“人名”“日期”这类泛指类别词当成字面关键词！若用户说类别词，请从 page_text_snippets 中挑出实际对应的具体文字，或改用 redact_semantic。
2. {"op":"redact_semantic","kind":"org|project|person|place|code|date|contact","pages":[1]}  // 按语义类别在指定页查找并脱敏
3. {"op":"add_region","page":1,"box":[u0,v0,u1,v1],"label":"说明"}  // 新增区域删除，page 可为页码或 "all"
4. {"op":"expand_region","target":"title_block","direction":"left|right|up|down|all","delta":0.08,"page":1}  // 扩大已有区域
5. {"op":"toggle_category","category":"image|annot|red_stamp|title_block|header_footer|org|project|person|contact|code|metadata","enabled":true,"pages":"all"}
6. {"op":"remove_all_images","pages":"all"}  // 删除指定页全部图片
7. {"op":"undo_last"}  // 撤销上一次新增的脱敏项
只返回严格 JSON：{"actions":[...],"reply":"一句话中文说明"}"""


def _extract_json_obj(text):
    text = text.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text, flags=re.S)
    start, end = text.find('{'), text.rfind('}')
    if start >= 0 and end > start:
        return json.loads(text[start:end + 1])
    return json.loads(text)


def call_local_llm(base_url, model, instruction, context):
    url = validate_local_llm_url(base_url)
    endpoint = url if url.endswith('/chat/completions') else (url + '/chat/completions' if url.endswith('/v1') else url + '/v1/chat/completions')
    payload = {
        'model': model,
        'temperature': 0.1,
        'messages': [
            {'role': 'system', 'content': NL_SYSTEM_PROMPT},
            {'role': 'user', 'content': f'当前文档状态：{json.dumps(context, ensure_ascii=False)}\n用户指令：{instruction}'},
        ],
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': 'Bearer local'},
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode('utf-8', 'replace'))
    content = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
    return _extract_json_obj(content)


SEMANTIC_PATTERNS = [
    ('org', re.compile(r'^(?:把|将)?(?:封面|本页|上面的?|底部的?)?(?:公司|单位|企业|设计院|勘察院|业主)(?:名称|名|信息)?$')),
    ('place', re.compile(r'^(?:把|将)?(?:封面|本页|上面的?)?(?:省市区|地名|地址|地区|地点|省市县)$')),
    ('project', re.compile(r'^(?:把|将)?(?:工程|项目|变电站|站点)(?:名称|名)?$')),
    ('code', re.compile(r'^(?:把|将)?(?:勘察|设计|资质)?(?:证书号?|证书编号|资质等级|图号|编号|检索号)$')),
    ('date', re.compile(r'^(?:把|将)?(?:封面|落款)?(?:日期|年月|时间)$')),
    ('person', re.compile(r'^(?:把|将)?(?:所有)?(?:人名|姓名|签字|签名)$')),
    ('contact', re.compile(r'^(?:把|将)?(?:电话|手机号?|邮箱|联系方式|身份证号?|证件号?)$')),
]

SEMANTIC_LINE_MATCHERS = {
    'org': (
        'org', '单位名称',
        re.compile(r'[^\s，。、；;：:“”"《》]{2,30}?(?:公司|集团|设计院|勘察院|勘测院|研究院|经研院|电科院|测绘院|供电局|电力局|工程局|定额站|质监站|事务所|人民政府|县政府|区政府|市政府|发改委|能源局|自然资源局)'),
    ),
    'place': (
        'org', '地名/地址',
        re.compile(r'[\u4e00-\u9fff]{2,8}(?:省|自治区|市(?![场政区民价值])|自治州|县(?![城域级])|区(?![间域别分块段])|镇|乡|街道|路\d*号)'),
    ),
    'project': (
        'project', '工程/站名',
        re.compile(r'(?:\d+(?:\.\d+)?\s*kV\s*)?[\u4e00-\u9fff]{2,16}?(?:输变电工程|送变电工程|变电站|开关站|换流站)', re.I),
    ),
    'code': (
        'code', '证书/编号',
        re.compile(r'(?:(?:资质等级|勘察证书号|设计证书号|证书编号|证书号|检索号)[：:\s]*[^\n]{2,28}|\b[A-Z]{2,6}-[A-Z0-9\-]{4,20}\b)'),
    ),
    'date': (
        'keyword', '日期',
        re.compile(r'(?:19|20)\d{2}\s*[年.\-/]\s*\d{1,2}(?:\s*[月.\-/](?:\s*\d{1,2}\s*日?)?)?'),
    ),
    'person': ('person', '人名/签字', ROLE_PERSON_RE),
    'contact': ('contact', '联系方式', CREDIT_CODE_RE),
}


def _semantic_kind_of_phrase(phrase):
    s = re.sub(r'(?:也要|也|全部|都|统统|一并)?(?:删掉|删除|去掉|脱敏|清除|隐藏|抹掉)$', '', str(phrase or '').strip()).strip()
    s = re.sub(r'^(?:把|将|请把|请将)\s*', '', s).strip()
    for kind, pat in SEMANTIC_PATTERNS:
        if pat.match(s):
            return kind
    return ''


POSITION_BOXES = [
    (r'左上角?', [0.0, 0.0, 0.35, 0.16], '左上角区域'),
    (r'右上角?', [0.65, 0.0, 1.0, 0.16], '右上角区域'),
    (r'左下角?', [0.0, 0.84, 0.35, 1.0], '左下角区域'),
    (r'右下角?|图签', [0.64, 0.84, 1.0, 1.0], '右下角区域'),
    (r'页眉|顶部|最上方|上边', [0.0, 0.0, 1.0, 0.09], '页眉/顶部区域'),
    (r'页脚|底部|最下方|下边', [0.0, 0.91, 1.0, 1.0], '页脚/底部区域'),
    (r'右侧说明|右边说明|右下方说明', [0.76, 0.50, 1.0, 0.90], '右侧说明区'),
]


def parse_nl_rules(instruction, current_page, page_count):
    """内置本机中文规则解析器：无需安装任何模型也能执行常见二次脱敏指令。"""
    text = str(instruction or '').strip()
    if not text:
        return {'actions': [], 'reply': '请输入脱敏指令。'}

    page_nums = [int(m) for m in re.findall(r'第\s*(\d+)\s*(?:页|张表)', text) if 1 <= int(m) <= page_count]
    is_all_pages = bool(re.search(r'所有页|全部页|每页|全文|整份|全部|整本|全表', text)) and not page_nums
    pages = 'all' if is_all_pages else (page_nums if page_nums else [current_page])
    page_single = 'all' if is_all_pages else (page_nums[0] if page_nums else current_page)

    actions = []
    notes = []

    if re.search(r'撤销|取消上一步|回退', text):
        return {'actions': [{'op': 'undo_last'}], 'reply': '已撤销上一次新增的脱敏项。'}

    # 0.5 整页删除 / 恢复指定页指令（如“删除第1页”“把第1到3页删掉”“删除第1、2、5页”“删除封面页”“恢复第1页”）
    m_del_page = re.search(
        r'^(?:请)?(?:把|将)?(?:第?\s*(?:[\d\s,，、\-—~～到至]+)\s*页|封面页?|首页|当前页|这[一]?页|本页)\s*(?:整页|全部|直接)?(?:删掉|删除|去掉|移除)$'
        r'|^(?:请)?(?:直接)?(?:删掉|删除|去掉|移除)\s*(?:第?\s*(?:[\d\s,，、\-—~～到至]+)\s*页|封面页?|首页|当前页|这[一]?页|本页)$',
        text,
    )
    m_res_page = re.search(
        r'^(?:请)?(?:恢复|保留|取消删除)\s*(?:第?\s*(?:[\d\s,，、\-—~～到至]+)\s*页|封面页?|首页|当前页|这[一]?页|本页|全部页)$',
        text,
    )
    if m_del_page or m_res_page:
        is_restore = bool(m_res_page)
        if re.search(r'封面|首页', text):
            target_p = [1]
        elif re.search(r'当前页|这[一]?页|本页', text):
            target_p = [current_page]
        elif is_restore and '全部页' in text:
            target_p = list(range(1, page_count + 1))
        else:
            m_spec = re.search(r'第?\s*([\d\s,，、\-—~～到至]+)\s*页', text)
            target_p = parse_page_spec(m_spec.group(1), page_count) if m_spec else []
        if target_p:
            op_name = 'restore_pages' if is_restore else 'delete_pages'
            verb = '恢复' if is_restore else '标记删除'
            return {
                'actions': [{'op': op_name, 'pages': target_p}],
                'reply': f'已{verb}第 {", ".join(map(str, target_p[:12]))}{"…" if len(target_p) > 12 else ""} 页。',
            }

    if re.search(r'扩[大展张]|往[左右上下]移|加宽|加高', text):
        direction = 'all'
        if '左' in text:
            direction = 'left'
        elif '右' in text:
            direction = 'right'
        elif '上' in text:
            direction = 'up'
        elif '下' in text:
            direction = 'down'
        pct_m = re.search(r'(\d+(?:\.\d+)?)\s*%', text)
        delta = min(0.35, max(0.02, float(pct_m.group(1)) / 100.0)) if pct_m else 0.08
        target = 'title_block' if ('图签' in text or '右下' in text) else 'last'
        actions.append({'op': 'expand_region', 'target': target, 'direction': direction, 'delta': delta, 'page': page_single})
        notes.append(f'扩大{"图签" if target == "title_block" else "最近"}区域（方向：{direction}，幅度 {delta:.0%}）')

    sem_kind = _semantic_kind_of_phrase(text)
    if sem_kind:
        return {
            'actions': [{'op': 'redact_semantic', 'kind': sem_kind, 'pages': pages}],
            'reply': f'已按语义类别（{sem_kind}）查找并脱敏。',
        }

    quoted = re.findall(r'[“"「『\']([^”"」』\']{1,30})[”"」』\']', text)
    if not quoted:
        m_kw = re.search(r'(?:把|将|删除|去掉|脱敏|隐藏)(?:正文里的?|全文里的?|里面的?|含|包含)?\s*([^\s，。、“”"；;：:]{2,22}?)\s*(?:这个|该|此)?(?:名称|名字|字样|字眼|文字|一词|词语)?\s*(?:删掉|删除|去掉|脱敏|清除|隐藏|全部脱敏|全部删除)', text)
        if m_kw:
            cand = re.sub(r'(?:这个|该|此)?(?:名称|名字|字样|字眼|文字|一词|词语)$', '', m_kw.group(1)).strip()
            if cand and not re.search(r'图片|印章|红章|注释|签章|页眉|页脚|图签|左上|右上|左下|右下|顶部|底部|右侧', cand):
                quoted = [c.strip() for c in re.split(r'[、和与及,]', cand) if c.strip()]
    if quoted:
        actions.append({'op': 'add_keyword', 'keywords': quoted, 'pages': 'all' if is_all_pages or not page_nums else pages})
        notes.append('按关键词脱敏：' + '、'.join(quoted))

    m_box = re.search(r'([01](?:\.\d+)?)\s*[,，]\s*([01](?:\.\d+)?)\s*[,，]\s*([01](?:\.\d+)?)\s*[,，]\s*([01](?:\.\d+)?)', text)
    if m_box:
        box = [float(m_box.group(i)) for i in range(1, 5)]
        actions.append({'op': 'add_region', 'page': page_single, 'box': box, 'label': '指令指定区域'})
        notes.append(f'新增区域 {box}')

    if not actions or not any(a['op'] == 'expand_region' for a in actions):
        for pat, box, label in POSITION_BOXES:
            if re.search(pat, text):
                actions.append({'op': 'add_region', 'page': page_single, 'box': box, 'label': label})
                notes.append(f'新增{label}')
                break

    is_keep = bool(re.search(r'保留|不删|恢复|取消删除', text))
    if re.search(r'图片|照片|扫描|logo|标志', text, re.I):
        if is_keep:
            actions.append({'op': 'toggle_category', 'category': 'image', 'enabled': False, 'pages': pages})
            notes.append('保留图片对象')
        else:
            actions.append({'op': 'remove_all_images', 'pages': pages})
            notes.append('删除全部图片')
    if re.search(r'印章|公章|红章|专用章|出图章|执业章', text):
        actions.append({'op': 'toggle_category', 'category': 'red_stamp', 'enabled': not is_keep, 'pages': pages})
        notes.append(('保留' if is_keep else '删除') + '红色印章')
    if re.search(r'注释|批注|电子签章', text):
        actions.append({'op': 'toggle_category', 'category': 'annot', 'enabled': not is_keep, 'pages': pages})
        notes.append(('保留' if is_keep else '删除') + '注释/电子签章')

    if not actions:
        return {
            'actions': [],
            'reply': '本机规则暂未听懂这条指令。你可以这样说：“把‘某某’脱敏”“删掉第1页左上角”“把右下角往左扩大10%”“删除所有图片和印章”。',
        }
    return {'actions': actions, 'reply': '已按指令执行：' + '；'.join(notes) + '。'}


def _locate_exact_pdf_keyword_hits(pdf_file, target_pages_set, kw):
    """在真实 PDF 指定页面上计算关键词 kw 的精确字符级 UV 框（或旋转水印单字框），绝不使用整行大框！"""
    hits = []
    if not pdf_file or not Path(pdf_file).is_file() or Path(pdf_file).suffix.lower() != '.pdf':
        return None
    with PDF_LOCK, pdfium.PdfDocument(str(pdf_file)) as doc:
        for pno in sorted(target_pages_set):
            if not (1 <= pno <= len(doc)):
                continue
            page = doc[pno - 1]
            try:
                tp = page.get_textpage()
                try:
                    _, tp_hits, _, _ = _extract_textpage_analysis(page, tp, [kw])
                    for h in tp_hits:
                        if h['cat'] == 'keyword' or kw in h['snippet']:
                            hits.append((pno, h))
                finally:
                    tp.close()
            finally:
                page.close()
    return hits


def _locate_office_keyword_items(file_path, fmt, target_pages_set, kw):
    """在真实 Excel / Word 指定表或页中精确定位关键词 kw 并生成原位局部脱敏项列表。"""
    new_items = []
    p = Path(file_path)
    if not p.is_file():
        return new_items
    if fmt == 'excel':
        wb = redact_office._load_excel_workbook(p)
        try:
            for s_idx, ws in enumerate(wb.worksheets, 1):
                if s_idx not in target_pages_set:
                    continue
                if kw in ws.title:
                    new_items.append({
                        'id': uuid.uuid4().hex[:10], 'page': s_idx, 'category': 'keyword',
                        'category_name': CATEGORIES['keyword'], 'label': f'关键词（表名）：{kw}',
                        'detail': f'工作表名：{ws.title}', 'snippet': kw, 'box': [0, 0, 0, 0],
                        'locator': {'type': 'excel_sheet_name', 'sheet': ws.title, 'target': kw},
                        'enabled': True, 'source': 'nl', 'kind': 'office',
                    })
                for row in ws.iter_rows():
                    for cell in row:
                        v = cell.value
                        if isinstance(v, str) and not v.startswith('=') and kw in v:
                            new_items.append({
                                'id': uuid.uuid4().hex[:10], 'page': s_idx, 'category': 'keyword',
                                'category_name': CATEGORIES['keyword'], 'label': f'关键词：{kw}',
                                'detail': f'{ws.title}!{cell.coordinate}：{v.strip()[:80]}', 'snippet': kw,
                                'box': [0, 0, 0, 0],
                                'locator': {'type': 'excel_cell_sub', 'sheet': ws.title, 'coord': cell.coordinate, 'target': kw},
                                'enabled': True, 'source': 'nl', 'kind': 'office',
                            })
        finally:
            wb.close()
    elif fmt == 'docx':
        import docx as _docx
        doc = _docx.Document(str(p))
        para_list = list(redact_office._iter_docx_paragraph_elements(doc))
        page_count = max(1, (len(para_list) + redact_office.DOCS_BLOCKS_PER_PAGE - 1) // redact_office.DOCS_BLOCKS_PER_PAGE)
        for p_idx, (p_el, zone) in enumerate(para_list):
            pno = min(page_count, p_idx // redact_office.DOCS_BLOCKS_PER_PAGE + 1)
            if pno not in target_pages_set:
                continue
            ptxt, _ = redact_office._paragraph_text_and_map(p_el)
            if kw in ptxt:
                new_items.append({
                    'id': uuid.uuid4().hex[:10], 'page': pno, 'category': 'keyword',
                    'category_name': CATEGORIES['keyword'], 'label': f'关键词：{kw}',
                    'detail': ptxt.strip()[:90], 'snippet': kw, 'box': [0, 0, 0, 0],
                    'locator': {'type': 'docx_para_sub', 'p_index': p_idx, 'zone': zone, 'target': kw},
                    'enabled': True, 'source': 'nl', 'kind': 'office',
                })
    return new_items


def _estimate_sub_uv_in_snippet(sn_text, sn_box, sub_str):
    """当内存单元测试无真实 PDF 文件时，按字符比例在非旋转行内估算子串紧凑框（绝不返回跨整页框）。"""
    if not sn_box or len(sn_box) != 4 or not sn_text:
        return sn_box
    idx = sn_text.find(sub_str)
    if idx < 0:
        return sn_box
    total_len = max(1, len(sn_text))
    u0, v0, u1, v1 = sn_box
    span_u = u1 - u0
    su0 = round(_clamp01(u0 + span_u * (idx / total_len)), 4)
    su1 = round(_clamp01(u0 + span_u * ((idx + len(sub_str)) / total_len)), 4)
    return [su0, v0, max(round(_clamp01(su0 + 0.005), 4), su1), v1]


def execute_nl_instruction(state, instruction, current_page, llm_cfg=None):
    """解析并应用自然语言二次脱敏指令（支持 PDF / Excel / Word），返回 (reply, by, applied_count)。"""
    page_count = int(state.get('page_count') or 1)
    current_page = max(1, min(page_count, int(current_page or 1)))
    fmt = state.get('format') or file_format_of(state.get('file')) or 'pdf'
    st = local_llm_runtime.status()
    use_embedded = bool(st.get('installed')) and not (isinstance(llm_cfg, dict) and llm_cfg.get('enabled') is False)
    by = 'local_rules'
    plan = None

    if use_embedded:
        page_meta = next((p for p in state.get('pages') or [] if p['page'] == current_page), {})
        def _rbox(b):
            return [round(float(x), 2) for x in (b or [0, 0, 0, 0])[:4]]
        def _sani(s, lim=36):
            return str(s or '').encode('utf-8', 'ignore').decode('utf-8')[:lim]
        context = {
            'format': fmt,
            'current_page': current_page,
            'page_count': page_count,
            'existing_items_on_page': [
                {'category': it['category'], 'label': _sani(it['label'], 24), 'box': _rbox(it.get('box')), 'enabled': it['enabled']}
                for it in (state.get('items') or []) if it['page'] == current_page
            ][:16],
            'page_text_snippets': [
                {'text': _sani(sn.get('text'), 40), 'box': _rbox(sn.get('box'))}
                for sn in (page_meta.get('snippets') or [])[:24]
            ],
        }
        try:
            clean_inst = _sani(instruction, 200)
            user_prompt = f'当前文档状态：{json.dumps(context, ensure_ascii=False)}\n用户指令：{clean_inst}'
            plan = local_llm_runtime.chat_json(NL_SYSTEM_PROMPT, user_prompt, timeout=60)
            by = f"embedded:{st['model']}"
        except Exception as exc:
            plan = parse_nl_rules(instruction, current_page, page_count)
            plan['reply'] = f'（内置小模型暂不可用：{exc}，已由本机规则处理）' + plan['reply']
    if plan is None:
        plan = parse_nl_rules(instruction, current_page, page_count)

    actions = plan.get('actions') or []
    items = state.setdefault('items', [])
    applied = 0

    def resolve_pages(p):
        if p == 'all' or p is None:
            return list(range(1, page_count + 1))
        if isinstance(p, int):
            return [p] if 1 <= p <= page_count else [current_page]
        if isinstance(p, list):
            valid = [int(x) for x in p if isinstance(x, (int, float)) and 1 <= int(x) <= page_count]
            return valid or [current_page]
        return [current_page]

    def _clean_kw(k):
        s = str(k or '').strip().strip('“”"\'「」『』')
        s = re.sub(r'(?:这\s*\d+\s*个?字|这几个字|也要|也|全部|都|统统)?(?:删掉|删除|去掉|脱敏|清除|隐藏)?$', '', s).strip()
        if len(s) > 3:
            s = re.sub(r'(?:这个|该|此)?(?:名称|名字|字样|字眼|文字|一词|词语|区域)$', '', s).strip()
        return s.strip('“”"\'「」『』')

    def _normalize_act(act):
        op = str(act.get('op') or act.get('type') or act.get('action') or '').strip()
        alias = {
            'deleteText': 'add_keyword', 'delete_text': 'add_keyword', 'remove_text': 'add_keyword',
            'redact_text': 'add_keyword', 'keyword': 'add_keyword', 'add_keywords': 'add_keyword',
            'resize': 'expand_region', 'expand': 'expand_region',
            'box': 'add_region', 'region': 'add_region', 'delete_region': 'add_region',
            'undo': 'undo_last',
        }
        return alias.get(op, op)

    rule_plan = parse_nl_rules(instruction, current_page, page_count)
    if not actions and rule_plan.get('actions'):
        actions = rule_plan['actions']

    not_found_kws = []
    matched_kws = []

    def _ensure_page_ocr(target_pages_set):
        if fmt == 'pdf' and state.get('file') and Path(state['file']).is_file():
            check_pages = sorted(target_pages_set) if len(target_pages_set) <= 5 else [current_page]
            need_ocr = [
                p['page'] for p in (state.get('pages') or [])
                if p['page'] in check_pages and not p.get('ocr_lines') and p.get('cjk_chars', 0) < 30
            ]
            if need_ocr:
                ocr_map, _ = local_ocr.ocr_pdf_pages(state['file'], need_ocr)
                for p in state.get('pages') or []:
                    pno = p['page']
                    if pno in ocr_map:
                        p['ocr_lines'] = ocr_map[pno]
                        for ln in ocr_map[pno]:
                            if len(ln['text']) >= 4 and len(p.setdefault('snippets', [])) < 120:
                                p['snippets'].append({'text': ln['text'][:80], 'box': ln['box'], 'src': 'ocr'})

    def _add_exact_keyword_across_pages(kw, target_pages_set, cat_code='keyword', label_prefix='关键词'):
        """在 PDF / Excel / Word 目标页中精确定位子串 kw，返回命中次数。"""
        hits_cnt = 0
        file_str = state.get('file') or ''
        if fmt in ('excel', 'docx') and file_str and Path(file_str).is_file():
            off_items = _locate_office_keyword_items(file_str, fmt, target_pages_set, kw)
            for oit in off_items:
                oit['category'] = cat_code
                oit['category_name'] = CATEGORIES.get(cat_code, label_prefix)
                oit['label'] = f'{label_prefix}：{kw[:24]}'
                items.append(oit)
                hits_cnt += 1
            return hits_cnt

        # PDF：优先打开真实 PDF 计算字符级精确 UV 框（或旋转水印单字框），绝不用整行 sn['box']
        exact_pdf_hits = _locate_exact_pdf_keyword_hits(file_str, target_pages_set, kw)
        if exact_pdf_hits is not None:
            for pno, h in exact_pdf_hits:
                is_rot = h['rotated']
                items.append({
                    'id': uuid.uuid4().hex[:10],
                    'page': pno,
                    'category': cat_code,
                    'category_name': CATEGORIES.get(cat_code, label_prefix),
                    'label': f'{label_prefix}{"（斜水印）" if is_rot else ""}：{kw[:22]}',
                    'detail': h['ctx'],
                    'snippet': kw,
                    'box': h['uv'],
                    **({'sub_boxes': h['sub_uvs']} if is_rot and h.get('sub_uvs') else {}),
                    'enabled': True,
                    'source': 'nl',
                    'kind': 'watermark_text' if is_rot else 'text',
                })
                hits_cnt += 1
        else:
            # 内存单元测试兜底（无磁盘 PDF 文件）
            for p in state.get('pages') or []:
                if p['page'] not in target_pages_set:
                    continue
                for sn in p.get('snippets') or []:
                    if sn.get('src') == 'ocr' or sn.get('rotated'):
                        continue
                    if kw in sn.get('text', ''):
                        sub_uv = _estimate_sub_uv_in_snippet(sn.get('text', ''), sn.get('box'), kw)
                        items.append({
                            'id': uuid.uuid4().hex[:10], 'page': p['page'], 'category': cat_code,
                            'category_name': CATEGORIES.get(cat_code, label_prefix), 'label': f'{label_prefix}：{kw}',
                            'detail': sn['text'], 'snippet': kw, 'box': sub_uv,
                            'enabled': True, 'source': 'nl', 'kind': 'text',
                        })
                        hits_cnt += 1

        # 叠加 OCR 行子串查找（针对 CAD 单线字与扫描页）
        for p in state.get('pages') or []:
            if p['page'] not in target_pages_set:
                continue
            for matched_txt, sbox in local_ocr.find_substring_boxes(p.get('ocr_lines') or [], kw, allow_fuzzy=True):
                items.append({
                    'id': uuid.uuid4().hex[:10], 'page': p['page'], 'category': cat_code,
                    'category_name': CATEGORIES.get(cat_code, label_prefix), 'label': f'{label_prefix}：{kw}',
                    'detail': f'图纸/扫描识别：{matched_txt}', 'snippet': kw, 'box': sbox,
                    'enabled': True, 'source': 'nl', 'kind': 'ocr_text',
                })
                hits_cnt += 1
        return hits_cnt

    def _apply_semantic(sem_kind, target_pages_set):
        nonlocal applied
        _ensure_page_ocr(target_pages_set)
        cat_code, label_prefix, matcher = SEMANTIC_LINE_MATCHERS.get(sem_kind, SEMANTIC_LINE_MATCHERS['org'])
        hits_here = 0
        for it in items:
            if it['page'] in target_pages_set and it['category'] == cat_code and not it.get('enabled'):
                it['enabled'] = True
                hits_here += 1

        # 收集候选匹配词再走精确子串字符定位，彻底避免使用整行 sn['box']
        cand_values = set()
        for p in state.get('pages') or []:
            pno = p['page']
            if pno not in target_pages_set:
                continue
            for sn in p.get('snippets') or []:
                if sn.get('src') == 'ocr':
                    continue
                for m in matcher.finditer(sn.get('text', '')):
                    val = (m.group(1) if m.lastindex else m.group(0)).strip()
                    if sem_kind == 'project':
                        ps = redact_entities.extract_project_place_spans(val)
                        if ps:
                            cand_values.update(x[3] for x in ps)
                    elif val:
                        cand_values.add(val)

            for ln in p.get('ocr_lines') or []:
                m = matcher.search(ln.get('text', ''))
                if m:
                    val = (m.group(1) if m.lastindex else m.group(0)).strip()
                    sboxes = local_ocr.find_substring_boxes([ln], val, allow_fuzzy=True) or [(val, ln['box'])]
                    for _, sbox in sboxes:
                        if not any(it['page'] == pno and abs(it['box'][1] - sbox[1]) < 0.012 and abs(it['box'][0] - sbox[0]) < 0.02 and it.get('enabled') for it in items):
                            items.append({
                                'id': uuid.uuid4().hex[:10], 'page': pno, 'category': cat_code,
                                'category_name': CATEGORIES.get(cat_code, label_prefix), 'label': f'{label_prefix}：{val[:22]}',
                                'detail': f'图纸/扫描识别：{ln["text"][:80]}', 'snippet': val, 'box': sbox,
                                'enabled': True, 'source': 'nl', 'kind': 'ocr_text',
                            })
                            hits_here += 1

        for val in sorted(cand_values, key=len, reverse=True):
            hits_here += _add_exact_keyword_across_pages(val, target_pages_set, cat_code=cat_code, label_prefix=label_prefix)

        if sem_kind == 'org' and hits_here == 0 and fmt == 'pdf':
            p_cur = next((p for p in (state.get('pages') or []) if p['page'] == current_page), None)
            page_stamps = [it['box'] for it in items if it['page'] == current_page and it['category'] == 'red_stamp']
            for sb in page_stamps:
                crossed = [
                    ln for ln in ((p_cur or {}).get('ocr_lines') or [])
                    if ln['box'][1] <= sb[3] + 0.03 and ln['box'][3] >= sb[1] - 0.03
                    and not re.fullmatch(r'[\d\s年月日.\-/]+', ln['text'])
                ]
                if crossed:
                    for ln in crossed:
                        items.append({
                            'id': uuid.uuid4().hex[:10], 'page': current_page, 'category': 'org',
                            'category_name': CATEGORIES['org'], 'label': f'单位名称：{ln["text"][:18]}',
                            'detail': f'公章落款行：{ln["text"][:80]}', 'snippet': ln['text'][:24], 'box': ln['box'],
                            'enabled': True, 'source': 'nl', 'kind': 'ocr_text',
                        })
                        hits_here += 1
                else:
                    band = [round(_clamp01(sb[0] - 0.14), 4), round(_clamp01((sb[1] + sb[3]) * 0.5 - 0.035), 4),
                            round(_clamp01(sb[2] + 0.14), 4), round(_clamp01((sb[1] + sb[3]) * 0.5 + 0.035), 4)]
                    items.append({
                        'id': uuid.uuid4().hex[:10], 'page': current_page, 'category': 'org',
                        'category_name': CATEGORIES['org'], 'label': '公章落款单位区域',
                        'detail': '按公章位置自动定位落款单位行', 'snippet': '公章落款单位区域', 'box': band,
                        'enabled': True, 'source': 'nl', 'kind': 'region',
                    })
                    hits_here += 1

        if hits_here > 0:
            applied += hits_here
            matched_kws.append(f'{label_prefix}（{hits_here} 处）')
        else:
            not_found_kws.append(label_prefix)

    has_spatial_hint = bool(re.search(r'左上|右上|左下|右下|顶部|底部|页眉|页脚|左侧|右侧|左边|右边|上边|下边|中间|图签|[01]\.\d+\s*[,，]', instruction))
    explicit_quoted = [_clean_kw(q) for q in re.findall(r'[“"「『\']([^”"」』\']{1,30})[”"」』\']', instruction) if _clean_kw(q)]
    direct_sem = '' if explicit_quoted else _semantic_kind_of_phrase(instruction)
    if direct_sem:
        is_all = bool(re.search(r'所有页|全部页|每页|全文|整份|整本|全表', instruction))
        p_nums = [int(m) for m in re.findall(r'第\s*(\d+)\s*(?:页|张表)', instruction) if 1 <= int(m) <= page_count]
        t_pages = set(range(1, page_count + 1)) if is_all else set(p_nums or [current_page])
        _apply_semantic(direct_sem, t_pages)
        actions = []
    elif explicit_quoted:
        is_all = bool(re.search(r'所有页|全部页|每页|全文|整份|整本|全表', instruction))
        p_nums = [int(m) for m in re.findall(r'第\s*(\d+)\s*(?:页|张表)', instruction) if 1 <= int(m) <= page_count]
        scope = 'all' if is_all else (p_nums or [current_page])
        actions = [a for a in actions if _normalize_act(a) not in ('add_region', 'add_keyword')]
        actions.insert(0, {'op': 'add_keyword', 'keywords': explicit_quoted, 'pages': scope})

    for act in actions[:10]:
        if not isinstance(act, dict):
            continue
        op = _normalize_act(act)
        if op == 'add_region' and not has_spatial_hint:
            cand_kw = _clean_kw(act.get('label') or '')
            if cand_kw and cand_kw not in ('指令框选区域', '指定区域'):
                op = 'add_keyword'
                act = {'op': 'add_keyword', 'keywords': [cand_kw], 'pages': act.get('page', current_page)}
        if op == 'undo_last':
            idx = next((i for i in range(len(items) - 1, -1, -1) if items[i].get('source') in ('nl', 'manual')), None)
            if idx is not None:
                items.pop(idx)
                applied += 1
        elif op in ('delete_pages', 'restore_pages') and fmt == 'pdf':
            p_list = parse_page_spec(act.get('pages', []), page_count)
            cur_del = set(int(x) for x in (state.get('deleted_pages') or []) if str(x).isdigit())
            if op == 'delete_pages':
                if len(cur_del | set(p_list)) >= page_count:
                    raise ValueError('PDF 至少需保留 1 页，不能删除全部页面')
                before_n = len(cur_del)
                cur_del.update(p_list)
                applied += max(1, len(cur_del) - before_n) if p_list else 0
            else:
                before_n = len(cur_del)
                cur_del.difference_update(p_list)
                applied += max(1, before_n - len(cur_del)) if p_list else 0
            state['deleted_pages'] = sorted(cur_del)
        elif op == 'redact_semantic':
            sem_k = str(act.get('kind') or 'org').strip()
            t_pages = set(resolve_pages(act.get('pages', act.get('page', current_page))))
            _apply_semantic(sem_k, t_pages)
        elif op == 'add_keyword':
            raw_kws = act.get('keywords')
            if isinstance(raw_kws, str):
                raw_kws = [raw_kws]
            elif not isinstance(raw_kws, list):
                raw_kws = []
            for extra_key in ('keyword', 'text', 'value', 'name'):
                if act.get(extra_key):
                    raw_kws.append(act[extra_key])
            kws = [_clean_kw(k) for k in raw_kws if _clean_kw(k)]
            is_all_explicit = bool(re.search(r'所有页|全部页|每页|全文|整份|整本|全表', instruction))
            default_scope = 'all' if is_all_explicit else current_page
            target_pages = set(resolve_pages(act.get('pages', act.get('page', default_scope))))
            _ensure_page_ocr(target_pages)

            for kw in kws:
                sem_kw = _semantic_kind_of_phrase(kw)
                if sem_kw:
                    _apply_semantic(sem_kw, target_pages)
                    continue
                if kw not in state.setdefault('keywords', []):
                    state['keywords'].append(kw)
                kw_hits = _add_exact_keyword_across_pages(kw, target_pages, cat_code='keyword', label_prefix='关键词')
                if kw_hits > 0:
                    applied += kw_hits
                    matched_kws.append(f'“{kw}”（{kw_hits} 处）')
                else:
                    not_found_kws.append(f'“{kw}”')
        elif op == 'add_region' and fmt == 'pdf':
            box = act.get('box')
            if isinstance(box, list) and len(box) == 4:
                u0, v0, u1, v1 = (_clamp01(x) for x in box)
                if u1 > u0 and v1 > v0:
                    label = str(act.get('label') or '指令框选区域')[:30]
                    for pno in resolve_pages(act.get('page', current_page)):
                        items.append({
                            'id': uuid.uuid4().hex[:10], 'page': pno, 'category': 'manual',
                            'category_name': CATEGORIES['manual'], 'label': label,
                            'detail': f'由自然语言指令添加（{instruction[:40]}）', 'snippet': label,
                            'box': [round(u0, 4), round(v0, 4), round(u1, 4), round(v1, 4)],
                            'enabled': True, 'source': 'nl', 'kind': 'region',
                        })
                        applied += 1
        elif op == 'expand_region' and fmt == 'pdf':
            direction = str(act.get('direction') or 'all')
            raw_delta = act.get('delta')
            if raw_delta is None and act.get('percentage') is not None:
                raw_delta = float(act['percentage']) / 100.0
            delta = min(0.35, max(0.01, float(raw_delta or 0.08)))
            target = str(act.get('target') or 'title_block')
            target_pages = set(resolve_pages(act.get('page', current_page)))
            cands = [it for it in items if it['page'] in target_pages and it.get('kind') in ('region', 'ocr_text')]
            if 'title' in target or 'sign' in target or '图签' in target:
                cands = [it for it in cands if it['category'] == 'title_block'] or cands
            elif cands:
                cands = [cands[-1]]
            for it in cands:
                u0, v0, u1, v1 = it['box']
                if direction in ('left', 'all'):
                    u0 = _clamp01(u0 - delta)
                if direction in ('right', 'all'):
                    u1 = _clamp01(u1 + delta)
                if direction in ('up', 'all'):
                    v0 = _clamp01(v0 - delta)
                if direction in ('down', 'all'):
                    v1 = _clamp01(v1 + delta)
                it['box'] = [round(u0, 4), round(v0, 4), round(u1, 4), round(v1, 4)]
                it['enabled'] = True
                applied += 1
        elif op == 'toggle_category':
            cat = str(act.get('category') or '')
            enabled = bool(act.get('enabled', True))
            target_pages = set(resolve_pages(act.get('pages', act.get('page', current_page))))
            for it in items:
                if it['category'] == cat and it['page'] in target_pages:
                    it['enabled'] = enabled
                    applied += 1
            if fmt == 'pdf' and cat == 'red_stamp' and enabled and state.get('file') and Path(state['file']).is_file():
                check_p = sorted(target_pages) if len(target_pages) <= 6 else [current_page]
                extra_stamps = local_ocr.scan_stamps_on_pages(state['file'], check_p, sensitive=True)
                for pno, sboxes in extra_stamps.items():
                    for sb in sboxes:
                        if not any(
                            it['page'] == pno and it['category'] == 'red_stamp' and it.get('enabled')
                            and it['box'][0] <= sb[0] + 0.03 and it['box'][2] >= sb[2] - 0.03
                            and it['box'][1] <= sb[1] + 0.03 and it['box'][3] >= sb[3] - 0.03
                            for it in items
                        ):
                            items.append({
                                'id': uuid.uuid4().hex[:10], 'page': pno, 'category': 'red_stamp',
                                'category_name': CATEGORIES['red_stamp'], 'label': '补检公章/专用章',
                                'detail': f'高灵敏度图像印章补检 ({sb[0]:.0%},{sb[1]:.0%})–({sb[2]:.0%},{sb[3]:.0%})',
                                'snippet': '补检公章', 'box': sb, 'enabled': True, 'source': 'nl', 'kind': 'ocr_text',
                            })
                            applied += 1
        elif op == 'remove_all_images':
            target_pages = set(resolve_pages(act.get('pages', 'all')))
            for it in items:
                if it['category'] == 'image' and it['page'] in target_pages:
                    it['enabled'] = True
                    applied += 1

    state['clusters'] = build_entity_clusters(items)
    base_reply = str(plan.get('reply') or '已更新脱敏项。')
    if matched_kws:
        base_reply = f'已定位并脱敏 {"、".join(matched_kws)}。'
    if not_found_kws:
        hint = '，请放大预览后点“框选补删”直接框选该位置。' if fmt == 'pdf' else '。'
        base_reply = (f'已处理 {"、".join(matched_kws)}；' if matched_kws else '') + \
                     f'未在文档内容中识别到 {"、".join(not_found_kws)}{hint}'
    return base_reply, by, applied


# ---------- 多级文件夹递归批量脱敏与文件名双向联动脱敏 ----------
_FNAME_DRAWING_PREFIX_RE = re.compile(r'\b[A-Z][A-Z0-9]{1,6}-[A-Z0-9]{2,6}-(?:[A-Z]\d{3,4}[-\s]*)?', re.I)


def extract_filename_keywords(stem):
    """从单个文件名（不含扩展名）提取专有站名/地名与机构派生简称，供同批次文件名和正文共享脱敏。"""
    found = set()
    s = str(stem or '')
    for _, _, _, core in redact_entities.extract_project_place_spans(s):
        if len(core) >= 2:
            found.add(core)
    for alias in redact_entities.extract_document_aliases([s]):
        found.add(alias)
    return sorted(found, key=len, reverse=True)


def _quick_peek_document_aliases(file_path):
    """轻量毫秒级预读文档封面/前几页提取机构简称与工程地名专名，使单文件/文件夹规划时文件名即获全文别名联动。"""
    p = Path(file_path)
    ext = p.suffix.lower()
    samples = [p.stem]
    try:
        if ext == '.pdf':
            with pymupdf.open(str(p)) as fdoc:
                for i in range(min(6, len(fdoc))):
                    samples.append(fdoc[i].get_text('text')[:2500])
        elif ext in ('.xlsx', '.xls') and p.stat().st_size <= 25_000_000:
            wb = redact_office._load_excel_workbook(p)
            try:
                samples.extend(wb.sheetnames)
                for ws in wb.worksheets[:3]:
                    for r in range(1, min(15, (ws.max_row or 0) + 1)):
                        for c in range(1, min(10, (ws.max_column or 0) + 1)):
                            v = ws.cell(r, c).value
                            if isinstance(v, str) and not v.startswith('='):
                                samples.append(v[:120])
            finally:
                wb.close()
        elif ext == '.docx' and p.stat().st_size <= 25_000_000:
            import docx as _docx
            doc = _docx.Document(str(p))
            for para in doc.paragraphs[:25]:
                if para.text.strip():
                    samples.append(para.text.strip()[:200])
    except Exception:
        pass
    return redact_entities.extract_document_aliases(samples)


def desensitize_filename(filename, extra_keywords=None):
    """对文档文件名（.pdf / .xlsx / .xls / .docx）进行精准脱敏（文件夹名称原样不动）。"""
    p = Path(filename)
    raw_ext = (p.suffix or '.pdf').lower()
    # 旧版 .xls 脱敏后统一输出无损 .xlsx
    suffix = '.xlsx' if raw_ext == '.xls' else (p.suffix or '.pdf')
    stem = re.sub(r'_已脱敏$', '', p.stem).strip()

    # 1. 先剥离设计院工程图号前缀（如 DEMO-A282S-Z0201-01-变电站护坡挡墙布置图 → 01-变电站护坡挡墙布置图）
    stem = _FNAME_DRAWING_PREFIX_RE.sub('', stem)

    # 2. 使用统一敏感实体擦除器：自动剥离单位全称/简称（如“南方电网公司”）、真实省市区县地名、工程/变电站地名专名（保留 220kV输变电工程 / 35kV变 等通用词！）
    stem, _ = redact_entities.scrub_text_preserving_structure(stem, extra_keywords=extra_keywords)

    # 3. 剥离单列在文件名首尾的省份词（如“云南省...”“广东...”）
    stem = redact_entities.PROVINCE_EXACT_RE.sub('', stem)

    # 4. 移除补充共享词（按长词优先）
    for kw in sorted({str(k).strip() for k in (extra_keywords or []) if str(k).strip()}, key=len, reverse=True):
        if kw:
            stem = stem.replace(kw, '')

    # 5. 清理多余空格（如“220kV 输变电工程”紧凑化为“220kV输变电工程”）、空括号与连接符
    stem = re.sub(r'(\d+(?:\.\d+)?)\s*(kV|千伏)\s+', r'\1\2', stem, flags=re.I)
    stem = re.sub(r'[（(]\s*[）)]', '', stem)
    stem = re.sub(r'[<>:"/\\|?*]', '', stem)
    stem = re.sub(r'\s+', ' ', stem)
    stem = re.sub(r'[-_—·]{2,}', '-', stem)
    stem = stem.strip(' -_—·.，、')

    if not stem:
        stem = '脱敏文档'
    return stem + suffix


def plan_batch_folder(input_dir, output_dir='', extra_keywords=None, desensitize_filenames=True):
    """递归扫描源文件夹下所有子文件夹与支持文档（PDF / Excel / Word），保持子文件夹结构一致，共享实体词并规划脱敏文件名。"""
    src_root = Path(str(input_dir or '').strip().strip('"'))
    if not src_root.is_dir():
        raise ValueError(f'源文件夹不存在：{src_root}')
    src_root = src_root.resolve()

    if str(output_dir or '').strip():
        dst_root = Path(str(output_dir).strip().strip('"')).resolve()
    else:
        dst_root = (src_root.parent / f'{src_root.name}_已脱敏').resolve()

    if dst_root == src_root or src_root in dst_root.parents:
        raise ValueError('输出文件夹不能与源文件夹相同，也不能建在源文件夹内部，请另选新文件夹路径')

    subdirs = sorted(
        str(d.relative_to(src_root))
        for d in src_root.rglob('*')
        if d.is_dir() and dst_root not in (d, *d.parents)
    )
    doc_files = sorted(
        f for f in src_root.rglob('*')
        if f.is_file() and is_supported_file(f) and dst_root not in f.parents
    )
    if not doc_files:
        raise ValueError('所选文件夹及其子文件夹下未找到可脱敏文档（支持 PDF、Excel .xlsx/.xls、Word .docx）')

    extra_list = [str(k).strip() for k in (extra_keywords or []) if str(k).strip()]
    shared_kws = list(dict.fromkeys(extra_list))
    for f in doc_files:
        for kw in extract_filename_keywords(f.stem):
            if kw not in shared_kws:
                shared_kws.append(kw)
    # 若批次文件数适中（<= 40 份），轻量预读封面/首页联动全批别名
    if len(doc_files) <= 40:
        for f in doc_files:
            for kw in _quick_peek_document_aliases(f):
                if kw not in shared_kws:
                    shared_kws.append(kw)

    used_per_folder = {}
    entries = []
    for idx, f in enumerate(doc_files, 1):
        rel_dir = f.parent.relative_to(src_root)
        rel_dir_str = '' if str(rel_dir) == '.' else str(rel_dir)
        clean_name = desensitize_filename(f.name, extra_keywords=shared_kws) if desensitize_filenames else (
            f.with_suffix('.xlsx').name if f.suffix.lower() == '.xls' else f.name
        )
        taken = used_per_folder.setdefault(rel_dir_str.lower(), set())
        if clean_name.lower() in taken:
            base_stem, ext = Path(clean_name).stem, Path(clean_name).suffix
            n = 2
            while f'{base_stem}_{n}{ext}'.lower() in taken:
                n += 1
            clean_name = f'{base_stem}_{n}{ext}'
        taken.add(clean_name.lower())
        target_path = (dst_root / rel_dir / clean_name) if rel_dir_str else (dst_root / clean_name)
        entries.append({
            'index': idx,
            'src': str(f),
            'src_name': f.name,
            'format': file_format_of(f),
            'rel_dir': rel_dir_str,
            'dst_name': clean_name,
            'dst': str(target_path),
            'checked': True,
            'status': 'done' if target_path.is_file() else 'pending',
            'pages': 0,
            'items_count': 0,
            'error': '',
        })

    return {
        'mode': 'folder',
        'input_dir': str(src_root),
        'output_dir': str(dst_root),
        'root_name': src_root.name,
        'out_root_name': dst_root.name,
        'subdirs': subdirs,
        'extra_keywords': extra_list,
        'shared_keywords': shared_kws,
        'desensitize_filenames': bool(desensitize_filenames),
        'files': entries,
        'total': len(entries),
        'done': sum(1 for e in entries if e['status'] == 'done'),
    }


def plan_single_file(file_path, output_dir='', extra_keywords=None, desensitize_filenames=True):
    """将单个文档（PDF / Excel / Word）纳入统一的目录树结构。"""
    src_file = Path(str(file_path or '').strip().strip('"'))
    if not src_file.is_file() or not is_supported_file(src_file):
        raise ValueError(f'请选择有效的 PDF、Excel (.xlsx/.xls) 或 Word (.docx) 文件：{src_file}')
    src_file = src_file.resolve()
    src_root = src_file.parent

    if str(output_dir or '').strip():
        dst_root = Path(str(output_dir).strip().strip('"')).resolve()
    else:
        dst_root = (src_root.parent / f'{src_root.name}_已脱敏').resolve()

    if dst_root == src_root:
        raise ValueError('输出文件夹不能与原文件所在文件夹相同，请另选新文件夹路径')

    extra_list = [str(k).strip() for k in (extra_keywords or []) if str(k).strip()]
    shared_kws = list(dict.fromkeys(extra_list))
    for kw in extract_filename_keywords(src_file.stem):
        if kw not in shared_kws:
            shared_kws.append(kw)
    for kw in _quick_peek_document_aliases(src_file):
        if kw not in shared_kws:
            shared_kws.append(kw)

    clean_name = desensitize_filename(src_file.name, extra_keywords=shared_kws) if desensitize_filenames else (
        src_file.with_suffix('.xlsx').name if src_file.suffix.lower() == '.xls' else src_file.name
    )
    target_path = dst_root / clean_name
    entry = {
        'index': 1,
        'src': str(src_file),
        'src_name': src_file.name,
        'format': file_format_of(src_file),
        'rel_dir': '',
        'dst_name': clean_name,
        'dst': str(target_path),
        'checked': True,
        'status': 'done' if target_path.is_file() else 'pending',
        'pages': 0,
        'items_count': 0,
        'error': '',
    }
    return {
        'mode': 'file',
        'single_file': str(src_file),
        'input_dir': str(src_root),
        'output_dir': str(dst_root),
        'root_name': src_root.name,
        'out_root_name': dst_root.name,
        'subdirs': [],
        'extra_keywords': extra_list,
        'shared_keywords': shared_kws,
        'desensitize_filenames': bool(desensitize_filenames),
        'files': [entry],
        'total': 1,
        'done': 1 if entry['status'] == 'done' else 0,
    }
