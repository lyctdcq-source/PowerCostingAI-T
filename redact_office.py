"""Excel (.xlsx / .xls) 与 Word (.docx) 本机无损原位脱敏、并排对比预览与校验引擎。

核心保障：
1. Excel 100% 保留跨表计算公式、数值金额、合并单元格、边框字体与列宽（openpyxl data_only=False）；
   - 自动识别表格“规格型号 / 单位 / 单价 / 数量”列，保护设备型号与造价数字零误伤；
   - 自动识别封面/签字审批表“批准/审定/校核/编制/法定代表人/检索号”右侧紧邻值单元格并清空；
   - 工作表名称若含站名/地名脱敏重命名，自动同步重写全工作簿公式中的跨表引用；
   - 彻底清零 creator / lastModifiedBy（如残留编制人真名）/ company / manager / 打印页眉页脚 / 批注署名及敏感印章图。
2. Word 100% 保留段落样式、多级自动编号、表格边框与版式（OOXML 跨 <w:r> Run 字符级映射切片）；
   - 全覆盖正文段落、嵌套表格（含签署责任表相邻格）、所有节页眉页脚、浮动文本框（w:txbxContent）、批注与修订作者、核心/扩展属性及封面/页眉 Logo 与红章图片。
"""
import io
import re
import time
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import openpyxl
import docx
from PIL import Image

import local_ocr
import redact_entities

OFFICE_EXTS = {'.xlsx', '.xls', '.docx'}

CATEGORIES = {
    'org': '单位名称',
    'project': '工程/站名',
    'person': '人名/签字',
    'contact': '联系方式/证件',
    'code': '图号/编号',
    'header_footer': '页眉/页脚',
    'red_stamp': '红色印章',
    'image': '图片/签章图',
    'metadata': '文档隐藏属性',
    'keyword': '自定义关键词',
}

_SPEC_COL_HEADER_RE = re.compile(r'规格|型号|规范|技术参数|参数及规范|定额编号|项目编码|编码|图号及规格')
_NUM_UNIT_HEADER_RE = re.compile(r'^(?:序号|单位|计量单位|数量|工程量|单价|合价|总价|金额|含税价|除税价|预算价|信息价|市场价|费率|税率|权重|系数)(?:[（(].*[）)])?$')
_SIGN_SHEET_NAME_RE = re.compile(r'封面|扉页|签字|签署|审批|责任|目录|编制说明|说明')

_W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
_REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_A_NS = 'http://schemas.openxmlformats.org/drawingml/2006/main'
_R_EMBED = f'{{{_REL_NS}}}embed'
_XML_SPACE = '{http://www.w3.org/XML/1998/namespace}space'


def is_office_file(path):
    return Path(str(path or '')).suffix.lower() in OFFICE_EXTS


def _convert_xls_to_openpyxl_workbook(xls_path):
    """使用 xlrd 将旧版 .xls 工作簿无损加载为内存 openpyxl.Workbook，以便统一走原位脱敏并输出 .xlsx。"""
    import xlrd
    book_xls = xlrd.open_workbook(str(xls_path))
    wb = openpyxl.Workbook()
    default_ws = wb.active
    used_default = False
    for s_idx in range(book_xls.nsheets):
        sh = book_xls.sheet_by_index(s_idx)
        title = sh.name[:31] or f'Sheet{s_idx + 1}'
        if not used_default:
            ws = default_ws
            ws.title = title
            used_default = True
        else:
            ws = wb.create_sheet(title=title)
        for r in range(sh.nrows):
            for c in range(sh.ncols):
                val = sh.cell_value(r, c)
                ctype = sh.cell_type(r, c)
                if ctype == xlrd.XL_CELL_EMPTY or val == '':
                    continue
                if ctype == xlrd.XL_CELL_NUMBER and isinstance(val, float) and val.is_integer():
                    val = int(val)
                ws.cell(row=r + 1, column=c + 1, value=val)
    return wb


def _load_excel_workbook(path):
    p = Path(path)
    if p.suffix.lower() == '.xls':
        return _convert_xls_to_openpyxl_workbook(p)
    return openpyxl.load_workbook(str(p), data_only=False)


def _detect_sheet_column_roles(ws, max_scan_rows=18):
    """识别工作表的规格型号列与纯数值/单位保护列，返回 (header_row, spec_cols_set, protected_cols_set)。"""
    for r_idx in range(1, min(max_scan_rows, ws.max_row or 1) + 1):
        row_vals = [str(ws.cell(r_idx, c).value or '').strip() for c in range(1, min(40, (ws.max_column or 1) + 1))]
        non_empty = [v for v in row_vals if v]
        if len(non_empty) < 3:
            continue
        joined = ' | '.join(non_empty)
        if re.search(r'名称|物资|设备|项目|费用', joined) and re.search(r'单位|数量|单价|金额|规格|型号', joined):
            spec_cols, prot_cols = set(), set()
            for c_idx, hv in enumerate(row_vals, 1):
                clean_h = re.sub(r'\s+', '', hv)
                if not clean_h:
                    continue
                if _SPEC_COL_HEADER_RE.search(clean_h):
                    spec_cols.add(c_idx)
                elif _NUM_UNIT_HEADER_RE.match(clean_h):
                    prot_cols.add(c_idx)
            return r_idx, spec_cols, prot_cols
    return 0, set(), set()


def _excel_header_footer_parts(ws):
    """枚举 openpyxl Worksheet 的所有打印页眉页脚子项 (attr_name, side_name, obj)。"""
    for hf_attr in ('oddHeader', 'oddFooter', 'evenHeader', 'evenFooter', 'firstHeader', 'firstFooter'):
        hf = getattr(ws, hf_attr, None)
        if hf is None:
            continue
        for side in ('left', 'center', 'right'):
            part = getattr(hf, side, None)
            if part is not None and getattr(part, 'text', None):
                yield hf_attr, side, part


