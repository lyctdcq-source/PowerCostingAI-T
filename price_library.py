"""信息价导入：把一个季度的信息价工作簿解析成价格库条目。

一份文件常把多张分表拼进同一个工作表：序号与“一/二”层级多次重启，块与块之间没有标题行，
而同名同型号在不同块里价格可能差几倍，所以解析时按层级重启切块，每块的标签由人工补齐。
单位统一到规范名称，备注里的折算系数单独取出，名称型号单位相同而价格不同的整理成重复清单交人工定。
税口径、税率与构成系数不在表里，由导入时逐份声明，随条目一并保存，供价格评审换算时引用。
"""
import math
import re
import unicodedata
from pathlib import Path

import openpyxl

import price_attrs

_DIGITS = '零一二三四五六七八九'
# 只写需要改写的单位；表里的中文计量单位（台、套、面…）原样保留
UNIT_ALIASES = {'t': '吨', '公吨': '吨', 'km': '千米', '公里': '千米', 'm': '米', '延米': '米', '米/根': '米',
                'm2': '平方米', 'm²': '平方米', '平米': '平方米', 'm3': '立方米', 'm³': '立方米', '立方': '立方米',
                'kg': '公斤', '千克': '公斤', '个/只': '只', 'pcs': '只'}
UNIT_MAX = 6                      # 超过这个字数的“单位”按备注错列处理
# 归一后仍不在这里的单位，多半是备注或名称串进了单位列，标出来让人工核对；不拦截导入
KNOWN_UNITS = {'吨', '千米', '米', '平方米', '立方米', '公斤', '台', '套', '件', '个', '只', '根', '面', '块',
               '支', '组', '座', '付', '副', '条', '片', '段', '间隔', '串', '粒', '三相米', '项', '部', '台架'}
_FACTOR_HEAD = re.compile(r'折算系数[：:]?\s*(.+)')
_FACTOR_ITEM = re.compile(r'([一-龥A-Za-z]+?)\s*(\d+(?:\.\d+)?)')
_PERIOD_HINT = re.compile(r'(\d{4,8})\D*$')


def text(value):
    if value is None:
        return ''
    s = str(value).strip()
    s = re.sub(r'(?<=\S)[\x01-\x08\x0b\x0c\x0e-\x1f]+(?=\S)', '-', s)
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', s).strip()


def number(value):
    """表里的价格常带千分位或单位后缀，取不到数值返回 None。"""
    raw = text(value).replace(',', '').replace('，', '')
    try:
        return float(raw)
    except ValueError:
        return None


def money(value):
    """金额文本：千分位，不用科学计数法，整数不带小数。"""
    amount = number(value)
    if amount is None:
        return ''
    return f'{int(amount):,}' if float(amount).is_integer() else f'{amount:,.2f}'


def normalize(value):
    """全角转半角、去掉空白、乘号统一，用于显示与比较前的归一。"""
    cleaned = unicodedata.normalize('NFKC', text(value))
    cleaned = re.sub(r'\s+', '', cleaned)
    return re.sub(r'[xX*×]', '×', cleaned)


def match_key(value):
    """匹配用的键：归一后不区分大小写。"""
    return normalize(value).upper()


def item_key(item):
    """比价与去重用的键：名称、规格型号归一后加规范单位。"""
    unit = item.get('unit') if isinstance(item, dict) else ''
    return f'{match_key((item or {}).get("name"))}|{match_key((item or {}).get("spec"))}|{canonical_unit(unit)[0]}'


def numeral(value):
    """“一”“十七”“（三）”转成序号；不是中文序号返回 None。"""
    stripped = re.sub(r'[（）()\s、.，,]', '', text(value))
    if not stripped or any(char not in '十' + _DIGITS for char in stripped):
        return None
    if stripped == '十':
        return 10
    if '十' in stripped:
        tens, _, ones = stripped.partition('十')
        return (_DIGITS.index(tens) if tens else 1) * 10 + (_DIGITS.index(ones) if ones else 0)
    return _DIGITS.index(stripped)


def canonical_unit(value):
    """单位归一：t→吨、km→千米、m²→平方米；备注错列到单位列的返回空单位和原因。"""
    raw = normalize(value)
    if not raw:
        return '', '原表单位为空'
    if len(raw) > UNIT_MAX or re.search(r'[，。；、:：]', raw):
        return '', '单位列内容像备注，未作为单位'
    return UNIT_ALIASES.get(raw, UNIT_ALIASES.get(raw.lower(), raw)), ''


def parse_factors(notes):
    """备注里的折算系数：“折算系数： 普通1 ZRC1.01 ZRB1.03”→ 标号与系数。"""
    head = _FACTOR_HEAD.search(text(notes))
    if not head:
        return []
    out = []
    for label, factor in _FACTOR_ITEM.findall(head.group(1)):
        value = float(factor)
        if 0 < value < 100:
            out.append(dict(label=label, factor=value))
    return out


def period_hint(filename):
    """文件名尾部的数字当作期次提示（如“…信息价1031”→“1031”）；期次仍以导入时填写的为准。"""
    found = _PERIOD_HINT.search(Path(filename).stem)
    return found.group(1) if found else ''


def _header(rows):
    """表头行：同时出现“名称”和“单价”的那一行；返回行号与列序。"""
    for index, row in enumerate(rows[:10]):
        cells = [normalize(cell) for cell in row]
        if not any('名称' in cell for cell in cells) or not any('单价' in cell or '价格' in cell for cell in cells):
            continue
        columns = {}
        for position, cell in enumerate(cells):
            for key, words in (('seq', ('序号',)), ('name', ('名称',)), ('spec', ('规格', '型号')),
                               ('unit', ('单位',)), ('price', ('单价', '价格')), ('notes', ('备注', '说明'))):
                if key not in columns and any(word in cell for word in words):
                    columns[key] = position
        if {'name', 'price'} <= set(columns):
            return dict(row=index, columns=columns)
    return None


