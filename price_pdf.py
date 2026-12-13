"""云南省工程建设材料与设备价格信息（电子价格凭据 PDF）导入：按页面坐标解析，输出与 Excel 信息价导入相同的结构。

这份 PDF 每条物资占两行价格：“市场参考价”在上、“除税信息价”在下，16 个州市各一列，末列为发布时间；
产品名称和规格型号常折成两行。页面带斜向水印，文本流里价格行会排到名称行前面，按行读会把相邻条目的价格
配错（实测“LGJ-150/25”按文本流读成了上一条 LGJ-150/20 的 18,210，按坐标是 17,890），所以必须按坐标对齐。

价格类型直接取“除税信息价”作为比价价格：市场参考价与除税价之比不是固定的 1.13（1.086～1.106 都有），
不能用税率从市场参考价反推。工程涉及全省时，参考价取 16 州市除税信息价的中位数，并保留最低、最高价与各州市明细。
解析在本机完成，不调用模型。
"""
import re
import statistics
from pathlib import Path

import pypdfium2 as pdfium

import price_library

REGIONS = ('昆明', '曲靖', '玉溪', '保山', '昭通', '丽江', '普洱', '临沧', '楚雄', '红河', '文山', '版纳', '大理',
           '德宏', '怒江', '迪庆')
INFO, MARKET = '除税信息价', '市场参考价'
_SEQ = re.compile(r'^\d{1,4}$')
_PRICE = re.compile(r'^-?\d+(?:\.\d+)?$')
_DATE = re.compile(r'^20\d{2}-\d{2}-\d{2}$')
_ISSUE = re.compile(r'发布时间[：:\s]*(20\d{2})\s*年\s*(\d{1,2})\s*月')
_CODE = re.compile(r'溯源编码[：:]\s*([0-9a-fA-F]+)')
ROW_GAP = 40                 # 同一条物资的名称、单位、两行价格离序号行的最大竖直距离（pt）
LINE_MAX = 20                # 正文一行高约 10 pt；更高的文字框是水印


def runs(page):
    """页面上的文字段：[(x0, y0, x1, y1, 文字)]。水印字与正文重叠时会被一并取出，排在“\\r”之后，只留第一段。"""
    text = page.get_textpage()
    out = []
    for index in range(text.count_rects()):
        x0, y0, x1, y1 = text.get_rect(index)
        if y1 - y0 > LINE_MAX:
            continue                  # 斜向水印的外接框跨越多行，框内会把整片正文再取一遍
        value = text.get_text_bounded(x0, y0, x1, y1).split('\r')[0].strip()
        value = re.sub(r'(?<=\S)[\x01-\x08\x0b\x0c\x0e-\x1f]+(?=\S)', '-', value)
        value = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', value).strip()
        if value:
            out.append((x0, y0, x1, y1, value))
    return out, text.get_text_range()


def layout(items):
    """表头行给出各列的横向位置；支持 16 州市矩阵表与“地区材料”分县区表。某页没有表头时沿用上一页。"""
    head = {value: (x0 + x1) / 2 for x0, _, x1, _, value in items}
    if '价格类型' in head and '昆明' in head:
        regions = {name: head[name] for name in REGIONS if name in head}
        return dict(mode='matrix', header_y=max(y1 for _, _, _, y1, v in items if v == '价格类型'),
                    name=head.get('产品名称', 110), spec=head.get('规格型号', 210), unit=head.get('单位', 280),
                    kind=head['价格类型'], regions=regions, published=head.get('发布时间', 1128))
    if INFO in head and '发布区域' in head:
        unit_x0 = min((x0 for x0, _, _, _, v in items if v == '单位'), default=head.get('单位', 476) - 10)
        seq_x1 = max((x1 for _, _, x1, _, v in items if v == '序号'), default=65)
        name_c, spec_c = head.get('产品名称', 168), head.get('规格型号', 354)
        return dict(mode='regional', header_y=max(y1 for _, _, _, y1, v in items if v == INFO),
                    seq=head.get('序号', 55), seq_right=seq_x1 + 5, name=name_c, spec=spec_c,
                    name_spec_split=(name_c + spec_c) / 2, spec_unit_split=unit_x0 - 15,
                    unit=head.get('单位', 476), info=head[INFO], market=head.get(MARKET, 628),
                    region=head['发布区域'], published=head.get('发布时间', 775))
    return None


