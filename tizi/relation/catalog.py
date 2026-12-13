"""固定母版、属性登记和试点坐标绑定。"""
from __future__ import annotations

import hashlib
import os
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

TEMPLATE_NAME = "110kV某线路工程提资单.xlsx"
_DEFAULT_EXTERNAL_SHA256 = "e997c9b23fb315040eebfa455d4a6de4e7d44938b61798760c936708f029bddf"
TEMPLATE_SHA256 = _DEFAULT_EXTERNAL_SHA256
BUILTIN_TEMPLATE_SHA256 = "5b96d28f2cc1a4e269063cb8c28a4dd5a04c9f0e7657932fbc4b68cafb63b499"
BUILTIN_TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "defaults" / "templates" / "line_tizi_template.xlsx"
HUMAN_HAUL = "basic.human_haul_km"
VEHICLE_HAUL = "basic.vehicle_haul_km"
HAUL_CELLS = {HUMAN_HAUL: "J4", VEHICLE_HAUL: "K4"}
TOWER_FIELD = "tower.identity"
ANCHOR_BOLT = "tower.anchor_bolt_kg"
PILOT_FIELDS = {
    HUMAN_HAUL: "基本信息 / 人力运距（km）",
    "basic.vehicle_haul_km": "基本信息 / 汽车运距（km）",
    TOWER_FIELD: "杆塔明细表 / 杆塔号、型号",
}


def open_template():
    env_override = (os.environ.get("TIZI_FIXED_TEMPLATE_PATH") or "").strip()
    external_default = Path(__file__).resolve().parents[3] / TEMPLATE_NAME
    using_builtin_fallback = False
    if env_override:
        path = Path(env_override)
    elif external_default.is_file():
        path = external_default
    elif BUILTIN_TEMPLATE_PATH.is_file():
        path = BUILTIN_TEMPLATE_PATH
        using_builtin_fallback = True
    else:
        path = external_default
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"找不到固定母版《{TEMPLATE_NAME}》。请检查 TIZI_FIXED_TEMPLATE_PATH。") from exc
    allowed_shas = (
        {TEMPLATE_SHA256, BUILTIN_TEMPLATE_SHA256}
        if (using_builtin_fallback and TEMPLATE_SHA256 == _DEFAULT_EXTERNAL_SHA256)
        else {TEMPLATE_SHA256}
    )
    if hashlib.sha256(data).hexdigest() not in allowed_shas:
        raise ValueError(f"《{TEMPLATE_NAME}》的 SHA-256 与固定母版不符。")
    return load_workbook(BytesIO(data))


def inspect_template():
    workbook = open_template()
    try:
        return [
            {"name": sheet.title, "visibility": sheet.sheet_state,
             "attributes": _sheet_attributes(sheet) if sheet.sheet_state == "visible" else []}
            for sheet in workbook
        ]
    finally:
        workbook.close()


def _sheet_attributes(sheet):
    headers = {(row, col): sheet.cell(row, col).value
               for row in (2, 3) for col in range(1, sheet.max_column + 1)}
    for merged in sheet.merged_cells.ranges:
        if merged.min_row not in (2, 3):
            continue
        label = sheet.cell(merged.min_row, merged.min_col).value
        for row in range(merged.min_row, min(3, merged.max_row) + 1):
            for col in range(merged.min_col, merged.max_col + 1):
                headers[row, col] = label
    result = []
    for col in range(1, sheet.max_column + 1):
        labels = list(dict.fromkeys(str(headers[row, col]) for row in (2, 3) if headers[row, col]))
        if labels:
            letter = get_column_letter(col)
            result.append({"column": letter, "key": f"{sheet.title}!{letter}", "header": " / ".join(labels)})
    return result
