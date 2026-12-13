"""价格评审·规则复核：只用估算书本身和定额、编制规定的规则检查价格表，不需要信息价，不调用模型。

估算书的价格分几层：主材汇总表（设计用量、损耗率、单价、合价）、主材价差表（预算价、市场价、价差）、
建筑材料汇总与价差表（带 C 字头定额材料编码）、设备汇总表（市场价、运杂费）。这些表里的算术、损耗率、
预算价与税口径，不依赖外部价格就能核对，结论确定性最高，所以排在信息价比对之前。

规则参数（损耗率表、定额基准价）在 domain_knowledge/price_rules.json，按定额版本保存。
"""
import json
import re
import unicodedata
from pathlib import Path

import cleaning

RULES_FILE = Path(__file__).resolve().parent / 'domain_knowledge' / 'price_rules.json'
VERSION = '2025'                 # 现价复核以 2025 版定额为基准（2026-11-30 用户确认）
VERSION_HIT = 0.8                # C 编码预算价与某版本基准价一致的比例达到这个值，认定采用该版本
RULE_NAMES = {'R1': '合价算术', 'R2': '损耗率', 'R3': '预算价', 'R4': '价差算术', 'R5': '价差异常', 'R7': '设备运杂费',
              'R6': '同物资多价', 'R8': '税口径'}
SKIP_NAMES = ('小计', '合计', '税率', '其他材料费', '其他机械费')
STAGES = (('可研', '可研估算'), ('估算', '可研估算'), ('初设', '初设概算'), ('概算', '初设概算'),
          ('施工图', '施工图预算'), ('预算', '施工图预算'))
_DATE = re.compile(r'(20\d{2})\s*年\s*(\d{1,2})\s*月')
_CODE = re.compile(r'^C\d{8,9}$')


OVERLAY = None      # 平台设置：把定额基准库里启用的导入版本叠加到内置规则参数上（quota_library.QuotaStore.apply）


def load_rules(path=RULES_FILE):
    rules = json.loads(Path(path).read_text(encoding='utf-8'))
    return OVERLAY(rules) if OVERLAY else rules


def text(value):
    return cleaning.text(value)


def number(value):
    return cleaning.number(value)


def norm(value):
    """全角转半角、去空白、乘号统一：名称规格比较用。"""
    flat = re.sub(r'\s+', '', unicodedata.normalize('NFKC', text(value)))
    return re.sub(r'[xX*×]', '×', flat)


# ── 读表：识别价格表的类型、供货方、专业和列 ──────────────────────────────
def table_kind(title):
    """价格表类型；不是价格表返回空串。机械、配合比、人工按系数调差不在本模块范围。"""
    if any(word in title for word in ('机械', '配合比', '按系数', '单公里', '编制期价差明细', '基准期价差明细')):
        return ''
    if '价差' in title:
        return 'diff'
    if '设备汇总' in title:
        return 'equipment'
    if '主材汇总' in title or '装置性材料汇总' in title:
        return 'material'
    if '材料汇总' in title:
        return 'priced'
    return ''


def supply_of(title):
    return '甲供' if '甲供' in title else '乙供' if '乙供' in title else ''


def header(rows):
    """表头：从含“名称”的行起，连同其下最多两行子表头，拼成每列的表头路径。

    合并单元格已由 cleaning.sheet_tables 填满，“单价”分组下的“预算价/市场价”能各自带上分组名。
    子表头行的判断：名称列为空，且至少有一格是文字。
    """
    for start, row in enumerate(rows[:12]):
        cells = [norm(c) for c in row]
        if not any('名称' in c and len(c) <= 8 for c in cells) or not any(c in ('单位', '计量单位') for c in cells):
            continue
        name = next(i for i, c in enumerate(cells) if '名称' in c and len(c) <= 8)
        end = start
        while end + 1 < len(rows) and end - start < 2:
            below = [norm(c) for c in rows[end + 1]]
            if (name < len(below) and below[name] and below[name] != cells[name]) or \
                    not any(c and number(c) is None for c in below):
                break
            end += 1
        width = max(len(r) for r in rows[start:end + 1])
        paths = []
        for col in range(width):
            path = []
            for r in rows[start:end + 1]:
                cell = norm(r[col]) if col < len(r) else ''
                if cell and cell not in path:
                    path.append(cell)
            paths.append(path)
        return dict(first=start, last=end, paths=paths)
    return None


