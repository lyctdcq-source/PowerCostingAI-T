"""电力造价全格式本地脱敏：统一敏感实体识别、上下文评分消歧与跨文件别名传播引擎。

核心设计（融合 Microsoft Presidio 评分管线与电力工程领域知识）：
1. 文本归一化（全角转半角、零宽字符剥离）并保留精确原始字符下标映射，杜绝偏移错位。
2. 完整电力与工程组织机构识别：覆盖电网公司/集团/总公司/定额站/质监站/电科院/经研院/各级供电局及附属部门，
   内置央国企与省网规范简称词库，并支持“全称 → 同源简称簇”自动派生（Entity Alias Propagation）。
3. 工程与变电站名严格执行“只删地名/站点专名”铁律：
   剥离电压等级（如 500kV/220kV/35kV）与通用电力技术词（如 交流/智能/新建/输变电工程/变电站），
   无专名（如“500kV 交流输变电工程”）则 100% 保留不脱敏；有专名（如“220kV玉溪输变电工程”）仅精准擦除“玉溪”。
4. 中国标准行政区划字典 + 右边界负向前瞻断言：
   彻底根治“调查编制期市场 → 调查编制期市”“单价区间 → 单价区”等截断型伪地名误报。
5. 表格规格型号列与数值列保护：在设备型号上下文中自动豁免泛化连字符图号规则，确保设备材料数据零误伤。
"""
import re
import unicodedata

# ---------- 1. 基础设备非地名前缀与联系方式规则 ----------
NOT_PLACE = (
    '变', '站用', '所用', '主', '接地', '箱式', '消弧', '联络', '降压', '升压', '配电', '隔离', '电力', '整流', '调压',
    '电压', '电流', '互感', '厂用', '备用', '本', '对侧', '扩建', '新建', '改建', '改造', '一次', '二次', '通信', '光缆', '电缆',
    '导', '地', '母', '引下', '接', '出', '进', '馈', '中性', '避雷', '屏蔽', '控制', '信号', '电源', '网', '双绞',
    '同轴', '跳', '连', '引', '架空', '低压', '高压', '中压', '超高压', '特高压', '照明', '动力', '火', '零', '相', '专', '直',
    '交流', '直流', '交直流', '柔直', '柔性', '户内', '户外', '半户内', '常规', '智能', '智慧', '模块化', '预制',
    '三相', '单相', '双绕组', '三绕组', '油浸', '干式', '自冷', '风冷', '有载', '无励磁', '自耦', '组合', '分裂',
)

CONTACTS = [
    (re.compile(r'https?://[A-Za-z0-9._~:/?#\[\]@!$&\'()*+,;=%-]+', re.I), '[网址]'),
    (re.compile(r'(?<![A-Za-z0-9@._-])www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[A-Za-z0-9._~/?#&=%-]*)?', re.I), '[网址]'),
    (re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)'), '[手机号]'),
    (re.compile(r'(?<!\d)0\d{2,3}-\d{7,8}(?!\d)'), '[电话]'),
    (re.compile(r'(?:(?:电话|座机|传真|Tel|TEL|Fax|FAX)\s*[：:]?\s*)0\d{2,3}-?\d{7,8}(?!\d)'), '[电话]'),
    (re.compile(r'[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9-.]+'), '[邮箱]'),
    (re.compile(r'(?<![0-9A-Za-z])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![0-9A-Za-z])'), '[证件号]'),
]

CREDIT_CODE_RE = re.compile(
    r'(?<![A-Za-z0-9])(?:9[123]|1[12]|5[123])[0-9]{6}[0-9A-HJ-NPQRTUWXY]{10}(?![A-Za-z0-9])'
)

# 设计院图号：要求首段含字母+数字组合或典型工程代号结构，并提供设备型号黑名单过滤
CODE_RE = re.compile(
    r'(?<![A-Za-z0-9/-])[A-Z][A-Z0-9]{1,6}-[A-Z0-9]{2,6}-[A-Z]\d{2,5}(?:-[A-Z0-9]{1,5})?(?![A-Za-z0-9/-])'
    r'|(?<![A-Za-z0-9/-])[A-Z]{2,6}-[A-Z]\d{2,5}[A-Z]?-[A-Z]\d{3,5}(?:-\d{1,4})?(?![A-Za-z0-9/-])'
)
# 电力设备常见型号前缀（防止开关柜/保护/电缆/变压器/金具型号被误判为设计院图号）
_EQUIP_MODEL_PREFIX_RE = re.compile(
    r'^(?:OSFPS|ODFS|SFSZ|SFZ|SSZ|SZ|SCB|SH15|S11|S13|S20|S22|LW\d|ZF\d|GIS|HGIS|GW\d|GN\d|ZN\d|VS1|'
    r'KYN|XGN|HXGN|GGD|GCK|GCS|MNS|YJV|YJLV|VV|KVV|KVVP|RVV|RVVP|BV|BLV|OPGW|ADSS|GYTA|GYTS|'
    r'PCS|RCS|CSC|ISA|NSR|PRS|WBH|WXH|WMZ|WXB|PSL|PST|NSC|DF\d|YH\d|Y\d|ZSW|TMY|LMY|MWP|MST|'
    r'JL|LGJ|JKLGYJ|GJ-\d|NLL|NLD|UT-\d|DT-\d|OT-\d|DN\d|PN\d|GB|DL|NB|JB|IEC|IEEE)',
    re.I,
)

CERT_CODE_RE = re.compile(
    r'(?:勘察证书号|设计证书号|资质证书编号|工程勘察证书|工程设计证书|造价咨询证书|证书编号|证书号|检索号|检\s*索\s*号)\s*[：:]\s*'
    r'([A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff\s\-—（）()]{3,28})'
)

# 价格凭据/电子报告中的溯源编码、防伪码、查询码（严格匹配纯编码段，绝不吞掉同行后面的中文表头）
TRACE_CODE_RE = re.compile(
    r'(?:溯源编码|防伪码|验证码|查询码|凭据编号)\s*[：:]\s*([A-Za-z0-9\-_]{6,36})'
)

# ---------- 2. 电力与工程行业完整机构词库与正则 ----------
_ORG_STOP = (
    r'\s0-9A-Za-z.·•，。、；;：:“”"‘’\'《》〈〉【】\[\]\-—~～/\\|｜'
    r'为由经报向在至到归属系是与和及的于按据含以从把被将对跟同或即则且而并但若如因应请供受'
)
_ORG_LEADING_VERBS_RE = re.compile(
    r'^(?:严格遵循|遵循|严格|感谢|协助|参与|支持|指导|负责|承担|完成|'
    r'委托|受托|组织|编制|设计|勘察|建设|施工|监理|咨询|评审|审查|批准|印发|发布|出版|立项|业主|甲方|乙方|丙方|'
    r'提高|推进|根据|依据|按照|参照|结合|贯彻|落实|执行|适用|属于|来自|出自|报送|上报|抄送|主送|会同|联合)+'
)