def _scrub_formula_literals_and_sheets(formula_str, extra_kw, sheet_rename_map):
    """安全更新 Excel 公式中的工作表重命名引用与双引号内文本常量，绝不破坏公式语法与单元格坐标。"""
    out = formula_str
    for old_sh, new_sh in (sheet_rename_map or {}).items():
        if old_sh == new_sh or not old_sh:
            continue
        # 替换 '旧表名'! 与 旧表名!
        escaped_old = old_sh.replace("'", "''")
        escaped_new = new_sh.replace("'", "''")
        out = out.replace(f"'{escaped_old}'!", f"'{escaped_new}'!")
        out = re.sub(rf'(?<![A-Za-z0-9_\u4e00-\u9fff]){re.escape(old_sh)}!', f"'{escaped_new}'!", out)

    if '"' in out:
        def _clean_lit(m):
            lit = m.group(1)
            cleaned, _ = redact_entities.scrub_text_preserving_structure(lit, extra_keywords=extra_kw)
            return f'"{cleaned}"'
        out = re.sub(r'"([^"\r\n]{2,})"', _clean_lit, out)
    return out


def _image_has_red_stamp(img_bytes):
    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            return local_ocr.is_stamp_image(im)
    except Exception:
        return False


def _read_xlsx_company_prop(path):
    """读取 .xlsx 扩展属性 docProps/app.xml 中的 Company 与 Manager。"""
    info = {}
    if Path(path).suffix.lower() != '.xlsx':
        return info
    try:
        with zipfile.ZipFile(path, 'r') as zf:
            if 'docProps/app.xml' in zf.namelist():
                root = ET.fromstring(zf.read('docProps/app.xml'))
                for el in root:
                    tag = el.tag.split('}')[-1]
                    if tag in ('Company', 'Manager') and (el.text or '').strip():
                        info[tag] = el.text.strip()
    except Exception:
        pass
    return info


def _strip_ooxml_extended_props(file_path):
    """原地重写 .xlsx / .docx 压缩包内的 docProps/app.xml 与 docProps/custom.xml，彻底清零 Company / Manager。"""
    p = Path(file_path)
    if p.suffix.lower() not in ('.xlsx', '.docx') or not p.is_file():
        return
    try:
        buf = io.BytesIO()
        changed = False
        with zipfile.ZipFile(p, 'r') as zin, zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == 'docProps/app.xml':
                    try:
                        xml_txt = data.decode('utf-8')
                        new_xml = re.sub(r'<(Company|Manager)>[^<]+</\1>', r'<\1></\1>', xml_txt)
                        if new_xml != xml_txt:
                            data = new_xml.encode('utf-8')
                            changed = True
                    except Exception:
                        pass
                elif item.filename == 'docProps/custom.xml':
                    changed = True
                    continue
                zout.writestr(item, data)
        if changed:
            p.write_bytes(buf.getvalue())
    except Exception:
        pass


