"""物资属性解析：把名称规格解析成结构化属性，按属性判断造价物资与信息价是同一物资还是近似物资。

字符串对应只能处理写法一致的情况。同一根电缆，估算写“ZR-YJV22 1kV 四芯 16”，信息价写“0.6/1KV,YJV22,16mm²,4芯”；
同一根扁钢，估算写“热镀锌扁钢 —50×5”，信息价写“热轧扁钢（热镀锌 Q235、50×5-1-GB/T702”。按属性比较才对得上。

判定分两档：
- 同一物资：决定价格的属性全部相同（导线结构与截面；电缆型号、电压、芯数、截面；型钢品种、镀锌与规格……）；
- 近似物资：本体与主规格相同、次要属性不同（钢芯↔铝包钢芯、阻燃↔非阻燃、型钢规格不同），只能作参考，不自动定档。
解析不出的物资返回 None，留给原有的字符串匹配和人工/模型判定，不猜。
"""
import re
import unicodedata

CORE_WORDS = {'单': 1, '双': 2, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5}


def flat(item):
    raw = f'{item.get("name") or ""} {item.get("spec") or ""}'
    raw = re.sub(r'(?<=\S)[\x01-\x08\x0b\x0c\x0e-\x1f]+(?=\S)', '-', raw)
    raw = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', raw)
    value = unicodedata.normalize('NFKC', raw).upper()
    value = re.sub(r'[*xX×]', '×', value).replace('∟', 'L').replace('Ф', 'Φ').replace('φ', 'Φ')
    value = value.replace('GIA', 'G1A').replace('MM²', 'MM2').replace('MM2', '')
    return re.sub(r'(\d)\s*MM(?![A-Z])', r'\1', value)


def number(text):
    return float(text) if text is not None else None


def conductor(text):
    """裸导线：结构（钢芯 JL/G1A＝LGJ、铝包钢芯 JL/LB、铝包钢绞线 JLB、铝绞线 JL）与铝/钢截面。"""
    if not re.search(r'JL/|JLB|LGJ|LBGJ|铝绞线|钢芯|铝包钢', text) or re.search(r'绝缘|电缆|OPGW|光缆|线夹|管|金具', text):
        return None
    if re.search(r'JL/LB|铝包钢芯', text):
        struct = '铝包钢芯铝绞线'
    elif re.search(r'JLB|LBGJ|铝包钢绞线', text):
        struct = '铝包钢绞线'
    elif re.search(r'JL/G\d|LGJ|钢芯铝绞线', text):
        struct = '钢芯铝绞线'
    elif re.search(r'\bJL\b|铝绞线', text):
        struct = '铝绞线'
    else:
        return None
    pair = re.search(r'(\d{2,4})/(\d{1,3})(?![\d.])', text)
    single = re.search(r'-(\d{2,4})(?![\d/])', text)
    if pair:
        size = (int(pair.group(1)), int(pair.group(2)))
    elif single:
        size = (int(single.group(1)),)
    else:
        return None
    return dict(kind='裸导线', same=(struct, size), near=size, label=f'{struct} {"/".join(map(str, size))}')


def cable(text):
    """电力电缆与电线：型号（YJV22、VV、BV…）、电压、芯数、截面；阻燃/耐火前缀只影响“同一”与“近似”。"""
    found = re.search(r'(?<![A-Z])(M?(?:YJL?V|YJY|VLV|VV|KVVP?|KVV|BVR|BV|BLV|RVV)(?:22|23|32|62)?)(?![A-Z])', text)
    if not found or re.search(r'终端|接头|头|管|桥架|槽', text):
        return None
    model = found.group(1)
    if model.startswith('M'):
        return None                     # 矿用电缆不与一般电力电缆互认
    flame = bool(re.search(r'(?<![A-Z])(ZR|ZC|ZB|ZA|NH|WDZ[A-Z]*)[-\s]|阻燃|耐火', text))
    if re.search(r'26/35|35KV', text):
        voltage = '35kV'
    elif re.search(r'8\.7/1[05]|6/10|10KV', text):
        voltage = '10kV'
    elif re.search(r'450/750', text):
        voltage = '750V'
    elif re.search(r'0\.6/1|1KV|300/500', text):
        voltage = '1kV'
    else:
        voltage = '750V' if model.startswith(('BV', 'BLV')) else ''
    combo = re.search(r'(\d)×(\d+(?:\.\d+)?)(?:\+(\d)×(\d+(?:\.\d+)?))?', text)
    cores, section, extra = None, None, ''
    if combo:
        cores, section = int(combo.group(1)), number(combo.group(2))
        extra = f'+{combo.group(3)}×{combo.group(4)}' if combo.group(3) else ''
    words = re.search(r'([单双二两三四五])芯', text)
    digits = re.search(r'(\d)芯', text)
    if cores is None:
        cores = CORE_WORDS[words.group(1)] if words else int(digits.group(1)) if digits else (1 if model.startswith('B') else None)
    if section is None:
        after = re.search(r'芯\s*(\d+(?:\.\d+)?)(?!\d)', text)
        size = re.search(r'(?<![\d/.])(\d+(?:\.\d+)?)\s*(?:MM)?(?=$|[,，\s芯])', text.split(model, 1)[-1])
        section = number(after.group(1)) if after else number(size.group(1)) if size else None
    if not cores or not section or not voltage:
        return None
    base = (model, voltage, cores, section, extra)
    label = f'{"阻燃" if flame else ""}{model} {voltage} {cores}芯 {section:g}{extra}'
    return dict(kind='电缆电线', same=base + (flame,), near=base, label=label)