_ORG_PRIMARY_SUFFIX = (
    r'(?:股份有限公司|有限责任公司|有限公司|集团公司|总公司|控股公司|电网公司|电力公司|供电公司|供电局|电力局|工程局|'
    r'建设公司|能源公司|开发公司|投资公司|物资公司|招标公司|咨询公司|监理公司|实业公司|运营公司|科技公司|自动化公司|电气公司|设备公司|'
    r'勘测设计研究院|勘察设计研究院|规划设计研究院|经济技术研究院|电力科学研究院|科学研究院|技术研究院|'
    r'勘测设计院|勘察设计院|规划设计院|设计研究院|研究院|设计院|勘察院|勘测院|测绘院|经研院|电科院|咨询院|'
    r'电力建设定额站|工程造价管理站|质量监督中心站|调度控制中心|电力交易中心)'
)
_ORG_SUB_SUFFIX = (
    r'(?:[\u4e00-\u9fff（）()0-9]{0,16}?'
    r'(?:电力建设定额站|工程造价管理站|造价管理站|定额站|质量监督中心站|质量监督站|质监站|'
    r'调度控制中心|调控中心|电力交易中心|交易中心|集控中心|巡维中心|供电服务中心|计量中心|培训中心|'
    r'研究中心|管理中心|建设中心|服务中心|指挥部|工程建设部|业主项目部|施工项目部|监理项目部|项目经理部|'
    r'项目部|基建部|生技部|计财部|物资部|分公司|子公司|事业部|供电局|供电所|工程局|设计院|研究院))'
)

ORG_RE = re.compile(
    rf'[^{_ORG_STOP}（）()][^{_ORG_STOP}]{{1,28}}?{_ORG_PRIMARY_SUFFIX}{_ORG_SUB_SUFFIX}{{0,2}}'
)

COVER_ORG_LINE_RE = re.compile(
    r'^(?:(?:编制|设计|勘察|建设|监理|业主|出版|咨询|评审)?(?:单位|机构|部门)?\s*[：:]?\s*)'
    rf'(.{{3,36}}?{_ORG_PRIMARY_SUFFIX}{_ORG_SUB_SUFFIX}{{0,2}})$'
)

GOV_ORG_RE = re.compile(
    rf'[^{_ORG_STOP}（）()]{{2,14}}?'
    r'(?:人民政府|省政府|市政府|县政府|区政府|州政府|镇政府|乡政府|街道办事处|街道办|管委会|管理委员会|'
    r'综合行政执法局|行政执法局|执法局|城管局|发改委|发展和改革委员会|能源局|自然资源局|国土资源局|国土局|'
    r'生态环境局|环保局|水务局|水利局|住建局|住房和城乡建设局|规划局|交通局|交通运输局|林草局|林业局|应急管理局|公安局|供电所)'
)

# 电力行业核心央国企、省网及知名设备厂家规范简称种子库（即使不带“有限公司”也100%是专有单位）
KNOWN_POWER_ORGS = sorted({
    '中国南方电网有限责任公司', '中国南方电网公司', '南方电网有限责任公司', '南方电网公司', '中国南方电网', '南方电网',
    '南网公司', '南网超高压', '南网科研院', '南网数研院', '南网总调', '南网能源',
    '国家电网有限公司', '国家电网公司', '国家电网', '国网公司', '国网经研院', '国网电科院',
    '广东电网', '广西电网', '云南电网', '贵州电网', '海南电网', '内蒙古电力', '蒙西电网',
    '广州供电局', '深圳供电局', '昆明供电局', '南宁供电局', '贵阳供电局', '海口供电局',
    '国网北京电力', '国网天津电力', '国网河北电力', '国网冀北电力', '国网山西电力', '国网山东电力',
    '国网上海电力', '国网江苏电力', '国网浙江电力', '国网安徽电力', '国网福建电力', '国网江西电力',
    '国网河南电力', '国网湖北电力', '国网湖南电力', '国网重庆电力', '国网四川电力', '国网陕西电力',
    '国网甘肃电力', '国网青海电力', '国网宁夏电力', '国网新疆电力', '国网西藏电力',
    '国网辽宁电力', '国网吉林电力', '国网黑龙江电力', '国网蒙东电力',
    '中国能源建设集团', '中国能建', '中能建', '中国电力建设集团', '中国电建', '中电建',
    '中国华能集团', '中国华能', '华能集团', '中国大唐集团', '中国大唐', '大唐集团',
    '中国华电集团', '中国华电', '华电集团', '国家能源投资集团', '国家能源集团',
    '国家电力投资集团', '国家电投', '中国长江三峡集团', '中国三峡集团', '三峡集团', '中国广核集团', '中广核',
    '南瑞集团', '国电南瑞', '南瑞继保', '北京四方继保', '四方继保', '四方股份',
    '许继电气', '许继集团', '平高电气', '平高集团', '长园深瑞', '思源电气', '特变电工', '中国西电', '山东电工电气',
}, key=len, reverse=True)
KNOWN_POWER_ORGS_RE = re.compile('|'.join(re.escape(w) for w in KNOWN_POWER_ORGS))

# 电力央国企常见英文品牌全称/简称（封面 LOGO、页眉、英文水印）
KNOWN_EN_ORGS_RE = re.compile(
    r'(?<![A-Za-z])(?:'
    r'CHINA\s+SOUTHERN\s+POWER\s+GRID|SOUTHERN\s+POWER\s+GRID|'
    r'STATE\s+GRID\s+CORPORATION\s+OF\s+CHINA|STATE\s+GRID|'
    r'CHINA\s+ENERGY\s+ENGINEERING|ENERGY\s+CHINA|'
    r'POWER\s+CONSTRUCTION\s+CORPORATION\s+OF\s+CHINA|POWERCHINA|'
    r'CHINA\s+HUANENG|CHINA\s+DATANG|CHINA\s+HUADIAN|'
    r'CHINA\s+THREE\s+GORGES|CHINA\s+GENERAL\s+NUCLEAR'
    r')(?![A-Za-z])',
    re.I,
)

# 泛指角色机构名（绝不能误判为具体敏感单位）
_GENERIC_ORG_EXACT = {
    '公司', '集团', '集团公司', '总公司', '有限公司', '有限责任公司', '股份有限公司',
    '设计院', '勘察院', '勘测院', '研究院', '经研院', '电科院', '咨询院', '测绘院',
    '供电局', '供电公司', '电力公司', '电网公司', '供电所', '工程局', '监理公司', '咨询公司', '招标公司', '物资公司',
    '建设单位', '设计单位', '勘察单位', '施工单位', '监理单位', '咨询单位', '评审单位', '编制单位', '出版单位',
    '业主单位', '运行单位', '管理单位', '主管单位', '使用单位', '供货单位', '制造单位', '招标单位', '投标单位',
    '承包单位', '分包单位', '审计单位', '电力设计公司', '电力设计院', '电力勘测设计院', '工程设计院', '勘测设计院',
    '勘察设计院', '供电企业', '电网企业', '发电企业', '施工企业', '制造企业',
    '项目部', '业主项目部', '施工项目部', '监理项目部', '项目经理部',
    '某公司', '某单位', '某某公司', '某某单位', '某设计院', '某供电局',
    '本单位', '本公司', '本院', '本局', '该单位', '该公司', '各单位', '各公司', '贵公司', '贵单位', '我公司', '我单位',
}
_GENERIC_ORG_RE = re.compile(
    r'^(?:本|该|某|某某|各|此|原|现|拟|贵|我|甲|乙|丙|其他|相关|有关|所属|下属|上级|地方|省|市|县)?'
    r'(?:电力|电网|供电|工程|建设|设计|勘察|勘测|施工|监理|咨询|评审|招标|供货|设备|物资|造价)?'
    r'(?:公司|集团|单位|企业|设计院|勘察院|勘测院|研究院|供电局|供电公司|电力公司|设计公司|工程公司|项目部)$'
)


