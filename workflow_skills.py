"""对话可调用的流程技能：物资智能评审与土石方数智化算量的各个步骤，以及物资价格数据库的信息价入库、定额入库。

本模块只描述技能（名称、别名、必需输入、结果在右侧面板的位置）并从用户的话里识别要调用哪个技能，
不访问平台状态；能否执行、缺什么资料和实际执行由 server.py 判断。用户提到技能名并要求执行时直接调用，
提问（“数量评审结果为什么不一致？”）和修改技能规则（“修改资料清洗规则…”）不算调用。
各模块的技能只在本模块对话里按短名识别（两个模块都有“资料清洗”）；带模块名的全称（qualified）和
价格库技能（shared）在任何对话里都能调用。
"""
import re
from pathlib import Path

SKILLS = {
    'review.clean': dict(
        module='review', name='资料清洗', panel={'view': 'quantity', 'tab': 'clean'},
        aliases=('资料清洗', '数据清洗', '清洗资料', '清洗数据', '清洗工程', '重新清洗'),
        qualified=('物资资料清洗', '物资评审资料清洗', '估算清册清洗', '清洗估算书'),
        summary='在本机读取工作空间里的估算书和设计清册，按规则清洗为造价、清册两侧物资清单（不调用在线模型）。',
        inputs=('工作空间（含估算书和设计清册的工程资料文件夹）',)),
    'review.quantity': dict(
        module='review', name='数量评审', panel={'view': 'quantity', 'tab': 'quantity'},
        aliases=('数量评审', '数量核对', '物资匹配', '数量匹配', '核对数量'),
        summary='以设计清册为基准建立配对、识别成套项，再逐项核对数量、单位和规格，给出四档结论。',
        inputs=('资料清洗结果', '在线模型 API Key', '同意把脱敏后的清洗结果发给在线模型')),
    'review.price': dict(
        module='review', name='价格评审', panel={'view': 'quantity', 'tab': 'price'},
        aliases=('价格评审', '信息价核对', '价格核对', '核对价格', '信息价比对'),
        summary='用价格库信息价逐条比对造价物资单价，按税口径与构成系数换算后给出偏差率和结论（本机规则）。',
        inputs=('资料清洗结果', '价格库信息价')),
    'review.report': dict(
        module='review', name='成果报告', panel={'view': 'quantity', 'tab': 'docs'},
        aliases=('成果报告', '生成报告', '评审报告'),
        summary='汇总数量评审结果，生成 Word 成果报告。',
        inputs=('数量评审结果',)),
    'earthwork.clean': dict(
        module='earthwork', name='资料清洗', panel={'view': 'earthwork', 'tab': 'clean'},
        aliases=('资料清洗', '数据清洗', '清洗资料', '清洗图纸', '重新清洗'),
        qualified=('土石方资料清洗', '勘察资料清洗', '清洗勘察报告'),
        summary='把布置图和勘察报告清洗成三维建模基础数据 DXF、钻孔分层 CSV 和勘探点平面位置图 DXF（本机规则，不调用模型）。',
        inputs=('地形与场地图（DXF/PDF）', '钻孔资料（CSV/PDF）', '勘探点平面位置图（DXF/PDF，可选）')),
    'earthwork.model': dict(
        module='earthwork', name='三维建模', panel={'view': 'earthwork', 'tab': 'build'},
        aliases=('三维建模', '三维模型', '地形建模', '地质建模', '生成模型', '重新建模', '建模'),
        summary='由清洗成果构三角网、重采样格网 DEM、按钻孔插值地层界面，生成三维地形和地层模型（本机计算）；'
                '还没有清洗成果时按所给 PDF 先清洗，建模后接着完成标高寻优和建构筑物建模。',
        inputs=('资料清洗成果，或地形与场地图、钻孔资料、勘探点平面位置图 PDF', '建构筑物施工图目录（可选）')),
    'earthwork.optimize': dict(
        module='earthwork', name='标高寻优', panel={'view': 'earthwork', 'tab': 'model'},
        aliases=('标高寻优', '放坡寻优', '场平寻优', '方案寻优'),
        summary='在坡度限值内寻优场地标高和纵横坡，找出造价最低的场平方案并说明造价构成。',
        inputs=('三维模型',)),
    'earthwork.structures': dict(
        module='earthwork', name='建构筑物建模', panel={'view': 'earthwork', 'tab': 'structures'},
        aliases=('建构筑物建模', '建构筑物', '构筑物建模', '基坑开挖', '基坑二次开挖'),
        summary='在确定的场平方案上建立建构筑物地上与地下三维模型，计算基坑二次开挖与超深换填工程量。',
        inputs=('三维模型', '确定的场平方案')),
    'price.import': dict(
        module='price', name='信息价入库', panel={'view': 'database', 'tab': ''}, shared=True,
        aliases=('信息价入库', '导入信息价', '信息价导入', '入库信息价', '更新信息价'),
        summary='把一期信息价文件（Excel 或价格信息凭据 PDF）按声明的期次和税口径解析成价格库条目，切分表块、统一单位、列出重复价格（本机规则）。',
        inputs=('信息价文件（XLSX/XLS/PDF）', '期次', '税口径与税率（Excel）', '构成系数（Excel）')),
    'price.publish': dict(
        module='price', name='信息价发布', panel={'view': 'database', 'tab': ''}, shared=True,
        aliases=('信息价发布', '发布信息价', '发布价格库', '价格库发布'),
        summary='分表块标签确认、条目审核后，把当前信息价发布为价格库的一个期次版本，可回滚。',
        inputs=('已导入的信息价', '分表块标签确认', '审核')),
    'quota.import': dict(
        module='quota', name='定额入库', panel={'view': 'database', 'tab': 'quota'}, shared=True,
        aliases=('定额入库', '导入定额', '定额导入', '定额基准入库', '导入典型材料价', '导入损耗率'),
        summary='把定额的典型材料价格表或损耗率表（Excel/CSV）整理成定额基准库，按定额版本保存，供价格评审的规则复核使用（本机规则）。',
        inputs=('定额表格（XLSX/XLS/CSV）', '定额版本', '数据类别')),
}