def column(x, cols):
    """文字段落在哪一列：按与各列中心的距离就近归列。"""
    centers = [('seq', 47), ('name', cols['name']), ('spec', cols['spec']), ('unit', cols['unit']),
               ('kind', cols['kind'])] + [(r, c) for r, c in cols['regions'].items()] + [('published', cols['published'])]
    return min(centers, key=lambda pair: abs(pair[1] - x))[0]


def _regional_col(x0, x, cols):
    """地区材料表的列归属：名称与规格左对齐且列宽大，按左边界切分；其余窄列按中心就近归列。"""
    if x0 < cols['seq_right']:
        return 'seq'
    if x0 < cols['name_spec_split']:
        return 'name'
    if x0 < cols['spec_unit_split']:
        return 'spec'
    centers = [('unit', cols['unit']), ('info', cols['info']), ('market', cols['market']),
               ('region', cols['region']), ('published', cols['published'])]
    return min(centers, key=lambda pair: abs(pair[1] - x))[0]


def _regional_page_rows(items, cols):
    """地区材料表一页上的条目：每行一个区县的价格，含除税信息价、市场参考价与发布区域。"""
    body = [it for it in items if (it[1] + it[3]) / 2 < cols['header_y'] - 4 and it[1] > 35]
    anchors = sorted(((y0 + y1) / 2, value) for x0, y0, x1, y1, value in body
                     if x0 < cols['seq_right'] and _SEQ.match(value))
    records = [dict(y=y, seq=int(value), name=[], spec=[], unit=[], info=None, market=None,
                    region=[], published='', notes=[]) for y, value in anchors]
    for x0, y0, x1, y1, value in sorted(body, key=lambda it: -(it[1] + it[3]) / 2):
        y, x = (y0 + y1) / 2, (x0 + x1) / 2
        if value.startswith('说明') or (x0 < 60 and x1 - x0 > 120):
            owner = min((r for r in records if r['y'] > y), key=lambda r: r['y'] - y, default=None)
            if owner:
                owner['notes'].append(value)
            continue
        if not records:
            continue
        owner = min(records, key=lambda r: abs(r['y'] - y))
        if abs(owner['y'] - y) > 16:
            continue
        col = _regional_col(x0, x, cols)
        if col in ('name', 'spec', 'unit', 'region'):
            owner[col].append((-y, x0, value))
        elif col in ('info', 'market') and _PRICE.match(value.replace(',', '')):
            owner[col] = float(value.replace(',', ''))
        elif col == 'published' and _DATE.match(value):
            owner['published'] = value
    return records


def page_rows(items, cols, category):
    """一页上的物资条目：以序号段为锚，名称、规格、单位和两行价格按竖直距离归到最近的序号。"""
    if cols.get('mode') == 'regional':
        return _regional_page_rows(items, cols), category
    body = [it for it in items if (it[1] + it[3]) / 2 < cols['header_y'] - 4 and it[1] > 55]
    anchors = sorted(((y0 + y1) / 2, value) for x0, y0, x1, y1, value in body
                     if column((x0 + x1) / 2, cols) == 'seq' and _SEQ.match(value))
    records = [dict(y=y, seq=int(value), name=[], spec=[], unit=[], info={}, market={}, published='', notes=[],
                    category=category) for y, value in anchors]
    headings = []
    for x0, y0, x1, y1, value in sorted(body, key=lambda it: -(it[1] + it[3]) / 2):
        y, x = (y0 + y1) / 2, (x0 + x1) / 2
        if '>>>' in value:
            headings.append((y, value))
            continue
        # 跨越多列的整行备注（含“说明”及其折行续行），归入上方最近条目，避免落进单位或地区列
        if value.startswith('说明') or (x0 < 55 and x1 - x0 > 120):
            owner = min((r for r in records if r['y'] > y), key=lambda r: r['y'] - y, default=None)
            if owner:
                owner['notes'].append(value)
            continue
        if not records:
            continue
        owner = min(records, key=lambda r: abs(r['y'] - y))
        if abs(owner['y'] - y) > ROW_GAP:
            continue
        col = column(x, cols)
        if col in ('name', 'spec', 'unit'):
            owner[col].append((-y, x0, value))
        elif col in cols['regions'] and _PRICE.match(value.replace(',', '')):
            kind = 'market' if y > owner['y'] else 'info'      # 市场参考价在序号行之上，除税信息价在下
            owner[kind][col] = float(value.replace(',', ''))
        elif col == 'published' and _DATE.match(value):
            owner['published'] = value
    for record in records:
        # 条目上方最近的分类标题；本页没有标题的沿用上一页的分类
        above = [(y, v) for y, v in headings if y > record['y']]
        if above:
            record['category'] = min(above, key=lambda pair: pair[0] - record['y'])[1]
    last = min(headings, key=lambda pair: pair[0])[1] if headings else category
    return records, last