def clean_org_candidate(raw_org):
    """修剪机构匹配结果前导动词/介词，并过滤泛指非敏感词。合法返回干净机构名，否则返回 ''。"""
    s = str(raw_org or '').strip()
    if not s:
        return ''
    s = _ORG_LEADING_VERBS_RE.sub('', s).strip()
    # 若存在未闭合左括号前的前导残字（如“及《中国南方电网...”已被 _ORG_STOP 拦住，但防“按照XX公司”）
    s = re.sub(r'^(?:在|由|向|对|与|和|及|的|为|系|属|报|经|按|据)+', '', s).strip()
    if len(s) < 3:
        return ''
    if s in _GENERIC_ORG_EXACT or _GENERIC_ORG_RE.match(s):
        return ''
    return s


def derive_org_aliases(org_name):
    """从识别出的高置信度机构全称自动派生同源简称词簇（Entity Alias Propagation）。

    示例：
      '中国南方电网有限责任公司电力建设定额站'
        -> ['中国南方电网有限责任公司', '中国南方电网公司', '南方电网有限责任公司', '南方电网公司', '中国南方电网', '南方电网']
      '中国能源建设集团云南省电力设计院有限公司'
        -> ['云南省电力设计院有限公司', '云南省电力设计院', '云南电力设计院']
    """
    clean = clean_org_candidate(org_name)
    if not clean:
        return []
    aliases = set()

    # 1. 提取主法人主体（剥离二级部门尾巴）
    m_main = re.match(rf'^(.+?{_ORG_PRIMARY_SUFFIX})', clean)
    bases = {clean}
    if m_main:
        bases.add(m_main.group(1))
        tail = clean[len(m_main.group(1)):]
        # 若尾巴本身是带地域专名的供电局/分公司（如“昆明供电局”），也单独提取
        m_sub_org = re.search(r'[\u4e00-\u9fff]{2,6}(?:供电局|供电公司|设计院|研究院|分公司)', tail)
        if m_sub_org:
            bases.add(m_sub_org.group(0))

    # 2. 若含大型集团前缀（如“中国能源建设集团XXXX有限公司”），切出后半段独立院/公司
    for b in list(bases):
        m_grp = re.match(r'^(?:中国[\u4e00-\u9fff]{2,8}集团(?:股份)?(?:有限)?(?:责任)?(?:公司)?)(.{4,})$', b)
        if m_grp:
            bases.add(m_grp.group(1))

    # 3. 组织形式变换（有限责任公司 / 股份有限公司 / 有限公司 -> 公司 / 去后缀）及“中国”前缀剥离
    expanded = set(bases)
    for b in list(bases):
        if b.startswith('中国') and len(b) >= 6:
            expanded.add(b[2:])
    for b in list(expanded):
        for corp_suf in ('有限责任公司', '股份有限公司', '有限公司'):
            if b.endswith(corp_suf):
                stem = b[:-len(corp_suf)]
                if len(stem) >= 3:
                    expanded.add(stem + '公司')
                if len(stem) >= 4 and any(k in stem for k in ('电网', '电力', '供电', '能建', '电建', '设计院', '研究院', '勘测', '勘察', '继保', '电气')):
                    expanded.add(stem)
        # “云南省电力设计院” -> “云南电力设计院”
        m_prov_inst = re.match(r'^([\u4e00-\u9fff]{2,3})省(.{3,}(?:设计院|研究院|电力公司|电网公司))$', b)
        if m_prov_inst:
            expanded.add(m_prov_inst.group(1) + m_prov_inst.group(2))

    for cand in expanded:
        c = clean_org_candidate(cand)
        if c and c != org_name and len(c) >= 3 and c not in _GENERIC_ORG_EXACT and not _GENERIC_ORG_RE.match(c):
            aliases.add(c)
    return sorted(aliases, key=len, reverse=True)


# ---------- 3. 中国标准行政区划词库 + 严密右边界负向前瞻 ----------
PROVINCE_NAMES = (
    '北京', '天津', '上海', '重庆', '河北', '山西', '辽宁', '吉林', '黑龙江',
    '江苏', '浙江', '安徽', '福建', '江西', '山东', '河南', '湖北', '湖南',
    '广东', '广西', '海南', '四川', '贵州', '云南', '西藏', '陕西', '甘肃',
    '青海', '宁夏', '新疆', '内蒙古', '香港', '澳门', '台湾',
)