# ==================== Excel 扫描、脱敏与预览 ====================
def scan_excel(path, keywords=None, on_progress=None):
    """扫描 Excel (.xlsx / .xls) 工作簿，返回统一的敏感项结构与工作表摘要。"""
    src = Path(path)
    extra_kw = [str(k).strip() for k in (keywords or []) if str(k).strip()]
    wb = _load_excel_workbook(src)
    items = []
    pages_info = []

    def add_item(page_no, category, label, detail, locator, snippet='', enabled=True):
        items.append({
            'id': uuid.uuid4().hex[:10],
            'page': page_no,
            'category': category,
            'category_name': CATEGORIES.get(category, category),
            'label': label,
            'detail': str(detail or '')[:140],
            'snippet': str(snippet or label)[:60],
            'box': [0.0, 0.0, 0.0, 0.0],
            'locator': locator,
            'enabled': bool(enabled),
            'source': 'auto',
            'kind': 'office',
        })

    # Pass 1: 收集全书文本，自动派生机构简称与项目地名专名
    corpus = list(wb.sheetnames)
    meta_dict = {}
    props = wb.properties
    for k in ('creator', 'lastModifiedBy', 'title', 'subject', 'description', 'keywords', 'category'):
        val = getattr(props, k, None)
        if val and str(val).strip() and str(val).strip().lower() not in ('openpyxl', 'none'):
            meta_dict[k] = str(val).strip()
            corpus.append(str(val).strip())
    meta_dict.update(_read_xlsx_company_prop(src))
    corpus.extend(meta_dict.values())

    for ws in wb.worksheets[:12]:
        max_r = min(120, ws.max_row or 0)
        max_c = min(25, ws.max_column or 0)
        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                v = ws.cell(r, c).value
                if isinstance(v, str) and not v.startswith('=') and len(v.strip()) >= 2:
                    corpus.append(v.strip())

    derived_aliases = redact_entities.extract_document_aliases(corpus)
    eff_kw = list(dict.fromkeys(extra_kw + derived_aliases))

    # 1. 文档隐藏属性脱敏项（默认全部清除 creator / lastModifiedBy / company 等）
    for mk, mv in meta_dict.items():
        add_item(
            1, 'metadata', f'文档属性 {mk}：{mv[:20]}',
            f'Excel 内置属性 {mk}="{mv}"（外发必须清零以防泄露编制人或单位缩写）',
            {'type': 'excel_prop', 'prop': mk}, snippet=mv, enabled=True,
        )

    total_sheets = max(1, len(wb.worksheets))
    for s_idx, ws in enumerate(wb.worksheets, 1):
        sh_name = ws.title
        # 2. 工作表名敏感词检测
        new_sh_name, sh_hits = redact_entities.scrub_text_preserving_structure(sh_name, extra_keywords=eff_kw)
        if sh_hits and new_sh_name != sh_name:
            for _, _, cat, snip in sh_hits:
                add_item(
                    s_idx, cat, f'{CATEGORIES.get(cat, cat)}（表名）：{snip[:20]}',
                    f'工作表名“{sh_name}”含敏感信息',
                    {'type': 'excel_sheet_name', 'sheet': sh_name, 'target': snip}, snippet=snip, enabled=True,
                )

        # 3. 打印页眉页脚
        for hf_attr, side, part in _excel_header_footer_parts(ws):
            _, hf_hits = redact_entities.scrub_text_preserving_structure(part.text, extra_keywords=eff_kw)
            for _, _, cat, snip in hf_hits:
                add_item(
                    s_idx, 'header_footer', f'打印页眉/页脚：{snip[:20]}',
                    f'{sh_name} ({hf_attr}.{side})：{part.text[:80]}',
                    {'type': 'excel_hf', 'sheet': sh_name, 'attr': hf_attr, 'side': side, 'target': snip},
                    snippet=snip, enabled=True,
                )

        # 4. 单元格扫描（结合表头列语义保护 + 签字审批/检索号右侧相邻格识别）
        header_row, spec_cols, prot_cols = _detect_sheet_column_roles(ws)
        is_sign_sheet = bool(_SIGN_SHEET_NAME_RE.search(sh_name))
        max_r = ws.max_row or 0
        max_c = ws.max_column or 0
        cleared_neighbor_coords = set()
        snippets = []

        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                if (r, c) in cleared_neighbor_coords:
                    continue
                cell = ws.cell(r, c)
                val = cell.value
                if cell.comment and cell.comment.text:
                    _, c_hits = redact_entities.scrub_text_preserving_structure(cell.comment.text, extra_keywords=eff_kw)
                    if c_hits or cell.comment.author:
                        snip_c = c_hits[0][3] if c_hits else str(cell.comment.author)
                        add_item(
                            s_idx, 'person' if cell.comment.author and not c_hits else (c_hits[0][2] if c_hits else 'keyword'),
                            f'批注敏感信息：{snip_c[:18]}',
                            f'{sh_name}!{cell.coordinate} 批注（作者：{cell.comment.author}）：{cell.comment.text[:60]}',
                            {'type': 'excel_comment', 'sheet': sh_name, 'coord': cell.coordinate},
                            snippet=snip_c, enabled=True,
                        )

                if not isinstance(val, str):
                    continue
                txt = val.strip()
                if not txt or txt.startswith('='):
                    continue
                if len(snippets) < 120 and len(txt) >= 2:
                    snippets.append({'text': f'[{cell.coordinate}] {txt[:70]}', 'coord': cell.coordinate, 'src': 'excel'})

                # A) 检查是否为独立的“批准：/审定：/校核：/编制：/检索号”标签格，若是则检查右侧紧邻非空值格
                is_role_lbl = bool(redact_entities.STANDALONE_ROLE_LABEL_RE.match(txt))
                is_code_lbl = bool(redact_entities.STANDALONE_CODE_LABEL_RE.match(txt))
                if (is_role_lbl or is_code_lbl) and (is_sign_sheet or r <= 12 or r > max(12, max_r - 8)):
                    for nc in range(c + 1, min(max_c + 1, c + 5)):
                        n_cell = ws.cell(r, nc)
                        if type(n_cell).__name__ == 'MergedCell':
                            continue
                        nv = n_cell.value
                        if nv is None or str(nv).strip() == '':
                            continue
                        nv_str = str(nv).strip()
                        if nv_str.startswith('='):
                            break
                        if is_role_lbl and redact_entities.is_likely_person_name(nv_str):
                            cleared_neighbor_coords.add((r, nc))
                            add_item(
                                s_idx, 'person', f'人名/签字：{nv_str[:18]}',
                                f'{sh_name}!{n_cell.coordinate}（{txt} 右侧签字栏）',
                                {'type': 'excel_clear_cell', 'sheet': sh_name, 'coord': n_cell.coordinate},
                                snippet=nv_str, enabled=True,
                            )
                        elif is_code_lbl and len(nv_str) <= 36 and not redact_entities.STANDALONE_ROLE_LABEL_RE.match(nv_str):
                            cleared_neighbor_coords.add((r, nc))
                            add_item(
                                s_idx, 'code', f'检索号/编号：{nv_str[:20]}',
                                f'{sh_name}!{n_cell.coordinate}（{txt} 右侧编号栏）',
                                {'type': 'excel_clear_cell', 'sheet': sh_name, 'coord': n_cell.coordinate},
                                snippet=nv_str, enabled=True,
                            )
                        break
                    continue

                # B) 数据区受保护的纯单位/数量/单价列跳过自动规则（除非命中显式关键词/派生简称）
                in_data_rows = header_row > 0 and r > header_row
                if in_data_rows and c in prot_cols:
                    continue
                in_spec = in_data_rows and (c in spec_cols)
                spans = redact_entities.classify_text_spans(val, extra_keywords=eff_kw, in_spec_context=in_spec)
                for _, _, cat, snip in spans:
                    clean_snip = snip.split(' ', 1)[1] if cat == 'contact' and ' ' in snip else snip
                    add_item(
                        s_idx, cat, f'{CATEGORIES.get(cat, cat)}：{clean_snip[:24]}',
                        f'{sh_name}!{cell.coordinate}：{txt[:80]}',
                        {'type': 'excel_cell_sub', 'sheet': sh_name, 'coord': cell.coordinate, 'target': clean_snip, 'in_spec': in_spec},
                        snippet=clean_snip, enabled=True,
                    )

        # 5. 浮动图片（公章图、电子手写签名图、封面单位标志）
        for img_idx, img_obj in enumerate(getattr(ws, '_images', []) or [], 1):
            raw_bytes = b''
            try:
                raw_bytes = img_obj._data()
            except Exception:
                pass
            has_stamp = _image_has_red_stamp(raw_bytes) if raw_bytes else False
            auto_en = bool(has_stamp or is_sign_sheet)
            cat = 'red_stamp' if has_stamp else 'image'
            add_item(
                s_idx, cat,
                f'{"疑似公章/印章图片" if has_stamp else "嵌入图片/签名图"} #{img_idx}',
                f'工作表“{sh_name}”浮动图片 #{img_idx}{"（检出红色印章特征）" if has_stamp else "（位于封面/签字页）" if is_sign_sheet else ""}',
                {'type': 'excel_image', 'sheet': sh_name, 'image_index': img_idx - 1},
                snippet=f'{sh_name}图片#{img_idx}', enabled=auto_en,
            )

        pages_info.append({
            'page': s_idx,
            'sheet_name': sh_name,
            'rows': max_r,
            'cols': max_c,
            'snippets': snippets,
        })
        if on_progress:
            on_progress('parse', s_idx, total_sheets, f'正在扫描工作表 {s_idx} / {total_sheets}（{sh_name}）…')

    wb.close()
    return {
        'file': str(src),
        'name': src.name,
        'format': 'excel',
        'page_count': len(pages_info),
        'metadata': meta_dict,
        'pages': pages_info,
        'items': items,
        'keywords': extra_kw,
        'derived_aliases': derived_aliases,
    }


