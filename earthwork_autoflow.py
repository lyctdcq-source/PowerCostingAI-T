"""土石方数智化算量 · 对话一键流程的资料定位：在工作空间（或对话里给出的文件夹）中找出三维建模要用的三项资料和
建构筑物施工图目录，并把建构筑物施工图精简筛选为核心图纸清单（纯本机规则，不调用模型）。

典型的脱敏资料目录：
    模拟数据/
      土石方三维建模/   01_场地地形与布置图.pdf、03_钻孔柱状图.pdf、04_勘探点平面位置图.pdf
      建构筑物建模/     01_总平面与土建总说明/…、02_站内建筑物_基础图+剖面图/…（按卷册分子目录）
"""
import csv
import re
from pathlib import Path

import earthwork_clean as eclean
import earthwork_structures as estruct

# 三项建模资料按文件名识别；同一项多个文件时按格式优先（DXF/CSV 不必转换）
SLOT_NAMES = (
    ('plan', re.compile(r'勘探点|平面位置|钻孔平面'), ('.dxf', '.pdf')),
    ('holes', re.compile(r'钻孔|柱状|勘察|地质'), ('.csv', '.pdf')),
    ('terrain', re.compile(r'地形|场地|场平|地貌|测绘|测量|三维建模基础'), ('.dxf', '.pdf')),
)
EARTH_DIR = re.compile(r'土石方|地形|勘察|三维|场平|地质|建模')
STRUCT_DIR = re.compile(r'建构筑物|构筑物|施工图|土建|结构|建筑')
SKIP_DIR = re.compile(r'^\.|^__|' + re.escape(eclean.OUTPUT_DIR))
MAX_DEPTH = 3


def _dirs(root, depth=MAX_DEPTH):
    """root 及其下 depth 层以内的子目录（跳过清洗成果目录和隐藏目录）。"""
    out, level = [root], [root]
    for _ in range(depth):
        nxt = []
        for d in level:
            try:
                nxt += sorted(p for p in d.iterdir() if p.is_dir() and not SKIP_DIR.search(p.name))
            except OSError:
                continue
        out += nxt
        level = nxt
    return out


def classify_files(folder):
    """按文件名把文件夹里的文件归到三项资料：{slot: 路径}。"""
    found = {}
    try:
        files = sorted(p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() in ('.pdf', '.dxf', '.csv'))
    except OSError:
        return found
    for slot, pattern, suffixes in SLOT_NAMES:
        hits = [p for p in files if pattern.search(p.stem) and p.suffix.lower() in suffixes and p not in found.values()]
        if hits:
            found[slot] = min(hits, key=lambda p: (suffixes.index(p.suffix.lower()), p.name))
    return found


def find_model_sources(root):
    """在 root 下找三维建模资料：返回 {'folder', 'terrain', 'holes', 'plan'}（路径字符串），找不到时返回 None。

    先按文件名找同时有地形图和钻孔资料的目录（目录名像土石方资料的优先，像建构筑物施工图的靠后）；
    都按名字认不出时，再对像土石方资料的目录按图纸内容判断（读 PDF 图层，稍慢）。"""
    root = Path(str(root or '').strip().strip('"'))
    if not root.is_dir():
        return None
    best, best_score = None, None
    for d in _dirs(root):
        found = classify_files(d)
        if 'terrain' not in found or 'holes' not in found:
            continue
        score = ('plan' in found) * 2 + bool(EARTH_DIR.search(d.name)) - bool(STRUCT_DIR.search(d.name)) * 5
        if best_score is None or score > best_score:
            best, best_score = (d, found), score
    if best:
        d, found = best
        return {'folder': str(d), **{k: str(found.get(k) or '') for k in ('terrain', 'holes', 'plan')}}
    for d in _dirs(root, 2):
        if d != root and STRUCT_DIR.search(d.name) and not EARTH_DIR.search(d.name):
            continue
        try:
            result = eclean.scan(d)
        except (OSError, ValueError):
            continue
        if result.get('ready'):
            src = result['sources']
            named = classify_files(d)
            plan = str(named['plan']) if 'plan' in named else (str(d / src['plan']) if src.get('plan') else '')
            return {'folder': str(d), 'terrain': str(d / src['terrain']), 'holes': str(d / src['holes']), 'plan': plan}
    return None


def find_structures_folder(*roots, exclude=''):
    """建构筑物施工图目录：在给出的各个目录下，先找名字像施工图的子目录，再看目录本身；取识别到核心图最多的。"""
    exclude = str(Path(exclude)) if exclude else ''
    best, best_count = '', 0
    seen = set()
    for root in roots:
        root = Path(str(root or '').strip().strip('"'))
        if not str(root) or not root.is_dir():
            continue
        named = [d for d in _dirs(root, 2) if d != root and STRUCT_DIR.search(d.name)]
        for d in named + [root]:
            key = str(d.resolve())
            if key in seen or (exclude and key == str(Path(exclude).resolve())):
                continue
            seen.add(key)
            try:
                scan = estruct.scan_drawings(str(d))
            except Exception:       # 单个目录读不了不影响其他目录
                continue
            if scan.get('found') and scan.get('total_files', 0) > best_count:
                best, best_count = str(d), scan['total_files']
        if best:
            break
    return best


def clean_structures(folder, output_dir=None, progress=None):
    """建构筑物施工图清洗：排除无关卷册，按六类筛出决定二次开挖与换填量的核心图纸，写出核心图纸清单 CSV。"""
    log = progress or (lambda text: None)
    scan = estruct.scan_drawings(str(folder))
    if not scan.get('found'):
        raise ValueError(scan.get('excluded_note') or f'{folder} 下没有识别到建构筑物施工图 PDF')
    log(f'建构筑物施工图：{scan["folder"]}，必选核心图 {scan["total_files"]} 份，辅助详图 {scan["aux_total"]} 份'
        + (f'，排除无关卷册 {scan["skipped_unrelated"]} 份' if scan.get('skipped_unrelated') else '') + '。')
    manifest = ''
    if output_dir:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        path = out / '建构筑物核心图纸清单.csv'
        with open(path, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['分组', '层级', '用途', '文件', '相对路径'])
            for g in scan['groups']:
                for item in g['files']:
                    w.writerow([g['name'], '必选核心图' if item['tier'] == 'core' else '辅助详图', item['role'], item['name'], item['rel_path']])
        manifest = str(path)
    groups = [(g['name'], g['count'], g['aux_count']) for g in scan['groups']]
    return {'folder': scan['folder'], 'core': scan['total_files'], 'aux': scan['aux_total'], 'groups': groups, 'manifest': manifest}