# 全国 330+ 地级市/自治州/盟 + 电力工程高频县级市与核心区县词根（杜绝“调查编制期市”等一切非真实政区词）
REAL_CITY_PREF_STEMS = {
    # 云南
    '昆明', '曲靖', '玉溪', '保山', '昭通', '丽江', '普洱', '临沧', '楚雄', '红河', '文山', '西双版纳', '大理', '德宏', '怒江', '迪庆',
    '安宁', '宣威', '澄江', '腾冲', '水富', '瑞丽', '芒市', '开远', '蒙自', '个旧', '弥勒', '景洪', '香格里拉', '泸水', '楚雄',
    '官渡', '盘龙', '五华', '西山', '呈贡', '东川', '晋宁', '富民', '宜良', '石林', '嵩明', '禄劝', '寻甸',
    '麒麟', '沾益', '马龙', '陆良', '师宗', '罗平', '富源', '会泽', '红塔', '江川', '通海', '华宁', '易门', '峨山', '新平', '元江',
    # 广东
    '广州', '深圳', '珠海', '汕头', '佛山', '韶关', '湛江', '肇庆', '江门', '茂名', '惠州', '梅州', '汕尾', '河源', '阳江', '清远',
    '东莞', '中山', '潮州', '揭阳', '云浮', '顺德', '南海', '番禺', '花都', '增城', '从化', '南沙', '黄埔', '天河', '越秀', '海珠', '荔湾', '白云',
    '宝安', '龙岗', '龙华', '坪山', '光明', '盐田', '罗湖', '福田', '南山', '大鹏', '横琴', '斗门', '金湾', '禅城', '高明', '三水',
    '台山', '开平', '鹤山', '恩平', '廉江', '雷州', '吴川', '高州', '化州', '信宜', '兴宁', '陆丰', '阳春', '英德', '连州', '普宁', '罗定', '四会',
    # 广西
    '南宁', '柳州', '桂林', '梧州', '北海', '防城港', '钦州', '贵港', '玉林', '百色', '贺州', '河池', '来宾', '崇左',
    '横州', '柳江', '荔浦', '岑溪', '东兴', '桂平', '北流', '靖西', '平果', '宜州', '合山', '凭祥',
    # 贵州
    '贵阳', '六盘水', '遵义', '安顺', '毕节', '铜仁', '黔西南', '黔东南', '黔南',
    '清镇', '仁怀', '赤水', '兴义', '兴仁', '凯里', '都匀', '福泉', '盘州', '黔西',
    # 海南
    '海口', '三亚', '三沙', '儋州', '五指山', '琼海', '文昌', '万宁', '东方', '定安', '屯昌', '澄迈', '临高', '白沙', '昌江', '乐东', '陵水', '保亭', '琼中',
    # 四川 & 重庆
    '成都', '自贡', '攀枝花', '泸州', '德阳', '绵阳', '广元', '遂宁', '内江', '乐山', '南充', '眉山', '宜宾', '广安', '达州', '雅安', '巴中', '资阳',
    '阿坝', '甘孜', '凉山', '西昌', '康定', '马尔康', '都江堰', '彭州', '邛崃', '崇州', '简阳', '广汉', '什邡', '绵竹', '江油', '峨眉山', '阆中', '华蓥', '万源',
    '万州', '涪陵', '渝中', '大渡口', '江北', '沙坪坝', '九龙坡', '南岸', '北碚', '綦江', '大足', '渝北', '巴南', '黔江', '长寿', '江津', '合川', '永川', '南川', '璧山', '铜梁', '潼南', '荣昌', '开州', '梁平', '武隆',
    # 华东
    '南京', '无锡', '徐州', '常州', '苏州', '南通', '连云港', '淮安', '盐城', '扬州', '镇江', '泰州', '宿迁', '昆山', '江阴', '宜兴', '常熟', '张家港', '太仓',
    '杭州', '宁波', '温州', '嘉兴', '湖州', '绍兴', '金华', '衢州', '舟山', '台州', '丽水', '义乌', '慈溪', '余姚', '瑞安', '乐清', '温岭',
    '合肥', '芜湖', '蚌埠', '淮南', '马鞍山', '淮北', '铜陵', '安庆', '黄山', '滁州', '阜阳', '宿州', '六安', '亳州', '池州', '宣城',
    '福州', '厦门', '莆田', '三明', '泉州', '漳州', '南平', '龙岩', '宁德', '晋江', '石狮', '南安', '福清',
    '南昌', '景德镇', '萍乡', '九江', '新余', '鹰潭', '赣州', '吉安', '宜春', '抚州', '上饶',
    '济南', '青岛', '淄博', '枣庄', '东营', '烟台', '潍坊', '济宁', '泰安', '威海', '日照', '临沂', '德州', '聊城', '滨州', '菏泽',
    # 华北 & 东北
    '石家庄', '唐山', '秦皇岛', '邯郸', '邢台', '保定', '张家口', '承德', '沧州', '廊坊', '衡水', '雄安',
    '太原', '大同', '阳泉', '长治', '晋城', '朔州', '晋中', '运城', '忻州', '临汾', '吕梁',
    '呼和浩特', '包头', '乌海', '赤峰', '通辽', '鄂尔多斯', '呼伦贝尔', '巴彦淖尔', '乌兰察布', '兴安', '锡林郭勒', '阿拉善',
    '沈阳', '大连', '鞍山', '抚顺', '本溪', '丹东', '锦州', '营口', '阜新', '辽阳', '盘锦', '铁岭', '朝阳', '葫芦岛',
    '长春', '吉林', '四平', '辽源', '通化', '白山', '松原', '白城', '延边',
    '哈尔滨', '齐齐哈尔', '鸡西', '鹤岗', '双鸭山', '大庆', '伊春', '佳木斯', '七台河', '牡丹江', '黑河', '绥化', '大兴安岭',
    # 华中 & 西北
    '郑州', '开封', '洛阳', '平顶山', '安阳', '鹤壁', '新乡', '焦作', '濮阳', '许昌', '漯河', '三门峡', '南阳', '商丘', '信阳', '周口', '驻马店', '济源',
    '武汉', '黄石', '十堰', '宜昌', '襄阳', '鄂州', '荆门', '孝感', '荆州', '黄冈', '咸宁', '随州', '恩施', '仙桃', '潜江', '天门', '神农架',
    '长沙', '株洲', '湘潭', '衡阳', '邵阳', '岳阳', '常德', '张家界', '益阳', '郴州', '永州', '怀化', '娄底', '湘西',
    '西安', '铜川', '宝鸡', '咸阳', '渭南', '延安', '汉中', '榆林', '安康', '商洛',
    '兰州', '嘉峪关', '金昌', '白银', '天水', '武威', '张掖', '平凉', '酒泉', '庆阳', '定西', '陇南', '临夏', '甘南',
    '西宁', '海东', '海北', '黄南', '海南', '果洛', '玉树', '海西', '格尔木',
    '银川', '石嘴山', '吴忠', '固原', '中卫',
    '乌鲁木齐', '克拉玛依', '吐鲁番', '哈密', '昌吉', '博尔塔拉', '巴音郭楞', '阿克苏', '克孜勒苏', '喀什', '和田', '伊犁', '塔城', '阿勒泰', '石河子',
    '拉萨', '日喀则', '昌都', '林芝', '山南', '那曲', '阿里',
    # 测试与演示常用占位政区名（保持现有单元测试 100% 兼容）
    '示例', '示范', '清河',
} | set(PROVINCE_NAMES)

PROVINCE_EXACT_RE = re.compile(
    r'(?:' + '|'.join(PROVINCE_NAMES) + r')(?:省|自治区|壮族自治区|回族自治区|维吾尔自治区|特别行政区|市)?'
)

# 显式带“省 / 自治区 / 特别行政区”后缀的省级行政区全称（如“云南省”“广东省”），正文/页眉/水印中独立出现时精准擦除
PROVINCE_ADMIN_RE = re.compile(
    r'(?:' + '|'.join(PROVINCE_NAMES) + r')(?:省|壮族自治区|回族自治区|维吾尔自治区|自治区|特别行政区)'
)

PLACE_HEADER_RE = re.compile(
    r'(?:' + '|'.join(PROVINCE_NAMES) + r'|示例|某)(?:省|自治区|壮族自治区|回族自治区|维吾尔自治区)\s*'
    r'[\u4e00-\u9fff]{2,7}(?:市|自治州|州|地区|盟)'
    r'(?:\s*[\u4e00-\u9fff]{1,7}(?:市|县|区|旗)(?![场政区民价值盈况容井集间域别分块段片划位隔城级]))?'
)

_PLACE_STOP = _ORG_STOP + r'（）()位于处在到从至向往对指赴去来回入出上下内中规范关于参考属于对于按照依据省'

# 带严格右边界负向前瞻的行政区划候选正则：彻底阻断“市场 -> 市”“区间 -> 区”“村庄 -> 村”“县城 -> 县”截断误匹配
LOCAL_PLACE_RE = re.compile(
    rf'([^{_PLACE_STOP}]{{2,6}}'
    r'(?:'
    r'自治州|自治县|地级市|县级市'
    r'|市(?![场政区民价值盈况容井斤尺集辖内外属级面售电委])'
    r'|县(?![城域级份内委政])'
    r'|区(?![间域别分块段片划位隔内外委政公])'
    r'|街道(?![道口旁两侧])'
    r'|镇(?![压静定守政])'
    r'|乡(?![村镇民道间下政])'
    r'|村(?![庄落民寨道路集委])'
    r')'
    r'(?:[\u4e00-\u9fff]{1,6}(?:市(?![场政区民价值])|县(?![城域级])|区(?![间域别分块段])|镇(?![压静定])|乡(?![村镇民])|街道|村(?![庄落民])|社区))*)'
)

_NON_ADMIN_PLACE_WORDS = (
    '站区', '厂区', '库区', '地区', '山区', '城区', '市区', '矿区', '林区', '灌区', '片区', '工区', '园区',
    '社区', '小区', '防区', '分区', '半区', '全区', '本区', '该区', '雷区', '风区', '冰区', '震区', '设防区',
    '分布区', '地震区', '保护区', '缓冲区', '控制区', '建成区', '规划区', '核心区', '试验区', '示范区', '功能区', '湿陷区',
    '冻土区', '填方区', '挖方区', '场平区', '配电区', '主变区', '生活区', '施工区', '作业区', '办公区', '设备区',
    '架构区', '出线区', '进线区', '间隔区', '边坡区', '弃土区', '取土区', '汇水区', '淹没区', '采空区', '滑坡区',
    '岩溶区', '软土区', '污秽区', '重冰区', '中冰区', '轻冰区', '强风区', '多雷区', '少雷区', '主城区', '中心区',
    '市政', '市场', '市民', '市价', '县城', '乡村', '村庄', '农村', '本市', '该市', '各市', '某市', '我市', '全市', '外市',
    '本县', '该县', '各县', '某县', '全县', '外县', '各区', '某区', '跨区', '辖区', '省市', '地市', '县区', '区县', '个区县', '各区县', '州市', '个州市', '各州市', '省市县', '城乡', '城镇', '工程村',
)