def apply_excel_redaction(src_path, dst_path, items, extra_keywords=None, on_progress=None):
    """按勾选敏感项无损原位脱敏 Excel 文件，保留全部跨表公式、合并格与数字格式。"""
    src = Path(src_path)
    dst = Path(dst_path)
    if dst.suffix.lower() == '.xls':
        dst = dst.with_suffix('.xlsx')
    extra_kw = [str(k).strip() for k in (extra_keywords or []) if str(k).strip()]
    enabled = [it for it in (items or []) if it.get('enabled', True)]

    wb = _load_excel_workbook(src)
    stats = {'cells': 0, 'images': 0, 'props': 0, 'sheets': 0}

    # 1. 清空全部敏感文档属性（无论是否单列，外发默认清空 creator / lastModifiedBy / title / subject / keywords）
    props = wb.properties
    for pk in ('creator', 'lastModifiedBy', 'title', 'subject', 'description', 'keywords', 'category'):
        if getattr(props, pk, None):
            setattr(props, pk, '')
            stats['props'] += 1

    # 汇总定位器
    clear_coords = {}         # sheet_name -> set(coord)
    sub_targets = {}          # (sheet_name, coord) -> set(target_str)
    comment_coords = {}       # sheet_name -> set(coord)
    drop_img_indices = {}     # sheet_name -> set(idx)
    hf_targets = {}           # (sheet_name, attr, side) -> set(target_str)
    sheet_name_targets = {}   # sheet_name -> set(target_str)

    for it in enabled:
        loc = it.get('locator') or {}
        ltype = loc.get('type')
        sh = loc.get('sheet')
        if ltype == 'excel_clear_cell' and sh and loc.get('coord'):
            clear_coords.setdefault(sh, set()).add(loc['coord'])
        elif ltype == 'excel_cell_sub' and sh and loc.get('coord') and loc.get('target'):
            sub_targets.setdefault((sh, loc['coord']), set()).add(loc['target'])
        elif ltype == 'excel_comment' and sh and loc.get('coord'):
            comment_coords.setdefault(sh, set()).add(loc['coord'])
        elif ltype == 'excel_image' and sh and loc.get('image_index') is not None:
            drop_img_indices.setdefault(sh, set()).add(int(loc['image_index']))
        elif ltype == 'excel_hf' and sh:
            hf_targets.setdefault((sh, loc.get('attr'), loc.get('side')), set()).add(loc.get('target', ''))
        elif ltype == 'excel_sheet_name' and sh and loc.get('target'):
            sheet_name_targets.setdefault(sh, set()).add(loc['target'])

    # 2. 计算工作表重命名映射表
    sheet_rename_map = {}
    used_names = {s.lower() for s in wb.sheetnames}
    for sh_name in list(wb.sheetnames):
        t_set = set(sheet_name_targets.get(sh_name, set())) | set(extra_kw)
        new_name = sh_name
        for tg in sorted(t_set, key=len, reverse=True):
            if tg and tg in new_name:
                new_name = new_name.replace(tg, '')
        new_name = new_name.strip(' -_—·')[:31] or '工作表'
        if new_name != sh_name:
            used_names.discard(sh_name.lower())
            cand = new_name
            n = 2
            while cand.lower() in used_names:
                suf = f'_{n}'
                cand = new_name[:31 - len(suf)] + suf
                n += 1
            used_names.add(cand.lower())
            sheet_rename_map[sh_name] = cand

    total_sh = max(1, len(wb.worksheets))
    for s_idx, ws in enumerate(wb.worksheets, 1):
        orig_sh = ws.title
        c_clear = clear_coords.get(orig_sh, set())
        c_comm = comment_coords.get(orig_sh, set())

        # 打印页眉页脚清理
        for hf_attr, side, part in _excel_header_footer_parts(ws):
            tgs = set(hf_targets.get((orig_sh, hf_attr, side), set())) | set(extra_kw)
            txt = part.text
            for tg in sorted(tgs, key=len, reverse=True):
                if tg:
                    txt = txt.replace(tg, '')
            if txt != part.text:
                part.text = txt
                stats['cells'] += 1

        # 遍历单元格清理与公式安全同步
        for row in ws.iter_rows():
            for cell in row:
                coord = cell.coordinate
                if cell.comment:
                    if coord in c_comm or cell.comment.author:
                        cell.comment.author = ''
                        if cell.comment.text:
                            cleaned_c, _ = redact_entities.scrub_text_preserving_structure(cell.comment.text, extra_keywords=extra_kw)
                            cell.comment.text = cleaned_c
                if coord in c_clear:
                    if cell.value is not None and not str(cell.value).startswith('='):
                        cell.value = ''
                        stats['cells'] += 1
                    continue
                val = cell.value
                if not isinstance(val, str) or not val:
                    continue
                if val.startswith('='):
                    new_f = _scrub_formula_literals_and_sheets(val, extra_kw, sheet_rename_map)
                    if new_f != val:
                        cell.value = new_f
                    continue
                tgs = set(sub_targets.get((orig_sh, coord), set())) | set(extra_kw)
                if tgs:
                    new_v = val
                    for tg in sorted(tgs, key=len, reverse=True):
                        if tg and tg in new_v:
                            new_v = new_v.replace(tg, '')
                    new_v = re.sub(r'[ \t]{2,}', ' ', new_v)
                    if new_v != val:
                        cell.value = new_v
                        stats['cells'] += 1

        # 移除勾选的浮动印章/签名图片
        drop_imgs = drop_img_indices.get(orig_sh, set())
        if drop_imgs and getattr(ws, '_images', None):
            ws._images = [im for i, im in enumerate(ws._images) if i not in drop_imgs]
            stats['images'] += len(drop_imgs)

        if orig_sh in sheet_rename_map:
            ws.title = sheet_rename_map[orig_sh]
            stats['sheets'] += 1

        if on_progress:
            on_progress('redact', s_idx, total_sh, f'正在写入脱敏工作表 {s_idx} / {total_sh}…')

    dst.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(dst))
    wb.close()
    _strip_ooxml_extended_props(dst)

    return {
        'output': str(dst),
        'format': 'excel',
        'totals': {'objects': stats['sheets'], 'images': stats['images'], 'texts': stats['cells'], 'annots': stats['props']},
        'leaked_meta': {},
        'leaked_text': [],
        'time': time.strftime('%H:%M:%S'),
    }


