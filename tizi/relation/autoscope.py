"""按关系中的资料角色，自动在工程目录里圈定 PDF 文件和相关页段。

人工只需给出线路名。线路归属仍由引擎逐页核验（线路标题限定），本模块只负责缩小阅读范围。
"""
from __future__ import annotations

from pathlib import Path

import pymupdf

from .catalog import HAUL_CELLS
from .engine import HUMAN_LABELS, VEHICLE_LABELS

# 资料角色 → 文件名或首页标题线索。用户自建的角色名本身也作为线索。
ROLE_HINTS = {
    "线路设备材料清册": ("设备材料清册", "材料清册", "材料汇总"),
    "施工图设计说明书": ("设计说明书", "总说明", "设计总说明"),
    "电气部分杆塔明细表": ("杆塔明细表",),
}
TOPIC_HINTS = ("运距", "搬运", "小运", "汽运", "工地运")
EXCLUDE_CONTEXT = ("拆除", "退运", "弃土", "渣土", "废旧", "供电局仓库")
MAX_FILES_PER_ROLE = 3
MAX_SCAN_PAGES = 600
MAX_RANGE = 20
MAX_TOTAL = 60


def _hints(role, rules):
    extra = [label for rule in rules if rule["role"] == role for label in rule.get("evidence_labels", [])]
    return ROLE_HINTS.get(role, ()) + (role,), extra


def _pages(path):
    try:
        with pymupdf.open(path) as pdf:
            if pdf.needs_pass:
                return None
            return [pdf[i].get_text() for i in range(min(pdf.page_count, MAX_SCAN_PAGES))]
    except (pymupdf.FileDataError, RuntimeError, ValueError):
        return None


def _ranges(pages):
    result, start, prev = [], None, None
    for page in pages:
        if start is not None and page == prev + 1 and page - start < MAX_RANGE:
            prev = page
            continue
        if start is not None:
            result.append((start, prev))
        start = prev = page
    if start is not None:
        result.append((start, prev))
    return result


def _page_has_haul(text, keywords):
    """按行筛页，排除仅在拆除回收或弃土外运备注里出现「运距」的页。"""
    for line in text.splitlines():
        lowered = line.casefold()
        if any(word in lowered for word in keywords) and not any(bad in lowered for bad in EXCLUDE_CONTEXT):
            return True
    return False


def discover_entries(folder, rules, roles=None):
    """返回 (entries, notes)。entries 可直接作为 `_collect` 的输入，notes 说明未能圈定的角色。"""
    root = Path(folder).resolve()
    wanted = {rule["role"] for rule in rules if rule["attribute"] in HAUL_CELLS}
    if roles is not None:
        wanted &= set(roles)
    pdfs = sorted(path for path in root.rglob("*.pdf") if path.is_file())
    entries, notes, budget = [], [], MAX_TOTAL
    cache = {}
    for role in sorted(wanted):
        hints, labels = _hints(role, rules)
        keywords = tuple(word.casefold() for word in TOPIC_HINTS + HUMAN_LABELS + VEHICLE_LABELS + tuple(labels))
        matched = 0
        found_file = False
        for path in pdfs:
            if matched >= MAX_FILES_PER_ROLE or budget <= 0:
                break
            if path not in cache:
                cache[path] = _pages(path)
            pages = cache[path]
            if pages is None:
                continue
            head = path.name + "".join(pages[:3])[:3000]
            if not any(hint in head for hint in hints):
                continue
            found_file = True
            hit = [number for number, text in enumerate(pages, 1) if _page_has_haul(text, keywords)]
            if not hit:
                notes.append(f"{role}：{path.name} 中未找到运距相关页。")
                continue
            matched += 1
            for first, last in _ranges(hit):
                size = min(last - first + 1, budget)
                if size <= 0:
                    break
                budget -= size
                entries.append({"file": path.relative_to(root).as_posix(), "role": role, "segment": "",
                                "first_page": first, "last_page": first + size - 1, "confirmed_scope": True})
        if not found_file:
            notes.append(f"{role}：目录中未发现对应资料。")
    if budget <= 0:
        notes.append("相关页超过 60 页，已截取靠前部分，请核对或手动收窄。")
    return entries, notes