def _block(result, sheet, row):
    block = dict(id=len(result['blocks']) + 1, sheet=sheet, first_row=row, last_row=row,
                 label='', label_auto=True, categories=[], count=0)
    result['blocks'].append(block)
    return block


def auto_label(block):
    """按一级类目给分表块先填一个标签。类目名常常分不出主配网或电压等级，所以只是草稿，待人工确认。"""
    names = [name for name in block['categories'] if name]
    if not names:
        return f'第{block["first_row"]}–{block["last_row"]}行'
    head = '·'.join(names[:2])
    return f'{head}等{len(names)}类' if len(names) > 2 else head


def _parse_sheet(sheet, source, meta, result):
    rows = list(sheet.iter_rows(values_only=True))
    head = _header(rows)
    if not head:
        result['warnings'].append(f'{sheet.title}：未找到同时含“名称”和“单价”的表头，整表未导入')
        return
    columns = head['columns']
    block, category, subcategory, previous, titled = None, '', '', None, False
    for index in range(head['row'] + 1, len(rows)):
        cells = [text(cell) for cell in rows[index]]
        if not any(cells):
            continue
        def column(key):
            position = columns.get(key)
            return cells[position] if position is not None and position < len(cells) else ''
        seq, name, spec = column('seq'), column('name'), column('spec')
        unit, notes, price = column('unit'), column('notes'), number(column('price'))
        level_no, row_no = numeral(seq), index + 1
        if price is None and not unit:
            if name and level_no is not None:                     # 分类标题行
                level = 2 if re.match(r'^[（(]', seq) else 1
                if level == 1:
                    if level_no == 1 and block and block['count']:
                        block = None                              # 层级从“一”重启：这里是下一张分表
                    block = block or _block(result, sheet.title, row_no)
                    category, subcategory = name, ''
                    block['categories'].append(name)
                else:
                    block = block or _block(result, sheet.title, row_no)
                    subcategory = name
                titled = True
                continue
            if name and number(seq) is not None and previous is not None:
                previous['notes'] = (previous['notes'] + ' ' + name).strip()   # 上一条的备注折行到了下一行
                result['warnings'].append(f'{sheet.title} 第{row_no}行：内容并入上一条的备注（原表折行）')
                continue
            if name and not seq:
                block = block or _block(result, sheet.title, row_no)
                subcategory, titled = name, True                  # 没编号的小类标题
                continue
        if not name:
            result['rejected'].append(dict(sheet=sheet.title, row=row_no, name=name, unit=unit,
                                           price=column('price'), reason='没有名称，未导入'))
            continue
        if price is None or price <= 0:
            result['rejected'].append(dict(sheet=sheet.title, row=row_no, name=name, unit=unit,
                                           price=column('price'), reason='原表没有有效单价，未导入'))
            continue
        block = block or _block(result, sheet.title, row_no)
        canonical, unit_note = canonical_unit(unit)
        if unit_note and unit:
            result['warnings'].append(f'{sheet.title} 第{row_no}行：{unit_note}（“{unit[:20]}”）')
        item = dict(code=f'B{block["id"]:02d}R{row_no:05d}', name=name, spec=spec,
                    unit=canonical, unit_raw=unit, price=price, notes=notes, factors=parse_factors(notes),
                    block=block['id'], block_label=block['label'], category=category, subcategory=subcategory,
                    period=result['period'], region=meta.get('region', ''), tax=meta.get('tax', '含税'),
                    tax_rate=meta.get('tax_rate', 13.0), composition=meta.get('composition', 1.0),
                    basis=meta.get('basis', ''), source=source.name, sheet=sheet.title, row=row_no, page=row_no,
                    approved=False, inferred=False)
        item['key'] = item_key(item)
        if not canonical:
            item['price_warning'] = '单位缺失或无法识别，比价前需人工补单位'
        elif canonical not in KNOWN_UNITS:
            item['price_warning'] = f'单位“{canonical}”不是常用计量单位，需人工核对'
            result['warnings'].append(f'{sheet.title} 第{row_no}行：单位“{canonical}”不是常用计量单位，需人工核对')
        result['items'].append(item)
        block.update(last_row=row_no, count=block['count'] + 1)
        # 分类标题后序号从 1 开始是正常的；没有标题却重新从 1 开始，说明这里可能是丢了标题的分表边界
        if number(seq) == 1 and not titled and block['count'] > 4:
            result['warnings'].append(f'{sheet.title} 第{row_no}行：序号重新从 1 开始但前面没有分类标题，可能是分表边界，请在打标签时核对')
        previous, titled = item, False


def duplicates(items):
    """名称、型号、单位相同而价格不同的条目：比价时不能自动取第一条，必须人工指定。"""
    groups = {}
    for item in items:
        groups.setdefault(item['key'], []).append(item)
    out = []
    for key, group in groups.items():
        prices = sorted({round(float(x['price']), 2) for x in group})
        if len(group) < 2 or len(prices) < 2:
            continue
        out.append(dict(key=key, name=group[0]['name'], spec=group[0]['spec'], unit=group[0]['unit'],
                        count=len(group), ratio=round(prices[-1] / prices[0], 2) if prices[0] > 0 else None,
                        entries=[dict(code=x['code'], block=x['block'], row=x['row'], price=x['price'],
                                      notes=x['notes'][:60]) for x in group]))
    out.sort(key=lambda record: -(record['ratio'] or 0))
    return out