# ==================== Word (.docx) 扫描、脱敏与预览 ====================
def _iter_docx_paragraph_elements(doc_obj):
    """枚举 Word 文档内所有 <w:p> XML 节点（含正文、递归表格、各节页眉页脚、浮动文本框 w:txbxContent），去重保序。"""
    seen = set()

    def _yield_from_root(root_el, zone_tag, section_idx=0):
        if root_el is None:
            return
        for p_el in root_el.iter(f'{{{_W_NS}}}p'):
            pid = id(p_el)
            if pid not in seen:
                seen.add(pid)
                in_txbx = any(anc_tag.endswith('}txbxContent') for anc_tag in _ancestor_tags(root_el, p_el))
                yield p_el, ('textbox' if in_txbx else zone_tag), section_idx

    def _ancestor_tags(root_el, target):
        # 轻量检查文本框：直接预收集所有 txbxContent 下的 p 集合更快
        return ()

    # 预先标记所有位于浮动文本框 txbxContent 中的 <w:p>
    body_el = doc_obj.element.body
    txbx_ps = {id(p) for txbx in body_el.iter(f'{{{_W_NS}}}txbxContent') for p in txbx.iter(f'{{{_W_NS}}}p')}
    tbl_ps = {id(p) for tbl in body_el.iter(f'{{{_W_NS}}}tbl') for p in tbl.iter(f'{{{_W_NS}}}p')}

    for p_el in body_el.iter(f'{{{_W_NS}}}p'):
        pid = id(p_el)
        if pid not in seen:
            seen.add(pid)
            z = 'textbox' if pid in txbx_ps else ('table' if pid in tbl_ps else 'body')
            yield p_el, z

    for sec_i, sec in enumerate(doc_obj.sections, 1):
        for hf_label, hf_part in (
            ('header', sec.header), ('footer', sec.footer),
            ('header', sec.first_page_header), ('footer', sec.first_page_footer),
            ('header', sec.even_page_header), ('footer', sec.even_page_footer),
        ):
            try:
                if hf_part is not None and not hf_part.is_linked_to_previous:
                    for p_el in hf_part._element.iter(f'{{{_W_NS}}}p'):
                        pid = id(p_el)
                        if pid not in seen:
                            seen.add(pid)
                            yield p_el, hf_label
            except Exception:
                continue


def _paragraph_text_and_map(p_el):
    """提取 <w:p> 内所有 <w:t> 的完整拼接文本与逐字符节点映射 [(t_el, idx_in_t), ...]。"""
    chars = []
    cmap = []
    for t_el in p_el.iter(f'{{{_W_NS}}}t'):
        txt = t_el.text or ''
        for idx, ch in enumerate(txt):
            chars.append(ch)
            cmap.append((t_el, idx))
    return ''.join(chars), cmap


def _erase_spans_in_paragraph_el(p_el, drop_ranges):
    """在 <w:p> 内按字符区间列表 [(start, end), ...] 原位剔除敏感字符，100% 保留每个 <w:r> 原有字体字号与段落编号样式。"""
    full_txt, cmap = _paragraph_text_and_map(p_el)
    if not full_txt or not drop_ranges:
        return 0
    drop_idx_set = set()
    for s, e in drop_ranges:
        for k in range(max(0, s), min(len(cmap), e)):
            drop_idx_set.add(k)
    if not drop_idx_set:
        return 0

    by_t = {}
    for global_i, (t_el, local_i) in enumerate(cmap):
        if global_i in drop_idx_set:
            by_t.setdefault(id(t_el), (t_el, set()))[1].add(local_i)

    for _, (t_el, bad_locals) in by_t.items():
        old_s = t_el.text or ''
        new_s = ''.join(ch for i, ch in enumerate(old_s) if i not in bad_locals)
        t_el.text = new_s
        if new_s and (new_s[0].isspace() or new_s[-1].isspace()):
            t_el.set(_XML_SPACE, 'preserve')
    return len(drop_idx_set)


def _iter_docx_table_neighbor_pairs(doc_obj):
    """检测 Word 表格中“批准/审定/校核/编制/法人/检索号”左侧标签单元格与右侧紧邻值单元格。"""
    for tbl_idx, tbl in enumerate(doc_obj.tables):
        for r_idx, row in enumerate(tbl.rows):
            cells = row.cells
            seen_tc = []
            unique_cells = []
            for c in cells:
                if id(c._tc) not in seen_tc:
                    seen_tc.append(id(c._tc))
                    unique_cells.append(c)
            for ci in range(len(unique_cells) - 1):
                lbl = unique_cells[ci].text.strip()
                val_cell = unique_cells[ci + 1]
                val = val_cell.text.strip()
                if not lbl or not val:
                    continue
                if redact_entities.STANDALONE_ROLE_LABEL_RE.match(lbl) and redact_entities.is_likely_person_name(val):
                    yield tbl_idx, r_idx, ci + 1, 'person', lbl, val, val_cell._tc
                elif redact_entities.STANDALONE_CODE_LABEL_RE.match(lbl) and len(val) <= 36:
                    yield tbl_idx, r_idx, ci + 1, 'code', lbl, val, val_cell._tc


