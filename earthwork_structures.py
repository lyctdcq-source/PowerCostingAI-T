"""土石方数智化算量 · 场平后建构筑物三维建模（含地下）、核心图纸精简筛选与跨项目 CAD 自动识别（纯本机规则，不调用在线模型）。

核心能力：
1. 最小必选核心图纸筛选（scan_drawings）：
   - 自动排除输电线路塔基、对侧变电站扩建、站外道路、站外给排水、二次接线等无关卷册；
   - 区分 `core`（必选核心图，约 15~22 份，决定 99% 二次开挖与换填量）与 `aux`（单件支架/配筋/立面等辅助详图，默认折叠）；
   - 同时兼容“单页拆图 PDF”（一图一文件）和“整册合并多页 PDF”（一卷册一文件，如其他设计院出图习惯）。
2. 跨项目总平面 CAD 矢量 + 离线 OCR 自动识别建模（auto_extract_structures）：
   - 根据当前场平模型 `model['platform']` 自动解算站区尺寸 `(W, L)`；
   - 在新项目的《总平面/竖向布置图》PDF（或清洗成果 DXF）中自动识别站区围墙边界与比例尺，提取 `WALL/COLUMN/建筑/基础` 平面轮廓；
   - 结合本机离线 OCR 标注定位（自动过滤“预留/远景/本期不上”）与各单体《基础图/总说明》文本中的埋深、层高、持力层换填规则，自动生成新项目的三维建构筑物参数表。
3. 支持前端可视化增删改参数校验、独立基础柱网自动重排与按工程目录持久化（normalize_structures / load_or_extract / save_custom）。
"""
from pathlib import Path
import copy
import json
import math
import re

import earthwork_clean as eclean
import earthwork_geom as geom
import earthwork_pdf as epdf

CUSTOM_FILENAME = 'structures.json'

# 1. 完全排除：不属于本站场平范围内二次开挖的卷册目录/文件名
EXCLUDE_DIR_RE = re.compile(
    r'线路部分|对侧|扩建间隔|变电二次|系统通信|配网部分|'
    r'进站道路|Z0202|T0501|T0502|站外给排水|S0108|厂家回函|空调通风|N0101|灭火器|S0107|'
    r'变频生活给水|S0103|消火栓系统|S0105|水喷雾|S0106|照明部分|D0110|D0111|D0112|D0113|'
    r'防雷接地|D0109|站用电|D0107|无功补偿|D0106|强制性条文|意见回复|脱敏测试'
)
EXCLUDE_FILE_RE = re.compile(
    r'目录|强制性条文|门窗表|楼梯|屋面.*配筋|二层.*配筋|三层.*配筋|一层梁配筋|柱配筋|墙身大样|'
    r'卫生间|蓄电池|屏位|落水管|雨水口|钢爬梯|构件|节点详图|梁详图|柱详图|柱通用|透视图|'
    r'安装图|组装图|接线图|清册|材料表|回复函|说明）泰开|铁丝网|监测点|机耕道|站外挡土墙'
)

DRAWING_GROUPS = (
    ('site_plan', '一、总平面与土建总说明', '确定全站建构筑物平面坐标定位、室内外高差，以及天然持力层与超深换填原则'),
    ('buildings', '二、站内建筑物（仅需基础图+剖面图）', '每栋建筑仅需 1 张基础平面图（定独基/筏板尺寸埋深）+ 1 张剖面图（定层高）；整册合并 PDF 直接入选'),
    ('main_trans', '三、主变基础、深基坑油池与电容器', '提取主变筏板及排油坑、深埋地下事故油池（危大深基坑）、污水处理池与电容器板基'),
    ('outdoor_110', '四、110kV 配电装置场地基础总图', '仅需构架基础布置总图 + 设备支架基础布置总图（附表已含各基础尺寸及换填量，无需翻单件详图）'),
    ('outdoor_220', '五、220kV/高压配电装置场地基础总图', '仅需高压场地构架基础布置总图 + 设备支架基础布置总图（110kV/35kV 变电站无此项属正常）'),
    ('trenches_wall', '六、全站户外主干电缆沟详图', '提取全站纵横主干电缆沟断面深宽及填方区垫层做法（围墙、照明等零星基础可忽略或归入辅助参考）'),
)


