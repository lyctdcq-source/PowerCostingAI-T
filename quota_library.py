"""定额基准库：把定额的典型材料价格表、损耗率表整理成价格评审规则复核用的基准数据。

内置基准在 domain_knowledge/price_rules.json（2025 版，人工录入）；用户导入的表按“定额版本 + 类别”保存为新版本，
启用后覆盖内置的同版本同类别数据，由 apply() 叠加到 price_checks 读到的规则上。全程本机规则，不调用模型。
当前只解析 Excel / CSV 表格；定额册 PDF 需先另存为表格。
"""
import copy
import csv
import json
import re
import time
from pathlib import Path

import openpyxl

import protected

KINDS = {'materials': '典型材料价格', 'loss_rates': '损耗率'}
BOOKS = ('电气', '架空线路', '电缆线路')
SUFFIXES = ('.xlsx', '.xlsm', '.xls', '.csv')
HEADER_ROWS = 15            # 表头只在前几行里找
CODE = re.compile(r'^C\d{8,9}$')
MATERIAL_COLS = {'code': r'编码|代码|编号', 'name': r'名称', 'spec': r'规格|型号', 'unit': r'单位',
                 'price': r'单价|价格|预算价|基准价|除税价', 'category': r'类别|分类|类型'}
LOSS_COLS = {'book': r'定额册|专业|册', 'category': r'材料|类别|名称', 'match': r'关键词|匹配|包含',
             'exclude': r'排除', 'low': r'下限|最小', 'high': r'上限|最大', 'rate': r'损耗率|损耗'}


def text(value):
    return '' if value is None else re.sub(r'\s+', ' ', str(value)).strip()


def number(value):
    value = text(value).replace(',', '').rstrip('%％')
    try:
        return float(value)
    except ValueError:
        return None


def read_rows(path):
    """表格的全部行（取第一个有数据的工作表）。"""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == '.csv':
        raw = path.read_bytes()
        for encoding in ('utf-8-sig', 'gb18030'):
            try:
                return [row for row in csv.reader(raw.decode(encoding).splitlines())]
            except UnicodeDecodeError:
                continue
        raise ValueError('CSV 编码无法识别，请另存为 UTF-8')
    if suffix == '.xls':
        import xlrd
        book = xlrd.open_workbook(str(path))
        sheets = [[sheet.row_values(i) for i in range(sheet.nrows)] for sheet in book.sheets()]
    else:
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = [[list(row) for row in sheet.iter_rows(values_only=True)] for sheet in book.worksheets]
        finally:
            book.close()
    return next((rows for rows in sheets if any(any(text(c) for c in row) for row in rows)), [])


def find_header(rows, columns, needed):
    """在前几行里找表头：needed 中的列都找到的第一行。返回（行号, {字段: 列号}）。"""
    for index, row in enumerate(rows[:HEADER_ROWS]):
        cells = [text(c) for c in row]
        found = {}
        for field, pattern in columns.items():
            col = next((i for i, c in enumerate(cells) if c and re.search(pattern, c) and i not in found.values()), None)
            if col is not None:
                found[field] = col
        if all(f in found for f in needed):
            return index, found
    names = '、'.join({'name': '名称', 'unit': '单位', 'price': '单价', 'category': '材料类别', 'rate': '损耗率'}.get(f, f) for f in needed)
    raise ValueError(f'前 {HEADER_ROWS} 行里没有找到表头（至少要有：{names}）')


def cell(row, cols, field):
    col = cols.get(field)
    return text(row[col]) if col is not None and col < len(row) else ''


def parse_materials(rows):
    start, cols = find_header(rows, MATERIAL_COLS, ('name', 'unit', 'price'))
    items, warnings, section, codes = [], [], '', set()
    for number_, row in enumerate(rows[start + 1:], start + 2):
        name, unit, price = cell(row, cols, 'name'), cell(row, cols, 'unit'), number(cell(row, cols, 'price'))
        if not name:
            continue
        if price is None and not unit:
            section = name                  # 只有名称的行是分类标题
            continue
        if price is None or price <= 0:
            warnings.append(f'第 {number_} 行“{name}”没有有效单价，未导入')
            continue
        spec = cell(row, cols, 'spec')
        code = cell(row, cols, 'code')
        if code and not CODE.match(code):
            warnings.append(f'第 {number_} 行编码“{code}”不是 C 加 8～9 位数字，规则复核按编码比对时会用不上')
        if code and code in codes:
            warnings.append(f'第 {number_} 行编码 {code} 重复')
        codes.add(code)
        items.append([code, f'{name} {spec}'.strip(), unit, price, cell(row, cols, 'category') or section])
    return items, warnings


def loss_range(row, cols):
    low, high = number(cell(row, cols, 'low')), number(cell(row, cols, 'high'))
    if low is not None:
        return [low, high if high is not None else low]
    values = [float(x) for x in re.findall(r'\d+(?:\.\d+)?', cell(row, cols, 'rate'))]
    return [min(values), max(values)] if values else None