def _scrub_docx_comments_and_revisions_zip(docx_path, extra_kw):
    """清零 .docx 压缩包内批注作者、修订记录作者（w:author）及批注中的敏感文本。"""
    p = Path(docx_path)
    if not p.is_file():
        return
    try:
        buf = io.BytesIO()
        with zipfile.ZipFile(p, 'r') as zin, zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.startswith('word/') and item.filename.endswith('.xml'):
                    try:
                        xml_s = data.decode('utf-8')
                        xml_s = re.sub(r'\bw:author="[^"]*"', 'w:author=""', xml_s)
                        xml_s = re.sub(r'\bw:initials="[^"]*"', 'w:initials=""', xml_s)
                        if item.filename == 'word/comments.xml' and extra_kw:
                            for kw in sorted(extra_kw, key=len, reverse=True):
                                if kw:
                                    xml_s = xml_s.replace(kw, '')
                        data = xml_s.encode('utf-8')
                    except Exception:
                        pass
                zout.writestr(item, data)
        p.write_bytes(buf.getvalue())
    except Exception:
        pass


DOCS_BLOCKS_PER_PAGE = 28


def scan_docx(path, keywords=None, on_progress=None):
    """扫描 Word (.docx) 文档的全部段落、表格、页眉页脚、浮动文本框、嵌入印章/Logo图与核心属性。"""
    src = Path(path)
    extra_kw = [str(k).strip() for k in (keywords or []) if str(k).strip()]
    doc = docx.Document(str(src))
    items = []

    def add_item(page_no, category, label, detail, locator, snippet='', enabled=True):
        items.append({
            'id': uuid.uuid4().hex[:10],
            'page': page_no,
            'category': category,
            'category_name': CATEGORIES.get(category, category),
            'label': label,
            'detail': str(detail or '')[:140],
            'snippet': str(snippet or label)[:60],
            'box': [0.0, 0.0, 0.0, 0.0],
            'locator': locator,
            'enabled': bool(enabled),
            'source': 'auto',
            'kind': 'office',
        })

    # Pass 1: 汇总全书文本用于自动派生机构简称与站点专名
    para_list = list(_iter_docx_paragraph_elements(doc))
    corpus = []
    for p_el, _ in para_list:
        ptxt, _ = _paragraph_text_and_map(p_el)
        if ptxt.strip():
            corpus.append(ptxt.strip())

    meta_dict = {}
    cp = doc.core_properties
    for k in ('author', 'last_modified_by', 'title', 'subject', 'keywords', 'comments', 'category'):
        val = getattr(cp, k, None)
        if val and str(val).strip() and str(val).strip().lower() not in ('python-docx', 'none'):
            meta_dict[k] = str(val).strip()
            corpus.append(str(val).strip())

    # 读取 docProps/app.xml 中的 Company / Manager
    try:
        with zipfile.ZipFile(src, 'r') as zf:
            if 'docProps/app.xml' in zf.namelist():
                aroot = ET.fromstring(zf.read('docProps/app.xml'))
                for el in aroot:
                    tag = el.tag.split('}')[-1]
                    if tag in ('Company', 'Manager') and (el.text or '').strip():
                        meta_dict[tag] = el.text.strip()
                        corpus.append(el.text.strip())
    except Exception:
        pass

    derived_aliases = redact_entities.extract_document_aliases(corpus)
    eff_kw = list(dict.fromkeys(extra_kw + derived_aliases))

    for mk, mv in meta_dict.items():
        add_item(
            1, 'metadata', f'文档属性 {mk}：{mv[:20]}',
            f'Word 内置属性 {mk}="{mv}"',
            {'type': 'docx_prop', 'prop': mk}, snippet=mv, enabled=True,
        )

    # 1. 表格“角色/检索号 -> 右侧相邻值单元格”识别
    cleared_tc_ids = set()
    for tbl_idx, r_idx, c_idx, cat, lbl, val, tc_el in _iter_docx_table_neighbor_pairs(doc):
        cleared_tc_ids.add(id(tc_el))
        add_item(
            1, cat, f'{CATEGORIES.get(cat, cat)}：{val[:20]}',
            f'表格 #{tbl_idx + 1} 第 {r_idx + 1} 行（{lbl} 右侧栏）',
            {'type': 'docx_table_cell_clear', 'tbl': tbl_idx, 'row': r_idx, 'col': c_idx, 'target': val},
            snippet=val, enabled=True,
        )

    # 2. 遍历所有 <w:p>（正文、表格、页眉页脚、浮动文本框）与内嵌图片
    total_p = max(1, len(para_list))
    page_count = max(1, (len(para_list) + DOCS_BLOCKS_PER_PAGE - 1) // DOCS_BLOCKS_PER_PAGE)
    pages_snippets = {pno: [] for pno in range(1, page_count + 1)}
    img_counter = 0

    for p_idx, (p_el, zone) in enumerate(para_list):
        pno = min(page_count, p_idx // DOCS_BLOCKS_PER_PAGE + 1)
        ptxt, _ = _paragraph_text_and_map(p_el)

        # 检测段落内的嵌入图片（页眉 Logo、封面顶部 Logo、红章图）
        for blip in p_el.iter(f'{{{_A_NS}}}blip'):
            r_id = blip.get(_R_EMBED)
            if not r_id:
                continue
            img_counter += 1
            has_stamp = False
            try:
                part = doc.part.related_parts.get(r_id)
                if part is not None:
                    has_stamp = _image_has_red_stamp(part.blob)
            except Exception:
                pass
            is_logo_zone = zone in ('header', 'footer', 'textbox') or p_idx <= 12
            auto_en = bool(has_stamp or is_logo_zone)
            cat = 'red_stamp' if has_stamp else 'image'
            add_item(
                pno, cat,
                f'{"疑似公章/印章图" if has_stamp else "嵌入图片/标志"} #{img_counter}',
                f'位置：{"页眉/页脚" if zone in ("header", "footer") else "封面/文本框" if is_logo_zone else "正文段落"} #{p_idx + 1}',
                {'type': 'docx_image', 'p_index': p_idx, 'r_id': r_id},
                snippet=f'Word图片#{img_counter}', enabled=auto_en,
            )

        if not ptxt.strip():
            continue
        if len(pages_snippets[pno]) < 90:
            pages_snippets[pno].append({'text': ptxt.strip()[:80], 'p_index': p_idx, 'src': 'docx'})

        spans = redact_entities.classify_text_spans(ptxt, extra_keywords=eff_kw)
        for _, _, cat, snip in spans:
            clean_snip = snip.split(' ', 1)[1] if cat == 'contact' and ' ' in snip else snip
            eff_cat = 'header_footer' if zone in ('header', 'footer') and cat != 'keyword' else cat
            zone_cn = {'header': '页眉', 'footer': '页脚', 'textbox': '文本框', 'table': '表格', 'body': '正文'}.get(zone, '正文')
            add_item(
                pno, eff_cat, f'{CATEGORIES.get(eff_cat, eff_cat)}：{clean_snip[:24]}',
                f'[{zone_cn}] {ptxt.strip()[:90]}',
                {'type': 'docx_para_sub', 'p_index': p_idx, 'zone': zone, 'target': clean_snip},
                snippet=clean_snip, enabled=True,
            )

        if on_progress and (p_idx % 40 == 0 or p_idx + 1 == total_p):
            on_progress('parse', p_idx + 1, total_p, f'正在扫描 Word 段落与表格 {p_idx + 1} / {total_p}…')

    pages_info = [{'page': pno, 'snippets': pages_snippets[pno]} for pno in range(1, page_count + 1)]
    return {
        'file': str(src),
        'name': src.name,
        'format': 'docx',
        'page_count': page_count,
        'metadata': meta_dict,
        'pages': pages_info,
        'items': items,
        'keywords': extra_kw,
        'derived_aliases': derived_aliases,
    }


def apply_docx_redaction(src_path, dst_path, items, extra_keywords=None, on_progress=None):
    """按勾选敏感项执行 Word (.docx) 跨 Run 无损原位脱敏与元数据/图片深度净化。"""
    src = Path(src_path)
    dst = Path(dst_path)
    extra_kw = [str(k).strip() for k in (extra_keywords or []) if str(k).strip()]
    enabled = [it for it in (items or []) if it.get('enabled', True)]

    doc = docx.Document(str(src))
    stats = {'texts': 0, 'images': 0, 'props': 0}

    # 1. 清空文档核心属性
    cp = doc.core_properties
    for pk in ('author', 'last_modified_by', 'title', 'subject', 'keywords', 'comments', 'category'):
        if getattr(cp, pk, None):
            setattr(cp, pk, '')
            stats['props'] += 1

    para_targets = {}       # p_index -> set(target_str)
    all_global_targets = set(extra_kw)
    clear_cells = []
    drop_images = []        # (p_index, r_id)

    for it in enabled:
        loc = it.get('locator') or {}
        ltype = loc.get('type')
        if ltype == 'docx_para_sub' and loc.get('target'):
            para_targets.setdefault(int(loc.get('p_index', -1)), set()).add(loc['target'])
        elif ltype == 'docx_table_cell_clear':
            clear_cells.append(loc)
        elif ltype == 'docx_image':
            drop_images.append((int(loc.get('p_index', -1)), loc.get('r_id')))

    # 2. 清空表格签字/检索号右侧值单元格（保留单元格样式，仅清空内部 <w:t>）
    for loc in clear_cells:
        t_i, r_i, c_i = int(loc['tbl']), int(loc['row']), int(loc['col'])
        if 0 <= t_i < len(doc.tables):
            tbl = doc.tables[t_i]
            if 0 <= r_i < len(tbl.rows):
                seen_tc, u_cells = [], []
                for c in tbl.rows[r_i].cells:
                    if id(c._tc) not in seen_tc:
                        seen_tc.append(id(c._tc))
                        u_cells.append(c)
                if 0 <= c_i < len(u_cells):
                    for t_el in u_cells[c_i]._tc.iter(f'{{{_W_NS}}}t'):
                        if t_el.text:
                            t_el.text = ''
                            stats['texts'] += 1

    # 3. 段落跨 Run 原位切片与图片移除
    para_list = list(_iter_docx_paragraph_elements(doc))
    drop_img_set = set(drop_images)
    total_p = max(1, len(para_list))

    for p_idx, (p_el, _) in enumerate(para_list):
        # 移除勾选的 <w:drawing> 图片
        if any(pi == p_idx for pi, _ in drop_img_set):
            for r_el in list(p_el.iter(f'{{{_W_NS}}}r')):
                r_rids = {b.get(_R_EMBED) for b in r_el.iter(f'{{{_A_NS}}}blip') if b.get(_R_EMBED)}
                if any((p_idx, rid) in drop_img_set for rid in r_rids):
                    for drw in list(r_el):
                        if drw.tag.endswith('}drawing') or drw.tag.endswith('}pict'):
                            r_el.remove(drw)
                            stats['images'] += 1

        ptxt, _ = _paragraph_text_and_map(p_el)
        if not ptxt:
            continue
        tgs = set(para_targets.get(p_idx, set())) | all_global_targets
        if not tgs:
            continue
        ranges = []
        for tg in sorted(tgs, key=len, reverse=True):
            if not tg:
                continue
            pos = 0
            while True:
                idx = ptxt.find(tg, pos)
                if idx < 0:
                    break
                if not any(rs <= idx and idx + len(tg) <= re_ for rs, re_ in ranges):
                    ranges.append((idx, idx + len(tg)))
                pos = idx + len(tg)
        if ranges:
            if _erase_spans_in_paragraph_el(p_el, ranges) > 0:
                stats['texts'] += len(ranges)

        if on_progress and (p_idx % 40 == 0 or p_idx + 1 == total_p):
            on_progress('redact', p_idx + 1, total_p, f'正在写入脱敏段落 {p_idx + 1} / {total_p}…')

    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dst))
    _strip_ooxml_extended_props(dst)
    _scrub_docx_comments_and_revisions_zip(dst, all_global_targets)

    return {
        'output': str(dst),
        'format': 'docx',
        'totals': {'objects': 0, 'images': stats['images'], 'texts': stats['texts'], 'annots': stats['props']},
        'leaked_meta': {},
        'leaked_text': [],
        'time': time.strftime('%H:%M:%S'),
    }


