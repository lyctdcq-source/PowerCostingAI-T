# -*- coding: utf-8 -*-
"""统一 `rules.aux_20261208.yaml` 规则配置加载器（单一真源 + mtime_ns 自动热失效 + CSafeLoader）。

消除 `materials.py` 与 `survey_relations.py` 双份加载与双份内置兜底字典的漂移风险。
"""
from __future__ import annotations

import copy
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

DEFAULT_AUX_RULES_PATH = (
    Path(__file__).resolve().parent / "defaults" / "config" / "rules.aux_20261208.yaml"
)

ACCEPTED_MAT_UNITS_DEFAULT: tuple[str, ...] = (
    "套", "件", "付", "个", "串", "吨", "片", "支", "只", "台",
    "t", "m", "米", "平方米", "千米", "批", "块",
    "kg", "g", "kW.h", "km", "m²", "m³", "工日", "组", "根",
)

BUILTIN_FALLBACK_AUX_RULES: dict[str, Any] = {
    "version": "20261208.2",
    "strings": {
        "elec_tower_primary": True,
        "elec_tower_min_coverage": 0.95,
        "xray_warn_min_kv": 110,
    },
    "survey": {
        "gravity_pillar_width_col": "重力式.立柱宽(m)",
        "manual_soil_ratio_sections": ["主要技术经济指标", "地质概况", "工程地质", "土质统计", "土质分类"],
        "default_fruit_stage": "盛挂果",
        "default_nonfruit_dbh": "中胸径",
        "dryland_mapping": None,
        "fill_default_cols_explicitly": False,
        "auto_emit_permanent_row": True,
    },
    "foundation": {
        "auto_extract_when_drawings_present": True,
        "preserve_bracketed_variants": True,
        "other_steel_merge_target": "HPB300",
        "rebar_ratio_valid_range": [25.0, 220.0],
        "drilled_pile_overpour_m": 0.5,
        "drilled_pile_chip_count": 1,
        "manual_dug_pile_chip_count": 0,
    },
    "materials": {
        "leave_unit_price_blank": True,
        "auto_derive_untaxed_price_on_edit": True,
        "tax_rates": {
            "default": 0.13,
            "steel_tower": 0.13,
            "rebar": 0.13,
            "anchor_bolt": 0.13,
            "concrete": 0.03,
        },
        "unit_weight_tolerance": 0.02,
        "accepted_units": list(ACCEPTED_MAT_UNITS_DEFAULT),
    },
    "yunnan_2021": {
        "version": "yn_2021_trial",
        "sq_m_per_mu": 666.67,
        "permanent_margin_per_side_m": 1.0,
        "permanent_margin_per_axis_m": 2.0,
        "permanent_area_valid_range_mu": [0.02, 1.50],
        "permanent_area_blocking_max_mu": 5.0,
        "table_1_1_permanent_ref_mu": {
            "35kV": {"单回路直线": 0.07, "单回路耐张": 0.10, "双回路直线": 0.08, "双回路耐张": 0.11},
            "110kV": {"单回路直线": 0.15, "单回路耐张": 0.18, "双回路直线": 0.17, "双回路耐张": 0.22},
            "220kV": {"单回路直线": 0.22, "单回路耐张": 0.29, "双回路直线": 0.27, "双回路耐张": 0.34},
            "500kV": {"单回路直线": 0.34, "单回路耐张": 0.38, "双回路直线": 0.54, "双回路耐张": 0.60},
        },
        "table_2_1_temp_mu": {
            "35kV": 0.92,
            "110kV": 1.40,
            "220kV": 2.56,
            "500kV": 3.13,
        },
        "table_2_2_pulling_field_mu": {
            "conductor_interval_km": 6.0,
            "conductor_mu_per_site": {"35kV": 1.62, "110kV": 2.25, "220kV": 2.83, "500kV": 4.12},
            "optical_interval_km": 4.0,
            "optical_mu_per_site": 0.96,
        },
        "new_car_road_width_m": 3.5,
    },
    "attachments_dict": {
        "yunnan_admin_tree": {
            "昆明市": ["五华区", "盘龙区", "官渡区", "西山区", "东川区", "呈贡区", "晋宁区", "富民县", "宜良县", "石林县", "嵩明县", "禄劝县", "寻甸县", "安宁市"],
            "玉溪市": ["红塔区", "江川区", "澄江市", "通海县", "华宁县", "易门县", "峨山县", "新平县", "元江县"],
            "曲靖市": ["麒麟区", "沾益区", "马龙区", "陆良县", "师宗县", "罗平县", "富源县", "会泽县", "宣威市"],
        },
    },
}


def deep_merge_dict(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge_dict(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


@lru_cache(maxsize=16)
def _load_merged_yaml_cached(path_str: str, mtime_ns: int) -> dict[str, Any]:
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    with open(path_str, encoding="utf-8") as fh:
        data = yaml.load(fh, Loader=loader) or {}
    loaded = data if isinstance(data, dict) else {}
    return deep_merge_dict(BUILTIN_FALLBACK_AUX_RULES, loaded)


def load_aux_rules(
    rules_path: str | os.PathLike | None = None,
    *,
    overrides: dict | None = None,
) -> dict[str, Any]:
    """加载 `rules.aux_20261208.yaml`（C-Loader + `st_mtime_ns` 热更新缓存 + 深度合并内置兜底）。"""
    p = Path(rules_path) if rules_path else DEFAULT_AUX_RULES_PATH
    if p.is_file():
        try:
            st = os.stat(p)
            base = _load_merged_yaml_cached(str(p.resolve()), st.st_mtime_ns)
        except Exception:  # noqa: BLE001
            base = BUILTIN_FALLBACK_AUX_RULES
    else:
        base = BUILTIN_FALLBACK_AUX_RULES
    if isinstance(overrides, dict) and overrides:
        return deep_merge_dict(base, overrides)
    return base