def columns(paths):
    """按表头路径找各字段所在列。分组（单价/合价）与子项（预算价/市场价/运杂费）都要看。"""
    out = {}

    def put(key, col):
        out.setdefault(key, col)

    for col, path in enumerate(paths):
        joined = '/'.join(path)
        leaf = path[-1] if path else ''
        in_total = any('合价' in p and p != leaf for p in path) or leaf.startswith('合价') or '预算合价' in leaf
        if not path:
            continue
        if col <= 1 and any(w in path[0] for w in ('编号', '编码')):
            put('code', col)
        elif '名称' in leaf and len(leaf) <= 8:
            put('name', col)
        elif leaf in ('规格', '型号', '规格型号'):
            put('spec', col)
        elif leaf in ('单位', '计量单位'):
            put('unit', col)
        elif '设计用量' in leaf or leaf in ('数量',):
            put('qty', col)
        elif '损耗率' in leaf:
            put('loss', col)
        elif '运杂费率' in leaf or (leaf.startswith('费率') and '运杂费' in joined):
            put('freight_rate', col)
        elif leaf in ('预算价', '市场价'):
            # 表头没合并时分组名只在首列：同名的第二列就是合价下的那一列
            key = 'budget' if leaf == '预算价' else 'market'
            put(f'total_{key}' if in_total or key in out else key, col)
        elif leaf == '价差':
            put('total_diff', col)
        elif leaf == '运杂费' and not in_total:
            put('freight', col)
        elif leaf == '合计' and not in_total and any('单价' in p for p in path):
            put('unit_total', col)
        elif leaf == '合计' and in_total:
            put('total_all', col)
        elif leaf in ('单价', '预算单价', '不含税价') or (leaf.startswith('预算单价') and '含税' not in leaf.replace('不含税', '')):
            put('total' if in_total else 'price', col)
        elif leaf.startswith('合价') or leaf.startswith('预算合价'):
            put('total', col)
    if 'market' in out and 'price' not in out and 'budget' not in out:
        out['price'] = out['market']               # 设备表：单价分组下的“市场价”就是设备单价
    if 'total_market' in out and 'total' not in out and 'budget' not in out:
        out['total'] = out['total_market']
    return out


def tax_of(paths):
    """表头写明的税口径：含税 / 不含税；没写返回空串。"""
    joined = ' '.join('/'.join(p) for p in paths)
    if '不含税' in joined or '除税' in joined:
        return '不含税'
    return '含税' if '含税' in joined else ''


def read_tables(path, relative=''):
    """读一本估算书的价格表：返回 [{sheet, kind, supply, tax, discipline, cols, rows}]，以及封面文字。"""
    tables, cover = [], []
    for title, rows, _ in cleaning.sheet_tables(Path(path)):
        if any(word in title for word in ('封面', '签字', '编制说明')):
            cover.extend(text(c) for r in rows[:30] for c in r if text(c))
        kind = table_kind(title)
        if not kind:
            continue
        head = header(rows)
        if not head:
            continue
        cols = columns(head['paths'])
        if 'name' not in cols or 'unit' not in cols:
            continue
        records, group = [], ''
        for index in range(head['last'] + 1, len(rows)):
            row = rows[index]

            def value(key):
                col = cols.get(key)
                return row[col] if col is not None and col < len(row) else None

            name, unit = text(value('name')), norm(value('unit'))
            if not name:
                continue
            if not unit:
                group = name                          # 没有单位的是章节标题
                continue
            if any(word in name for word in SKIP_NAMES):
                continue
            record = dict(row=index + 1, name=name, spec=text(value('spec')), unit=unit, group=group,
                          code=text(value('code')))
            for key in ('qty', 'loss', 'price', 'total', 'budget', 'market', 'total_budget', 'total_market',
                        'total_diff', 'freight', 'freight_rate', 'unit_total', 'total_all'):
                if key in cols:
                    record[key] = number(value(key))
            records.append(record)
        tables.append(dict(file=relative or Path(path).name, sheet=title, kind=kind, supply=supply_of(title),
                           tax=tax_of(head['paths']), building='建筑' in title, cols=sorted(cols), rows=records))
    return tables, cover