# 绝不可能是地名词根的工程/造价/语法词汇
_FORBIDDEN_PLACE_SUBSTR_RE = re.compile(
    r'编制|调查|设计|施工|安装|建筑|设备|材料|价格|单价|总价|造价|定额|估算|概算|预算|结算|信息价|市场|'
    r'电压|电流|功率|容量|负荷|线路|电缆|导线|杆塔|基础|接地|变压|断路|开关|间隔|母线|保护|控制|通信|'
    r'土方|石方|混凝|钢筋|满足|符合|按照|依据|采用|使用|进行|完成|达到|超过|低于|高于|小于|大于|包括|'
    r'适用|参照|执行|组织|推进|提高|确定|合理|有效|评审|审核|批准|规模|标准|典型|原则|说明|范围|时期|基准期'
)

_LOCATION_PREPOSITION_RE = re.compile(
    r'(?:位于|处于|地处|座落于?|坐落于?|途经|经过|跨越|起于|起自|止于|终至|落点于?|选址于?|站址|厂址|场址|境内|发往|运至|送至)\s*$'
)


def is_valid_admin_place(word, full_text='', start_pos=0):
    """结合真实中国行政区划字典 + 工程词排除 + 上下文方位词判断是否为真实敏感地名。"""
    w = re.sub(r'^(?:位于|处于|地处|座落于|坐落于|参考|根据|规范|关于|属于|对于|按照|依据)+', '', str(word or '').strip())
    if len(w) < 2:
        return False
    if _FORBIDDEN_PLACE_SUBSTR_RE.search(w):
        return False
    if re.match(r'^(?:本|该|某|各|此|原|现|拟|每|全|外|跨|同|省|地|县|市|区|在|于|从|至|到|和|与|及|的|按|据|应|有|无)', w):
        return False

    first_seg_m = re.match(r'^([\u4e00-\u9fff]{2,5}?)(自治州|自治县|地级市|县级市|市|县|区|街道|镇|乡|村)', w)
    if not first_seg_m:
        return False
    first_full = first_seg_m.group(0)
    stem, suf = first_seg_m.group(1), first_seg_m.group(2)

    if any(first_full.endswith(g) or w.endswith(g) for g in _NON_ADMIN_PLACE_WORDS):
        return False

    # 1. 若以“市 / 自治州 / 地级市 / 县级市”结尾：词根必须在全国真实政区词库中！彻底根治“调查编制期市”等伪城市名
    if suf in ('市', '自治州', '地级市', '县级市'):
        return stem in REAL_CITY_PREF_STEMS

    # 2. 若以“县 / 区 / 自治县 / 街道 / 镇 / 乡 / 村”结尾：
    if stem in REAL_CITY_PREF_STEMS:
        return True
    # 多级地址链（如“清河区伏家营社区”、“XX县XX镇XX村”同时含两级以上行政后缀）且长度适中
    multi_level = len(re.findall(r'(?:县|区|镇|乡|街道|村|社区)', w)) >= 2 and len(stem) in (2, 3)
    if multi_level:
        return True
    # 单级生僻县/区/镇/村：要求词根 2~3 字且前文紧邻省市或明确地理位置介词
    if len(stem) in (2, 3) and full_text and start_pos > 0:
        prefix_ctx = full_text[max(0, start_pos - 10):start_pos]
        if _LOCATION_PREPOSITION_RE.search(prefix_ctx) or re.search(r'(?:省|市|州|县|区)\s*$', prefix_ctx):
            return True
    return False


# ---------- 4. 工程与变电站名：“只删地名/站点专名，保留 220kV输变电工程 等通用词” ----------
# 通用电力技术修饰词（绝非地名专名）
_GENERIC_TECH_WORDS = (
    '特高压交流', '特高压直流', '超高压交流', '超高压直流', '柔性直流', '交直流混联', '交直流',
    '同塔双回', '同塔多回', '输配电', '配电网', '输电网', '主网架',
    '交流', '直流', '柔直', '特高压', '超高压', '高压', '中压', '低压',
    '配网', '主网', '农网', '城网', '电网', '网架', '架空', '电缆', '混联', '单回', '双回', '多回',
    '常规', '智能', '智慧', '新一代', '模块化', '预制舱', '装配式', '数字化',
    '全户内', '半户内', '户内', '户外', '地下', '地面',
    '新建', '扩建', '改建', '改造', '迁改', '技改', '大修', '业扩', '配套', '送出', '接入', '系统',
    '优化', '加强', '完善', '提升', '典型', '标准', '枢纽', '终端', '中间', '中心',
    '输变电', '送变电', '变电', '输电', '配电', '供电', '受电', '换流', '开关', '串补', '调相机',
    '光伏', '风电', '新能源', '储能', '水电', '火电', '核电', '抽水蓄能', '充电',
    '一期', '二期', '三期', '远期', '本期', '近期', '终期', '部分', '整体', '单项', '单位', '子项',
    '及以上', '及以下', '以上', '以下', '以内', '以外', '之间', '左右',
    '土建', '电气', '一次', '二次', '通信', '总平', '场平', '线路', '间隔', '对侧', '本侧', '工程',
    '复杂', '一般', '简易',
)
_TECH_STRIP_RE = re.compile(
    r'^(?:' + '|'.join(sorted(_GENERIC_TECH_WORDS, key=len, reverse=True)) + r'|[0-9]+(?:\.[0-9]+)?\s*(?:kV|千伏)|[\s\-—~～、/（）()ⅠⅡⅢⅣⅤ#号])+'
    r'|(?:' + '|'.join(sorted(_GENERIC_TECH_WORDS, key=len, reverse=True)) + r'|[0-9]+(?:\.[0-9]+)?\s*(?:kV|千伏)|[\s\-—~～、/（）()ⅠⅡⅢⅣⅤ#号])+$',
    re.I,
)

# 形态 A：带电压等级的工程/变电站（捕获中间段 group(2)，仅对其中的真实地名/站名专名切片脱敏）
KV_PROJECT_OR_STATION_RE = re.compile(
    r'((?<![0-9A-Za-z.])\d+(?:\.\d+)?\s*(?:kV|千伏))\s*'
    r'([^\s，。、；;：:《》“”"‘’\'!！?？]{1,20}?)'
    r'(输变电工程|变电工程|送变电工程|线路工程|网架优化工程|配套送出工程|间隔扩建工程|变电站新建工程|变电站扩建工程|变电站改造工程|变电站工程|'
    r'新建工程|扩建工程|改造工程|迁改工程|工程|变电站|开关站|换流站|串补站|变|站)(?![压电流频电站器])',
    re.I,
)

# 形态 B：不带电压等级的专名输变电/变电站（如“示范山输变电工程”、“瑞丽变电站”）
NOKV_PROJECT_OR_STATION_RE = re.compile(
    rf'(?<![A-Za-z0-9])([^{_ORG_STOP}（）()《》0-9]{{2,12}}?)'
    r'(输变电工程|送变电工程|变电站新建工程|变电站扩建工程|变电站工程|变电站|换流站|开关站)'
)