def parse(path, meta=None):
    """解析信息价工作簿：返回条目、分块、重复键清单和未导入的行。

    meta 为导入时声明的口径：period 期次、region 区域、tax 含税/除税、tax_rate 税率、
    composition 构成系数（运杂与采购保管）、basis 交货口径。表里没有这些信息，不能推测。
    """
    source = Path(path)
    if not source.is_file():
        raise ValueError(f'信息价文件不存在：{path}')
    meta = dict(meta or {})
    result = dict(file=source.name, path=str(source), period=meta.get('period') or period_hint(source.name),
                  tax=meta.get('tax', '含税'), tax_rate=meta.get('tax_rate', 13.0),
                  composition=meta.get('composition', 1.0), region=meta.get('region', ''),
                  basis=meta.get('basis', ''), blocks=[], items=[], duplicates=[], rejected=[], warnings=[])
    book = openpyxl.load_workbook(source, data_only=True, read_only=True)
    try:
        for sheet in book.worksheets:
            _parse_sheet(sheet, source, meta, result)
    finally:
        book.close()
    for block in result['blocks']:
        block['suggestion'] = ' / '.join(block['categories'][:3])
        block['label'] = auto_label(block)
    for item in result['items']:
        item['block_label'] = next((b['label'] for b in result['blocks'] if b['id'] == item['block']), '')
    result['duplicates'] = duplicates(result['items'])
    if not result['items']:
        raise ValueError('未从该工作簿解析出任何带单价的信息价条目，请确认选的是信息价表')
    return result


def label_blocks(items, blocks, labels):
    """人工确认分表块标签：labels 为 {块号: 标签}，写回块与块内条目，并去掉“按类目暂填”的标记。

    返回仍未确认的块。导入时按类目填的是草稿，不算确认：类目名分不出主配网与电压等级，
    而同名同型号正是靠块来区分的，这一步不能跳过。
    """
    mapping = {int(key): str(value).strip() for key, value in dict(labels or {}).items() if str(value).strip()}
    for block in blocks:
        if block['id'] in mapping:
            block.update(label=mapping[block['id']], label_auto=False)
    for item in items:
        if item.get('block') in mapping:
            item['block_label'] = mapping[item['block']]
    return [block for block in blocks if not block['label'] or block.get('label_auto')]


# ── 召回：词面打分，供模型或人工在候选里判定 ──────────────────────────────
# 七千多条信息价不能整本塞进提示词，先由程序召回少量候选。型号是强标识符（SSZ-63000/110、
# JL/LB1A-70/10），所以字母数字词加权；太常见的词（“电缆”“户外”）不参与召回。
_WORD = re.compile(r'[A-Za-z0-9]+(?:[/×\-\.][A-Za-z0-9]+)*')
_NOISE_WORDS = {'MM', 'CM', 'KG', 'KM', 'KV', 'KVA', 'MPA', 'PA', 'GB', 'DL', 'YB', 'JB', 'NB', 'TB', 'HG', '220V', '380V'}
_CAT_PREFIX = re.compile(r'^[一二三四五六七八九十百零\d\.、\s（）()]+')
DISCRETE_UNITS = {'个', '件', '只', '套', '台', '盏', '块', '片', '根', '支', '组', '座', '付', '副', '把', '扇', '面', '串', '条'}
RECALL_MAX_DF = 0.08          # 出现在 8% 以上条目里的词太泛，跳过
RECALL_MIN_DF = 30            # 但库很小时按比例会把所有词都滤掉，至少留到这个出现次数
RECALL_LIMIT = 8              # 每条造价物资默认交给模型的候选数
RECALL_LIMIT_LLM = 12         # LLM 语义召回后交给精排匹配的候选数
MODEL_WORD_WEIGHT = 2.5       # 型号类词相对中文二元词的权重


def clean_category_name(raw):
    """去掉章节序号前缀（如“十七、电缆及光纤光缆”→“电缆及光纤光缆”，“17.3 电力电缆”→“电力电缆”）。"""
    return _CAT_PREFIX.sub('', text(raw)).strip()


def entry_category_label(entry):
    return (clean_category_name(entry.get('subcategory'))
            or clean_category_name(entry.get('category'))
            or clean_category_name(entry.get('block_label'))
            or '其他')