def compute_platform_size(platform_pts):
    """由 model['platform'] 多边形顶点解算站区有向包围盒尺寸 [宽 W_east, 长 L_south]（单位 m）。"""
    if not platform_pts or len(platform_pts) < 3:
        return [223.50, 161.00]
    best_l, ux, uy = 0.0, 1.0, 0.0
    n = len(platform_pts)
    for i in range(n):
        x1, y1 = platform_pts[i]
        x2, y2 = platform_pts[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        ln = math.hypot(dx, dy)
        if ln > best_l:
            best_l, ux, uy = ln, dx / ln, dy / ln
    if ux < 0:
        ux, uy = -ux, -uy
    vx, vy = uy, -ux
    us = [e * ux + no * uy for e, no in platform_pts]
    vs = [e * vx + no * vy for e, no in platform_pts]
    return [round(max(us) - min(us), 2), round(max(vs) - min(vs), 2)]


def _pdf_page_count_fast(pdf_path):
    try:
        doc = epdf.open_pdf(pdf_path)
        try:
            return len(doc)
        finally:
            doc.close()
    except Exception:
        return 1


def _is_combined_volume_pdf(fname, pages):
    """判断是否为其他设计院常见的“整册多页合并 PDF”（如 `T0201 主控通信楼结构施工图.pdf`，页数 >= 4）。"""
    if pages < 4:
        return False
    # 若文件名已明确是单张详图（如 01-说明、08-立面图），则不是整册合并包
    if re.match(r'^\d{1,2}[\s_-]', fname) and not re.search(r'施工图\.pdf$|结构图\.pdf$|建筑图\.pdf$|总说明\.pdf$', fname, re.I):
        return False
    return True


def _classify_pdf(rel_str, fname, pdf_path=None):
    """返回 (gid, role, structure_id, tier, core_slot) 或 None。

    tier: 'core' 为必选核心图（计入主清单），'aux' 为辅助详图（默认折叠）。
    core_slot: 同一构件同一用途只保留最佳 1 份核心图，避免多张剖面或副本重复膨胀。
    """
    s = f'{rel_str}/{fname}'
    # 《复杂岩土专题报告》中的附图多与正式施工图重复，仅当主目录缺失时兜底，优先级放为 aux
    is_geotech_copy = '复杂岩土' in rel_str

    # ---------- 1. 总平面、竖向与土建总说明（仅匹配总图目录，避免子建筑分册结构说明抢占槽位）
    if re.search(r'Z0101|Z0102|Z0201|D0101|总图部分|总平面|土建.*总说明', s):
        if re.search(r'土建总平面.*竖向|竖向布置图', fname):
            return ('site_plan', '【必选】全站建构筑物平面坐标与竖向标高定位', 'site',
                    'aux' if is_geotech_copy else 'core', 'site_vertical')
        if re.search(r'土建.*总说明书', fname):
            return ('site_plan', '【必选】天然持力层判定与 C20 超深换填原则', 'site', 'core', 'site_spec')
        if re.search(r'土方平衡图|场平竖向', fname):
            return ('site_plan', '场平一次挖填方格网，仅供核对', 'site', 'aux', '')
        if re.search(r'总平面及交通|站区土建总平面|电气总平面|护坡挡墙布置图', fname):
            return ('site_plan', '总平面道路/电气/边坡参考图', 'site', 'aux', '')
        if re.search(r'大门|照明灯基础|消防小室', fname):
            return ('trenches_wall', '大门及站区零星附属基础（占比<1%）', 'cable_trenches', 'aux', '')

    # ---------- 1b. 大门、照明灯基础、消防小室（无论位于总图目录还是建筑物目录，均归入附属辅助图，避免被漏掉）
    if re.search(r'大门|照明灯基础|消防小室', fname):
        return ('trenches_wall', '大门及站区零星附属基础（占比<1%）', 'cable_trenches', 'aux', '')

    # ---------- 2. 户外电缆沟与围墙
    if re.search(r'Z0103|T0601|电缆沟|围墙', s):
        if re.search(r'户外电缆沟详图|电缆沟平面布置|电缆沟施工图', fname):
            return ('trenches_wall', '【必选】全站户外电缆沟标准断面深宽与垫层做法', 'cable_trenches', 'core', 'trench_main')
        if re.search(r'围墙|过公路电缆沟|电缆沟设计说明|电缆井', fname):
            return ('trenches_wall', '围墙及过路沟/电缆井辅助详图', 'cable_trenches', 'aux', '')

    # ---------- 3. 站内建筑物（通用匹配，兼容主控楼/综合楼/配电室/GIS室/巡维楼/水池泵房/警传门卫及整册合并 PDF）
    bldg_defs = (
        ('ctrl_bldg', r'T0101|T0201|主控|通信楼|综合楼|生产综合', '主控通信楼/综合楼'),
        ('sw_10kv', r'T0102|T0202|配电装置室|配电楼|GIS室|开关室|10kV.*室|35kV.*室', '配电装置室/开关室'),
        ('maint_bldg', r'X0101|X0102|巡维|运维|值班楼', '巡维中心楼'),
        ('fire_pool', r'T0103|T0203|消防泵房|消防水池', '消防水池及泵房'),
        ('guard_room', r'T0104|T0204|警传室|门卫|传达室', '警传室/门卫'),
    )
    for sid, pat, label in bldg_defs:
        if re.search(pat, s, re.I):
            tier_base = 'aux' if is_geotech_copy else 'core'
            # (a) 基础平面布置图 / 水池结构图 —— 最核心必选图
            if re.search(r'基础平面|基础图|基础及拉梁|基础、拉梁|水池结构施工图|承台平面|桩位平面', fname):
                sub_key = 'pool' if '水池结构' in fname else 'found'
                return ('buildings', f'【必选】{label} · 地下基础平面与埋深图', sid, tier_base, f'{sid}_{sub_key}')
            # (b) 配电室室内电缆沟平面图 —— 室内沟槽挖方必选
            if sid == 'sw_10kv' and re.search(r'沟道平面', fname):
                return ('buildings', f'【必选】{label} · 室内电缆沟道平面图', sid, tier_base, f'{sid}_trench')
            # (c) 建筑剖面图（每栋只选 1 张代表剖面看层高与室内外高差，立面图归入 aux）
            if re.search(r'剖面', fname) and not re.search(r'大样|框架梁', fname):
                return ('buildings', f'【必选】{label} · 地上层高与室内外高差剖面', sid, tier_base, f'{sid}_sec')
            # (d) 兼容其他项目“整册多页合并 PDF”（如《主控楼结构施工图.pdf》共 12 页）
            if pdf_path and _is_combined_volume_pdf(fname, _pdf_page_count_fast(pdf_path)):
                vkind = 'struct' if re.search(r'结构|T02|X0102|J0', s) else 'arch'
                return ('buildings', f'【必选·整册】{label}合并施工图册', sid, tier_base, f'{sid}_vol_{vkind}')
            # (e) 其余说明、一层平面、立面、基础大样、地梁配筋归为辅助详图
            if re.search(r'说明|平面|立面|大样|地梁|埋管|电缆沟', fname):
                return ('buildings', f'{label}辅助详图（说明/立面/配筋）', sid, 'aux', '')
            return None

    # ---------- 4. 事故油池、污水处理池（先于主变分支判定，避免文件夹名含“主变”误伤水工文件）
    if re.search(r'BD-S0102|BD-S0104|站内室外给排水|事故油池|污水处理', s, re.I):
        # 已核对本站拆图：首份文件是目录，文件序号比目录内的正式图号大一。
        if re.fullmatch(r'BD-S0102站内室外给排水06\.pdf', fname, re.I) or re.search(r'事故油池.*(?:结构图一|基础平面|结构平面)|BD-S0102-06', fname, re.I):
            return ('main_trans', '【必选】事故油池结构平面及剖面', 'oil_pit', 'core', 'oil_pit_main')
        if re.fullmatch(r'BD-S0104生活污水处理装置05\.pdf', fname, re.I) or re.search(r'(?:污水处理|化粪池).*基础.*(?:布置|平面)|BD-S0104-05', fname, re.I):
            return ('main_trans', '【必选】污水处理设备基础布置与尺寸', 'sewage_pool', 'core', 'sewage_main')
        if re.fullmatch(r'BD-S0104生活污水处理装置04\.pdf', fname, re.I) or re.search(r'污水处理.*平剖面|BD-S0104-04', fname, re.I):
            return ('main_trans', '污水处理设备平剖面，供核对设备尺寸', 'sewage_pool', 'aux', '')
        if re.fullmatch(r'BD-S0102站内室外给排水(?:04N|07)\.pdf', fname, re.I) or re.search(r'事故油池.*结构图二|BD-S0102-07', fname, re.I):
            return ('main_trans', '水工总平面或油池结构补充图', 'oil_pit', 'aux', '')
        if re.search(r'BD-S0102|BD-S0104|站内室外给排水|事故油池|污水处理', fname, re.I):
            return None

    # ---------- 4b. 主变压器与电容器
    if re.search(r'T0401|T0301|主变|电容器', s):
        if re.search(r'主变压器基础及油坑|主变基础', fname):
            return ('main_trans', '【必选】主变筏板基础及排油坑尺寸埋深', 'trans_1', 'core', 'trans_pad')
        if re.search(r'电容器基础', fname):
            return ('main_trans', '【必选】电容器组大板基础尺寸埋深', 'cap_banks', 'core', 'cap_pad')
        if re.search(r'主变.*基础布置图|主变及电容器.*基础布置图', fname):
            return ('main_trans', '【必选】主变及电容器场地基础平面定位总图', 'trans_1', 'core', 'trans_layout')
        if pdf_path and _is_combined_volume_pdf(fname, _pdf_page_count_fast(pdf_path)):
            return ('main_trans', '【必选·整册】主变及电容器基础合并施工图册', 'trans_1', 'core', f'trans_vol_{fname[:8]}')
        if re.search(r'设计总说明|防火墙|220J-|中性点|母线支架|小电阻|油光谱|箱体基础', fname):
            return ('main_trans', '主变区防火墙及零星箱体/支架详图', 'trans_1', 'aux', '')
        if re.search(r'T0401|T0301|主变|电容器', fname):
            return None

    # ---------- 5. 110kV / 66kV / 35kV 配电装置构支架及设备基础
    if re.search(r'T0303|T0403|110kV.*(?:构架|支架|基础)|35kV.*(?:构架|支架|基础)|66kV.*(?:构架|支架|基础)', s, re.I):
        if re.search(r'构架基础布置图', fname):
            return ('outdoor_110', '【必选】110kV/中压场地构架杯口基础平面布置总图', 'outdoor_110', 'core', 'out110_gantry')
        if re.search(r'支架基础布置图|设备.*基础布置图', fname):
            return ('outdoor_110', '【必选】110kV/中压设备基础布置总图（含尺寸及换填表）', 'outdoor_110', 'core', 'out110_equip')
        if pdf_path and _is_combined_volume_pdf(fname, _pdf_page_count_fast(pdf_path)):
            return ('outdoor_110', '【必选·整册】110kV/中压构支架基础合并图册', 'outdoor_110', 'core', f'out110_vol_{fname[:8]}')
        if re.search(r'设计总说明|110J-|避雷器|电压互感器|电流互感器|隔离开关|断路器|支柱绝缘子|接地开关', fname):
            return ('outdoor_110', '110kV 单件设备支架/杯口配筋详图（总图附表已汇总）', 'outdoor_110', 'aux', '')
        return None

    # ---------- 6. 220kV / 330kV / 500kV 高压配电装置构支架及设备基础
    if re.search(r'T0302|T0402|(?:220kV|330kV|500kV).*(?:构架|支架|基础)', s, re.I):
        if re.search(r'构架基础布置图', fname):
            return ('outdoor_220', '【必选】220kV/高压场地构架深杯口基础布置总图', 'outdoor_220', 'core', 'out220_gantry')
        if re.search(r'支架基础布置图|设备.*基础布置图', fname):
            return ('outdoor_220', '【必选】220kV/高压设备基础布置总图（含断路器大板）', 'outdoor_220', 'core', 'out220_equip')
        if pdf_path and _is_combined_volume_pdf(fname, _pdf_page_count_fast(pdf_path)):
            return ('outdoor_220', '【必选·整册】220kV/高压构支架基础合并图册', 'outdoor_220', 'core', f'out220_vol_{fname[:8]}')
        if re.search(r'设计总说明|220J-|避雷器|隔离开关|接地开关|电压互感器|断路器.*基础|支柱绝缘子', fname):
            return ('outdoor_220', '220kV 单件设备支架/断路器详图（总图附表已汇总）', 'outdoor_220', 'aux', '')
        return None

    return None


def scan_drawings(folder=''):
    """扫描用户指定的变电站施工图目录，返回必选核心 PDF 与可折叠辅助详图。绝不自动回退到内置或本机硬编码目录。"""
    root = Path(folder).resolve() if folder and Path(folder).is_dir() else None
    if root:
        # 若工作空间选在父目录（如同时含原始目录与 `_已脱敏` 目录），自动优先进入 `_已脱敏` 施工图子目录，避免扫描未脱敏原件及双倍重复
        redacted_subs = sorted(
            (d for d in root.iterdir() if d.is_dir() and d.name.endswith('_已脱敏')),
            key=lambda d: (0 if '施工图' in d.name else 1, d.name),
        )
        if redacted_subs:
            root = redacted_subs[0].resolve()
    if not root:
        return {
            'found': False,
            'folder': str(folder or ''),
            'total_files': 0,
            'aux_total': 0,
            'groups': [{'id': gid, 'name': gname, 'desc': gdesc, 'count': 0, 'aux_count': 0, 'files': []}
                       for gid, gname, gdesc in DRAWING_GROUPS],
            'excluded_note': '尚未选择建构筑物施工图目录；请点击“选择施工图目录…”导入本项目施工图 PDF 后执行识别，或点击“参数表编辑 / 新增”手动录入。',
        }

    all_pdfs = sorted(
        (p for p in root.rglob('*') if p.is_file() and p.suffix.lower() == '.pdf'),
        key=lambda p: (1 if '复杂岩土' in str(p) else 0, str(p)),
    )
    grouped = {gid: [] for gid, _, _ in DRAWING_GROUPS}
    seen_names = set()
    used_core_slots = set()
    skipped_dirs = 0

    for pdf in all_pdfs:
        rel = str(pdf.relative_to(root)).replace('\\', '/')
        if EXCLUDE_DIR_RE.search(rel):
            skipped_dirs += 1
            continue
        if EXCLUDE_FILE_RE.search(pdf.name):
            continue
        hit = _classify_pdf(rel, pdf.name, pdf)
        if not hit:
            continue
        gid, role, sid, tier, core_slot = hit
        dedupe_key = (gid, re.sub(r'\s+', '', pdf.stem.lower()))
        if dedupe_key in seen_names:
            continue
        seen_names.add(dedupe_key)
        # 同一核心槽位只取排在最前的第 1 份主图，其余同槽位图（如第 2 张剖面、4~6号电容器同式样图）降级为辅助参考图
        if tier == 'core' and core_slot:
            if core_slot in used_core_slots:
                tier = 'aux'
                role = role.replace('【必选】', '同卷补充图 · ')
            else:
                used_core_slots.add(core_slot)
        grouped[gid].append({
            'name': pdf.name,
            'rel_path': rel,
            'path': str(pdf),
            'role': role,
            'structure_id': sid,
            'tier': tier,
        })

    groups_out = []
    core_total = 0
    aux_total = 0
    for gid, gname, gdesc in DRAWING_GROUPS:
        # 核心图排前，辅助图排后
        files = sorted(grouped[gid], key=lambda x: (0 if x['tier'] == 'core' else 1, x['rel_path']))
        c_cnt = sum(1 for f in files if f['tier'] == 'core')
        a_cnt = len(files) - c_cnt
        core_total += c_cnt
        aux_total += a_cnt
        groups_out.append({
            'id': gid, 'name': gname, 'desc': gdesc,
            'count': c_cnt, 'aux_count': a_cnt, 'files': files,
        })

    if core_total == 0 and aux_total == 0:
        return {
            'found': False,
            'folder': str(root),
            'total_files': 0,
            'aux_total': 0,
            'skipped_unrelated': skipped_dirs,
            'groups': groups_out,
            'excluded_note': (
                f'目录 {root} 下未识别到建构筑物施工图 PDF（若仅导入了土石方地形与勘察资料属正常）；'
                '请点击“选择施工图目录…”导入本项目建筑/结构施工图后再执行识别。'
            ),
        }

    return {
        'found': True,
        'folder': str(root),
        'total_files': core_total,
        'aux_total': aux_total,
        'skipped_unrelated': skipped_dirs,
        'groups': groups_out,
        'excluded_note': (
            f'已精简为 {core_total} 份必选核心图（另有 {aux_total} 份单件支架/配筋/立面详图默认折叠备查）；'
            '不同项目文件数随出图方式（单页拆图 vs 整册多页 PDF）与电压等级自动适配。'
        ),
    }


# ---------- 参数化几何生成与归一化（供跨项目自动识别及前端参数编辑共用）
def _grid_footings(xs, ys, fw, fl, fd):
    return [[round(x, 2), round(y, 2), round(fw, 2), round(fl, 2), round(fd, 2)] for x in xs for y in ys]


def auto_generate_sub_elements(st, force=False):
    """当新增建构筑物或修改了平面范围 (x0,x1,y0,y1) / 埋深 (embed_d) / 基础形式 (sub_mode) 时，自动生成匹配的地下构件几何。"""
    x0, x1 = float(st.get('x0', 10)), float(st.get('x1', 25))
    y0, y1 = float(st.get('y0', 10)), float(st.get('y1', 20))
    if x1 < x0 + 0.5:
        x1 = x0 + 0.5
    if y1 < y0 + 0.5:
        y1 = y0 + 0.5
    st['x0'], st['x1'], st['y0'], st['y1'] = round(x0, 2), round(x1, 2), round(y0, 2), round(y1, 2)
    w, l = x1 - x0, y1 - y0
    d = max(0.4, round(float(st.get('embed_d') or 1.8), 2))
    st['embed_d'] = d
    st['above_h'] = max(0.0, round(float(st.get('above_h') if st.get('above_h') is not None else 4.2), 2))
    st['pit_slope'] = max(0.0, round(float(st.get('pit_slope') if st.get('pit_slope') is not None else 0.5), 2))
    st['work_w'] = max(0.1, round(float(st.get('work_w') if st.get('work_w') is not None else 0.5), 2))
    st['fill_gravel_h'] = max(0.0, round(float(st.get('fill_gravel_h') or 0.0), 2))
    st['need_bearing'] = bool(st.get('need_bearing', True))
    cat = st.get('category') or 'building'
    mode = st.get('sub_mode') or ('trenches' if cat == 'trench' else 'raft' if cat in ('water_pit', 'transformer') else 'footings')
    st['sub_mode'] = mode

    if mode == 'footings':
        if force or not st.get('footings'):
            if cat in ('gantry_110', 'gantry_220'):
                span_x = 13.0 if cat == 'gantry_220' else 10.0
                span_y = 14.0 if cat == 'gantry_220' else 13.0
                nx = max(2, int(round((w - 4.0) / span_x)) + 1)
                ny = max(2, int(round((l - 3.0) / span_y)) + 1)
                xs = [x0 + 2.0 + i * (max(1.0, w - 4.0) / max(1, nx - 1)) for i in range(nx)]
                ys = [y0 + 1.5 + j * (max(1.0, l - 3.0) / max(1, ny - 1)) for j in range(ny)]
                fw = 2.8 if cat == 'gantry_220' else 2.4
                g_foots = _grid_footings(xs, ys, fw, fw, d)
                # 间隔内断路器/隔离开关设备基础
                eq_xs = [xs[i] + (xs[i + 1] - xs[i]) * 0.5 for i in range(len(xs) - 1)]
                eq_ys = [ys[j] + (ys[j + 1] - ys[j]) * r for j in range(len(ys) - 1) for r in (0.35, 0.68)]
                eq_foots = _grid_footings(eq_xs[:12], eq_ys[:6], 2.2, 2.6, min(d, 1.90))
                st['footings'] = g_foots + eq_foots
                st['portal_xs'] = [round(v, 2) for v in xs]
                st['portal_rows'] = [round(v, 2) for v in ys]
                st['portal_h'] = st.get('portal_h') or (16.0 if cat == 'gantry_220' else 12.0)
            else:
                # 建筑柱网：按 ~5.5m 跨度自动排布柱下独立基础
                nx = max(2, int(round((w - 1.6) / 5.5)) + 1)
                ny = max(2, int(round((l - 1.6) / 5.5)) + 1)
                xs = [x0 + 0.8 + i * (max(0.8, w - 1.6) / max(1, nx - 1)) for i in range(nx)]
                ys = [y0 + 0.8 + j * (max(0.8, l - 1.6) / max(1, ny - 1)) for j in range(ny)]
                fw = round(min(3.4, max(2.0, d * 1.05)), 2)
                st['footings'] = _grid_footings(xs, ys, fw, fw, d)
                st.setdefault('tie_beam_d', 0.9)
    elif mode == 'pads':
        if force or not st.get('pads'):
            cols = max(1, int(round(w / 10.0)))
            rows_n = max(1, int(round(l / 7.5)))
            pw = min(7.2, (w - (cols - 1) * 2.0) / cols)
            pl = min(5.4, (l - (rows_n - 1) * 1.8) / rows_n)
            pads = []
            for ic in range(cols):
                px0 = x0 + ic * ((w - pw) / max(1, cols - 1)) if cols > 1 else x0 + (w - pw) / 2
                for ir in range(rows_n):
                    py0 = y0 + ir * ((l - pl) / max(1, rows_n - 1)) if rows_n > 1 else y0 + (l - pl) / 2
                    pads.append([round(px0, 2), round(px0 + pw, 2), round(py0, 2), round(py0 + pl, 2), d])
            st['pads'] = pads
    elif mode == 'trenches':
        if force or not st.get('trenches'):
            ymid = round((y0 + y1) / 2, 2)
            st['trenches'] = [
                [round(x0, 2), round(y0, 2), round(x1, 2), round(y0, 2), 1.7, d],
                [round(x0, 2), ymid, round(x1, 2), ymid, 1.8, d],
                [round(x0, 2), round(y1, 2), round(x1, 2), round(y1, 2), 1.6, d],
                [round(x0 + w * 0.15, 2), round(y0, 2), round(x0 + w * 0.15, 2), round(y1, 2), 1.7, d],
                [round(x0 + w * 0.75, 2), round(y0, 2), round(x0 + w * 0.75, 2), round(y1, 2), 1.7, d],
            ]
    else:
        st.setdefault('raft_pad', 0.5)
        st.setdefault('slab_th', min(1.2, d))
    return st


def normalize_structures(items, station_size=None):
    """校验并标准化前端提交或自动识别的建构筑物列表。"""
    if not isinstance(items, list) or not items:
        raise ValueError('建构筑物列表不能为空')
    out = []
    seen = set()
    for idx, raw in enumerate(items[:60], 1):
        if not isinstance(raw, dict):
            continue
        st = copy.deepcopy(raw)
        sid = re.sub(r'[^a-zA-Z0-9_-]', '', str(st.get('id') or f'st_{idx}'))[:32] or f'st_{idx}'
        while sid in seen:
            sid = f'{sid}_{idx}'
        seen.add(sid)
        st['id'] = sid
        st['name'] = str(st.get('name') or f'建构筑物 {idx}').strip()[:50]
        cat = str(st.get('category') or 'building')
        if cat not in ('building', 'transformer', 'water_pit', 'capacitor', 'gantry_110', 'gantry_220', 'trench'):
            cat = 'building'
        st['category'] = cat
        st['drawing_ref'] = str(st.get('drawing_ref') or '参数自定义').strip()[:80]
        st['foundation_type'] = str(st.get('foundation_type') or '').strip()[:100]
        regen = bool(st.pop('_regen', False))
        auto_generate_sub_elements(st, force=regen)
        if not st['foundation_type']:
            mode_label = {'footings': '独立/杯口基础群', 'raft': '整片筏板/地下箱池', 'pads': '多块大板基础', 'trenches': '钢筋混凝土电缆沟'}.get(st['sub_mode'], '地下基础')
            extra = ' + 填方区C20毛石砼超深换填' if st.get('need_bearing') else (f" + {st['fill_gravel_h']}m砂石换填" if st.get('fill_gravel_h') else '')
            st['foundation_type'] = f"{mode_label}（设计埋深 -{st['embed_d']:.2f}m）{extra}"
        out.append(st)
    if not out:
        raise ValueError('未包含有效的建构筑物条目')
    return out


# ---------- 跨项目自动识别引擎：从任意新项目施工图 PDF 中解析总平面建构筑物轮廓、名称与基础埋深
def _extract_depths_and_rules_from_pdfs(scan_result):
    """读取已识别核心图纸中的可选文本，提取各卷册标注的基础埋深、基础类型与超深换填原则。"""
    hints = {
        'need_bearing_default': True,
        'depths': {},      # sid -> float depth
        'modes': {},       # sid -> 'footings' | 'raft'
        'heights': {},     # sid -> float above_h
    }
    depth_re = re.compile(r'(?:基底标高|基础底标高|基础埋深|垫层底标高)[^\d\-]{0,8}(-?\d\.\d{1,2})')
    elev_neg_re = re.compile(r'(?<!\d)-([1-5]\.\d{2,3})(?!\d)')

    for g in scan_result.get('groups') or []:
        for f in g.get('files') or []:
            if f.get('tier') != 'core':
                continue
            sid = f.get('structure_id') or ''
            try:
                doc = epdf.open_pdf(f['path'])
                txt_parts = [epdf.page_text(doc, i) for i in range(min(len(doc), 15))]
                doc.close()
                txt = '\n'.join(txt_parts)
            except Exception:
                continue
            if not txt.strip():
                continue
            if sid == 'site':
                if '毛石混凝土' in txt or '持力层' in txt:
                    hints['need_bearing_default'] = True
                if re.search(r'巡维[^。\n]{0,20}筏板', txt):
                    hints['modes']['maint_bldg'] = 'raft'
                if re.search(r'消防水池[^。\n]{0,20}筏板', txt):
                    hints['modes']['fire_pool'] = 'raft'
                if re.search(r'电容器[^。\n]{0,20}(?:筏板|大板)', txt):
                    hints['modes']['cap_banks'] = 'pads'
                if re.search(r'主变[^。\n]{0,20}大板', txt):
                    hints['modes']['trans_1'] = 'raft'
            if sid and sid != 'site':
                if '筏板' in txt or '平板式筏基' in txt:
                    hints['modes'][sid] = 'raft'
                elif '独立基础' in txt or '杯口' in txt:
                    hints['modes'].setdefault(sid, 'footings')
                m = depth_re.search(txt)
                if m:
                    val = abs(float(m.group(1)))
                    if 1.0 <= val <= 6.5:
                        hints['depths'][sid] = round(val, 2)
                else:
                    negs = [float(x) for x in elev_neg_re.findall(txt) if 1.3 <= float(x) <= 5.5]
                    if negs:
                        hints['depths'].setdefault(sid, round(max(negs), 2))
    return hints


def _find_site_plan_pdf(scan_result):
    """按优先级选取站区总平面布置图 PDF。"""
    site_group = next((g for g in (scan_result.get('groups') or []) if g['id'] == 'site_plan'), None)
    if not site_group:
        return None
    files = site_group['files']
    for pat in (r'土建总平面.*竖向|竖向布置', r'站区土建总平面', r'总平面及交通', r'电气总平面', r'护坡挡墙'):
        for f in files:
            if re.search(pat, f['name']):
                return Path(f['path'])
    return Path(files[0]['path']) if files else None


def _detect_station_transform_on_page(dwg, sheet_size, station_size):
    """在总平面 PDF 页面上自动定位站区围墙边界并计算 PDF 点坐标 → 站区米制坐标 (0..W, 0..L) 的映射。"""
    sw, sh = sheet_size
    w_m, l_m = station_size
    target_ratio = w_m / max(1.0, l_m)

    best = None
    best_err = 0.12
    for lname, lc in dwg['layers'].items():
        if re.search(r'Frame|图框|标题|文字|标注', lname, re.I):
            continue
        for ln in lc['lines']:
            if len(ln['pts']) < 4:
                continue
            x0, y0, x1, y1 = geom.bbox(ln['pts'])
            pw, ph = x1 - x0, y1 - y0
            if not (sw * 0.25 <= pw <= sw * 0.90 and sh * 0.22 <= ph <= sh * 0.90):
                continue
            ratio = pw / max(1.0, ph)
            err = abs(ratio - target_ratio) / target_ratio
            if err < best_err:
                best_err = err
                best = (x0, y1, pw / w_m, ph / l_m)

    if best:
        x_nw, y_nw, sx, sy = best
        sc = (sx + sy) * 0.5
        return x_nw, y_nw, sc, f'已匹配 CAD 站区边界线框（比例尺约 1:{round(72 / 25.4 * 1000 / sc / 10) * 10}）'

    # 兜底：按常见总图比例尺 (1:400 / 1:500 / 1:300 / 1:250) 与全图建筑/道路图层包围盒居中配准
    all_boxes = []
    for lname, lc in dwg['layers'].items():
        if re.search(r'WALL|COLUMN|建筑|围墙|道路|路面|电气', lname, re.I):
            for ln in lc['lines']:
                b = geom.bbox(ln['pts'])
                if sw * 0.05 < b[0] and b[2] < sw * 0.86 and sh * 0.06 < b[1] and b[3] < sh * 0.94:
                    all_boxes.append(b)
    if all_boxes:
        bx0 = min(b[0] for b in all_boxes)
        by0 = min(b[1] for b in all_boxes)
        bx1 = max(b[2] for b in all_boxes)
        by1 = max(b[3] for b in all_boxes)
        sc = max((bx1 - bx0) / max(10.0, w_m * 0.92), (by1 - by0) / max(10.0, l_m * 0.92))
        return bx0 - 2.0 * sc, by1 + 2.0 * sc, sc, '已按建筑与道路图层包络自动配准比例尺'

    sc = (sw * 0.65) / max(20.0, w_m)
    return sw * 0.10, sh * 0.90, sc, '使用图纸标准图幅比例估算坐标'


def auto_extract_structures(folder='', model=None, use_ocr=True):
    """对用户指定的施工图文件夹 + 当前场平 model 执行 CAD 矢量轮廓聚类与标签识别，输出建构筑物三维参数列表。"""
    station_size = compute_platform_size((model or {}).get('platform'))
    scan = scan_drawings(folder)
    w_st, l_st = station_size

    if not scan['found'] or scan['total_files'] == 0:
        raise ValueError('未找到建构筑物施工图 PDF，请先点击“选择施工图目录…”选择本项目施工图文件夹，或通过“参数表编辑 / 新增”手动录入。')

    site_pdf = _find_site_plan_pdf(scan)
    hints = _extract_depths_and_rules_from_pdfs(scan)

    if not site_pdf or not site_pdf.is_file():
        raise ValueError(f'已扫描到 {scan["total_files"]} 份结构施工图，但目录中缺少《总平面/竖向布置图》PDF，无法自动识别建构筑物平面坐标；请补充总平面图或点击“参数表编辑 / 新增”手动录入。')

    # ---------- 通用新项目总平面 CAD 矢量解析
    doc = epdf.open_pdf(site_pdf)
    pg = epdf.extract_page(doc, 0)
    doc.close()
    dwg = eclean.page_drawing(pg)
    x_nw, y_nw, sc, reg_note = _detect_station_transform_on_page(dwg, pg['size'], station_size)
    to_st = lambda x, y: ((x - x_nw) / sc, (y_nw - y) / sc)

    # 1. 聚类 WALL / COLUMN / 建筑 图层提取建筑物外框
    segs = []
    for lname, lc in dwg['layers'].items():
        if re.search(r'不上|远景|预留|二期|终期|图框|文字|标注|HATCH|填充|DGX|等高线', lname, re.I):
            continue
        if re.search(r'COLUMN|WALL|墙|柱|建筑|建构筑物|房屋', lname, re.I):
            for ln in lc['lines']:
                pts = [to_st(x, y) for x, y in ln['pts']]
                b = geom.bbox(pts)
                if -2 <= b[0] and b[2] <= w_st + 2 and -2 <= b[1] and b[3] <= l_st + 2:
                    if (b[2] - b[0]) < w_st * 0.65 and (b[3] - b[1]) < l_st * 0.65:
                        segs.append(list(b))

    pad = 2.8
    par = list(range(len(segs)))

    def find(i):
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i

    for i in range(len(segs)):
        a = segs[i]
        for j in range(i + 1, len(segs)):
            b = segs[j]
            if a[0] - pad <= b[2] and b[0] - pad <= a[2] and a[1] - pad <= b[3] and b[1] - pad <= a[3]:
                par[find(i)] = find(j)

    clusters = {}
    for i, b in enumerate(segs):
        c = clusters.setdefault(find(i), list(b))
        c[0], c[1], c[2], c[3] = min(c[0], b[0]), min(c[1], b[1]), max(c[2], b[2]), max(c[3], b[3])

    raw_footprints = [
        [max(0.5, c[0]), max(0.5, c[1]), min(w_st - 0.5, c[2]), min(l_st - 0.5, c[3]), 'building']
        for c in clusters.values() if (c[2] - c[0]) >= 3.8 and (c[3] - c[1]) >= 3.8
    ]

    # 2. 提取独立闭合矩形基础/池体（主变油坑、水池、事故油池等）
    for lname, lc in dwg['layers'].items():
        if re.search(r'不上|远景|预留|二期|图框|文字|HATCH|填充|DGX|等高线|COLUMN|WALL|路面', lname, re.I):
            continue
        if re.search(r'^0$|本期|基础|电气|设备|水池|主变|细实', lname, re.I):
            for ln in lc['lines']:
                if len(ln['pts']) < 4:
                    continue
                pts = [to_st(x, y) for x, y in ln['pts']]
                # 细实图层线元繁多，仅采纳黑色实线闭合矩形轮廓（灰色通常为远景/预留）
                if '细实' in lname:
                    col = ln.get('color') or (0, 0, 0)
                    if isinstance(col, (list, tuple)) and len(col) >= 3 and min(col[:3]) >= 100:
                        continue
                    if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 0.6:
                        continue
                b = geom.bbox(pts)
                bw, bl = b[2] - b[0], b[3] - b[1]
                if 3.5 <= bw <= 32.0 and 3.5 <= bl <= 25.0 and 0 <= b[0] and b[2] <= w_st and 0 <= b[1] and b[3] <= l_st:
                    # 排除与已识别建筑物重叠或重复的框
                    if not any(max(0, min(b[2], r[2]) - max(b[0], r[0])) * max(0, min(b[3], r[3]) - max(b[1], r[1])) > 0.3 * bw * bl for r in raw_footprints):
                        raw_footprints.append([b[0], b[1], b[2], b[3], 'pad_or_pit'])

    # 3. 提取页面文字标签（PDF 原生文字 + 可选本机离线 OCR）
    sw_pt, sh_pt = pg['size']
    labels = []
    for t in pg['texts']:
        sx, sy = to_st(t['x'], t['y'])
        if -5 <= sx <= w_st + 5 and -5 <= sy <= l_st + 5 and len(t['text']) >= 2:
            labels.append((sx, sy, t['text']))
    if use_ocr and len(labels) < 12:
        try:
            import local_ocr
            ocr_map, _ = local_ocr.ocr_pdf_pages(site_pdf, [1])
            for ln in ocr_map.get(1, []):
                u0, v0, u1, v1 = ln['box']
                sx, sy = to_st(((u0 + u1) * 0.5) * sw_pt, (1.0 - (v0 + v1) * 0.5) * sh_pt)
                if -5 <= sx <= w_st + 5 and -5 <= sy <= l_st + 5:
                    labels.append((sx, sy, ln['text']))
        except Exception:
            pass

    # 组装识别出的建构筑物条目
    extracted = []
    for idx, (x0, y0, x1, y1, fkind) in enumerate(sorted(raw_footprints, key=lambda r: (r[1], r[0])), 1):
        cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
        near = sorted(
            ((math.hypot(lx - cx, ly - cy), txt) for lx, ly, txt in labels if math.hypot(lx - cx, ly - cy) <= max(18.0, (x1 - x0) * 0.8)),
            key=lambda z: z[0],
        )
        near_text = ' '.join(t for _, t in near[:3])
        if re.search(r'预留|远景|二期|终期', near_text):
            continue

        cat = 'building' if fkind == 'building' else 'water_pit'
        name = f'识别建筑 #{idx}' if fkind == 'building' else f'识别构筑物/基础 #{idx}'
        sid_hint = ''
        above_h, embed_d, sub_mode, need_b, grav_h = (4.5 if fkind == 'building' else 0.8), 2.0, ('footings' if fkind == 'building' else 'raft'), hints['need_bearing_default'], 0.0

        if re.search(r'主变', near_text):
            cat, name, sid_hint, above_h, embed_d, sub_mode = 'transformer', ('1#主变基础及油坑' if '1#' in near_text else '2#主变基础及油坑' if '2#' in near_text else f'主变基础及油坑 #{idx}'), 'trans_1', 7.2, 1.85, 'raft'
        elif re.search(r'事故油池|油池', near_text):
            cat, name, sid_hint, above_h, embed_d, sub_mode = 'water_pit', '地下事故油池', 'oil_pit', 0.45, 4.0, 'raft'
        elif re.search(r'水池', near_text):
            cat, name, sid_hint, above_h, embed_d, sub_mode, need_b, grav_h = 'water_pit', '消防水池', 'fire_pool', 4.5, 1.7, 'raft', False, 1.5
        elif re.search(r'泵房', near_text):
            cat, name, sid_hint, above_h, embed_d, sub_mode = 'building', '消防泵房 (1F)', 'fire_pump', 4.2, 1.8, 'footings'
        elif re.search(r'10kV|35kV|配电.*室|GIS|开关室', near_text, re.I):
            cat, name, sid_hint, above_h, embed_d, sub_mode = 'building', '配电装置室 (1F)', 'sw_10kv', 5.4, 2.4, 'footings'
        elif re.search(r'巡维|运维|三层|3F', near_text, re.I):
            cat, name, sid_hint, above_h, embed_d, sub_mode = 'building', '巡维/综合楼', 'maint_bldg', 11.5, 1.9, 'raft'
        elif re.search(r'主控|通信|综合楼', near_text):
            cat, name, sid_hint, above_h, embed_d, sub_mode = 'building', '主控通信楼', 'ctrl_bldg', 4.8, 2.8, 'footings'
        elif re.search(r'警传|门卫|传达', near_text):
            cat, name, sid_hint, above_h, embed_d, sub_mode = 'building', '警传室 (1F)', 'guard_room', 3.9, 1.7, 'footings'
        elif re.search(r'电容', near_text):
            cat, name, sid_hint, above_h, embed_d, sub_mode = 'capacitor', '电容器组基础', 'cap_banks', 3.8, 1.7, 'pads'

        if sid_hint in hints['depths']:
            embed_d = hints['depths'][sid_hint]
        if sid_hint in hints['modes']:
            sub_mode = hints['modes'][sid_hint]

        st = {
            'id': sid_hint or f'auto_{idx}', 'name': name, 'category': cat,
            'drawing_ref': site_pdf.name, 'foundation_type': '',
            'x0': round(x0, 2), 'x1': round(x1, 2), 'y0': round(y0, 2), 'y1': round(y1, 2),
            'above_h': above_h, 'embed_d': embed_d, 'sub_mode': sub_mode,
            'need_bearing': need_b, 'fill_gravel_h': grav_h, 'pit_slope': 0.5, 'work_w': 0.5,
        }
        auto_generate_sub_elements(st, force=True)
        extracted.append(st)

    # 4. 依据 OCR 标签或扫描到的构支架卷册补充户外 110kV / 220kV 配电装置区、电容器区与主干电缆沟
    has_110 = any(g['id'] == 'outdoor_110' and g['count'] > 0 for g in scan['groups'])
    has_220 = any(g['id'] == 'outdoor_220' and g['count'] > 0 for g in scan['groups'])
    has_cap = any(
        f.get('structure_id') == 'cap_banks' and f.get('tier') == 'core'
        for g in scan['groups'] for f in g.get('files') or []
    ) and not any(s.get('category') == 'capacitor' for s in extracted)
    for lx, ly, txt in labels:
        if has_110 and re.search(r'110kV.*配电', txt, re.I):
            extracted.append(auto_generate_sub_elements({
                'id': 'outdoor_110', 'name': '110kV 配电装置构支架及设备基础群', 'category': 'gantry_110',
                'drawing_ref': '110kV构支架基础总图', 'x0': max(4.0, lx - w_st * 0.32), 'x1': min(w_st - 4.0, lx + w_st * 0.32),
                'y0': max(4.0, ly - l_st * 0.12), 'y1': min(l_st - 4.0, ly + l_st * 0.12),
                'above_h': 12.0, 'embed_d': hints['depths'].get('outdoor_110', 2.5), 'sub_mode': 'footings', 'need_bearing': True,
            }, force=True))
            has_110 = False
        elif has_220 and re.search(r'220kV.*配电', txt, re.I):
            extracted.append(auto_generate_sub_elements({
                'id': 'outdoor_220', 'name': '220kV 配电装置构支架及设备基础群', 'category': 'gantry_220',
                'drawing_ref': '220kV构支架基础总图', 'x0': max(6.0, lx - w_st * 0.28), 'x1': min(w_st - 6.0, lx + w_st * 0.28),
                'y0': max(6.0, ly - l_st * 0.18), 'y1': min(l_st - 6.0, ly + l_st * 0.18),
                'above_h': 16.0, 'embed_d': hints['depths'].get('outdoor_220', 3.3), 'sub_mode': 'footings', 'need_bearing': True,
            }, force=True))
            has_220 = False
        elif has_cap and re.search(r'电容', txt) and not re.search(r'预留', txt):
            extracted.append(auto_generate_sub_elements({
                'id': 'cap_banks', 'name': '电容器组基础（6组）', 'category': 'capacitor',
                'drawing_ref': '电容器基础施工图', 'x0': max(4.0, lx - 14.0), 'x1': min(w_st - 4.0, lx + 14.0),
                'y0': max(4.0, ly - 14.0), 'y1': min(l_st - 4.0, ly + 14.0),
                'above_h': 3.8, 'embed_d': hints['depths'].get('cap_banks', 1.7), 'sub_mode': 'pads', 'need_bearing': True,
            }, force=True))
            has_cap = False

    if not extracted:
        raise ValueError(f'未能从《{site_pdf.name}》自动识别出有效的建构筑物轮廓（可能为纯扫描件或图层命名非标准）；请检查总平面图或点击“参数表编辑 / 新增”手动录入。')

    has_trench_dwg = any(g['id'] == 'trenches_wall' and g['count'] > 0 for g in scan['groups'])
    if has_trench_dwg:
        extracted.append(auto_generate_sub_elements({
            'id': 'cable_trenches', 'name': '全站户外主干电缆沟', 'category': 'trench',
            'drawing_ref': '户外电缆沟详图', 'x0': round(w_st * 0.1, 1), 'x1': round(w_st * 0.9, 1),
            'y0': round(l_st * 0.15, 1), 'y1': round(l_st * 0.85, 1),
            'above_h': 0.12, 'embed_d': 1.25, 'sub_mode': 'trenches', 'need_bearing': False,
        }, force=True))

    normed = normalize_structures(extracted, station_size)
    return normed, station_size, {
        'mode': 'cad_auto',
        'site_plan': site_pdf.name,
        'station_size': station_size,
        'detected_count': len(normed),
        'summary': f'已从《{site_pdf.name}》自动识别出 {len(normed)} 项建构筑物与基础轮廓（{reg_note}）；可点击“参数表编辑”微调尺寸与埋深。',
    }


# ---------- 按工程工作空间读取 / 保存自定义或自动识别结果
def _custom_store_path(workspace=''):
    if not workspace:
        return None
    ws = Path(workspace)
    if not ws.is_dir():
        return None
    clean_dir = ws / eclean.OUTPUT_DIR
    return (clean_dir if clean_dir.is_dir() else ws) / CUSTOM_FILENAME


def load_saved_structures(workspace='', ew_mem=None):
    """优先从当前项目工作空间 structures.json 读取，其次从会话内存 ew_mem 读取。"""
    p = _custom_store_path(workspace)
    if p and p.is_file():
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
            if isinstance(data.get('structures'), list) and data['structures']:
                return data
        except Exception:
            pass
    if isinstance(ew_mem, dict) and isinstance(ew_mem.get('structures_saved'), dict):
        saved = ew_mem['structures_saved']
        if saved.get('workspace', '') == str(workspace or '') and saved.get('structures'):
            return saved
    return None


def save_structures_data(structures, station_size, workspace='', ew_mem=None, source_note='人工编辑保存'):
    if not structures:
        clear_saved_structures(workspace=workspace, ew_mem=ew_mem)
        return None
    normed = normalize_structures(structures, station_size)
    record = {
        'workspace': str(workspace or ''),
        'station_size': [round(float(station_size[0]), 2), round(float(station_size[1]), 2)],
        'source_note': source_note,
        'structures': normed,
    }
    p = _custom_store_path(workspace)
    if p:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    if isinstance(ew_mem, dict):
        ew_mem['structures_saved'] = record
    return record


def clear_saved_structures(workspace='', ew_mem=None):
    p = _custom_store_path(workspace)
    if p and p.is_file():
        p.unlink(missing_ok=True)
    if isinstance(ew_mem, dict):
        ew_mem.pop('structures_saved', None)


def get_payload(folder='', workspace='', model=None, ew_mem=None):
    """汇总当前项目的精简核心 PDF 清单 + 已保存的建构筑物三维参数列表；未导入施工图且未手动录入时返回空列表。"""
    eff_folder = folder or (workspace if workspace and Path(workspace).is_dir() else '')
    scan = scan_drawings(eff_folder)
    station_size = compute_platform_size((model or {}).get('platform'))

    saved = load_saved_structures(workspace, ew_mem)
    if saved:
        return {
            **scan,
            'station_size': saved.get('station_size') or station_size,
            'source_note': saved.get('source_note') or '已加载本项目保存的建构筑物参数',
            'structures': saved['structures'],
        }

    if scan['found'] and scan['total_files'] > 0:
        note = (
            f'已在目录中发现 {scan["total_files"]} 份建构筑物核心施工图，尚未生成建构筑物三维模型；'
            '请点击“⚡ 从图纸自动识别”提取，或点击“✎ 参数表编辑 / 新增”手动录入。'
        )
    else:
        note = (
            '当前仅加载了土石方三维场平模型，尚未导入建构筑物施工图数据（系统不内置示例建构筑物）。'
            '请点击“选择施工图目录…”导入本项目施工图后执行识别，或点击“✎ 参数表编辑 / 新增”手动添加。'
        )
    return {
        **scan,
        'station_size': station_size,
        'source_note': note,
        'structures': [],
    }