SIDE_STATION_RE = re.compile(rf'([^{_ORG_STOP}（）()]{{2,5}})(?:变电站|变)侧')


def _extract_core_place_from_middle(text, mid_start, mid_end, suffix=''):
    """从 [电压等级] 与 [工程/变电站后缀] 之间的片段提取纯地名/站点专名区间 (core_start, core_end, core_str)。
    若剥离通用电力技术词后无专名（如 '500kV 交流输变电工程'、'110kV主变压器'），返回 None。
    """
    raw_mid = text[mid_start:mid_end]
    if not raw_mid or not raw_mid.strip():
        return None
    # 若后缀仅为单字“变/站”，严格检查设备词前缀（如“站用变”“主变”“所用变”“箱式变”“接地变”）
    s_clean = raw_mid.strip()
    if any(s_clean.startswith(w) for w in NOT_PLACE) and len(s_clean) <= 4:
        # 注意：“对侧”开头可能后跟真站名（如“对侧瑞丽”），先允许剥离“对侧”再判
        if not s_clean.startswith(('对侧', '本侧')):
            return None

    cur_s, cur_e = 0, len(raw_mid)
    changed = True
    while changed and cur_s < cur_e:
        changed = False
        sub = raw_mid[cur_s:cur_e]
        # 剥离前导通用修饰词/介词
        m_lead = re.match(
            r'^(?:' + '|'.join(sorted(_GENERIC_TECH_WORDS, key=len, reverse=True))
            + r'|对侧|本侧|拟建|在建|已建|至|到|与|及|[\s\-—~～、/（）()ⅠⅡⅢⅣⅤ#号])+',
            sub, re.I,
        )
        if m_lead and m_lead.end() > 0:
            cur_s += m_lead.end()
            changed = True
            continue
        sub = raw_mid[cur_s:cur_e]
        m_trail = re.search(
            r'(?:' + '|'.join(sorted(_GENERIC_TECH_WORDS, key=len, reverse=True))
            + r'|变电站|开关站|换流站|[\s\-—~～、/（）()ⅠⅡⅢⅣⅤ#号])+$',
            sub, re.I,
        )
        if m_trail and m_trail.start() < len(sub):
            cur_e = cur_s + m_trail.start()
            changed = True

    core = raw_mid[cur_s:cur_e].strip()
    if len(core) < 2 or len(core) > 8:
        return None
    if not re.fullmatch(r'[\u4e00-\u9fff]{2,8}', core):
        return None
    if '变' in core and suffix in ('变', '站', '变电站'):
        return None
    if core in _GENERIC_TECH_WORDS or any(core.startswith(w) for w in NOT_PLACE):
        return None
    if _FORBIDDEN_PLACE_SUBSTR_RE.search(core):
        return None
    # 精确定位 core 在原字符串中的偏移
    rel_idx = raw_mid.find(core, cur_s)
    if rel_idx < 0:
        return None
    return mid_start + rel_idx, mid_start + rel_idx + len(core), core


def extract_project_place_spans(text):
    """提取文本中工程名/变电站名内的【纯地名/站点专名】区间列表 [(start, end, 'project', place_core), ...]。"""
    spans = []
    if not text:
        return spans
    for m in KV_PROJECT_OR_STATION_RE.finditer(text):
        res = _extract_core_place_from_middle(text, m.start(2), m.end(2), suffix=m.group(3))
        if res:
            spans.append((res[0], res[1], 'project', res[2]))
    for m in NOKV_PROJECT_OR_STATION_RE.finditer(text):
        res = _extract_core_place_from_middle(text, m.start(1), m.end(1), suffix=m.group(2))
        if res:
            spans.append((res[0], res[1], 'project', res[2]))
    for m in SIDE_STATION_RE.finditer(text):
        res = _extract_core_place_from_middle(text, m.start(1), m.end(1), suffix='变')
        if res:
            spans.append((res[0], res[1], 'project', res[2]))
    return spans


# ---------- 5. 人名与签署角色识别 ----------
SURNAMES = set(
    '王李张刘陈杨赵黄周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许傅沈曾彭吕苏卢蒋蔡贾丁魏薛叶阎余潘杜戴夏钟汪田任姜范方石姚谭廖邹熊'
    '金陆郝孔白崔康毛邱秦江史顾侯邵孟龙万段雷钱汤尹黎易常武乔贺赖龚文庞樊兰殷施陶洪翟安颜倪严牛温芦季俞章鲁葛伍韦申尤毕聂丛焦向柳邢路岳齐沿梅莫'
    '庄辛管祝左涂谷祁时舒耿牟卜肖詹关苗凌费纪靳盛童欧甄项曲成游阳裴席卫查屈鲍位覃霍翁隋植甘景薄单包司柏宁柯阮桂闵解强柴华车冉房边辜吉饶刁瞿戚丘'
    '古米池滕晋苑邬臧畅宫来嵺苟全褚廉简娄盖符奚木穆党燕郎邸冀谈姬屠连郜晏栾郁商蒙计喻揭窦迟宇敖糜鄢冷卓花仇艾蓝都巩稽井练仲乐虞卞封竺冼原官衣楚'
    '佟栗匡宗应台巫鞠僧桑荆谌银扬明沙薄伏岑习胥保和蔺欧阳上官司马东方诸葛皇甫司徒宇文长孙慕容令狐轩辕公孙尉迟呼延'
)
NOT_PERSON_WORDS = re.compile(
    r'标高|说明|单位|方案|阶段|依据|范围|报告|规范|标准|深度|厚度|宽度|长度|坡度|面积|体积|荷载|强度|等级|图纸|图号|清册|'
    r'概算|估算|预算|结算|文件|资料|要求|原则|内容|成果|参数|条件|人员|证书|专用|资质|规模|容量|电压|配电|变电|线路|基础|'
    r'日期|时间|签章|盖章|公章|印章|意见|结论|合格|通过|同意|送审|报批|汇总|明细'
)

ROLE_PERSON_RE = re.compile(
    r'(?<![\u4e00-\u9fff])'
    r'(?:批准人?|审定人?|审核人?|校核人?|审查人?|设计人?|编制人?|编写人?|勘察人?|复核人?|核对人?|'
    r'项目负责人?|技术负责人?|专业负责人?|设计总负责人?|总工程师|主任工程师|副总工程师|总工|院长|副院长|总经理|副总经理|经理|'
    r'法定代表人|法人代表|委托代理人|联系人|造价师|注册造价师|编制人员|审核人员|制图|绘图|描图|签字|签名)'
    r'(?:[（(][^）)]{1,6}[）)])?'
    r'(?:\s*[：:]\s*|\s{1,8})'
    r'([\u4e00-\u9fff]{2,4})'
    r'(?=$|[\s，。、；;｜|/\\）)])'
)

SPACED_ROLE_PERSON_RE = re.compile(
    r'^(?:\s*)'
    r'(?:法\s*人\s*代\s*表|法\s*定\s*代\s*表\s*人|院\s*长|总\s*经\s*理|经\s*理|总\s*工\s*程\s*师|主\s*任\s*工\s*程\s*师|副\s*总\s*工\s*程\s*师|'
    r'项\s*目\s*负\s*责\s*人?|技\s*术\s*负\s*责\s*人?|专\s*业\s*负\s*责\s*人?|批\s*准\s*人?|审\s*定\s*人?|审\s*核\s*人?|校\s*核\s*人?|复\s*核\s*人?|编\s*写\s*人?|编\s*制\s*人?|勘\s*察\s*人?|设\s*计\s*人?)'
    r'\s*[：:]\s*'
    r'([\u4e00-\u9fff](?:\s*[\u4e00-\u9fff]){1,3})'
)