def build_recall_catalog(prices):
    """汇总信息价库的归一化分类目录，供大模型做类目路由：返回 (类目名 -> 条目下标列表, 目录说明文本)。"""
    cat_map = {}
    for pos, entry in enumerate(prices):
        cat_map.setdefault(entry_category_label(entry), []).append(pos)
    ordered = sorted(cat_map.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    catalog_text = '｜'.join(f'{name}({len(idxs)})' for name, idxs in ordered)
    return cat_map, catalog_text


def tokens(value):
    """型号类词及其片段 + 中文二元/三元词。

    这里不删空格：造价常写成“JL/LB20A 300/40”，删了空格就切不出“300/40”这个截面词。
    型号再按 / - × . 拆成片段，让“SSZ20-50000/110”和“SSZ-50000/110”能靠“50000”“110”互相召回。
    过滤纯单位/标准号缩写（MM、KG、GB），加入中文三元词提升核心品名（如“电线管”“投光灯”“伸缩节”）区分度。
    """
    flat = re.sub(r'[xX*×]', '×', unicodedata.normalize('NFKC', text(value))).upper()
    out = []
    for word in _WORD.findall(flat):
        if len(word) >= 2 and word not in _NOISE_WORDS:
            out.append(word)
        for part in re.split(r'[/×\-\.]', word):
            if len(part) >= 2 and part != word and part not in _NOISE_WORDS:
                out.append(part)
    chinese = re.sub(r'[^\u4e00-\u9fa5]', '', flat)
    out += [chinese[i:i + 2] for i in range(len(chinese) - 1)]
    out += [chinese[i:i + 3] for i in range(len(chinese) - 2)]
    return out


def _unit_rank_weight(entry_unit, cost_unit):
    if unit_factor(entry_unit, cost_unit) is not None:
        return 1.0
    lu, ru = canonical_unit(entry_unit)[0], canonical_unit(cost_unit)[0]
    if lu in DISCRETE_UNITS and ru in DISCRETE_UNITS:
        return 0.92
    return 0.6


def semantic_recall(item, plan, prices, cat_map, postings, limit=RECALL_LIMIT_LLM):
    """结合大模型给出的目标类目（categories）与同义改写词（queries）进行锁定类目 + 混合倒排召回。"""
    if not prices:
        return []
    plan = plan or {}
    if plan.get('in_scope') is False:
        return []
    queries = [text(q) for q in (plan.get('queries') or []) if text(q)]
    chosen_cats = [text(c) for c in (plan.get('categories') or []) if text(c)]
    locked_positions = set()
    for c in chosen_cats:
        if c in cat_map:
            locked_positions.update(cat_map[c])
        else:
            # 容忍模型略写类目名（如“电缆套管”匹配“电线、电缆套管及其管件”）
            for cname, idxs in cat_map.items():
                if c in cname or cname in c:
                    locked_positions.update(idxs)
    base_toks = item_tokens(item)
    syn_toks = set()
    for q in queries:
        syn_toks.update(tokens(q))
    all_toks = base_toks | syn_toks
    total = len(prices)
    scores = {}
    # 1. 在锁定类目内放宽词频上限，让类目内的规格词/品名词充分打分
    if locked_positions:
        for pos in locked_positions:
            entry = prices[pos]
            etoks = item_tokens(entry)
            overlap = all_toks & etoks
            if not overlap:
                continue
            sc = 0.0
            for w in overlap:
                df = len(postings.get(w) or ())
                base_w = (MODEL_WORD_WEIGHT if _WORD.fullmatch(w) else (1.5 if len(w) == 3 else 1.0))
                if w in syn_toks:
                    base_w *= 1.25
                sc += base_w / math.log(2 + max(1, df))
            # 完整同义词子串命中加分（如“铜接线端子”“刚性阻燃管”“防火膨胀模块”）
            efull = match_key(f'{entry.get("name") or ""} {entry.get("spec") or ""}')
            for q in queries:
                qk = match_key(q)
                if len(qk) >= 3 and qk in efull:
                    sc += 2.5
            scores[pos] = sc * 2.2
    # 2. 全局倒排兜底（防止少数物资分在“地区材料”或相邻类目被漏掉）
    for word in all_toks:
        hits = postings.get(word)
        if not hits or len(hits) > max(total * RECALL_MAX_DF, RECALL_MIN_DF):
            continue
        weight = (MODEL_WORD_WEIGHT if _WORD.fullmatch(word) else (1.4 if len(word) == 3 else 1.0)) / math.log(2 + len(hits))
        if word in syn_toks:
            weight *= 1.2
        for pos in hits:
            if pos in locked_positions:
                continue
            scores[pos] = scores.get(pos, 0.0) + weight * (0.65 if locked_positions else 1.0)
    if not scores:
        return []
    best = max(scores.values())
    ranked = []
    for pos, sc in scores.items():
        entry = prices[pos]
        val = (sc / best * 100) * _unit_rank_weight(entry.get('unit'), item.get('unit'))
        ranked.append((entry, round(min(100.0, val), 1)))
    ranked.sort(key=lambda pair: -pair[1])
    return ranked[:limit]


def item_tokens(item):
    return set(tokens(item.get('name')) + tokens(item.get('spec')))


def build_recall_index(prices):
    postings = {}
    for position, entry in enumerate(prices):
        for word in item_tokens(entry):
            postings.setdefault(word, []).append(position)
    return postings


def recall(item, prices, postings, limit=RECALL_LIMIT):
    """按词面打分召回候选；单位可换算的排前面。返回 [(条目, 分数)]，分数已归一到 0~100。"""
    if not prices:
        return []
    scores, total = {}, len(prices)
    for word in item_tokens(item):
        hits = postings.get(word)
        if not hits or len(hits) > max(total * RECALL_MAX_DF, RECALL_MIN_DF):
            continue
        weight = (MODEL_WORD_WEIGHT if _WORD.fullmatch(word) else 1.0) / math.log(2 + len(hits))
        for position in hits:
            scores[position] = scores.get(position, 0.0) + weight
    if not scores:
        return []
    best = max(scores.values())
    ranked = []
    for position, score in scores.items():
        entry = prices[position]
        value = score / best * 100
        if unit_factor(entry.get('unit'), item.get('unit')) is None:
            value *= 0.6                      # 单位不可换算的留着让人看，但排后面
        ranked.append((entry, round(value, 1)))
    ranked.sort(key=lambda pair: -pair[1])
    return ranked[:limit]


def candidate_brief(entry, score=None):
    """交给模型或界面的候选摘要：只给判定需要的字段。"""
    brief = dict(code=entry.get('code'), name=entry.get('name'), spec=entry.get('spec'),
                 unit=entry.get('unit'), price=entry.get('price'), block=entry.get('block'),
                 block_label=entry.get('block_label'), notes=(entry.get('notes') or '')[:80],
                 category=entry.get('category'), row=entry.get('row'))
    if score is not None:
        brief['score'] = score
    return brief


# ── 比价：口径换算与本机匹配 ──────────────────────────────────────────────
# 量纲相同才自动换算单位。吨与米（导线按线密度）、吨与根（按单重）这类换算要查参数，
# 数量评审里有联网与模型的换算能力，价格侧不自动做，列为不可比交人工。
LENGTH, MASS, AREA, VOLUME = '长度', '质量', '面积', '体积'
UNIT_SCALE = {'米': (LENGTH, 1.0), '千米': (LENGTH, 1000.0), '三相米': (LENGTH, 1.0),
              '公斤': (MASS, 1.0), '吨': (MASS, 1000.0),
              '平方米': (AREA, 1.0), '立方米': (VOLUME, 1.0)}
MIN_LOOSE_NAME = 4            # 信息价没有型号时，名称至少这么长才允许按“名称出现在造价文本里”对应
# 表三甲的单价按供货方式分口径（在两本估算书上逐条核对过）：
# 甲设＝甲供设备汇总表的“市场价”，设备购置费明细表记为“甲供设备费含税”，不含运杂费（运杂费单列）；
# 乙设＝“乙供设备费不含税”，税金单列；甲材乙材＝主材价差表的“预算价（不含税）”，与市场价的差额走价差表。
SUPPLY_TAX = {'甲设': '含税', '乙设': '除税', '甲材': '除税', '乙材': '除税'}
MATERIAL_SUPPLIES = ('甲材', '乙材')
MATERIAL_PENDING = '该条不在主材价差表中，表三甲单价是否已是市场价待确认'
CALIBER_FIELDS = ('period', 'region', 'tax', 'basis')
MATERIAL_VAT = 13.0           # 材料增值税率（%），除税信息价还原含税价时用
BANDS_OK = ('一致', '基本一致')
# 分档品类：大宗金属材料价格透明、档位最严；设备按供货方式（甲设/乙设）认定，档位最宽
METALS = re.compile(r'导线|绞线|避雷线|地线|JL/|JLB|LGJ|钢筋|圆钢|角钢|槽钢|扁钢|工字钢|H型钢|型钢|钢板|钢管|塔材|铁塔|'
                    r'铜母线|铜排|铝排|母线|TMY|LMY|紫铜|铜绞线|铝绞线', re.I)


BANDS = {'大宗金属材料': (2, 5, 10), '一般材料': (3, 8, None), '设备': (5, 10, 20)}


def default_band(delta, limit, group='一般材料'):
    """内置档位，与可编辑技能 price_review 的默认版本相同；技能不可用时兜底。一般材料的显著偏差线取 limit。"""
    consistent, basic, significant = BANDS.get(group, BANDS['一般材料'])
    deviation = abs(delta)
    return ('一致' if deviation <= consistent else '基本一致' if deviation <= basic
            else '偏差' if deviation <= (significant or limit) else '显著偏差')


def price_group(item):
    """偏差分档用的品类：设备 / 大宗金属材料 / 一般材料。"""
    if str(item.get('supply') or '').endswith('设'):
        return '设备'
    return '大宗金属材料' if METALS.search(f'{item.get("name") or ""} {item.get("spec") or ""}') else '一般材料'


def unit_factor(info_unit, cost_unit):
    """一个信息价单位等于几个造价单位；量纲不同或单位缺失返回 None。"""
    left, right = canonical_unit(info_unit)[0], canonical_unit(cost_unit)[0]
    if not left or not right:
        return None
    if left == right:
        return 1.0
    kind_l, scale_l = UNIT_SCALE.get(left, (left, 1.0))
    kind_r, scale_r = UNIT_SCALE.get(right, (right, 1.0))
    return scale_l / scale_r if kind_l == kind_r else None


def comparable_price(entry, cost_unit, cost_tax='除税'):
    """信息价换算到与造价同口径：含税转除税、乘构成系数、按单位折算。返回（价格, 换算过程, 不可比原因）。"""
    price = number(entry.get('price'))
    if price is None or price <= 0:
        return None, '', '信息价条目没有有效单价'
    factor = unit_factor(entry.get('unit'), cost_unit)
    if factor is None:
        return None, '', ('单位无法换算（信息价%s → 造价%s），需人工确认换算参数'
                          % (canonical_unit(entry.get('unit'))[0] or '空', canonical_unit(cost_unit)[0] or '空'))
    steps = [f'信息价 {money(price)} 元/{entry.get("unit")}']
    rate = number(entry.get('tax_rate')) or 0
    if str(entry.get('tax') or '') == '含税' and rate > 0 and cost_tax == '除税':
        price /= 1 + rate / 100
        steps.append(f'÷(1+{rate:g}%) 得除税价 {money(round(price, 2))}')
    elif str(entry.get('tax') or '') == '除税' and cost_tax == '含税':
        # 甲供材料按含税价计列：除税信息价按材料增值税率还原为含税价再比
        rate = rate or MATERIAL_VAT
        price *= 1 + rate / 100
        steps.append(f'×(1+{rate:g}%) 得含税价 {money(round(price, 2))}')
    composition = number(entry.get('composition')) or 1
    if composition != 1:
        price *= composition
        steps.append(f'×构成系数 {composition:g} = {money(round(price, 2))}')
    if factor != 1:
        price /= factor
        steps.append(f'÷{factor:g}（{canonical_unit(entry.get("unit"))[0]}→{canonical_unit(cost_unit)[0]}）'
                     f'= {money(round(price, 2))}')
    return price, '；'.join(steps), ''


def _cost_text(item):
    return match_key(f'{item.get("name") or ""}{item.get("spec") or ""}')


def candidates(item, prices, index=None):
    """为一条造价物资找信息价候选。

    先按名称型号单位的键精确对应，再按名称与型号出现在造价文本里对应。
    第三个返回值是“名称对上但型号对不上”的条目：不能当作同一物资，但正是人工或模型要判定的地方。
    """
    index = index if index is not None else {}
    exact = index.get(item_key(item)) or []
    if exact:
        return list(exact), '名称、型号与单位完全一致', []
    text = _cost_text(item)
    loose, near = [], []
    for entry in prices:
        name, spec = match_key(entry.get('name')), match_key(entry.get('spec'))
        if not name or name not in text:
            continue
        if spec:
            loose.append((len(spec), entry)) if spec in text else near.append(entry)
        elif len(name) >= MIN_LOOSE_NAME:
            loose.append((0, entry))
    if not loose:
        return [], '', near
    best = max(score for score, _ in loose)
    return [entry for score, entry in loose if score == best], (
        '信息价名称与型号都出现在造价名称规格中' if best else '信息价名称出现在造价名称规格中，该条无型号'), near


def build_index(prices):
    index = {}
    for entry in prices:
        index.setdefault(entry.get('key') or item_key(entry), []).append(entry)
    return index


CALIBER_NAMES = {'period': '期次', 'region': '区域', 'tax': '税口径', 'basis': '交货口径'}


def _caliber_conflict(item, entry):
    """单独导入的待核对价格要逐项对齐口径；造价清洗结果不带这些字段（loose），按信息价口径参考比较。"""
    stated = [k for k in CALIBER_FIELDS if item.get(k)] if item.get('loose') else list(CALIBER_FIELDS)
    for key in stated:
        if not item.get(key) or not entry.get(key) or item[key] != entry[key]:
            return (f'{CALIBER_NAMES[key]}不齐，禁止直接比较'
                    f'（造价 {item.get(key) or "未注明"} / 信息价 {entry.get(key) or "未注明"}）')
    return ''


def _settle(record, item, entry, cost_price, cost_tax, basis, threshold, classify, basis_note, factor=1.0):
    """对着一条信息价算偏差率并定档，证据链写明换算过程、口径与出处。factor 为人工给近似物资定的换算系数。"""
    conflict = _caliber_conflict(item, entry)
    if conflict:
        record.update(status='口径不可比', reason=conflict)
        return record
    if entry.get('inferred'):
        record.update(status='口径不可比', reason='推算价仅供参考，不参与正式比较')
        return record
    value, steps, why = comparable_price(entry, item.get('unit'), cost_tax)
    if value is None:
        record.update(status='口径不可比', reason=why)
        return record
    if factor != 1:
        value *= factor
        steps += f'；×近似系数 {factor:g} = {money(round(value, 2))}'
    group = price_group(item)
    audited = value
    delta = (cost_price - value) / value * 100
    band = classify(delta, threshold, group)
    spread = ''
    low, high = number(entry.get('price_min')), number(entry.get('price_max'))
    if low and high and high > low:
        # 全省口径：参考价取各州市中位数；落在最低～最高之间的不超过“基本一致”，超出的按超出边界的幅度定档
        scale = value / number(entry.get('price'))
        low, high = low * scale, high * scale
        record['range'] = [round(low, 2), round(high, 2)]
        if low <= cost_price <= high:
            if band not in BANDS_OK:
                band = '基本一致'
            spread = f'造价单价落在全省各州市区间 {money(round(low, 2))}～{money(round(high, 2))} 内，档位不超过基本一致'
        else:
            edge = high if cost_price > high else low
            audited = edge                    # 审定单价取超出的那一侧边界：对造价最有利的全省价格
            delta = (cost_price - edge) / edge * 100
            band = classify(delta, threshold, group)
            spread = (f'造价单价超出全省各州市区间 {money(round(low, 2))}～{money(round(high, 2))}，'
                      f'按超出{"最高" if cost_price > high else "最低"}价的幅度 {delta:.2f}% 定档')
        for name, extreme in (('最高', max), ('最低', min)):
            regions = entry.get('regions') or {}
            if regions:
                where = extreme(regions, key=regions.get)
                spread += f'；{name}价在{where}'
    source = (f'{entry.get("source")} 第{entry.get("page")}页 序号{entry.get("row")}' if entry.get('sheet') == 'PDF'
              else f'{entry.get("source") or "信息价"} 第{entry.get("row") or entry.get("page")}行')
    if entry.get('block'):
        source += f'（块{entry["block"]}{entry.get("block_label") or ""}）'
    caliber = (f'按现价水平比较（信息价 {entry.get("period") or ""} {entry.get("region") or ""}），'
               '差异含编制期以来的市场涨跌' if item.get('loose') else
               f'口径同为 {entry.get("period") or ""} {entry.get("region") or ""} '
               f'{entry.get("tax") or ""} {entry.get("basis") or ""}')
    record.update(reference=entry, delta=delta, band=band, conversion=steps, group=group, ref_value=round(value, 2),
                  audited=None if band in BANDS_OK else round(audited, 2),
                  direction='' if band in BANDS_OK else ('偏高' if delta > 0 else '偏低'),
                  status='已比较',
                  reason=f'{basis}；{steps}；偏差率 ({money(cost_price)} − {money(round(value, 2))}) '
                         f'÷ {money(round(value, 2))} × 100% '
                         f'= {(cost_price - value) / value * 100:.2f}%；按{group}分档'
                         + (f'；{spread}' if spread else '')
                         + f'；造价单价按{cost_tax}价'
                         + (f'；{basis_note}' if basis_note else '')
                         + f'；{caliber}；出处 {source}')
    return record


def compare(items, prices, options=None, classify=None):
    """逐条比价：换算口径后算偏差率并定档；不能比的给出具体原因，不猜、不取第一条。"""
    options = dict(options or {})
    threshold = number(options.get('threshold')) or 10
    forced_tax = options.get('cost_tax') or ''      # 空＝按供货方式分口径，非空＝用户统一指定
    exclusions = {str(k): v for k, v in (options.get('exclusions') or {}).items()}
    picks = {str(k): v for k, v in (options.get('picks') or {}).items()}
    web_refs = {str(k): v for k, v in (options.get('web_refs') or {}).items()}
    by_code = {e.get('code'): e for e in prices if e.get('code')}
    classify = classify or default_band
    index = build_index(prices)
    attr_index = price_attrs.build(prices)
    out = []
    for item in items:
        record = dict(item=item, reference=None, candidates=[], delta=None, band='不可比',
                      direction='', conversion='', reason='', status='')
        excluded = exclusions.get(str(item.get('source_id') or ''))
        supply = str(item.get('supply') or '')
        # 造价税口径：用户统一指定 > 价差表表头写明的口径 > 按供货方式的默认口径
        cost_tax = forced_tax or item.get('cost_tax') or SUPPLY_TAX.get(supply, '除税')
        market = number(item.get('market_price'))
        material = supply in MATERIAL_SUPPLIES
        listed = number(item.get('price'))
        if material and market is not None:
            # 表三甲装材单价是基准期预算价，价差单列；比价要用价差表的市场价
            cost_price, basis_note = market, (f'造价侧取主材价差表的市场价（{"含税" if cost_tax == "含税" else "不含税"}）'
                                              + ('' if listed == market else f'，表三甲单价 {money(listed)} 为基准期预算价'))
        else:
            cost_price, basis_note = listed, (MATERIAL_PENDING if material else '')
        record.update(cost_tax=cost_tax, cost_price=cost_price, basis_note=basis_note)
        if excluded:
            record.update(status='不参与比价', reason=excluded)
        elif not prices:
            record.update(status='价格库为空', reason='价格库尚未载入信息价')
        elif cost_price is None or cost_price <= 0:
            record.update(status='造价无单价', reason='造价该条没有单价，不参与比价')
        elif picks.get(str(item.get('source_id') or '')):
            pick = picks[str(item.get('source_id'))]
            record['pick'] = pick
            entry = by_code.get(pick.get('code'))
            if entry is None:
                record.update(status='指定条目已失效',
                              reason=f'原先指定的参考条目 {pick.get("code")} 不在当前价格库版本里，请重新指定')
            else:
                who = pick.get('by') or '人工'
                basis = f'{who}指定参考条目' + (f'（置信度 {pick["confidence"]:g}）' if pick.get('confidence') else '')
                if pick.get('reason'):
                    basis += f'：{pick["reason"]}'
                factor = number(pick.get('factor')) or 1.0
                if pick.get('approx'):
                    basis += f'；近似物资作参考（系数 {factor:g}）'
                eff_entry = entry
                if (pick.get('unit_equiv')
                        and unit_factor(entry.get('unit'), item.get('unit')) is None
                        and canonical_unit(entry.get('unit'))[0] in DISCRETE_UNITS
                        and canonical_unit(item.get('unit'))[0] in DISCRETE_UNITS):
                    eff_entry = dict(entry, unit=item.get('unit'))
                    basis += f'（单体计数单位 1{entry.get("unit")}=1{item.get("unit")}）'
                _settle(record, item, eff_entry, cost_price, cost_tax, basis, threshold, classify, basis_note, factor)
                if eff_entry is not entry:
                    record['reference'] = entry
        else:
            found, basis, near = candidates(item, prices, index)
            approx = []
            if not found:
                # 写法对不上时按属性判同：电缆型号电压芯数截面、导线结构截面、型钢品种规格
                found, attr_basis, approx = price_attrs.lookup(item, attr_index)
                basis = attr_basis or basis
            priced = []
            for entry in found:
                conflict = _caliber_conflict(item, entry)
                if conflict:
                    priced.append((None, '', conflict, entry))
                    continue
                if entry.get('inferred'):
                    priced.append((None, '', '推算价仅供参考，不参与正式比较', entry))
                    continue
                value, steps, why = comparable_price(entry, item.get('unit'), cost_tax)
                priced.append((value, steps, why, entry))
            usable = [(v, s, e) for v, s, _, e in priced if v is not None]
            record['candidates'] = [dict(code=e.get('code'), name=e.get('name'), spec=e.get('spec'),
                                         unit=e.get('unit'), price=e.get('price'), block=e.get('block'),
                                         block_label=e.get('block_label'), notes=(e.get('notes') or '')[:60],
                                         comparable=v, reason=w) for v, _, w, e in priced]
            distinct = {round(v, 2) for v, _, _ in usable}
            if not found and approx:
                shown = []
                for entry, why in approx:
                    value, _, unusable = comparable_price(entry, item.get('unit'), cost_tax)
                    shown.append(dict(code=entry.get('code'), name=entry.get('name'), spec=entry.get('spec'),
                                      unit=entry.get('unit'), price=entry.get('price'), block=entry.get('block'),
                                      block_label=entry.get('block_label'), notes=(entry.get('notes') or '')[:60],
                                      comparable=value, reason=why + (f'；{unusable}' if unusable else '')))
                # 单位能换算的排前面，其余保持规格接近程度的顺序
                shown = sorted(shown, key=lambda c: c['comparable'] is None)[:8]
                values = [c['comparable'] for c in shown if c['comparable'] is not None]
                span = (f'，换算后 {money(round(min(values), 2))}～{money(round(max(values), 2))}' if values else '')
                record.update(status='近似物资', candidates=shown,
                              reason=f'信息价没有同一物资，有本体相同、次要属性不同的近似物资 {len(approx)} 条'
                                     f'（最接近：{shown[0]["reason"].split("；")[0]}{span}），只能作参考，不自动定档；'
                                     '确认可比后可指定参考条目')
            elif not found and near:
                shown = '、'.join(f'{e.get("spec")}（{money(e.get("price"))} 元/{e.get("unit")}）' for e in near[:3])
                record.update(status='型号不同', candidates=[dict(code=e.get('code'), name=e.get('name'),
                                                               spec=e.get('spec'), unit=e.get('unit'),
                                                               price=e.get('price'), block=e.get('block'),
                                                               block_label=e.get('block_label'),
                                                               notes=(e.get('notes') or '')[:60]) for e in near[:8]],
                              reason=f'价格库有同名条目 {len(near)} 条但型号对不上（{shown}'
                                     f'{" 等" if len(near) > 3 else ""}），是否同一物资需人工或模型判定')
            elif not found:
                record.update(status='无对应条目', reason='价格库没有名称型号对应的信息价条目，需人工指定参考条目或补录')
            elif not usable:
                record.update(status='口径不可比', reason='；'.join(sorted({w for v, _, w, _ in priced if w})))
            elif len(distinct) > 1:
                blocks = '、'.join(sorted({f'块{e.get("block")}{e.get("block_label") or ""}' for _, _, e in usable}))
                record.update(status='候选多价', reason=f'有 {len(usable)} 条可能对应且换算后价格不同（{blocks}），'
                                                       '不自动取值，需人工指定参考条目')
            else:
                _settle(record, item, usable[0][2], cost_price, cost_tax, basis, threshold, classify, basis_note)
        web_ref = web_refs.get(str(item.get('source_id') or ''))
        if record['delta'] is None and web_ref and not excluded and cost_price is not None and cost_price > 0:
            wprice = number(web_ref.get('price'))
            if wprice is not None and wprice > 0:
                wentry = dict(
                    code=f'WEB-{item.get("source_id") or ""}',
                    name=web_ref.get('name') or item.get('name') or '',
                    spec=web_ref.get('spec') or item.get('spec') or '',
                    unit=web_ref.get('unit') or item.get('unit') or '',
                    price=wprice,
                    tax=web_ref.get('tax') if web_ref.get('tax') in ('含税', '除税') else '含税',
                    tax_rate=number(web_ref.get('tax_rate')) if number(web_ref.get('tax_rate')) is not None else 13.0,
                    composition=1.0,
                    period=web_ref.get('source_date') or '联网现价',
                    region='联网检索',
                    basis='联网市场参考价',
                    source=web_ref.get('source_title') or '联网检索',
                    url=web_ref.get('source_url') or '',
                    notes=web_ref.get('reason') or '',
                    web=True,
                )
                wbasis = f'信息价库无对应条目，联网检索参考价（{wentry["source"]}'
                if web_ref.get('source_date'):
                    wbasis += f'，{web_ref["source_date"]}'
                wbasis += '）'
                if web_ref.get('reason'):
                    wbasis += f'：{web_ref["reason"]}'
                _settle(record, item, wentry, cost_price, cost_tax, wbasis, threshold, classify, basis_note)
                if record['status'] == '已比较':
                    record['status'] = '联网比价'
                    record['web_ref'] = web_ref
        out.append(grade(record))
    return out


GRADES = {'A': '同期信息价·同一物资', 'C': '近似物资·仅作参考', 'D': '联网市场价·仅供参考', 'E': '无参考价·建议询价'}
INQUIRY = ('无对应条目', '型号不同', '候选多价', '指定条目已失效', '近似物资')


def grade(record):
    """参考价等级与核增减额。现价评审取最新一期信息价，同一物资即 A 级；近似物资（含按系数指定的）为 C 级，
    只作参考、不作核增减依据；联网市场价为 D 级，仅供参考；找不到参考价的为 E 级，列入询价清单。
    核增减额＝（审定单价 − 造价单价）× 数量，负数为核减；数量取造价设计用量，未含损耗。"""
    pick = record.get('pick') or {}
    status = record['status']
    if status == '已比较':
        record['grade'] = 'C' if pick.get('approx') else 'A'
    elif status == '联网比价':
        record['grade'] = 'D'
    elif status in INQUIRY:
        record['grade'] = 'C' if status == '近似物资' else 'E'
    else:
        record['grade'] = ''
    record['inquiry'] = status in INQUIRY
    if record['grade'] in ('C', 'D') and record.get('audited') is not None:
        record['reason'] += '；联网市场价仅供参考，不作核增减依据' if record['grade'] == 'D' else '；近似参考，不作核增减依据'
        record['audited'] = None
    if record.get('basis_note') == MATERIAL_PENDING and record.get('audited') is not None:
        record['reason'] += '；造价侧比价基准待确认（可能是预算价），暂不计核增减'
        record['audited'] = None
    qty = number(record['item'].get('quantity'))
    record['adjust'] = (round((record['audited'] - record['cost_price']) * qty, 2)
                        if record.get('audited') is not None and qty else None)
    return record