def joined(parts):
    """折行的名称、规格按行序拼接，同一行内按横向顺序。"""
    return ''.join(value for _, _, value in sorted(parts)).strip()


def _finalize_regional(records, source, period, meta, result):
    """地区材料：同一物资在多区县各有一行，按（名称、规格、单位）汇总成全省条目，保留各区县明细与区间。"""
    grouped = {}
    for record in records:
        name, spec, unit = joined(record['name']), joined(record['spec']), joined(record['unit'])
        district = joined(record['region']) or '未注明区县'
        info = record.get('info')
        if not name or info is None or info <= 0:
            result['rejected'].append(dict(sheet=f'第{record["page"]}页', row=record['seq'], name=name, unit=unit,
                                           price='', reason='没有名称或除税信息价，未导入'))
            continue
        canonical, note = price_library.canonical_unit(unit)
        if note and unit:
            result['warnings'].append(f'第{record["page"]}页 序号{record["seq"]}：{note}（“{unit}”）')
        key = price_library.item_key(dict(name=name, spec=spec, unit=canonical))
        slot = grouped.get(key)
        if slot is None:
            slot = grouped[key] = dict(name=name, spec=spec, unit=canonical, unit_raw=unit, key=key,
                                       regions={}, market={}, notes=[], published=record['published'],
                                       page=record['page'], row=record['seq'])
        slot['regions'][district] = info
        if record.get('market') is not None:
            slot['market'][district] = record['market']
        for n in record['notes']:
            if n and n not in slot['notes']:
                slot['notes'].append(n)
    if not grouped:
        return
    block = dict(id=1, sheet='PDF', first_row=min(g['page'] for g in grouped.values()),
                 last_row=max(g['page'] for g in grouped.values()), label='地区材料', label_auto=False,
                 categories=['地区材料'], count=len(grouped), suggestion='地区材料')
    result['blocks'] = [block]
    for idx, slot in enumerate(grouped.values(), 1):
        prices = list(slot['regions'].values())
        item = dict(code=f'D{idx:05d}', name=slot['name'], spec=slot['spec'], unit=slot['unit'],
                    unit_raw=slot['unit_raw'], price=round(statistics.median(prices), 2), price_min=min(prices),
                    price_max=max(prices), regions=slot['regions'], market=slot['market'], price_type=INFO,
                    notes='；'.join(slot['notes'][:3]), factors=[], block=1, block_label='地区材料',
                    category='地区材料', subcategory='地区材料', period=period, region='全省', tax='除税',
                    tax_rate=0.0, composition=1.0, basis=meta.get('basis', ''), source=source.name, sheet='PDF',
                    row=slot['row'], page=slot['page'], published=slot['published'], approved=False, inferred=False,
                    key=slot['key'])
        result['items'].append(item)


def merge(results, label=''):
    """合并多份同口径信息价 PDF 的解析结果：同名同规格同单位同价跨册去重，编码与分块号全局重编。"""
    results = [r for r in results if r and r.get('items')]
    if not results:
        raise ValueError('没有可合并的信息价解析结果')
    first = results[0]
    merged = dict(file=label or '、'.join(r['file'] for r in results), path=first.get('path', ''),
                  period=first.get('period', ''), tax=first.get('tax', '除税'), tax_rate=first.get('tax_rate', 0.0),
                  composition=first.get('composition', 1.0), region=first.get('region', '全省'),
                  basis=first.get('basis', ''), blocks=[], items=[], duplicates=[], rejected=[], warnings=[],
                  price_type=INFO, files=[r['file'] for r in results])
    blocks_by_label = {}
    seen = {}
    for fidx, res in enumerate(results, 1):
        merged['rejected'].extend(res.get('rejected') or [])
        merged['warnings'].extend(res.get('warnings') or [])
        for raw in res['items']:
            dedup = (raw['key'], round(float(raw['price']), 2))
            if dedup in seen:
                continue
            seen[dedup] = True
            item = dict(raw)
            item['code'] = f'F{fidx:02d}{raw["code"]}'
            blabel = item.get('block_label') or '未分类'
            block = blocks_by_label.get(blabel)
            if block is None:
                block = blocks_by_label[blabel] = dict(
                    id=len(blocks_by_label) + 1, sheet='PDF', first_row=item.get('page', 1),
                    last_row=item.get('page', 1), label=blabel, label_auto=False,
                    categories=[item.get('category') or blabel], count=0, suggestion=blabel)
            block['count'] += 1
            item['block'] = block['id']
            merged['items'].append(item)
    merged['blocks'] = list(blocks_by_label.values())
    merged['duplicates'] = price_library.duplicates(merged['items'])
    return merged