def discipline(tables):
    """安装材料的损耗率按哪一册定额：架空线路、电缆线路或电气设备安装。"""
    titles = ' '.join(t['sheet'] for t in tables)
    if '架空' in titles:
        return '架空线路'
    if '电缆输电' in titles or '电缆线路' in titles:
        return '电缆线路'
    return '电气'


# ── 评审基准 ──────────────────────────────────────────────────────────────
def base_index(rules, version=VERSION):
    block = rules['base_prices'].get(version) or {}
    return {code: dict(name=name, unit=unit, price=price) for code, name, unit, price, _ in block.get('materials', [])}


def same(a, b, rel):
    return a is not None and b is not None and abs(a - b) <= max(abs(b) * rel, 0.005)


def detect_version(tables, rules):
    """用带 C 编码的预算价与各版本基准价比对：一致比例达到 VERSION_HIT 的版本即为采用版本。"""
    rel = rules['tolerance']['price_rel']
    priced = {}
    for table in tables:
        for row in table['rows']:
            price = row.get('budget') if table['kind'] == 'diff' else row.get('price')
            if _CODE.match(row.get('code') or '') and price is not None:
                priced.setdefault(row['code'], price)
    result = dict(version='', coded=len(priced), checked=0, hits={}, note='')
    for version in rules['base_prices']:
        base = base_index(rules, version)
        found = [code for code in priced if code in base]
        hits = sum(1 for code in found if same(priced[code], base[code]['price'], rel))
        result['hits'][version] = dict(found=len(found), same=hits)
        if found and hits / len(found) >= VERSION_HIT:
            result.update(version=version, checked=len(found))
    if result['version']:
        result['note'] = f'预算价与 {result["version"]} 版定额基准价一致'
    elif any(h['found'] >= 5 for h in result['hits'].values()):
        found = result['hits'].get(VERSION, {})
        result['note'] = (f'带编码的预算价与 {VERSION} 版典型材料价格普遍不一致（{found.get("same", 0)}/'
                          f'{found.get("found", 0)} 条一致），疑为按旧版（2018 版）定额编制')
    else:
        result['note'] = '带编码的材料太少，未能识别定额版本'
    return result


def baseline(name, tables, cover, rules):
    """一本估算书的评审基准：编制阶段、编制年月、专业、定额版本。价格水平与区域由评审设置给定。"""
    stage = next((label for word, label in STAGES if word in name), '')
    date = next((f'{m.group(1)}-{int(m.group(2)):02d}' for m in map(_DATE.search, cover) if m), '')
    version = detect_version(tables, rules)
    return dict(file=name, path=tables[0]['file'], stage=stage, compiled=date, discipline=discipline(tables), version=version,
                tables=[dict(sheet=t['sheet'], kind=t['kind'], supply=t['supply'], tax=t['tax'], rows=len(t['rows']))
                        for t in tables])


# ── 规则 ─────────────────────────────────────────────────────────────────
def finding(rule, level, table, row, detail, impact=None, **extra):
    return dict(rule=rule, rule_name=RULE_NAMES[rule], level=level, file=table['file'], sheet=table['sheet'],
                row=row['row'], name=row['name'], spec=row.get('spec', ''), unit=row['unit'], supply=table['supply'],
                detail=detail, impact=None if impact is None else round(impact, 2), **extra)