# 卡片上的输入表单：type 为 file（带“选择…”）、text、select
FORMS = {
    'price.import': [
        {'slot': 'path', 'label': '信息价文件', 'type': 'file', 'required': True, 'accept': ['XLSX', 'XLS', 'PDF']},
        {'slot': 'period', 'label': '期次', 'type': 'text', 'required': True, 'hint': '如 2026Q4 或 20261031；PDF 凭据可留空，按凭据填写'},
        {'slot': 'region', 'label': '地区', 'type': 'text', 'required': False, 'hint': '如 昆明市；PDF 凭据含 16 州市，可留空'},
        {'slot': 'tax', 'label': '税口径', 'type': 'select', 'required': True, 'options': ['含税', '除税'], 'value': '含税', 'hint': 'Excel 表里没有这项，须按发布文件声明；PDF 凭据为除税价'},
        {'slot': 'tax_rate', 'label': '税率（%）', 'type': 'text', 'required': True, 'value': '13'},
        {'slot': 'composition', 'label': '构成系数', 'type': 'text', 'required': True, 'value': '1', 'hint': '信息价是否含运杂与采购保管费：含为 1'},
        {'slot': 'basis', 'label': '发布依据', 'type': 'text', 'required': False, 'hint': '如 某省电力工程造价信息 2026 年第 4 期'},
    ],
    'quota.import': [
        {'slot': 'path', 'label': '定额表格', 'type': 'file', 'required': True, 'accept': ['XLSX', 'XLS', 'CSV']},
        {'slot': 'kind', 'label': '数据类别', 'type': 'select', 'required': True, 'options': ['典型材料价格', '损耗率'], 'value': '典型材料价格'},
        {'slot': 'edition', 'label': '定额版本', 'type': 'text', 'required': True, 'value': '2025', 'hint': '年份，如 2025、2018'},
        {'slot': 'book', 'label': '定额册', 'type': 'select', 'required': False, 'options': ['', '电气', '架空线路', '电缆线路'], 'hint': '损耗率表里没有“定额册”列时选'},
        {'slot': 'source', 'label': '出处', 'type': 'text', 'required': False, 'hint': '如 电力建设工程预算定额（2025年版）第三册 总说明表0-1'},
    ],
}