def parse(path, meta=None):
    """解析一份价格凭据 PDF 或包含多份凭据 PDF 的目录；返回值与 price_library.parse 一致。"""
    source = Path(path)
    if source.is_dir():
        pdfs = sorted(p for p in source.iterdir() if p.is_file() and p.suffix.lower() == '.pdf')
        if not pdfs:
            raise ValueError(f'目录下没有 PDF 文件：{path}')
        return merge([parse(p, meta) for p in pdfs], label=f'{source.name}（{len(pdfs)}份PDF）')
    if not source.is_file():
        raise ValueError(f'信息价文件不存在：{path}')
    meta = dict(meta or {})
    document = pdfium.PdfDocument(str(source))
    cols, category, records, issued, trace = None, '', [], '', ''
    mode = 'matrix'
    try:
        for number in range(len(document)):
            items, text = runs(document[number])
            issued = issued or next((f'{m.group(1)}-{int(m.group(2)):02d}' for m in [_ISSUE.search(text)] if m), '')
            trace = trace or next((m.group(1) for m in [_CODE.search(text)] if m), '')
            found_cols = layout(items)
            if found_cols:
                cols = found_cols
                mode = cols.get('mode', 'matrix')
            if not cols:
                continue
            found, category = page_rows(items, cols, category)
            for record in found:
                record['page'] = number + 1
            records.extend(found)
    finally:
        document.close()
    period = meta.get('period') or issued
    result = dict(file=source.name, path=str(source), period=period, tax='除税', tax_rate=0.0, composition=1.0,
                  region='全省', basis=meta.get('basis', ''), blocks=[], items=[], duplicates=[], rejected=[],
                  warnings=[], trace=trace, price_type=INFO)
    if mode == 'regional':
        _finalize_regional(records, source, period, meta, result)
        result['duplicates'] = price_library.duplicates(result['items'])
        if not result['items']:
            raise ValueError('未从该 PDF 解析出任何带除税信息价的条目，请确认是云南省材料与设备价格信息凭据')
        return result
    blocks = {}
    for record in records:
        name, spec, unit = joined(record['name']), joined(record['spec']), joined(record['unit'])
        prices = [record['info'][r] for r in REGIONS if r in record['info']]
        if not name or not prices:
            result['rejected'].append(dict(sheet=f'第{record["page"]}页', row=record['seq'], name=name, unit=unit,
                                           price='', reason='没有名称或除税信息价，未导入'))
            continue
        label = record['category'].split('>>>')[-1].strip() or '未分类'
        block = blocks.get(label)
        if block is None:
            block = blocks[label] = dict(id=len(blocks) + 1, sheet='PDF', first_row=record['page'],
                                         last_row=record['page'], label=label, label_auto=False,
                                         categories=[record['category'].split('>>>')[0].strip()], count=0,
                                         suggestion=record['category'])
        block.update(last_row=record['page'], count=block['count'] + 1)
        canonical, note = price_library.canonical_unit(unit)
        missing = [r for r in REGIONS if r not in record['info']]
        item = dict(code=f'P{record["page"]:03d}N{record["seq"]:03d}', name=name, spec=spec, unit=canonical,
                    unit_raw=unit, price=round(statistics.median(prices), 2), price_min=min(prices),
                    price_max=max(prices), regions=dict(record['info']), market=dict(record['market']),
                    price_type=INFO, notes='；'.join(record['notes']), factors=[], block=block['id'],
                    block_label=label, category=record['category'].split('>>>')[0].strip(), subcategory=label,
                    period=period, region='全省', tax='除税', tax_rate=0.0, composition=1.0,
                    basis=meta.get('basis', ''), source=source.name, sheet='PDF', row=record['seq'],
                    page=record['page'], published=record['published'], approved=False, inferred=False)
        item['key'] = price_library.item_key(item)
        if missing:
            item['price_warning'] = f'{len(missing)} 个州市缺价（{"、".join(missing[:4])}），中位数按其余州市计算'
        if note and unit:
            result['warnings'].append(f'第{record["page"]}页 序号{record["seq"]}：{note}（“{unit}”）')
        result['items'].append(item)
    result['blocks'] = list(blocks.values())
    result['duplicates'] = price_library.duplicates(result['items'])
    if not result['items']:
        raise ValueError('未从该 PDF 解析出任何带除税信息价的条目，请确认是云南省材料与设备价格信息凭据')
    return result