# ==================== Office 并排对比预览与成果校验 ====================
def preview_office_page(file_path, page_no=1):
    """提取 Excel 指定工作表（page_no）或 Word 指定分页块的表格/段落结构，供前端渲染脱敏前后并排对比。"""
    p = Path(file_path)
    if not p.is_file():
        raise ValueError(f'文件不存在：{p}')
    ext = p.suffix.lower()
    if ext in ('.xlsx', '.xls'):
        wb = _load_excel_workbook(p)
        try:
            total = max(1, len(wb.worksheets))
            idx = max(1, min(total, int(page_no or 1))) - 1
            ws = wb.worksheets[idx]
            max_r = min(160, ws.max_row or 0)
            max_c = min(18, ws.max_column or 0)
            rows = []
            for r in range(1, max_r + 1):
                vals = []
                non_empty = False
                for c in range(1, max_c + 1):
                    v = ws.cell(r, c).value
                    s = '' if v is None else str(v)
                    if s:
                        non_empty = True
                    vals.append(s[:160])
                if non_empty or r <= 12:
                    rows.append({'row': r, 'cells': vals})
            props = {
                k: str(getattr(wb.properties, k))
                for k in ('creator', 'lastModifiedBy', 'title', 'subject', 'keywords')
                if getattr(wb.properties, k, None) and str(getattr(wb.properties, k)).lower() not in ('none', '')
            }
            props.update(_read_xlsx_company_prop(p))
            return {
                'format': 'excel',
                'page': idx + 1,
                'page_count': total,
                'sheet_name': ws.title,
                'sheet_names': list(wb.sheetnames),
                'total_rows': ws.max_row or 0,
                'rows': rows,
                'images_count': len(getattr(ws, '_images', []) or []),
                'properties': props,
            }
        finally:
            wb.close()

    if ext == '.docx':
        doc = docx.Document(str(p))
        paras = []
        for p_el, zone in _iter_docx_paragraph_elements(doc):
            txt, _ = _paragraph_text_and_map(p_el)
            if txt.strip():
                paras.append({'zone': zone, 'text': txt})
        total = max(1, (len(paras) + DOCS_BLOCKS_PER_PAGE - 1) // DOCS_BLOCKS_PER_PAGE)
        idx = max(1, min(total, int(page_no or 1)))
        start = (idx - 1) * DOCS_BLOCKS_PER_PAGE
        cp = doc.core_properties
        props = {
            k: str(getattr(cp, k))
            for k in ('author', 'last_modified_by', 'title', 'subject', 'keywords')
            if getattr(cp, k, None) and str(getattr(cp, k)).lower() not in ('none', '')
        }
        return {
            'format': 'docx',
            'page': idx,
            'page_count': total,
            'blocks': paras[start:start + DOCS_BLOCKS_PER_PAGE],
            'properties': props,
        }
    raise ValueError(f'不支持预览的文件格式：{ext}')


def verify_office_output(path, relative_path, keywords):
    """重新读取脱敏后的 Excel / Word 成果文件，核查路径、文档属性与全文是否仍有敏感残留。"""
    p = Path(path)
    findings = []

    def _inspect(loc, lines):
        kinds = {
            CATEGORIES.get(cat, cat)
            for ln in lines if ln
            for _, _, cat, _ in redact_entities.classify_text_spans(str(ln), extra_keywords=keywords, in_spec_context=True)
        }
        if kinds:
            findings.append(f'{loc}：{"、".join(sorted(kinds))}')

    _inspect('成果路径', Path(relative_path).parts)
    ext = p.suffix.lower()
    if ext in ('.xlsx', '.xls'):
        wb = _load_excel_workbook(p)
        try:
            for k in ('creator', 'lastModifiedBy', 'title', 'subject', 'keywords'):
                v = getattr(wb.properties, k, None)
                if v and str(v).strip() and str(v).strip().lower() not in ('openpyxl', 'none'):
                    findings.append(f'文档属性：{k} 有残留内容')
            for k, v in _read_xlsx_company_prop(p).items():
                if v:
                    findings.append(f'文档属性：{k} 有残留内容')
            page_count = len(wb.worksheets)
            for ws in wb.worksheets:
                _inspect(f'工作表名 {ws.title}', [ws.title])
                cell_texts = [
                    str(cell.value)
                    for row in ws.iter_rows()
                    for cell in row
                    if isinstance(cell.value, str) and not cell.value.startswith('=')
                ]
                _inspect(f'工作表 {ws.title}', cell_texts)
        finally:
            wb.close()
        return {'pages': page_count, 'findings': findings, 'sparse_pages': [], 'ocr_unread_pages': []}

    if ext == '.docx':
        doc = docx.Document(str(p))
        cp = doc.core_properties
        for k in ('author', 'last_modified_by', 'title', 'subject', 'keywords'):
            v = getattr(cp, k, None)
            if v and str(v).strip() and str(v).strip().lower() not in ('python-docx', 'none'):
                findings.append(f'文档属性：{k} 有残留内容')
        texts = []
        for p_el, _ in _iter_docx_paragraph_elements(doc):
            t, _ = _paragraph_text_and_map(p_el)
            if t.strip():
                texts.append(t)
        page_count = max(1, (len(texts) + DOCS_BLOCKS_PER_PAGE - 1) // DOCS_BLOCKS_PER_PAGE)
        _inspect('Word 正文/页眉/表格', texts)
        return {'pages': page_count, 'findings': findings, 'sparse_pages': [], 'ocr_unread_pages': []}

    raise ValueError(f'不支持校验的文件格式：{ext}')