# 土石方资料清洗的三项资料：(名称, 接受的格式, 是否必需, 识别用的前置词)
CLEAN_SLOTS = {
    'terrain': ('地形与场地图', ('.dxf', '.pdf'), True, r'地形|场地|总平|布置|场平'),
    'holes': ('钻孔资料', ('.csv', '.pdf'), True, r'钻孔|勘察|柱状|地质'),
    'plan': ('勘探点平面位置图', ('.dxf', '.pdf'), False, r'勘探点|平面位置'),
}

# 建构筑物施工图目录：清洗时一并筛选核心图纸，建模后自动识别建构筑物
STRUCTURES_SLOT = ('structures', '建构筑物施工图目录', False)

QUESTION = re.compile(r'[？?]\s*$|为什么|为何|原因|怎么样|如何|是否|是不是|有没有|哪些|哪个|多少|什么|吗|呢')
EDIT = re.compile(r'规则|技能|代码|修改|调整|改成|改为')
VERB = re.compile(r'执行|开始|进行|运行|启动|调用|重新|重做|再做|帮我|做一下|做个|来一下|跑|生成|建立|开展|进入|找出|计算|请|一下|吧')
PATH = re.compile(r'(?:[A-Za-z]:[\\/]|/)[^\s"“”‘’，,；;、]+?\.(?:dxf|pdf|csv)(?![A-Za-z])', re.I)
FILE = re.compile(r'(?:[A-Za-z]:[\\/]|/)[^\s"“”‘’，,；;、]+?\.(?:xlsx|xlsm|xls|csv|pdf|dxf)(?![A-Za-z])', re.I)
FOLDER = re.compile(r'[A-Za-z]:[\\/][^\s"“”‘’，,；;、。！!？?（）()]*')


def catalog(module):
    """某个模块的技能，按流程顺序。"""
    return {sid: s for sid, s in SKILLS.items() if s['module'] == module}


def names(skill, module):
    """在 module 对话里能叫出这个技能的说法：本模块的短名、全称，其他模块的只认全称，价格库技能处处可用。"""
    if skill['module'] == module or skill.get('shared'):
        return skill['aliases'] + skill.get('qualified', ())
    return skill.get('qualified', ())


def match(text, module):
    """用户这句话要调用的技能 ID；不是调用时返回空字符串。"""
    raw = str(text or '')
    text = re.sub(r'\s+', '', raw)
    if not text or len(text) > 160 + sum(len(m) for m in FILE.findall(raw) + FOLDER.findall(raw)):
        return ''
    # 路径里的文件夹名（如“土石方三维建模”“建构筑物建模”）不算提到技能
    bare = re.sub(r'\s+', '', FOLDER.sub(' ', FILE.sub(' ', raw)))
    best, size = '', 0
    for sid, skill in SKILLS.items():
        for alias in names(skill, module):
            if alias in bare and len(alias) > size:
                best, size = sid, len(alias)
    if not best:
        return ''
    if QUESTION.search(bare) or EDIT.search(bare):
        return ''
    # 只说技能名（“数量评审”“三维建模吧”）或带有执行的意思时才算调用
    rest = bare
    for alias in sorted(names(SKILLS[best], module), key=len, reverse=True):
        rest = rest.replace(alias, '')
    # 带了文件或文件夹路径的（“导入信息价 D:\\…xlsx 期次 2026Q4 除税”）也是调用，后面是给技能的输入
    return best if len(re.sub(r'[，,。.！!：:、]', '', rest)) <= 8 or VERB.search(bare) or FILE.search(text) or FOLDER.search(text) else ''


def parse_sources(text):
    """从对话里取土石方资料清洗的文件路径：按路径前面的说明词归到三项资料，没有说明时按格式依次归类。"""
    text = str(text or '')
    found, loose = {}, []
    last = 0
    for m in PATH.finditer(text):
        path, before = m.group(0), text[last:m.start()][-16:]
        last = m.end()
        suffix = Path(path).suffix.lower()
        slot = next((k for k, (_, suffixes, _, words) in CLEAN_SLOTS.items()
                     if re.search(words, before) and suffix in suffixes and k not in found), '')
        if slot:
            found[slot] = path
        else:
            loose.append((path, suffix))
    for path, suffix in loose:
        slot = next((k for k in ('holes',) if suffix == '.csv' and k not in found), '') or \
               next((k for k, (_, suffixes, _, _) in CLEAN_SLOTS.items() if suffix in suffixes and k not in found), '')
        if slot:
            found[slot] = path
    return found