def money(value):
    return f'{value:,.2f}'.rstrip('0').rstrip('.') if value is not None else '—'


def close(actual, expected, rules, slack=0.0):
    tol = rules['tolerance']
    return abs(actual - expected) <= max(tol['amount_abs'], abs(expected) * tol['amount_rel']) + slack


def rounding(qty):
    """用量在表里常只存 3 位小数（如 0.05 km 电缆加 1% 损耗存成 0.051），合价却按未舍入的用量算；
    允许用量在最后一位上有半个单位的出入。"""
    digits = len(repr(float(qty)).split('.')[1].rstrip('0')) if '.' in repr(float(qty)) else 0
    return 0.5 * 10 ** -digits if 0 < digits <= 3 else 0.0


def check_amounts(table, rules):
    """R1 合价、R4 价差：合价 = 用量 ×（1 + 损耗率）× 单价；价差 = 市场价合价 − 预算价合价。"""
    out = []
    for row in table['rows']:
        qty, factor = row.get('qty'), 1 + (row.get('loss') or 0) / 100
        if qty is None:
            continue
        pairs = []
        if table['kind'] == 'diff':
            pairs = [('预算价合价', row.get('budget'), row.get('total_budget')),
                     ('市场价合价', row.get('market'), row.get('total_market'))]
        elif table['kind'] == 'equipment':
            # 甲供表：单价/合价分组下各有市场价、运杂费、合计；乙供表：合价分组只有设备费和运杂费两列
            pairs = [('设备费合价', row.get('price'), row.get('total_market') if row.get('total_market') is not None
                      else row.get('total')), ('合价合计', row.get('unit_total'), row.get('total_all'))]
            if row.get('unit_total') is not None and row.get('price') is not None and \
                    not close(row['unit_total'], row['price'] + (row.get('freight') or 0), rules):
                out.append(finding('R1', '问题', table, row, f'单价合计 {money(row["unit_total"])} ≠ 市场价 '
                                   f'{money(row["price"])} + 运杂费 {money(row.get("freight") or 0)}',
                                   row['unit_total'] - row['price'] - (row.get('freight') or 0)))
        else:
            pairs = [('合价', row.get('price'), row.get('total'))]
        for label, price, total in pairs:
            if price is None or total is None:
                continue
            expected = qty * factor * price
            if not close(total, expected, rules, rounding(qty) * factor * abs(price)):
                loss = f' ×（1 + {row["loss"]:g}%）' if row.get('loss') else ''
                out.append(finding('R1', '问题', table, row,
                                   f'{label} {money(total)} ≠ 用量 {qty:g}{loss} × 单价 {money(price)} = {money(expected)}',
                                   total - expected, expected=round(expected, 2)))
        if table['kind'] == 'diff' and None not in (row.get('total_market'), row.get('total_budget'), row.get('total_diff')):
            expected = row['total_market'] - row['total_budget']
            if not close(row['total_diff'], expected, rules):
                out.append(finding('R4', '问题', table, row,
                                   f'价差 {money(row["total_diff"])} ≠ 市场价合价 {money(row["total_market"])} − '
                                   f'预算价合价 {money(row["total_budget"])} = {money(expected)}',
                                   row['total_diff'] - expected))
    return out


def loss_rule(text_, items):
    """按列表顺序取第一条命中的损耗率类别。"""
    for item in items:
        if re.search(item['match'], text_, re.I) and not (item.get('exclude') and re.search(item['exclude'], text_, re.I)):
            return item
    return None