def parse_loss_rates(rows, book=''):
    start, cols = find_header(rows, LOSS_COLS, ('category',))
    if 'rate' not in cols and 'low' not in cols:
        raise ValueError('表头里没有找到“损耗率”或“下限/上限”列')
    books, warnings = {}, []
    for number_, row in enumerate(rows[start + 1:], start + 2):
        category = cell(row, cols, 'category')
        if not category:
            continue
        which = cell(row, cols, 'book') or book
        which = next((b for b in BOOKS if b in which or which in b), '') if which else ''
        if not which:
            warnings.append(f'第 {number_} 行“{category}”不知道属于哪一册（电气 / 架空线路 / 电缆线路），未导入')
            continue
        span = loss_range(row, cols)
        if span is None or not 0 <= span[0] <= span[1] <= 100:
            warnings.append(f'第 {number_} 行“{category}”损耗率无效，未导入')
            continue
        # 没有关键词列时，用材料类别里的词作匹配关键词（去掉括号里的说明）
        match = cell(row, cols, 'match') or '|'.join(w for w in re.split(r'[、，,/及和]', re.sub(r'[（(].*?[)）]', '', category)) if w.strip())
        item = {'category': category, 'match': match.replace('、', '|').replace('，', '|'), 'range': span}
        if cell(row, cols, 'exclude'):
            item['exclude'] = cell(row, cols, 'exclude').replace('、', '|')
        books.setdefault(which, []).append(item)
    return books, warnings


def parse(path, kind, edition, source='', book=''):
    """解析一份定额表格，返回草稿（未入库）。"""
    path = Path(str(path or '').strip().strip('"'))
    if kind not in KINDS:
        raise ValueError('定额数据类别只能是典型材料价格或损耗率')
    if not re.fullmatch(r'(19|20)\d{2}', str(edition or '')):
        raise ValueError('定额版本请填年份，如 2025 或 2018')
    if not path.is_absolute() or not path.is_file():
        raise ValueError(f'文件不存在：{path.name or "未指定"}')
    if path.suffix.lower() not in SUFFIXES:
        raise ValueError('定额表须为 XLSX / XLS / CSV；定额册 PDF 请先另存为表格')
    rows = read_rows(path)
    if kind == 'materials':
        items, warnings = parse_materials(rows)
        count = len(items)
        data = {'materials': items}
    else:
        books, warnings = parse_loss_rates(rows, book)
        count = sum(len(v) for v in books.values())
        data = {name: {'items': items} for name, items in books.items()}
    if not count:
        raise ValueError('没有解析出有效条目：' + ('；'.join(warnings[:3]) or '请检查表头和数据'))
    return {'kind': kind, 'edition': str(edition), 'source': text(source) or path.stem, 'file': path.name, 'count': count,
            'data': data, 'warnings': warnings, 'time': time.strftime('%Y-%m-%d %H:%M')}


def current(rules, kind, edition):
    if kind == 'materials':
        return {'materials': copy.deepcopy(((rules['base_prices'].get(edition) or {}).get('materials')) or [])}
    return {k: {'items': copy.deepcopy(v.get('items') or [])} for k, v in (rules['loss_rates'].get(edition) or {}).items()}


def compare(draft, rules):
    """草稿与现用基准的差异：新增、单价或区间变化、现用有而草稿没有的条数。"""
    old = current(rules, draft['kind'], draft['edition'])
    if draft['kind'] == 'materials':
        key = lambda x: x[0] or f'{x[1]}|{x[2]}'
        before, after = {key(x): x[3] for x in old['materials']}, {key(x): x[3] for x in draft['data']['materials']}
    else:
        before = {(b, x['category']): x['range'] for b, v in old.items() for x in v['items']}
        after = {(b, x['category']): x['range'] for b, v in draft['data'].items() for x in v['items']}
    return {'added': sum(k not in before for k in after), 'changed': sum(k in before and before[k] != v for k, v in after.items()),
            'missing': sum(k not in after for k in before), 'current': len(before)}


class QuotaStore:
    """定额基准库：每次入库存一个版本，同版本同类别以最新启用的为准；可停用回到内置数据。"""

    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        try:
            return json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {'versions': []}

    def save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        protected.write_text(self.path, json.dumps(data, ensure_ascii=False, indent=1))

    def publish(self, draft, user=''):
        data = self.load()
        for v in data['versions']:
            if v['kind'] == draft['kind'] and v['edition'] == draft['edition']:
                v['active'] = False
        version = {k: draft[k] for k in ('kind', 'edition', 'source', 'file', 'count', 'data')}
        version.update(id=len(data['versions']) + 1, time=time.strftime('%Y-%m-%d %H:%M'), user=user, active=True)
        data['versions'].append(version)
        self.save(data)
        return version

    def deactivate(self, version_id):
        data = self.load()
        for v in data['versions']:
            if v['id'] == version_id:
                v['active'] = False
        self.save(data)

    def summary(self):
        return [{k: v[k] for k in ('id', 'kind', 'edition', 'source', 'file', 'count', 'time', 'active')} | {'kind_name': KINDS[v['kind']]}
                for v in self.load()['versions']]

    def apply(self, rules):
        """把启用的版本叠加到规则参数上：典型材料价格整表替换，损耗率按定额册替换。"""
        rules = copy.deepcopy(rules)
        for v in self.load()['versions']:
            if not v.get('active'):
                continue
            label = f'{v["source"]}（导入 {v["file"]}，{v["time"]}）'
            if v['kind'] == 'materials':
                block = rules['base_prices'].setdefault(v['edition'], {})
                block.update(source=label, materials=v['data']['materials'])
            else:
                edition = rules['loss_rates'].setdefault(v['edition'], {})
                for book, value in v['data'].items():
                    edition[book] = {'source': label, 'items': value['items']}
        return rules