def parse_folders(text):
    """对话里写的文件夹路径（不带文件扩展名的 Windows 路径），按出现顺序；是否存在由调用方判断。"""
    text = FILE.sub(' ', str(text or ''))
    full = text.strip().strip('"')
    if full.startswith('/') and Path(full).is_dir():
        return [full]
    out = []
    for m in FOLDER.finditer(text):
        path = m.group(0).rstrip('\\/.:：')
        if len(path) > 3 and not Path(path).suffix and path not in out:
            out.append(path)
    return out


def earthwork_form(sources, structures=''):
    """土石方资料表单：三项建模资料（文件）加建构筑物施工图目录（文件夹）。"""
    form = [{'slot': k, 'label': label, 'type': 'file', 'required': required, 'accept': [x[1:].upper() for x in suffixes],
             'value': str(sources.get(k) or '')}
            for k, (label, suffixes, required, _) in CLEAN_SLOTS.items()]
    slot, label, required = STRUCTURES_SLOT
    form.append({'slot': slot, 'label': label, 'type': 'folder', 'required': required, 'value': str(structures or ''),
                 'hint': '含总平面、基础图、剖面图的施工图文件夹；填写后建模完成时自动识别建构筑物并计算二次开挖'})
    return form


def parse_form(sid, text):
    """从对话里取表单的值：文件路径，以及“期次 2026Q4”“除税”“税率 9%”“版本 2018”“损耗率”这类写法。"""
    text = str(text or '')
    values = {}
    found = FILE.search(text)
    if found:
        values['path'] = found.group(0)
    rest = FILE.sub('', text)
    if sid == 'price.import':
        m = re.search(r'期次\s*[:：为是]?\s*([0-9]{4}(?:Q[1-4]|[0-9]{2,4})?)', rest, re.I) or re.search(r'(20\d{2}\s*Q[1-4])', rest, re.I)
        if m:
            values['period'] = m.group(1).replace(' ', '').upper()
        m = re.search(r'(含税|除税|不含税)', rest)
        if m:
            values['tax'] = '除税' if m.group(1) != '含税' else '含税'
        m = re.search(r'税率\s*[:：为是]?\s*(\d+(?:\.\d+)?)', rest)
        if m:
            values['tax_rate'] = m.group(1)
        m = re.search(r'构成系数\s*[:：为是]?\s*(\d+(?:\.\d+)?)', rest)
        if m:
            values['composition'] = m.group(1)
        m = re.search(r'地区\s*[:：为是]?\s*([\u4e00-\u9fa5]{2,8})', rest)
        if m:
            values['region'] = m.group(1)
    elif sid == 'quota.import':
        m = re.search(r'((?:19|20)\d{2})\s*(?:年版|版|年)', rest) or re.search(r'版本\s*[:：为是]?\s*((?:19|20)\d{2})', rest)
        if m:
            values['edition'] = m.group(1)
        if '损耗' in rest:
            values['kind'] = '损耗率'
        elif re.search(r'材料.*价|基准价', rest):
            values['kind'] = '典型材料价格'
        m = re.search(r'(电气|架空线路|电缆线路)', rest)
        if m:
            values['book'] = m.group(1)
    return values


def form(sid, values):
    """卡片表单：字段定义加上已有的值；返回（表单, 缺的必填项名称）。"""
    fields = []
    for field in FORMS[sid]:
        value = str(values.get(field['slot']) or field.get('value') or '')
        fields.append(dict(field, value=value))
    missing = [f['label'] for f in fields if f['required'] and not f['value']]
    return fields, missing


def card(sid, status, **extra):
    """对话里的技能卡片：status 为 needs（缺资料或须确认）、running、done、failed、paused、ready。"""
    skill = SKILLS[sid]
    return {'id': sid, 'name': skill['name'], 'module': skill['module'], 'status': status, 'panel': dict(skill['panel']),
            'summary': skill['summary'], **extra}