def check_loss(tables, book, rules, seen):
    """R2 损耗率：安装装置性材料按对应定额册的表 0-1 核对。估算为 0 而定额有规定记“漏计损耗”（问题），
    不为 0 但不在定额区间内记“损耗率与 2025 版不同”（提示，可能是旧版定额）。建筑材料的损耗已含在定额消耗量里，不核对。"""
    table_rules = (rules['loss_rates'].get(VERSION) or {}).get(book)
    if not table_rules:
        return [], 0
    out, unclassified = [], 0
    for table in tables:
        if table['building'] or table['kind'] not in ('material', 'diff') or 'loss' not in table['cols']:
            continue
        for row in table['rows']:
            key = (norm(row['name']), norm(row['spec']), row['unit'])
            if key in seen or row.get('qty') is None:
                continue
            seen.add(key)
            rule = loss_rule(f'{row["name"]} {row["spec"]}', table_rules['items'])
            if not rule:
                unclassified += 1
                continue
            low, high = rule['range']
            actual = row.get('loss') or 0
            if low <= actual + 1e-9 and actual <= high + 1e-9:
                continue
            price = row.get('market') if row.get('market') is not None else row.get('price')
            target = low if actual < low else high
            impact = row['qty'] * (target - actual) / 100 * price if price is not None else None
            span = f'{low:g}%' if low == high else f'{low:g}%～{high:g}%'
            if actual == 0:
                out.append(finding('R2', '问题', table, row, f'估算未计损耗；定额规定“{rule["category"]}”损耗率 {span}'
                                   f'（{table_rules["source"]}）', impact, category=rule['category'], expected=target))
            else:
                out.append(finding('R2', '提示', table, row, f'估算损耗率 {actual:g}% 与 2025 版“{rule["category"]}”'
                                   f' {span} 不同，可能沿用旧版定额（{table_rules["source"]}）', impact,
                                   category=rule['category'], expected=target))
    return out, unclassified


def check_budget(tables, rules, version):
    """R3 预算价：带 C 编码的材料，预算价应等于 2025 版定额基准价。估算按旧版编制时，差异只改变
    预算价与价差的划分，不改变市场价合计，记为提示；认定为 2025 版而仍不一致的记为问题。"""
    base = base_index(rules)
    rel = rules['tolerance']['price_rel']
    out, seen, pending = [], set(), 0
    for table in tables:
        if table['kind'] not in ('diff', 'priced'):
            continue
        for row in table['rows']:
            code = row.get('code') or ''
            price = row.get('budget') if table['kind'] == 'diff' else row.get('price')
            if not _CODE.match(code) or price is None or code in seen:
                continue
            seen.add(code)
            entry = base.get(code)
            if not entry:
                pending += 1
                continue
            if same(price, entry['price'], rel):
                continue
            detail = (f'预算价 {money(price)} 元/{row["unit"]}，2025 版定额基准价 {money(entry["price"])} 元/{entry["unit"]}'
                      f'（{entry["name"]}）')
            if version['version'] == VERSION:
                out.append(finding('R3', '问题', table, row, detail + '；本估算其余预算价按 2025 版取定，此条不一致',
                                   (price - entry['price']) * row['qty'] if row.get('qty') is not None else None))
            else:
                out.append(finding('R3', '提示', table, row, detail + '；版本差异，只影响预算价与价差的划分，不改变市场价合计'))
    return out, pending


def check_ratio(tables, rules):
    """R5 价差异常：市场价/预算价超出经验区间，多半是单位、规格或录入错位。"""
    low, high = rules['price_diff_ratio']['range']
    out = []
    for table in tables:
        if table['kind'] != 'diff':
            continue
        for row in table['rows']:
            budget, market = row.get('budget'), row.get('market')
            if not budget or market is None or budget <= 0:
                continue
            ratio = market / budget
            if ratio < low or ratio > high:
                out.append(finding('R5', '提示', table, row, f'市场价 {money(market)} / 预算价 {money(budget)} = {ratio:.2f}，'
                                   f'超出 {low:g}～{high:g}，请核对单位、规格或录入', row.get('total_diff'),
                                   ratio=round(ratio, 3)))
    return out