def profile(text, name=''):
    """型钢、钢管、钢板与铜排：品种、镀锌与否、规格。规格不同按近似处理（同品种钢材按吨计价时差别小）。"""
    galv = bool(re.search(r'镀锌', text))
    rules = (('角钢', r'角钢', r'L?(\d{2,3})×(\d{1,2}(?:\.\d+)?)'),
             ('扁钢', r'扁钢', r'[-—–]?(\d{2,3})×(\d{1,2}(?:\.\d+)?)'),
             ('槽钢', r'槽钢', r'(\d{1,2}(?:\.\d)?)#?'),
             ('圆钢', r'圆钢|光圆钢筋', r'Φ(\d{1,2})'),
             ('钢管', r'钢管', r'(?:DN|Φ)(\d{2,3})'),
             ('钢板', r'钢板', r'(?:Δ\s*=?\s*|^|[、,])(\d{1,2}(?:\.\d+)?)(?=×|MM|$|\s|\()'),
             ('铜排', r'铜排|紫铜|铜母线|TMY', r'(\d{1,3}(?:\.\d+)?)×(\d{1,3}(?:\.\d+)?)'))
    for kind, word, size in rules:
        # 只看名称排除成品：规格里常写“配绝缘护套”“60*6支架”这类用途说明，不改变材料本身
        if not re.search(word, text) or re.search(r'支吊架|吊架|桥架|构件|塔|伸缩节|金具|护套|管件|接头|卡', name):
            continue
        spec = text.split(re.search(word, text).group(0), 1)[-1] or text
        found = re.search(size, spec) or re.search(size, text)
        dims = tuple(sorted(float(g) for g in found.groups() if g)) if found else ()
        if not dims and not re.search(word, name):
            continue                  # 品种词只出现在规格说明里（如动力箱“含铜排”），又没有规格，不是这种材料
        if kind == '钢管' and re.search(r'无缝', text):
            kind = '无缝钢管'
        coated = galv or kind == '铜排' and bool(re.search(r'镀锡', text))
        if kind == '钢板':
            coated = (galv, '冷轧' if re.search(r'冷轧', text) else '热轧')   # 冷轧板与热轧板不是同一物资
        finish = '镀锌' if galv else '镀锡' if kind == '铜排' and coated else ''
        if kind == '钢板':
            finish += coated[1]
        label = f'{finish}{kind} {"×".join(f"{d:g}" for d in dims) or "规格未注明"}'
        # 镀锌/镀锡、冷轧/热轧和规格不同都算近似：同品种钢材、铜材按重量计价，可作参考
        return dict(kind=kind, same=(kind, coated, dims) if dims else None, near=(kind,), coat=coated, label=label)
    return None


PARSERS = (conductor, cable, profile)


def parse(item):
    """解析一条物资的属性；解析不出返回 None。"""
    # 清洗后的名称常把规格接在全角空格之后，产品名只取第一段
    text, name = flat(item), (flat(dict(name=item.get('name'))).split() or [''])[0]
    for parser in PARSERS:
        found = parser(text, name) if parser is profile else parser(text)
        if found:
            return found
    return None


def build(prices):
    """信息价的属性索引：{same 键: [条目]}、{near 键: [条目]}。"""
    same, near = {}, {}
    for entry in prices:
        attrs = parse(entry)
        if not attrs:
            continue
        entry_key = (attrs['kind'], attrs['near'])
        near.setdefault(entry_key, []).append((entry, attrs))
        if attrs['same'] is not None:
            same.setdefault((attrs['kind'], attrs['same']), []).append(entry)
    return dict(same=same, near=near)


def lookup(item, index):
    """按属性找信息价：返回（同一物资条目, 依据, 近似物资 [(条目, 差异说明)]）。"""
    attrs = parse(item)
    if not attrs or not index:
        return [], '', []
    if attrs['same'] is not None:
        found = index['same'].get((attrs['kind'], attrs['same'])) or []
        if found:
            return list(found), f'属性一致：{attrs["label"]}', []
    near = index['near'].get((attrs['kind'], attrs['near']), [])
    # 规格最接近的排前面；不按价格排序，价格高低不能作为判同依据
    def rank(pair):
        gap = distance(attrs['same'], pair[1]['same'])
        return gap == float('inf'), pair[1].get('coat') != attrs.get('coat'), gap
    near = sorted(near, key=rank)
    return [], '', [(entry, f'造价 {attrs["label"]} / 信息价 {other["label"]}') for entry, other in near]


def distance(left, right):
    """两组属性里规格数值的差距；没有可比数值的排在最后。"""
    def sizes(attrs):
        tail = attrs[-1] if attrs else ()
        tail = tail if isinstance(tail, tuple) else ()
        return [v for v in tail if isinstance(v, (int, float))]
    a, b = sizes(left), sizes(right)
    if not a or len(a) != len(b):
        return float('inf')
    return sum(abs(x - y) / max(x, y, 1e-9) for x, y in zip(a, b))
