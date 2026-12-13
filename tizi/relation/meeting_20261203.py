"""加载服务端与工作台共享的《提资项目沟通记录20261203.md》内置关系。"""
from __future__ import annotations

import json
from pathlib import Path

MATERIAL = "线路设备材料清册"
DESIGN = "施工图设计说明书"
ELECTRICAL = "电气部分杆塔明细表"

MAPPING_FILE = Path(__file__).resolve().parents[2] / "static" / "tizi" / "meeting-20261203.json"
BUILTIN_MAPPINGS = tuple(json.loads(MAPPING_FILE.read_text(encoding="utf-8")))

MAPPINGS_BY_FIELD = {row["attribute"]: row for row in BUILTIN_MAPPINGS}


def seed_runtime_relations(fields):
    """已接通的字段直接从沟通记录内置关系初始化。"""
    for field in fields:
        mapping = MAPPINGS_BY_FIELD[field]
        for source in mapping["sources"]:
            yield {"attribute": field, **source, "intent": mapping["intent"],
                   "basis": f"提资项目沟通记录20261203.md {mapping['section']}"}