def check_repeats(tables):
    """R6 同物资多价：同一供货方的汇总表里，名称规格单位相同而单价不同。"""
    groups = {}
    for table in tables:
        if table['kind'] not in ('material', 'equipment'):
            continue
        for row in table['rows']:
            if row.get('price') is None:
                continue
            key = (table['file'], table['supply'], norm(row['name']), norm(row['spec']), row['unit'])
            groups.setdefault(key, []).append((table, row))
    out = []
    for members in groups.values():
        prices = sorted({round(r['price'], 2) for _, r in members})
        if len(prices) < 2:
            continue
        table, row = members[0]
        where = '；'.join(f'{t["sheet"]} 第{r["row"]}行 {money(r["price"])}' for t, r in members[:6])
        out.append(finding('R6', '提示', table, row, f'同一物资出现 {len(members)} 次、{len(prices)} 种单价：{where}',
                           occurrences=len(members)))
    return out


def freight_rate(rules, main, delivery=None):
    """应取的设备运杂费率（%）。delivery 为 None 表示供货商直接供货到现场；否则为 dict(region, rail_km, road_km)。"""
    block = rules['freight_rates'][VERSION]
    if not delivery:
        return block['direct']['main' if main else 'other']
    t = block['transport']
    steps = lambda km, base: max(0, -(-(km - base) // t['step_km'])) if km and km > base else 0
    rail = (t['main_rail'] + steps(delivery.get('rail_km') or 0, t['main_rail_base_km']) * t['main_rail_step'] if main
            else t['other_rail'].get(delivery.get('region') or '云南', t['other_rail']['云南']))
    return round(rail + t['road'] + steps(delivery.get('road_km') or 0, t['road_base_km']) * t['road_step'], 3)


def check_freight(tables, rules, version, delivery=None):
    """R7 设备运杂费：未计运杂费、费率与金额对不上记为问题；费率与 2025 版应取费率不同，估算按 2025 版编制时
    记为问题，按旧版编制时记为提示（旧版编制规定的费率不同）。默认按“供货商直接供货到现场”核对。"""
    block = rules['freight_rates'][VERSION]
    mode = '供货商直接供货到现场' if not delivery else (f'铁路水路{delivery.get("rail_km") or 0}km＋公路'
                                                    f'{delivery.get("road_km") or 0}km')
    out, groups = [], {}
    for table in tables:
        if table['kind'] != 'equipment':
            continue
        for row in table['rows']:
            price, qty = row.get('price'), row.get('qty')
            if not price or price <= 0 or qty is None:
                continue
            freight, stated = row.get('freight'), row.get('freight_rate')
            # 主设备是主变、换流变、高抗、组合电器本体；名称里带“主变”的端子箱、保护屏等附属设备按其他设备
            main = bool(re.search(block['main_match'], row['name'])) and not re.search(block['main_exclude'], row['name'])
            expected = freight_rate(rules, main, delivery)
            kind = '主设备' if main else '其他设备'
            if not freight and not stated:
                out.append(finding('R7', '问题', table, row, f'未计设备运杂费；按{mode}，{kind}应取 {expected:g}%'
                                   f'（{block["source"]}）', qty * price * expected / 100, expected=expected))
                continue
            if stated and not freight:
                out.append(finding('R7', '问题', table, row, f'运杂费率填 {stated:g}% 但运杂费金额为空，'
                                   f'设备购置费可能漏计 {money(qty * price * stated / 100)} 元', qty * price * stated / 100))
                continue
            actual = freight / price * 100
            if stated and abs(actual - stated) > 0.005:
                out.append(finding('R7', '问题', table, row, f'运杂费 {money(freight)} / 单价 {money(price)} = {actual:.3f}%，'
                                   f'与表中运杂费率 {stated:g}% 不符', qty * (freight - price * stated / 100)))
            if abs(actual - expected) > 0.005:
                impact = qty * price * (expected - actual) / 100
                if version.get('version') == VERSION:
                    out.append(finding('R7', '问题', table, row, f'运杂费率 {actual:.3g}%，按{mode}，2025 版{kind}应取 '
                                       f'{expected:g}%（{block["source"]}）', impact, expected=expected))
                else:
                    # 旧版编制的估算整表费率一致地偏离，逐条列出没有信息量：同表同费率合成一条提示
                    key = (table['sheet'], round(actual, 3), expected, kind)
                    group = groups.setdefault(key, dict(table=table, row=row, count=0, impact=0.0))
                    group.update(count=group['count'] + 1, impact=group['impact'] + impact)
    for (sheet, actual, expected, kind), group in groups.items():
        row = dict(group['row'], name=f'{group["count"]} 项{kind}（首项：{group["row"]["name"][:20]}）', spec='')
        out.append(finding('R7', '提示', group['table'], row,
                           f'运杂费率 {actual:g}%，按{mode}，2025 版{kind}应取 {expected:g}%；估算疑为旧版编制，'
                           f'旧版编制规定的费率不同（{block["source"]}）', group['impact'], expected=expected,
                           occurrences=group['count']))
    return out


def check_tax(tables):
    """R8 税口径：甲供材料按含税、乙供材料按不含税（编制规定与估算书表式）；表头写反的记为问题。"""
    out = []
    for table in tables:
        if table['kind'] not in ('material', 'diff') or not table['tax'] or not table['supply'] or not table['rows']:
            continue
        expected = '含税' if table['supply'] == '甲供' else '不含税'
        if table['tax'] != expected:
            row = table['rows'][0]
            out.append(finding('R8', '问题', table, row, f'{table["supply"]}材料应按{expected}价计列，'
                               f'表头为“{table["tax"]}”，整表 {len(table["rows"])} 条口径需核对'))
    return out


def review(paths, rules=None, delivery=None):
    """对若干本估算书做规则复核。paths 为 [(相对路径, 绝对路径)]；delivery 为设备运输条件（None＝直接供货到现场）。
    返回基准、发现与汇总。"""
    rules = rules or load_rules()
    books, findings, notes, diffs = [], [], [], []
    for relative, absolute in paths:
        tables, cover = read_tables(absolute, relative)
        if not tables:
            notes.append(f'{relative}：未找到主材、设备或价差表')
            continue
        info = baseline(Path(relative).name, tables, cover, rules)
        # 价差表的预算价、市场价与表头税口径：信息价比对时作为造价侧的比价基准
        diffs.extend(dict(file=relative, sheet=t['sheet'], supply=t['supply'], tax=t['tax'], name=r['name'],
                          unit=r['unit'], budget=r.get('budget'), market=r.get('market'), building=t['building'])
                     for t in tables if t['kind'] == 'diff' for r in t['rows'] if r.get('market') is not None)
        for table in tables:
            findings.extend(check_amounts(table, rules))
        loss, unclassified = check_loss(tables, info['discipline'], rules, set())
        budget, pending = check_budget(tables, rules, info['version'])
        findings.extend(loss + budget + check_ratio(tables, rules) + check_repeats(tables) + check_tax(tables)
                        + check_freight(tables, rules, info['version'], delivery))
        info.update(loss_unclassified=unclassified, base_pending=pending)
        books.append(info)
    counts = {}
    for item in findings:
        key = f'{item["rule"]} {item["rule_name"]}·{item["level"]}'
        counts[key] = counts.get(key, 0) + 1
    impact = sum(f['impact'] for f in findings if f['level'] == '问题' and f['impact'] is not None)
    return dict(books=books, findings=findings, counts=counts, notes=notes, diffs=diffs,
                problems=sum(1 for f in findings if f['level'] == '问题'),
                hints=sum(1 for f in findings if f['level'] == '提示'), impact=round(impact, 2))