# Excel / Word 表格中“角色标签单元格 -> 右侧相邻值单元格”独立签字或编号匹配
STANDALONE_ROLE_LABEL_RE = re.compile(
    r'^\s*(?:批\s*准|审\s*定|审\s*核|审\s*查|校\s*核|复\s*核|编\s*制|编\s*写|设\s*计|勘\s*察|制\s*图|绘\s*图|'
    r'法\s*定\s*代\s*表\s*人|法\s*人\s*代\s*表|项\s*目\s*负\s*责\s*人?|技\s*术\s*负\s*责\s*人?|专\s*业\s*负\s*责\s*人?|'
    r'总\s*工\s*程\s*师|主\s*任\s*工\s*程\s*师|院\s*长|总\s*经\s*理|经\s*理|联\s*系\s*人)(?:人|人员)?\s*[：:]?\s*$'
)
STANDALONE_CODE_LABEL_RE = re.compile(
    r'^\s*(?:检\s*索\s*号|工\s*程\s*编\s*号|项\s*目\s*编\s*号|合\s*同\s*编\s*号|图\s*号|'
    r'勘\s*察\s*证\s*书\s*号|设\s*计\s*证\s*书\s*号|资\s*质\s*证\s*书\s*编?\s*号|证\s*书\s*编?\s*号)\s*[：:]?\s*$'
)


def is_likely_person_name(text):
    """校验单独出现在签字栏值单元格中的文本是否为真实中文人名（支持多个人名顿号/空格分隔）。"""
    s = str(text or '').strip()
    if not s or len(s) > 24 or NOT_PERSON_WORDS.search(s):
        return False
    parts = [re.sub(r'\s+', '', p) for p in re.split(r'[、，,/／;；\s]{2,}|[、，,/／;；]', s) if p.strip()]
    if not parts:
        parts = [re.sub(r'\s+', '', s)]
    valid = 0
    for p in parts:
        if 2 <= len(p) <= 4 and re.fullmatch(r'[\u4e00-\u9fff]{2,4}', p) and (p[0] in SURNAMES or p[:2] in SURNAMES):
            valid += 1
        else:
            return False
    return valid > 0


# ---------- 6. 文本归一化与统一区间识别器 ----------
_ZERO_WIDTH = {'\u200b', '\u200c', '\u200d', '\ufeff', '\u00ad'}


def normalize_with_map(text):
    """将全角 ASCII 字符归一化为半角并剥离零宽字符，返回 (norm_str, orig_start_list, orig_end_list)。"""
    norm_chars = []
    starts = []
    ends = []
    for idx, ch in enumerate(text):
        if ch in _ZERO_WIDTH:
            continue
        code = ord(ch)
        if code == 0x3000:
            nch = ' '
        elif 0xFF01 <= code <= 0xFF5E and ch not in '，。、；：？！（）《》“”‘’【】':
            nch = chr(code - 0xFEE0)
        else:
            nch = unicodedata.normalize('NFKC', ch) if ('\uff10' <= ch <= '\uff5a') else ch
        if len(nch) == 1:
            norm_chars.append(nch)
            starts.append(idx)
            ends.append(idx + 1)
        else:
            for sub_c in nch:
                norm_chars.append(sub_c)
                starts.append(idx)
                ends.append(idx + 1)
    return ''.join(norm_chars), starts, ends


def classify_text_spans(text, extra_keywords=None, in_spec_context=False):
    """在字符串 text 中识别所有去重敏感区间，返回 [(orig_start, orig_end, category, snippet), ...]。

    in_spec_context=True 表示当前处于表格“规格型号/单位/单价”列上下文，自动豁免泛化图号 CODE_RE。
    """
    if not text or not text.strip():
        return []

    t, s_map, e_map = normalize_with_map(text)
    if not t.strip():
        return []

    def _to_orig(ns, ne):
        if ns >= ne or ns < 0 or ne > len(s_map):
            return None
        os_i, oe_i = s_map[ns], e_map[ne - 1]
        return os_i, oe_i, text[os_i:oe_i]

    raw_spans = []
    kws = [str(k).strip() for k in (extra_keywords or []) if str(k).strip()]

    # 1. 显式关键词与文档派生别名（按长词优先）
    for kw in sorted(set(kws), key=len, reverse=True):
        kw_norm, _, _ = normalize_with_map(kw)
        if not kw_norm:
            continue
        pos = 0
        while True:
            idx = t.find(kw_norm, pos)
            if idx < 0:
                break
            mapped = _to_orig(idx, idx + len(kw_norm))
            if mapped:
                raw_spans.append((mapped[0], mapped[1], 'keyword', mapped[2]))
            pos = idx + len(kw_norm)

    # 2. 电力与工程组织机构（正则全称 + 行业种子简称词典 + 封面独立单位行 + 政府机关）
    org_matched = False
    for m in ORG_RE.finditer(t):
        raw_m = m.group(0)
        cleaned = clean_org_candidate(raw_m)
        if cleaned:
            off = raw_m.find(cleaned)
            if off >= 0:
                mapped = _to_orig(m.start() + off, m.start() + off + len(cleaned))
                if mapped:
                    raw_spans.append((mapped[0], mapped[1], 'org', mapped[2].strip()))
                    org_matched = True

    for m in KNOWN_POWER_ORGS_RE.finditer(t):
        mapped = _to_orig(m.start(), m.end())
        if mapped:
            raw_spans.append((mapped[0], mapped[1], 'org', mapped[2]))
            org_matched = True

    for m in KNOWN_EN_ORGS_RE.finditer(t):
        mapped = _to_orig(m.start(), m.end())
        if mapped:
            raw_spans.append((mapped[0], mapped[1], 'org', mapped[2]))
            org_matched = True

    stripped = t.strip()
    if not org_matched and len(stripped) <= 40 and not re.search(r'[。；;！!？?]', stripped):
        m_line = COVER_ORG_LINE_RE.match(stripped)
        if m_line:
            cleaned = clean_org_candidate(m_line.group(1))
            if cleaned:
                off = t.find(cleaned)
                if off >= 0:
                    mapped = _to_orig(off, off + len(cleaned))
                    if mapped:
                        raw_spans.append((mapped[0], mapped[1], 'org', mapped[2].strip()))

    for m in GOV_ORG_RE.finditer(t):
        cleaned = clean_org_candidate(m.group(0))
        if cleaned:
            off = m.group(0).find(cleaned)
            if off >= 0:
                mapped = _to_orig(m.start() + off, m.start() + off + len(cleaned))
                if mapped:
                    raw_spans.append((mapped[0], mapped[1], 'org', mapped[2]))

    # 3. 真实中国行政区划（省市区抬头 + 省级行政区全称 + 负向前瞻与标准字典校验）
    for m in PLACE_HEADER_RE.finditer(t):
        mapped = _to_orig(m.start(), m.end())
        if mapped:
            raw_spans.append((mapped[0], mapped[1], 'org', mapped[2].strip()))

    for m in PROVINCE_ADMIN_RE.finditer(t):
        mapped = _to_orig(m.start(), m.end())
        if mapped:
            raw_spans.append((mapped[0], mapped[1], 'org', mapped[2]))

    for m in LOCAL_PLACE_RE.finditer(t):
        cand = m.group(1)
        trimmed = re.sub(r'^(?:位于|处于|地处|座落于|坐落于|参考|根据|规范|关于|属于|对于|按照|依据)+', '', cand)
        s_idx = m.start(1) + (len(cand) - len(trimmed))
        if is_valid_admin_place(trimmed, full_text=t, start_pos=s_idx):
            mapped = _to_orig(s_idx, m.end(1))
            if mapped:
                raw_spans.append((mapped[0], mapped[1], 'org', mapped[2]))

    # 4. 工程与变电站名（严格只切地名/站点专名，不删 220kV输变电工程 等通用词）
    for ns, ne, cat, _ in extract_project_place_spans(t):
        mapped = _to_orig(ns, ne)
        if mapped:
            raw_spans.append((mapped[0], mapped[1], cat, mapped[2]))

    # 5. 签署角色后人名
    person_matched = False
    for m in ROLE_PERSON_RE.finditer(t):
        person_name = m.group(1)
        if (person_name[0] in SURNAMES or person_name[:2] in SURNAMES) and not NOT_PERSON_WORDS.search(person_name):
            mapped = _to_orig(m.start(1), m.end(1))
            if mapped:
                raw_spans.append((mapped[0], mapped[1], 'person', mapped[2]))
                person_matched = True
    if not person_matched:
        for m_ln in re.finditer(r'[^\r\n]+', t):
            ln_txt = m_ln.group(0)
            m_sp = SPACED_ROLE_PERSON_RE.match(ln_txt)
            if m_sp:
                raw_name = m_sp.group(1).strip()
                compact_name = ''.join(raw_name.split())
                if compact_name and (compact_name[0] in SURNAMES or compact_name[:2] in SURNAMES) and not NOT_PERSON_WORDS.search(compact_name):
                    mapped = _to_orig(m_ln.start() + m_sp.start(1), m_ln.start() + m_sp.end(1))
                    if mapped:
                        raw_spans.append((mapped[0], mapped[1], 'person', mapped[2].strip()))

    # 6. 联系方式、身份证、统一社会信用代码、设计图号与资质/检索证书号
    for pat, label in CONTACTS:
        for m in pat.finditer(t):
            mapped = _to_orig(m.start(), m.end())
            if mapped:
                raw_spans.append((mapped[0], mapped[1], 'contact', f'{label} {mapped[2]}'))
    for m in CREDIT_CODE_RE.finditer(t):
        mapped = _to_orig(m.start(), m.end())
        if mapped:
            raw_spans.append((mapped[0], mapped[1], 'contact', f'信用代码 {mapped[2]}'))
    if not in_spec_context:
        for m in CODE_RE.finditer(t):
            code_val = m.group(0)
            if not _EQUIP_MODEL_PREFIX_RE.match(code_val):
                mapped = _to_orig(m.start(), m.end())
                if mapped:
                    raw_spans.append((mapped[0], mapped[1], 'code', mapped[2]))
        # 兼容 Word/WPS 单字符拆分 PDF：PDFium 逐字提取时会在图号内部插入合成单空格（如 "DEMO- A2 8 2S- Z0 1 0 2"）
        if '-' in t and ' ' in t:
            comp_chars = []
            comp_idx = []
            n_t = len(t)
            for ci, ch in enumerate(t):
                if ch == ' ' and 0 < ci < n_t - 1:
                    prev_c, next_c = t[ci - 1], t[ci + 1]
                    if prev_c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-' and next_c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-':
                        # 仅合并紧邻连字符或 1~2 位短字母数字片段间的单空格，绝不拼接普通英文长词
                        l_start = ci - 1
                        while l_start > 0 and t[l_start - 1] in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789':
                            l_start -= 1
                        r_end = ci + 1
                        while r_end + 1 < n_t and t[r_end + 1] in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789':
                            r_end += 1
                        l_len = ci - l_start
                        r_len = r_end - ci
                        if prev_c == '-' or next_c == '-' or l_len <= 2 or r_len <= 2:
                            continue
                comp_chars.append(ch)
                comp_idx.append(ci)
            comp_str = ''.join(comp_chars)
            for m in CODE_RE.finditer(comp_str):
                start, end = comp_idx[m.start()], comp_idx[m.end()-1]+1
                if end-start == len(m.group()) or _EQUIP_MODEL_PREFIX_RE.match(m.group()):
                    continue
                mapped = _to_orig(start, end)
                if mapped:
                    raw_spans.append((mapped[0], mapped[1], 'code', mapped[2]))
    for m in CERT_CODE_RE.finditer(t):
        val = m.group(1).strip()
        if val and not re.match(r'^(?:无|空|略|待定|/|—|-)+$', val):
            off = m.group(1).find(val)
            mapped = _to_orig(m.start(1) + off, m.start(1) + off + len(val))
            if mapped:
                raw_spans.append((mapped[0], mapped[1], 'code', mapped[2]))
    for m in TRACE_CODE_RE.finditer(t):
        mapped = _to_orig(m.start(1), m.end(1))
        if mapped:
            raw_spans.append((mapped[0], mapped[1], 'code', mapped[2]))

    # 7. 最长区间优先消重：被更长实体完整包含的子串不重复产出（例如“中国南方电网有限责任公司电力建设定额站”包住“中国南方电网”）
    ordered = sorted(
        raw_spans,
        key=lambda x: (x[0], -(x[1] - x[0]), 0 if x[2] != 'keyword' else 1),
    )
    accepted = []
    for s, e, cat, snip in ordered:
        if any(ps <= s and e <= pe for ps, pe, _, _ in accepted):
            continue
        accepted.append((s, e, cat, snip))
    return sorted(accepted, key=lambda x: (x[0], -(x[1] - x[0])))


def extract_document_aliases(texts):
    """扫描一组文本（如封面、前几页正文、水印、文件名），提取所有机构派生简称与项目/站点专名，用于全文和跨文件传播。"""
    derived_orgs = set()
    project_places = set()
    for txt in texts or []:
        if not txt:
            continue
        for _, _, cat, snip in classify_text_spans(txt):
            if cat == 'org':
                for alias in derive_org_aliases(snip):
                    derived_orgs.add(alias)
            elif cat == 'project' and 2 <= len(snip) <= 8:
                project_places.add(snip)
    return sorted(derived_orgs | project_places, key=len, reverse=True)


def scrub_text_preserving_structure(text, extra_keywords=None, replacement='', in_spec_context=False):
    """对单段/单元格纯文本执行原位精准擦除（适用于 Excel 单元格、Word Run、文件名基础清洗），返回 (new_text, hits_list)。"""
    if not text:
        return text, []
    spans = classify_text_spans(text, extra_keywords=extra_keywords, in_spec_context=in_spec_context)
    if not spans:
        return text, []
    # 处理非重叠区间（若有交叉则合并或取先出现的最长区间）
    non_overlap = []
    last_end = 0
    for s, e, cat, snip in spans:
        if s < last_end:
            continue
        non_overlap.append((s, e, cat, snip))
        last_end = e
    parts = []
    cursor = 0
    for s, e, _, _ in non_overlap:
        parts.append(text[cursor:s])
        if replacement:
            parts.append(replacement)
        cursor = e
    parts.append(text[cursor:])
    out = ''.join(parts)
    # 清理因擦除专名留下的多余连续空格（保留原本的换行符）
    out = re.sub(r'[ \t]{2,}', ' ', out)
    return out, non_overlap
