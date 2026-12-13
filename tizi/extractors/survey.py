# -*- coding: utf-8 -*-
"""《勘测信息一览表》提取器（20261208 升级版）。

核心能力：
1. 地勘报告解析（`.docx` / `.pdf`）：支持真实附表1单格内多行土层（如 `0~0.5m 耕土`、`0.5~1.5m 粉土`、`1.5m以下 卵石`）
   与「地形地貌」「地下水位」「备注」列解析；
2. 完整电力定额 10 类土质字典（含 `水坑`）+ 地下水位高于基坑底改判（`水坑/泥水坑/流砂坑`）+ 禁爆区改判 `岩石(人凿)`
   + Tier 1 LLM (`tizi/prompts/llm_survey_soil_v1.md`) 语义兜底（强制标 `llm_pending`）；
3. 设计说明书可研/初设土质比例提取 + 阶段二选一互斥：
   - 可研/初设阶段：填 `C` 列比例（%）且校验 Σ=100%，`D` 列分层深严格留空；
   - 施设/施工图阶段：填 `D` 列分层深（m），`C` 列比例严格留空；
4. 云南青苗 / 挂果林木 / 非挂果林木 / 土地性质 / 林地类型字典映射（读取 `rules.aux_20261208.yaml`）：
   - 严守云南「旱地」红线：当 `survey.dryland_mapping` 为 `null` 时严禁归入 `其他农用地`，留空 `None + pending` 并注明「原文：旱地」；
5. 结合 `survey_relations.py` 融合电气塔位「经过地名」+ 说明书行政区划补全 `R~U`，并按开关默认保持 `V..AG` 留空。
"""
from __future__ import annotations

import inspect
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

import pymupdf

from .. import cache
from ..grid_parser import GridCellExtractor
from ..provenance import make_evidence, make_prov
from ..relation.survey_relations import (
    is_feasibility_or_prelim_stage,
    load_aux_rules,
    resolve_admin_hierarchy,
)
from .foundation_detail import _infer_dimensions_from_code

# 完整 10 类院标《隐藏表（勿删）》G1:G10 唯一合法土质字典（补齐「水坑」+ 一~五类土壤）
VALID_SOIL_OPTIONS = (
    "普通土",
    "坚土",
    "松砂石",
    "岩石(爆破)",
    "岩石(人凿)",
    "泥水坑",
    "流砂坑",
    "干砂坑",
    "水坑",
    "冻土(≥300mm)",
)

SOIL_DICT_RULES = [
    (re.compile(r"(人凿|人工凿岩|风镐|人工开凿|静力破碎)"), "岩石(人凿)"),
    (re.compile(r"(冻土|永冻|季节性冻)"), "冻土(≥300mm)"),
    (re.compile(r"(泥水坑|泥水|淤泥|淤泥质|沼泽|泥炭|软塑.*水)"), "泥水坑"),
    (re.compile(r"(流砂|流沙|饱和粉细砂|饱和粉砂|粉细砂)"), "流砂坑"),
    (re.compile(r"(干砂|干燥砂|松散干砂)"), "干砂坑"),
    (re.compile(r"(水坑|积水|涌水|地下水丰富|常年积水|水田.*积水)"), "水坑"),
    (re.compile(r"(松砂石|碎石|角砾|圆砾|卵石|漂石|砾石|砂砾|块石|强风化|全风化|风化碎屑|残积碎石|三类土|四类土)"), "松砂石"),
    (re.compile(r"(岩石|基岩|中风化|微风化|未风化|灰岩|石灰岩|白云岩|玄武岩|砂岩|花岗岩|页岩|板岩|片麻岩|泥岩|五类土|六类土|次坚石|普坚石|特坚石)"), "岩石(爆破)"),
    (re.compile(r"(坚土|硬塑|坚硬.*粘土|粉质粘土|粉质黏土|红粘土|红黏土|粘土|黏土|亚粘土|二类土)"), "坚土"),
    (re.compile(r"(普通土|普土|耕土|耕植土|种植土|表土|腐殖土|素填土|杂填土|粉土|壤土|沙壤土|一类土)"), "普通土"),
]

# 严格对齐母版《隐藏表（勿删）》$C$79:$C$85 塔基位土地性质合法枚举（7 项）
VALID_LAND_KINDS = {
    "耕地-水浇地",
    "园地",
    "林地",
    "草地",
    "其他农用地",
    "集体建设用地",
    "未利用地",
}

VALID_FOREST_TYPES = {
    "乔木林地",
    "竹林地",
    "苗圃地",
    "灌木林地",
    "疏林地",
    "未成林造林地",
    "宜林地",
    "省级公益林",
}

LAND_KIND_RULES = [
    (re.compile(r"(水田|水浇地|稻田)"), "耕地-水浇地"),
    (re.compile(r"(果园|桃园|梨园|核桃园|茶园|橡胶园|咖啡园|桑园|园地)"), "园地"),
    (re.compile(r"(林地|森林|松林|杉林|桉树林|竹林|乔木林|灌木林|灌木|树林|杂木林|经济林|用材林|公益林)"), "林地"),
    (re.compile(r"(草地|牧草|草坡|草甸)"), "草地"),
    (re.compile(r"(宅基地|集体建设用地|村庄建设用地|建设用地)"), "集体建设用地"),
    (re.compile(r"(荒地|荒山|荒坡|裸地|裸岩|陡崖|石漠化|未利用地)"), "未利用地"),
]
_AMBIGUOUS_FARMLAND_RE = re.compile(r"(旱地|坡耕地|梯田|耕地|农田)")

_TOWER_ID_RE = re.compile(r"^N?[A-Z]{1,2}\d+[A-Z]?$")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_GW_DEPTH_RE = re.compile(
    r"(?:地下)?水位(?:埋深)?[：:为约]?\s*(\d+(?:\.\d+)?)\s*(?:m|米)",
    re.IGNORECASE,
)
_LAYER_RANGE_RE = re.compile(
    r"(?<![0-9.])(\d+(?:\.\d+)?)\s*[~～\-—至]\s*(\d+(?:\.\d+)?)\s*(?:m|米)\s*[：:、,，]?\s*([^\n;；]+)",
    re.IGNORECASE,
)
_LAYER_OPEN_RE = re.compile(
    r"(?<![0-9.])(\d+(?:\.\d+)?)\s*(?:m|米)\s*(?:以下|及以下|以深|以下为)\s*[：:、,，]?\s*([^\n;；]+)",
    re.IGNORECASE,
)
_INLINE_LAYER_SPLIT_RE = re.compile(
    r"(?<![0-9.])(?=(?:\d+(?:\.\d+)?\s*(?:[~～\-—至]\s*\d+(?:\.\d+)?\s*(?:m|米)|(?:m|米)\s*(?:以下|及以下|以深))))",
    re.IGNORECASE,
)
_MANUAL_RATIO_ITEM_RE = re.compile(
    r"([\u4e00-\u9fffA-Za-z0-9()（）≥]{2,16}?)\s*(?:约|占|比例为|为|[:：])?\s*(\d+(?:\.\d+)?)\s*[%％]"
)

_FRUIT_STAGE_ENUMS = ("幼苗", "未挂果", "初挂果", "盛挂果", "衰产")
_NONFRUIT_DBH_ENUMS = ("微胸径", "微小胸径", "小胸径", "中胸径", "大胸径")


def _compile_soil_rules(rules_cfg: dict | None = None) -> list[tuple[re.Pattern, str]]:
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    raw_rules = (cfg.get("soil_10_class_dict") or {}).get("rules") or []
    if not raw_rules:
        return SOIL_DICT_RULES
    # 保证先匹配更特异的规则（如强风化->松砂石 在 泥岩->岩石(爆破) 之前）
    compiled: list[tuple[re.Pattern, str]] = []
    # 将松砂石放在岩石(爆破)之前，避免「强风化泥岩/强风化砂岩」被岩石规则抢先匹配
    ordered = sorted(
        raw_rules,
        key=lambda r: (
            0 if r.get("target") in ("岩石(人凿)", "冻土(≥300mm)", "泥水坑", "流砂坑", "干砂坑", "水坑")
            else (1 if r.get("target") == "松砂石" else (2 if r.get("target") == "岩石(爆破)" else 3))
        ),
    )
    for item in ordered:
        tgt = str(item.get("target") or "").strip()
        pats = [str(p) for p in (item.get("patterns") or []) if p]
        if tgt in VALID_SOIL_OPTIONS and pats:
            compiled.append((re.compile("|".join(pats)), tgt))
    return compiled or SOIL_DICT_RULES


def map_standard_soil_detail(
    raw_desc: str,
    *,
    groundwater_depth_m: float | None = None,
    layer_top_m: float | None = None,
    layer_bot_m: float | None = None,
    fdn_depth_m: float | None = None,
    remark: str = "",
    rules_cfg: dict | None = None,
) -> tuple[str | None, bool, bool, str]:
    """将地勘岩土描述映射为电力定额 10 类土质，返回 `(std_soil, hit, needs_pending, note)`。

    - 支持结合基础最大埋深/桩长 `fdn_depth_m` 与地下水位判定水位是否高于基坑底并改判（`水坑`/`泥水坑`/`流砂坑`），强制标 `needs_pending=True`；
    - 支持禁爆区（靠近民房/构筑物等）将 `岩石(爆破)` 改判 `岩石(人凿)`，强制标 `needs_pending=True`。
    """
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    soil_cfg = cfg.get("soil_10_class_dict") or {}
    s = str(raw_desc or "").strip()
    rem = str(remark or "").strip()
    if not s:
        return None, False, True, ""

    std_soil = None
    hit = False
    for rx, target in _compile_soil_rules(cfg):
        if rx.search(s):
            std_soil = target
            hit = True
            break

    # 检测原文/备注中的地下水位埋深
    eff_gw = groundwater_depth_m
    if eff_gw is None:
        mgw = _GW_DEPTH_RE.search(f"{s} {rem}")
        if mgw:
            try:
                eff_gw = float(mgw.group(1))
            except ValueError:
                eff_gw = None

    needs_pending = not hit
    notes: list[str] = []
    if hit:
        notes.append(f"岩土「{s}」→ 定额土质「{std_soil}」")
    else:
        notes.append(f"未命中定额10类土质词典（原文：{s}），待复核或LLM归一")

    # 1) 地下水位高于基坑底修正（水位以下非坚硬基岩土层判水坑/泥水坑/流砂坑，防单价漏差 2~3 倍）
    below_gw = False
    pit_bot_ref: float | None = None
    if eff_gw is not None:
        if layer_bot_m is not None:
            below_gw = layer_bot_m > eff_gw
            pit_bot_ref = layer_bot_m
        elif fdn_depth_m is not None and fdn_depth_m > 0:
            below_gw = fdn_depth_m > eff_gw
            pit_bot_ref = fdn_depth_m
        elif layer_top_m is not None:
            below_gw = layer_top_m >= eff_gw or True  # 无基础埋深时按开放末层延伸至水位以下保守提醒
        else:
            below_gw = True

    if below_gw and std_soil not in ("岩石(爆破)", "岩石(人凿)", "冻土(≥300mm)"):
        if std_soil not in ("泥水坑", "流砂坑", "水坑"):
            gw_ov = soil_cfg.get("groundwater_override") or {}
            qs_pats = gw_ov.get("quicksand_patterns") or ["粉砂", "细砂", "粉细砂", "流砂", "流沙", "砂土"]
            mud_pats = gw_ov.get("mud_patterns") or ["淤泥", "软塑", "粘土", "黏土", "泥", "腐殖"]
            if any(p in s for p in qs_pats):
                std_soil = str(gw_ov.get("quicksand_target") or "流砂坑")
            elif any(p in s for p in mud_pats):
                std_soil = str(gw_ov.get("mud_target") or "泥水坑")
            else:
                std_soil = str(gw_ov.get("default_target") or "水坑")
            hit = True
        needs_pending = True
        bot_desc = f"坑底({pit_bot_ref:g}m)" if pit_bot_ref is not None else "坑底"
        notes.append(f"地下水位埋深{eff_gw:g}m高于{bot_desc}，水位以下判「{std_soil}」（待复核）")

    # 2) 禁爆区修正（靠近民房/构筑物/明确禁爆/禁止放炮 → 岩石(人凿)）
    no_blast_kws = list(soil_cfg.get("no_blast_keywords") or [
        "民房", "房屋", "构筑物", "建筑物", "禁爆", "不宜爆破", "人凿", "人工凿岩", "风镐",
    ])
    for extra_kw in ("禁止放炮", "严禁放炮", "禁止爆破", "严禁爆破", "不得放炮", "不得爆破"):
        if extra_kw not in no_blast_kws:
            no_blast_kws.append(extra_kw)
    if std_soil == "岩石(爆破)" and any(kw in f"{s} {rem}" for kw in no_blast_kws):
        std_soil = "岩石(人凿)"
        needs_pending = True
        notes.append("备注/环境涉及禁爆或禁止放炮约束，改判「岩石(人凿)」（待复核）")

    # 一~四类土壤概括表述标 pending 供复核
    if hit and re.search(r"[一二三四五六]类土", s) and not needs_pending:
        needs_pending = True
        notes.append("由土壤类别号推算，请核对")

    return std_soil, hit, needs_pending, "；".join(notes)


def map_standard_soil(raw_desc: str, *, rules_cfg: dict | None = None):
    """兼容旧签名的映射函数：返回 `(std_soil, hit)`。"""
    std_soil, hit, _, _ = map_standard_soil_detail(raw_desc, rules_cfg=rules_cfg)
    return std_soil, hit


def detect_land_kind(raw_desc: str, *, rules_cfg: dict | None = None):
    """判定土地性质（严格 7 项合法下拉；云南旱地未配置映射时返回 None，严禁归入其他农用地）。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    s = str(raw_desc or "").strip()
    if s in VALID_LAND_KINDS:
        return s
    lt_cfg = ((cfg.get("attachments_dict") or {}).get("land_types") or {})
    rules = lt_cfg.get("rules") or []
    for item in rules:
        tgt = str(item.get("target") or "").strip()
        pats = [str(p) for p in (item.get("patterns") or []) if p]
        if tgt in VALID_LAND_KINDS and pats and any(p in s for p in pats):
            return tgt
    for rx, kind in LAND_KIND_RULES:
        if rx.search(s):
            return kind
    # 云南旱地红线：仅当 YAML 显式配置了 survey.dryland_mapping 且合法时才映射，否则返回 None
    dry_kws = lt_cfg.get("dryland_keywords") or ["旱地", "耕地", "农田", "坡耕地", "梯田"]
    if any(k in s for k in dry_kws):
        dry_map = (cfg.get("survey") or {}).get("dryland_mapping")
        if dry_map in VALID_LAND_KINDS:
            return dry_map
        return None
    return None


def _normalize_land_kind(raw_land: str | None, raw_desc: str = "", *, rules_cfg: dict | None = None) -> tuple[str | None, str]:
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    cand = str(raw_land or "").strip()
    combined = f"{cand} {raw_desc}".strip()
    if cand in VALID_LAND_KINDS:
        return cand, "由地勘地形地貌/岩土备注初判，待外业复核"
    mapped = detect_land_kind(cand or raw_desc, rules_cfg=cfg)
    if mapped in VALID_LAND_KINDS:
        # 检查是否由旱地配置显式映射
        dry_kws = ((cfg.get("attachments_dict") or {}).get("land_types") or {}).get("dryland_keywords") or ["旱地", "耕地", "农田", "坡耕地", "梯田"]
        if any(k in combined for k in dry_kws) and not any(k in combined for k in ("水田", "水浇地", "果园", "林地", "草地", "荒地", "荒坡", "宅基地")):
            return mapped, f"按配置 survey.dryland_mapping 将旱地映射为「{mapped}」，待外业复核"
        return mapped, "由地勘地形地貌/岩土备注初判，待外业复核"
    m_dry = _AMBIGUOUS_FARMLAND_RE.search(combined)
    if m_dry:
        kw = m_dry.group(1)
        return None, f"原文：{kw}（云南旱地严禁默认归入「其他农用地」，留空待业务确认映射口径）"
    return None, ""


def _match_dict_terms(text: str, canon_list: list[str], aliases: dict[str, str], *, exclude_spans: set[str] | None = None) -> list[str]:
    """从文本中按最长优先匹配词典标准词条（去重保序，避免短词误叠）。"""
    s = str(text or "")
    if not s:
        return []
    pairs: list[tuple[str, str]] = []
    for k, v in (aliases or {}).items():
        if k and v:
            pairs.append((str(k), str(v)))
    for c in (canon_list or []):
        if c:
            pairs.append((str(c), str(c)))
    # 过滤过于泛化/单字易误判词（如「茶」「桃」「梨」「荞」「藕」在无明确搭配时避免误命中地名）
    pairs.sort(key=lambda kv: len(kv[0]), reverse=True)
    matched: list[str] = []
    occupied: list[tuple[int, int]] = []
    excl = exclude_spans or set()
    for pat, canon in pairs:
        if pat in excl:
            continue
        if len(pat) == 1 and pat not in ("藕", "荞"):
            continue
        for m in re.finditer(re.escape(pat), s):
            st, ed = m.start(), m.end()
            if any(not (ed <= o_st or st >= o_ed) for o_st, o_ed in occupied):
                continue
            occupied.append((st, ed))
            if canon not in matched:
                matched.append(canon)
    return matched


def extract_attachments_and_land(terrain_desc: str, *, rules_cfg: dict | None = None) -> dict[str, Any]:
    """从「地形地貌」描述中提取青苗、挂果林木、非挂果林木、土地性质及林地类型（对齐 `rules.aux_20261208.yaml`）。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    att_cfg = cfg.get("attachments_dict") or {}
    survey_cfg = cfg.get("survey") or {}
    s = str(terrain_desc or "").strip()

    if not s:
        return {
            "crops": [],
            "fruit_trees": [],
            "nonfruit_trees": [],
            "land_kind": None,
            "land_note": "",
            "forest_type": None,
            "forest_note": "",
            "is_wasteland": False,
        }

    # 1) 青苗匹配
    crops = _match_dict_terms(
        s,
        list(att_cfg.get("crops") or []),
        dict(att_cfg.get("crop_aliases") or {}),
    )

    # 2) 挂果类林木匹配（排除已被青苗精准匹配的作物如 甘蔗/芭蕉/菠萝）
    fruit_excl = set(crops)
    fruit_names = _match_dict_terms(
        s,
        list(att_cfg.get("fruit_trees") or []),
        dict(att_cfg.get("fruit_tree_aliases") or {}),
        exclude_spans=fruit_excl,
    )
    # 识别挂果期原文，未注则用配置默认（survey.default_fruit_stage，默认「盛挂果」且标 is_default=True -> pending）
    explicit_stage = next((st for st in _FRUIT_STAGE_ENUMS if st in s), None)
    def_fruit_stage = survey_cfg.get("default_fruit_stage", "盛挂果")
    fruit_trees = [
        {
            "kind": fn,
            "stage": explicit_stage if explicit_stage else def_fruit_stage,
            "stage_is_default": explicit_stage is None and bool(def_fruit_stage),
        }
        for fn in fruit_names
    ]

    # 3) 非挂果类林木匹配（排除已归入青苗或挂果林木的词条，防同词双计）
    nonfruit_excl = set(crops) | set(fruit_names) | {"茶", "橡胶", "花椒", "芭蕉", "香蕉", "甘蔗", "咖啡", "木瓜", "八角", "胡椒"}
    nonfruit_names = _match_dict_terms(
        s,
        list(att_cfg.get("nonfruit_trees") or []),
        dict(att_cfg.get("nonfruit_tree_aliases") or {}),
        exclude_spans=nonfruit_excl,
    )
    explicit_dbh = next((lv for lv in _NONFRUIT_DBH_ENUMS if lv in s), None)
    def_nonfruit_dbh = survey_cfg.get("default_nonfruit_dbh", "中胸径")
    nonfruit_trees = [
        {
            "kind": nfn,
            "dbh": explicit_dbh if explicit_dbh else def_nonfruit_dbh,
            "dbh_is_default": explicit_dbh is None and bool(def_nonfruit_dbh),
        }
        for nfn in nonfruit_names
    ]

    # 4) 土地性质（严格遵守云南旱地红线！）
    land_kind, land_note = _normalize_land_kind(None, s, rules_cfg=cfg)
    if land_kind is None and not land_note:
        # 若有林木或果园且原文未写「旱地/耕地」，可辅助推断土地性质
        if nonfruit_trees and not crops:
            land_kind = "林地"
            land_note = "由地形地貌林木树种初判为林地，待外业复核"
        elif fruit_trees and not crops and not nonfruit_trees:
            land_kind = "园地"
            land_note = "由地形地貌挂果林木初判为园地，待外业复核"

    # 5) 林地类型（仅当 land_kind == "林地" 或存在林木时判定，8 项下拉）
    forest_type = None
    forest_note = ""
    if land_kind == "林地" or nonfruit_trees:
        ft_rules = (att_cfg.get("forest_types") or {}).get("rules") or []
        for item in ft_rules:
            tgt = str(item.get("target") or "").strip()
            pats = [str(p) for p in (item.get("patterns") or []) if p]
            if tgt in VALID_FOREST_TYPES and any(p in s for p in pats):
                forest_type = tgt
                forest_note = f"由地形地貌树种特征推断林地类型「{tgt}」，待外业复核"
                break

    is_wasteland = land_kind == "未利用地" and not crops and not fruit_trees and not nonfruit_trees
    return {
        "crops": crops,
        "fruit_trees": fruit_trees,
        "nonfruit_trees": nonfruit_trees,
        "land_kind": land_kind,
        "land_note": land_note,
        "forest_type": forest_type,
        "forest_note": forest_note,
        "is_wasteland": is_wasteland,
    }


def _to_pos_float(v: Any) -> float | None:
    if v in (None, "") or isinstance(v, bool):
        return None
    try:
        f = float(v)
        return round(f, 3) if f > 0 else None
    except (TypeError, ValueError):
        m = _NUM_RE.search(str(v))
        if m:
            try:
                f = float(m.group(0))
                return round(f, 3) if f > 0 else None
            except ValueError:
                return None
        return None


def _extract_depth_from_fdn_lib_out(lib_out: dict) -> tuple[float | None, str]:
    """从《基础库》单行提取基础埋深/桩长（m），按灌注桩桩长 → 重力式基础深度 → 原状土埋深/全高顺序取值。"""
    if not isinstance(lib_out, dict):
        return None, ""
    for col_k, label in (
        ("灌注桩.桩长(m)", "灌注桩.桩长"),
        ("重力式.基础深度(m)", "重力式.基础深度"),
        ("原状土.基础埋深(m)", "原状土.基础埋深"),
        ("原状土.基础全高(m)", "原状土.基础全高"),
        ("预制桩基础.桩设计全长(m)", "预制桩.桩长"),
        ("岩石锚杆基础.埋深(m)", "岩石锚杆.埋深"),
        ("混凝土装配式基础.坑深(m)", "装配式.坑深"),
    ):
        val = _to_pos_float(lib_out.get(col_k))
        if val is not None:
            return val, label
    return None, ""


def _resolve_tower_foundation_depth_map(
    foundation_rows: list | None,
    foundation_lib_rows: list | None,
) -> dict[str, tuple[float, str]]:
    """按塔号联查《基础明细表》与《基础库》，计算各塔四腿基础最大埋深/桩长（支持括号桩长变体与代号编码回退）。"""
    if not foundation_rows:
        return {}

    exact_lib: dict[str, dict] = {}
    base_lib: dict[str, dict] = {}
    for lr in foundation_lib_rows or []:
        if not isinstance(lr, dict):
            continue
        lo = lr.get("out") if isinstance(lr.get("out"), dict) else lr
        mdl = str(lo.get("基础型号") or lr.get("row_id") or "").replace("（", "(").replace("）", ")").strip().upper()
        if not mdl:
            continue
        exact_lib[mdl] = lo
        base_m = str(lr.get("base_model") or mdl.split("(", 1)[0]).strip().upper()
        if base_m and ("(" not in mdl or base_m not in base_lib):
            base_lib[base_m] = lo

    depth_map: dict[str, tuple[float, str]] = {}
    for fr in foundation_rows or []:
        if not isinstance(fr, dict):
            continue
        fo = fr.get("out") if isinstance(fr.get("out"), dict) else fr
        tid = str(fo.get("杆塔号") or fr.get("row_id") or "").strip().upper()
        if not tid:
            continue

        leg_depths: list[tuple[float, str]] = []
        for leg in ("A", "B", "C", "D"):
            m_raw = str(fo.get(f"基础型号.{leg}腿") or "").replace("（", "(").replace("）", ")").strip().upper()
            if not m_raw:
                continue
            base_m = m_raw.split("(", 1)[0].strip()
            m_br = re.search(r"\((\d+(?:\.\d+)?)\)", m_raw)
            bracket_d = round(float(m_br.group(1)), 3) if m_br else None

            d_val: float | None = None
            d_src = ""
            # 1) 精确型号命中基础库
            if m_raw in exact_lib:
                d_val, d_src = _extract_depth_from_fdn_lib_out(exact_lib[m_raw])
            # 2) 括号变体桩长/埋深（当基础库未单列精确变体时优先于无括号母型）
            if d_val is None and bracket_d is not None and bracket_d > 0:
                d_val, d_src = bracket_d, "括号变体桩长"
            # 3) 母型命中基础库
            if d_val is None and base_m in base_lib:
                d_val, d_src = _extract_depth_from_fdn_lib_out(base_lib[base_m])
            # 4) 标准基础编码几何尺寸兜底（如 WK1490 / GZZ24140 / L3232 / TW1280）
            if d_val is None:
                cdims = _infer_dimensions_from_code(m_raw, "")
                for ck, clbl in (("pile_l", "编码推算桩长"), ("grav_d", "编码推算基础深"), ("orig_h", "编码推算埋深")):
                    cv = _to_pos_float(cdims.get(ck))
                    if cv is not None:
                        d_val, d_src = cv, clbl
                        break
            if d_val is not None and d_val > 0:
                leg_depths.append((d_val, f"{leg}腿{m_raw}({d_src}={d_val:g}m)"))

        if leg_depths:
            max_d, max_desc = max(leg_depths, key=lambda x: x[0])
            depth_map[tid] = (max_d, max_desc)
    return depth_map


def parse_multiline_soil_layers(
    cell_text: str,
    *,
    default_fdn_depth_m: float | None = None,
    fdn_depth_source: str = "",
    groundwater_depth_m: float | None = None,
    remark: str = "",
    rules_cfg: dict | None = None,
) -> list[dict[str, Any]]:
    """解析单格内多行分层土质文本（如 `0~0.5m 耕土\\n0.5~1.5m 粉土\\n1.5m以下 卵石`）。"""
    raw = str(cell_text or "").strip()
    if not raw:
        return []

    # 先按换行/分号拆行，再对同一行内连续出现多个深度段（如 `0~0.5m耕土 0.5~1.5m粉土`）二次切分
    chunks: list[str] = []
    for line in re.split(r"[\r\n;；]+", raw):
        line = line.strip()
        if not line:
            continue
        sub_parts = [p.strip() for p in _INLINE_LAYER_SPLIT_RE.split(line) if p and p.strip()]
        chunks.extend(sub_parts if sub_parts else [line])

    layers: list[dict[str, Any]] = []
    for seg in chunks:
        # 剥离段落编号（如「1、」「①」「1. 耕土」），严禁误剥小数如「0.5~1.5m」「1.5m以下」的整数与小数点！
        seg_clean = re.sub(r"^(?:[①②③④⑤⑥]\s*|\d+(?:[、)）]|\.(?!\d))\s*)", "", seg).strip()
        if not seg_clean:
            continue
        m_rng = _LAYER_RANGE_RE.search(seg_clean)
        m_open = _LAYER_OPEN_RE.search(seg_clean) if not m_rng else None

        if m_rng:
            top_m = float(m_rng.group(1))
            bot_m = float(m_rng.group(2))
            desc = m_rng.group(3).strip(" ，,。；;")
            thickness = round(max(0.0, bot_m - top_m), 3) if bot_m > top_m else round(bot_m, 3)
            std_soil, hit, needs_pending, note = map_standard_soil_detail(
                desc,
                groundwater_depth_m=groundwater_depth_m,
                layer_top_m=top_m,
                layer_bot_m=bot_m,
                fdn_depth_m=default_fdn_depth_m,
                remark=remark,
                rules_cfg=rules_cfg,
            )
            layers.append({
                "raw_desc": desc,
                "raw_segment": seg_clean,
                "std_soil": std_soil or desc,
                "hit": hit,
                "needs_pending": needs_pending,
                "soil_note": note,
                "top_m": top_m,
                "bot_m": bot_m,
                "depth_m": thickness,
                "is_open_layer": False,
                "depth_note": f"区间 {top_m:g}~{bot_m:g}m → 厚度 {thickness:g}m",
                "depth_formula_trace": f"{bot_m:g} - {top_m:g} = {thickness:g}m",
            })
        elif m_open:
            top_m = float(m_open.group(1))
            desc = m_open.group(2).strip(" ，,。；;")
            eff_bot_m: float | None = None
            if default_fdn_depth_m is not None and default_fdn_depth_m > 0:
                thickness = round(max(0.5, default_fdn_depth_m - top_m), 3)
                eff_bot_m = round(default_fdn_depth_m, 3)
                src_lbl = fdn_depth_source or f"基础深 {default_fdn_depth_m:g}m"
                d_trace = f"max(0.5, {default_fdn_depth_m:g} - {top_m:g}) = {thickness:g}m（依据{src_lbl}）"
                d_note = f"原文为 {top_m:g}m 以下（按{src_lbl}闭合：max(0.5, {default_fdn_depth_m:g} - {top_m:g}) = {thickness:g}m，开放末层待复核）"
            else:
                thickness = round(top_m, 3) if top_m > 0 else 1.0
                d_trace = f"开放末层 {top_m:g}m 以下（缺基础埋深，暂记 {thickness:g}m）"
                d_note = f"原文为 {top_m:g}m 以下（开放末层，暂记界深 {thickness:g}m，待按实际基础埋深核填）"
            std_soil, hit, needs_pending, note = map_standard_soil_detail(
                desc,
                groundwater_depth_m=groundwater_depth_m,
                layer_top_m=top_m,
                layer_bot_m=eff_bot_m,
                fdn_depth_m=default_fdn_depth_m,
                remark=remark,
                rules_cfg=rules_cfg,
            )
            layers.append({
                "raw_desc": desc,
                "raw_segment": seg_clean,
                "std_soil": std_soil or desc,
                "hit": hit,
                "needs_pending": needs_pending,
                "soil_note": note,
                "top_m": top_m,
                "bot_m": eff_bot_m,
                "depth_m": thickness,
                "is_open_layer": True,
                "depth_note": d_note,
                "depth_formula_trace": d_trace,
            })
        else:
            # 普通单行岩土描述（配合外部独立 depth/ratio 列使用）
            std_soil, hit, needs_pending, note = map_standard_soil_detail(
                seg_clean,
                groundwater_depth_m=groundwater_depth_m,
                fdn_depth_m=default_fdn_depth_m,
                remark=remark,
                rules_cfg=rules_cfg,
            )
            layers.append({
                "raw_desc": seg_clean,
                "raw_segment": seg_clean,
                "std_soil": std_soil or seg_clean,
                "hit": hit,
                "needs_pending": needs_pending,
                "soil_note": note,
                "top_m": None,
                "bot_m": None,
                "depth_m": None,
                "is_open_layer": False,
                "depth_note": "",
                "depth_formula_trace": "",
            })

    # 若地勘仅列浅表封闭层但基础最大埋深/桩长显著深于地下水位，向末层补充水坑/降排水提醒
    if (
        layers
        and groundwater_depth_m is not None
        and default_fdn_depth_m is not None
        and default_fdn_depth_m > groundwater_depth_m
    ):
        already_flagged = any(
            (l.get("std_soil") in ("水坑", "泥水坑", "流砂坑")) or ("地下水位" in str(l.get("soil_note") or ""))
            for l in layers
        )
        if not already_flagged:
            last_l = layers[-1]
            if last_l.get("std_soil") not in ("岩石(爆破)", "岩石(人凿)", "冻土(≥300mm)"):
                gw_std, _, _, gw_note = map_standard_soil_detail(
                    last_l.get("raw_desc") or last_l.get("std_soil") or "",
                    groundwater_depth_m=groundwater_depth_m,
                    fdn_depth_m=default_fdn_depth_m,
                    remark=remark,
                    rules_cfg=rules_cfg,
                )
                last_l["std_soil"] = gw_std or last_l["std_soil"]
                last_l["needs_pending"] = True
                src_lbl = fdn_depth_source or f"基础深{default_fdn_depth_m:g}m"
                last_l["soil_note"] = f"{gw_note}（联查{src_lbl}深于地下水位{groundwater_depth_m:g}m）"

    return layers


def _detect_survey_col_map(texts: list[str]) -> dict[str, int]:
    col_map: dict[str, int] = {}
    for ci, t in enumerate(texts):
        ht = re.sub(r"\s+", "", str(t or ""))
        if ("塔号" in ht or "杆塔" in ht) and "tower" not in col_map:
            col_map["tower"] = ci
        elif any(k in ht for k in ("土质", "岩土", "地层", "地质条件")) and "soil" not in col_map:
            col_map["soil"] = ci
        elif ("比例" in ht or "%" in ht) and "ratio" not in col_map:
            col_map["ratio"] = ci
        elif ("深" in ht or "厚" in ht) and "水位" not in ht and "depth" not in col_map:
            col_map["depth"] = ci
        elif any(k in ht for k in ("地形", "地貌", "植被", "地表", "附着", "土地性质")) and "terrain" not in col_map:
            col_map["terrain"] = ci
        elif ("水位" in ht or "地下水" in ht) and "groundwater" not in col_map:
            col_map["groundwater"] = ci
        elif ("备注" in ht or "说明" in ht or "建议" in ht) and "remark" not in col_map:
            col_map["remark"] = ci
        elif ("经过地名" in ht or "地名" in ht or "所在地" in ht or "位置" in ht) and "place" not in col_map:
            col_map["place"] = ci
        elif ("市" in ht or "州" in ht) and "city" not in col_map:
            col_map["city"] = ci
        elif ("县" in ht or "区" in ht) and "county" not in col_map:
            col_map["county"] = ci
        elif ("镇" in ht or "街道" in ht) and "town" not in col_map:
            col_map["town"] = ci
        elif ("村" in ht or "社区" in ht) and "village" not in col_map:
            col_map["village"] = ci
    return col_map


def _extract_docx_cell_text(tc, w_ns: str) -> str:
    """保留 Word 表格单元格内各段落 `<w:p>` 与换行 `<w:br/>` 的换行分隔符，防止多层土质粘连。"""
    para_lines: list[str] = []
    for p in tc.findall(f"./{w_ns}p"):
        buf: list[str] = []
        for elem in p.iter():
            if elem.tag == f"{w_ns}t" and elem.text:
                buf.append(elem.text)
            elif elem.tag == f"{w_ns}br":
                buf.append("\n")
        txt = "".join(buf).strip()
        if txt:
            para_lines.append(txt)
    if para_lines:
        return "\n".join(para_lines)
    # 兜底
    parts = [t.text for t in tc.findall(f".//{w_ns}t") if t.text]
    return "".join(parts).strip()


def _parse_groundwater_m(raw_gw: str, extra_text: str = "") -> float | None:
    s = str(raw_gw or "").strip()
    if s and not any(k in s for k in ("未见", "无", "不考虑", "-")):
        m = _NUM_RE.search(s)
        if m:
            try:
                return float(m.group(0))
            except ValueError:
                pass
    m2 = _GW_DEPTH_RE.search(str(extra_text or ""))
    if m2:
        try:
            return float(m2.group(1))
        except ValueError:
            pass
    return None


def _build_tower_survey_rows(
    *,
    tower: str,
    layers: list[dict[str, Any]],
    terrain_desc: str = "",
    city: str | None = None,
    county: str | None = None,
    town: str | None = None,
    village: str | None = None,
    admin_ambiguous: bool = False,
    admin_ambiguous_note: str = "",
    ev: dict | None = None,
    method: str = "extract",
    design_stage: str = "施工图预算",
    project_id: str | None = None,
    rules_cfg: dict | None = None,
    truncated_collector: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """把单基塔的土质层列表 + 地形地貌附着物打包为 1~4 行规范勘测记录（严格遵守阶段 C/D 互斥、超 4 行显式告警与 V..AG 默认留空）。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    survey_cfg = cfg.get("survey") or {}
    is_prelim = is_feasibility_or_prelim_stage(design_stage)
    auto_perm = bool(survey_cfg.get("auto_emit_permanent_row", True))
    fill_explicit_defaults = bool(survey_cfg.get("fill_default_cols_explicitly", False))

    att = extract_attachments_and_land(terrain_desc, rules_cfg=cfg)
    crops = att["crops"]
    fruit_trees = att["fruit_trees"]
    nonfruit_trees = att["nonfruit_trees"]

    # 按 20261208 规则展开每类附着物的 (临时 / 永久) 行项，并记录超出 4 行块的截断项（严禁静默丢弃！）
    def _expand_entries_all(items: list, *, allow_perm: bool) -> list[tuple[Any, str]]:
        out_entries: list[tuple[Any, str]] = []
        for it in items:
            out_entries.append((it, "临时"))
            if allow_perm and auto_perm:
                out_entries.append((it, "永久"))
        return out_entries

    crop_entries_all = _expand_entries_all(crops, allow_perm=(not att["is_wasteland"]))
    fruit_entries_all = _expand_entries_all(fruit_trees, allow_perm=True)
    nonfruit_entries_all = _expand_entries_all(nonfruit_trees, allow_perm=True)
    layers_all = list(layers or [])

    crop_entries = crop_entries_all[:4]
    fruit_entries = fruit_entries_all[:4]
    nonfruit_entries = nonfruit_entries_all[:4]
    eff_layers = layers_all[:4]

    dropped_layers = layers_all[4:]
    dropped_crops = crop_entries_all[4:]
    dropped_fruit = fruit_entries_all[4:]
    dropped_nonfruit = nonfruit_entries_all[4:]

    n_rows = max(1, len(eff_layers), len(crop_entries), len(fruit_entries), len(nonfruit_entries))
    n_rows = min(4, n_rows)

    out_rows: list[dict[str, Any]] = []
    for idx in range(n_rows):
        layer = eff_layers[idx] if idx < len(eff_layers) else None
        crop_it = crop_entries[idx] if idx < len(crop_entries) else None
        fruit_it = fruit_entries[idx] if idx < len(fruit_entries) else None
        nonfruit_it = nonfruit_entries[idx] if idx < len(nonfruit_entries) else None

        soil_val = layer["std_soil"] if layer else None
        soil_hit = bool(layer["hit"]) if layer else False
        soil_pending = bool(layer.get("needs_pending")) if layer else True
        soil_note = str(layer.get("soil_note") or "") if layer else ""
        layer_method = str(layer.get("method") or method) if layer else method

        # 阶段二选一互斥：可研/初设填 C 比例% 置 D=None；施设填 D 分层深(m) 置 C=None
        if is_prelim:
            ratio_v = layer.get("ratio_pct") if layer else None
            depth_v = None
            depth_is_open = False
            depth_note = ""
            depth_trace = ""
        else:
            ratio_v = None
            depth_v = layer.get("depth_m") if layer else None
            depth_is_open = bool(layer.get("is_open_layer")) if layer else False
            depth_note = str(layer.get("depth_note") or "") if layer else ""
            depth_trace = str(layer.get("depth_formula_trace") or depth_note) if layer else ""
            # 若仅有比例无深度（例如电阻率兜底），保留 ratio_v 以便人工核对
            if depth_v is None and layer and layer.get("ratio_pct") is not None and layer_method in ("cross_doc_extract", "llm_semantic"):
                ratio_v = layer.get("ratio_pct")

        is_first = (idx == 0)
        evs = [ev] if ev else []

        # 仅在显式开启 fill_default_cols_explicitly 时提供浅表层接地土质候选；默认严格留空 None
        shallow_ground_soil = None
        if fill_explicit_defaults and is_first and soil_val and soil_hit and (depth_v is None or float(depth_v) <= 1.5):
            shallow_ground_soil = soil_val

        out: dict[str, Any] = {
            "杆塔号": tower,
            "基础土质.土质类型": soil_val,
            "基础土质.比例（%）": ratio_v,
            "基础土质.分层深(m)": depth_v,
            "青苗.种类": crop_it[0] if crop_it else None,
            "青苗.占地面积（亩）": None,
            "青苗.占地类型": crop_it[1] if crop_it else None,
            "挂果类林木.种类": fruit_it[0]["kind"] if fruit_it else None,
            "挂果类林木.类型": fruit_it[0]["stage"] if fruit_it else None,
            "挂果类林木.占地面积（亩）": None,
            "挂果类林木.占地类型": fruit_it[1] if fruit_it else None,
            "非挂果类林木.种类": nonfruit_it[0]["kind"] if nonfruit_it else None,
            "非挂果类林木.类型": nonfruit_it[0]["dbh"] if nonfruit_it else None,
            "非挂果类林木.占地面积（亩）": None,
            "非挂果类林木.占地类型": nonfruit_it[1] if nonfruit_it else None,
            "塔基位土地性质": att["land_kind"] if is_first else None,
            "林地类型": att["forest_type"] if is_first else None,
            "地点.州（市）": city if is_first else None,
            "地点.县（市、区）": county if is_first else None,
            "地点.镇（街道）": town if is_first else None,
            "地点.村（社区）": village if is_first else None,
            "临时占地林地面积": None,
            "挖土方式": None,
            "接地土质类型": shallow_ground_soil,
            "排水沟土质类型": None,
            "尖峰及施工基面土质类型": None,
            "挡土墙土质类型": None,
            "护坡土质类型": None,
            "湿陷性黄土": None,
            "实际弃土距离.人运": None,
            "实际弃土距离.汽运": None,
            "实际取土距离.人运": None,
            "实际取土距离.汽运": None,
        }

        if soil_val is None:
            st_soil = "empty"
            conf_soil = 0.0
        elif layer_method == "llm_semantic":
            st_soil = "llm_pending"
            conf_soil = 0.74
        elif soil_hit and not soil_pending and layer_method == "extract":
            st_soil = "confirmed"
            conf_soil = 0.92
        else:
            st_soil = "pending"
            conf_soil = 0.75

        prov: dict[str, Any] = {
            "杆塔号": make_prov("extract", conf=0.99, status="confirmed", machine_value=tower, evidences=evs),
            "基础土质.土质类型": make_prov(
                layer_method, conf=conf_soil, status=st_soil,
                machine_value=soil_val, note=soil_note, formula_trace=soil_note, evidences=evs,
            ),
            "基础土质.比例（%）": make_prov(
                layer_method,
                conf=0.92 if (ratio_v is not None and not soil_pending) else (0.72 if ratio_v is not None else 0.0),
                status=(
                    "confirmed"
                    if (ratio_v is not None and layer and layer.get("ratio_confirmed") and layer_method == "extract")
                    else ("pending" if ratio_v is not None else "empty")
                ),
                unit="%", machine_value=ratio_v,
                note=(layer.get("ratio_note") or "") if layer else "",
                evidences=evs,
            ),
            "基础土质.分层深(m)": make_prov(
                layer_method,
                conf=0.95 if (depth_v is not None and not depth_is_open) else (0.78 if depth_v is not None else 0.0),
                status=(
                    "confirmed"
                    if (depth_v is not None and not depth_is_open and soil_hit and not soil_pending)
                    else ("pending" if depth_v is not None else "empty")
                ),
                unit="m", machine_value=depth_v,
                note=depth_note, formula_trace=depth_trace, evidences=evs,
            ),
            "青苗.种类": make_prov(
                "extract", conf=0.86 if crop_it else 0.0,
                status="pending" if crop_it else "empty",
                machine_value=out["青苗.种类"],
                note=f"地形地貌命中青苗「{out['青苗.种类']}」，外业复核项" if crop_it else "",
                evidences=evs,
            ),
            "青苗.占地面积（亩）": make_prov(
                "derive", conf=0.0, status="pending" if crop_it else "empty", unit="亩",
                machine_value=None, note="待云南2021占地引擎重算" if crop_it else "",
                evidences=evs,
            ),
            "青苗.占地类型": make_prov(
                "rule", conf=0.85 if crop_it else 0.0,
                status="pending" if crop_it else "empty",
                machine_value=out["青苗.占地类型"],
                note="按云南2021口径分配临时/永久行" if crop_it else "",
                evidences=evs,
            ),
            "挂果类林木.种类": make_prov(
                "extract", conf=0.85 if fruit_it else 0.0,
                status="pending" if fruit_it else "empty",
                machine_value=out["挂果类林木.种类"],
                note=f"地形地貌命中挂果林木「{out['挂果类林木.种类']}」，外业复核项" if fruit_it else "",
                evidences=evs,
            ),
            "挂果类林木.类型": make_prov(
                "rule" if (fruit_it and fruit_it[0]["stage_is_default"]) else "extract",
                conf=0.65 if (fruit_it and fruit_it[0]["stage_is_default"]) else (0.85 if fruit_it else 0.0),
                status="pending" if (fruit_it and out["挂果类林木.类型"]) else "empty",
                machine_value=out["挂果类林木.类型"],
                note=(
                    f"原文未注挂果期，按配置默认「{out['挂果类林木.类型']}」（待外业复核）"
                    if (fruit_it and fruit_it[0]["stage_is_default"])
                    else ("由地形地貌提取挂果期" if fruit_it else "")
                ),
                evidences=evs,
            ),
            "挂果类林木.占地面积（亩）": make_prov(
                "derive", conf=0.0, status="pending" if fruit_it else "empty", unit="亩",
                machine_value=None, note="待云南2021占地引擎重算" if fruit_it else "",
                evidences=evs,
            ),
            "挂果类林木.占地类型": make_prov(
                "rule", conf=0.85 if fruit_it else 0.0,
                status="pending" if fruit_it else "empty",
                machine_value=out["挂果类林木.占地类型"], evidences=evs,
            ),
            "非挂果类林木.种类": make_prov(
                "extract", conf=0.85 if nonfruit_it else 0.0,
                status="pending" if nonfruit_it else "empty",
                machine_value=out["非挂果类林木.种类"],
                note=f"地形地貌命中非挂果林木「{out['非挂果类林木.种类']}」，外业复核项" if nonfruit_it else "",
                evidences=evs,
            ),
            "非挂果类林木.类型": make_prov(
                "rule" if (nonfruit_it and nonfruit_it[0]["dbh_is_default"]) else "extract",
                conf=0.65 if (nonfruit_it and nonfruit_it[0]["dbh_is_default"]) else (0.85 if nonfruit_it else 0.0),
                status="pending" if (nonfruit_it and out["非挂果类林木.类型"]) else "empty",
                machine_value=out["非挂果类林木.类型"],
                note=(
                    f"原文未注胸径等级，按配置默认「{out['非挂果类林木.类型']}」（待外业复核）"
                    if (nonfruit_it and nonfruit_it[0]["dbh_is_default"])
                    else ("由地形地貌提取胸径等级" if nonfruit_it else "")
                ),
                evidences=evs,
            ),
            "非挂果类林木.占地面积（亩）": make_prov(
                "derive", conf=0.0, status="pending" if nonfruit_it else "empty", unit="亩",
                machine_value=None, note="待云南2021占地引擎重算" if nonfruit_it else "",
                evidences=evs,
            ),
            "非挂果类林木.占地类型": make_prov(
                "rule", conf=0.85 if nonfruit_it else 0.0,
                status="pending" if nonfruit_it else "empty",
                machine_value=out["非挂果类林木.占地类型"], evidences=evs,
            ),
            "塔基位土地性质": make_prov(
                "derive",
                conf=0.85 if (is_first and att["land_kind"]) else 0.0,
                status="pending" if (is_first and (att["land_kind"] or att["land_note"])) else "empty",
                machine_value=out["塔基位土地性质"],
                note=att["land_note"] if is_first else "",
                evidences=evs,
            ),
            "林地类型": make_prov(
                "derive",
                conf=0.80 if (is_first and att["forest_type"]) else 0.0,
                status="pending" if (is_first and att["forest_type"]) else "empty",
                machine_value=out["林地类型"],
                note=att["forest_note"] if is_first else "",
                evidences=evs,
            ),
            "地点.州（市）": make_prov(
                method,
                conf=0.92 if (is_first and city and not admin_ambiguous) else (0.55 if (is_first and city) else 0.0),
                status=("pending" if (is_first and admin_ambiguous) else ("confirmed" if (is_first and city) else "empty")),
                machine_value=out["地点.州（市）"],
                note=(admin_ambiguous_note if (is_first and admin_ambiguous) else ""),
                evidences=evs,
            ),
            "地点.县（市、区）": make_prov(
                method,
                conf=0.92 if (is_first and county and not admin_ambiguous) else (0.55 if (is_first and county) else 0.0),
                status=("pending" if (is_first and admin_ambiguous) else ("confirmed" if (is_first and county) else "empty")),
                machine_value=out["地点.县（市、区）"],
                note=(admin_ambiguous_note if (is_first and admin_ambiguous) else ""),
                evidences=evs,
            ),
            "地点.镇（街道）": make_prov(
                method,
                conf=0.55 if (is_first and town and admin_ambiguous) else (0.92 if (is_first and town) else 0.0),
                status=("pending" if (is_first and town and admin_ambiguous) else ("confirmed" if (is_first and town) else "empty")),
                machine_value=out["地点.镇（街道）"],
                note=(admin_ambiguous_note if (is_first and town and admin_ambiguous) else ""),
                evidences=evs,
            ),
            "地点.村（社区）": make_prov(method, conf=0.92 if (is_first and village) else 0.0, status="confirmed" if (is_first and village) else "empty", machine_value=out["地点.村（社区）"], evidences=evs),
            "临时占地林地面积": make_prov("constant", conf=1.0, status="empty", machine_value=None, note="模板原生留空（需同步林木临时占地时请人工触发）"),
            "挖土方式": make_prov("constant", conf=1.0, status="empty", machine_value=None, note="模板原生留空由造价软件读取内置默认"),
            "接地土质类型": make_prov(
                "derive" if shallow_ground_soil else "constant",
                conf=0.80 if shallow_ground_soil else 1.0,
                status="pending" if shallow_ground_soil else "empty",
                machine_value=shallow_ground_soil,
                note="浅表层(≤1.5m)土质候选，待核实" if shallow_ground_soil else "模板原生留空由造价软件读取内置默认",
                evidences=evs if shallow_ground_soil else [],
            ),
        }

        row_obj: dict[str, Any] = {
            "row_id": f"{tower}#{idx + 1}",
            "tower_id": tower,
            "layer_idx": idx + 1,
            "out": out,
            "prov": prov,
        }
        if project_id:
            row_obj["project_id"] = project_id
        out_rows.append(row_obj)

    # #8a 单塔超 4 行块显式截断告警：在保留末行对应列写 pending + 详细提示，并在首行与 truncated_collector 留痕
    trunc_channels: dict[str, dict[str, Any]] = {}
    trunc_specs = (
        ("土层", "基础土质.土质类型", len(layers_all), [str(x.get("std_soil") or x.get("raw_desc") or "") for x in dropped_layers]),
        ("青苗", "青苗.种类", len(crop_entries_all), [f"{it[0]}({it[1]})" for it in dropped_crops]),
        ("挂果类林木", "挂果类林木.种类", len(fruit_entries_all), [f"{it[0]['kind']}({it[1]})" for it in dropped_fruit]),
        ("非挂果类林木", "非挂果类林木.种类", len(nonfruit_entries_all), [f"{it[0]['kind']}({it[1]})" for it in dropped_nonfruit]),
    )
    for ch_lbl, col_k, total_n, dropped_lbls in trunc_specs:
        if not dropped_lbls:
            continue
        n_drop = len(dropped_lbls)
        preview = "、".join(dropped_lbls[:4]) + ("等" if n_drop > 4 else "")
        ch_warn = f"存在 {n_drop} 项{ch_lbl}超出4行块已合并/截断（含：{preview}），请人工核对"
        last_pv = out_rows[-1]["prov"].get(col_k)
        if isinstance(last_pv, dict):
            last_pv["status"] = "pending"
            prev_note = str(last_pv.get("note") or "").strip()
            last_pv["note"] = f"{prev_note}；{ch_warn}" if prev_note else ch_warn
        trunc_channels[ch_lbl] = {
            "column": col_k,
            "total": total_n,
            "kept": 4,
            "dropped": n_drop,
            "dropped_items": dropped_lbls,
        }

    if trunc_channels:
        dropped_total = sum(int(v["dropped"]) for v in trunc_channels.values())
        detail_str = "；".join(f"{k}截断{v['dropped']}项" for k, v in trunc_channels.items())
        summary_warn = f"存在 {dropped_total} 项超出4行块已合并/截断（{detail_str}），请人工核对"
        out_rows[0]["truncation_warning"] = summary_warn
        prev_tid_note = str(out_rows[0]["prov"]["杆塔号"].get("note") or "").strip()
        out_rows[0]["prov"]["杆塔号"]["note"] = f"{prev_tid_note}；{summary_warn}" if prev_tid_note else summary_warn
        if truncated_collector is not None:
            truncated_collector.append({
                "tower_id": tower,
                "dropped_total": dropped_total,
                "channels": trunc_channels,
                "warning": summary_warn,
            })

    return out_rows


def _parse_survey_table_records(
    raw_records: list[dict[str, Any]],
    *,
    design_stage: str = "施工图预算",
    rules_cfg: dict | None = None,
    tower_fdn_depth_map: dict[str, tuple[float, str] | float] | None = None,
    truncated_collector: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """将按行读取的原始地勘附表记录聚合为按塔分块的标准化勘测行（兼容每层一行与单格多行两种表式）。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    fdn_map = tower_fdn_depth_map or {}
    by_tower: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    last_ctx_city = ""
    last_ctx_county = ""

    for rec in raw_records:
        tid = rec["tower"]
        if tid not in by_tower:
            order.append(tid)
            by_tower[tid] = {
                "layers": [],
                "terrain_parts": [],
                "city": None,
                "county": None,
                "town": None,
                "village": None,
                "admin_ambiguous": False,
                "admin_ambiguous_note": "",
                "ev": rec.get("ev"),
            }
        bucket = by_tower[tid]
        if rec.get("terrain"):
            bucket["terrain_parts"].append(rec["terrain"])
        for ak in ("city", "county", "town", "village"):
            if rec.get(ak) and not bucket[ak]:
                bucket[ak] = rec[ak]
        if bucket["city"] or bucket["county"]:
            last_ctx_city = str(bucket["city"] or last_ctx_city)
            last_ctx_county = str(bucket["county"] or last_ctx_county)
        if rec.get("place") and not (bucket["city"] and bucket["county"] and bucket["town"]):
            adm = resolve_admin_hierarchy(
                rec["place"],
                context_city=str(bucket["city"] or last_ctx_city),
                context_county=str(bucket["county"] or last_ctx_county),
                rules_cfg=cfg,
            )
            for ak in ("city", "county", "town", "village"):
                if adm.get(ak) and not bucket[ak]:
                    bucket[ak] = adm[ak]
            if adm.get("ambiguous"):
                bucket["admin_ambiguous"] = True
                bucket["admin_ambiguous_note"] = str(adm.get("ambiguous_note") or "")
            elif adm.get("city") or adm.get("county"):
                last_ctx_city = str(adm.get("city") or last_ctx_city)
                last_ctx_county = str(adm.get("county") or last_ctx_county)

        fdn_entry = fdn_map.get(tid)
        if isinstance(fdn_entry, tuple):
            fdn_depth_m, fdn_depth_src = fdn_entry[0], fdn_entry[1]
        elif fdn_entry is not None:
            fdn_depth_m, fdn_depth_src = float(fdn_entry), f"基础深{float(fdn_entry):g}m"
        else:
            fdn_depth_m, fdn_depth_src = None, ""

        gw_m = _parse_groundwater_m(rec.get("groundwater", ""), f"{rec.get('soil_raw', '')} {rec.get('remark', '')}")
        parsed_layers = parse_multiline_soil_layers(
            rec.get("soil_raw", ""),
            default_fdn_depth_m=fdn_depth_m,
            fdn_depth_source=fdn_depth_src,
            groundwater_depth_m=gw_m,
            remark=rec.get("remark", ""),
            rules_cfg=cfg,
        )
        # 若表格带有独立深度/比例列且本单元格为单层描述，回填该列值
        if len(parsed_layers) == 1:
            if parsed_layers[0]["depth_m"] is None and rec.get("depth_col") is not None:
                parsed_layers[0]["depth_m"] = rec["depth_col"]
                parsed_layers[0]["depth_note"] = f"地勘表独立深度列：{rec['depth_col']:g}m"
            if rec.get("ratio_col") is not None:
                parsed_layers[0]["ratio_pct"] = rec["ratio_col"]
                parsed_layers[0]["ratio_confirmed"] = True
        bucket["layers"].extend(parsed_layers)

    rows: list[dict[str, Any]] = []
    for tid in order:
        b = by_tower[tid]
        terrain_combined = "；".join(dict.fromkeys(p for p in b["terrain_parts"] if p))
        # 若地形地貌列为空但岩土描述里带地类词，传岩土描述兜底检测土地性质
        if not terrain_combined:
            terrain_combined = " ".join(l["raw_desc"] for l in b["layers"])
        rows.extend(_build_tower_survey_rows(
            tower=tid,
            layers=b["layers"],
            terrain_desc=terrain_combined,
            city=b["city"],
            county=b["county"],
            town=b["town"],
            village=b["village"],
            admin_ambiguous=bool(b["admin_ambiguous"]),
            admin_ambiguous_note=str(b["admin_ambiguous_note"] or ""),
            ev=b["ev"],
            method="extract",
            design_stage=design_stage,
            rules_cfg=cfg,
            truncated_collector=truncated_collector,
        ))
    return rows


def parse_survey_docx(
    path: str,
    rel_path: str = "",
    *,
    design_stage: str = "施工图预算",
    rules_cfg: dict | None = None,
    tower_fdn_depth_map: dict[str, tuple[float, str] | float] | None = None,
    truncated_collector: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """纯标准库解析 Word(.docx)《岩土工程勘测/勘察报告》附表1（支持单格多行土层 + 地形地貌 + 地下水位）。"""
    rel = (rel_path or "").replace("\\", "/")
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return []
            xml_bytes = zf.read("word/document.xml")
    except (OSError, zipfile.BadZipFile):
        return []

    root = ET.fromstring(xml_bytes)
    raw_records: list[dict[str, Any]] = []
    cur_tower = ""

    for tbl in root.findall(f".//{w_ns}tbl"):
        col_map: dict[str, int] = {}
        for tr in tbl.findall(f"./{w_ns}tr"):
            texts = [_extract_docx_cell_text(tc, w_ns) for tc in tr.findall(f"./{w_ns}tc")]
            if not any(texts):
                continue
            joined = "".join(texts)
            if ("塔号" in joined or "杆塔" in joined) and any(k in joined for k in ("土质", "岩土", "地层", "地质条件")):
                col_map = _detect_survey_col_map(texts)
                continue

            if not col_map or "soil" not in col_map:
                continue

            def _get(k: str) -> str:
                i = col_map.get(k)
                return texts[i].strip() if (i is not None and i < len(texts)) else ""

            t_raw = re.sub(r"\s+", "", _get("tower")).upper()
            if _TOWER_ID_RE.match(t_raw):
                cur_tower = t_raw
            elif t_raw:
                continue

            soil_raw = _get("soil")
            if not cur_tower or not soil_raw:
                continue

            m_rat = _NUM_RE.search(_get("ratio"))
            m_dep = _NUM_RE.search(_get("depth"))
            ratio_v = float(m_rat.group()) if m_rat else None
            depth_v = float(m_dep.group()) if m_dep else None
            terrain_s = _get("terrain")
            gw_s = _get("groundwater")
            rem_s = _get("remark")

            ev = make_evidence(
                "Word勘测报告逐塔分层表", rel,
                page=None, bbox=None,
                raw_text=f"{cur_tower} | {soil_raw.replace(chr(10), '; ')} | {terrain_s}"[:160],
            )
            raw_records.append({
                "tower": cur_tower,
                "soil_raw": soil_raw,
                "ratio_col": ratio_v,
                "depth_col": depth_v,
                "terrain": terrain_s,
                "groundwater": gw_s,
                "remark": rem_s,
                "place": _get("place"),
                "city": _get("city") or None,
                "county": _get("county") or None,
                "town": _get("town") or None,
                "village": _get("village") or None,
                "ev": ev,
            })

    return _parse_survey_table_records(
        raw_records,
        design_stage=design_stage,
        rules_cfg=rules_cfg,
        tower_fdn_depth_map=tower_fdn_depth_map,
        truncated_collector=truncated_collector,
    )


def parse_survey_pdf(
    path: str,
    rel_path: str = "",
    cache_dir=None,
    *,
    design_stage: str = "施工图预算",
    rules_cfg: dict | None = None,
    tower_fdn_depth_map: dict[str, tuple[float, str] | float] | None = None,
    truncated_collector: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """解析 PDF《岩土工程勘测/勘察报告》逐塔土质分层附表，支持单格多行土层与地形地貌解析。"""
    doc = cache.get_doc_features(path, cache_dir=cache_dir)
    rel = (rel_path or "").replace("\\", "/")
    raw_records: list[dict[str, Any]] = []
    cur_tower = ""
    col_map: dict[str, int] = {}

    for p_idx, pg in enumerate(doc["pages"]):
        txt = pg.get("text") or ""
        if not any(k in txt for k in ("土质", "岩土", "分层", "塔号", "杆塔")):
            continue
        grid = GridCellExtractor.extract_page(path, p_idx, cache_dir=cache_dir)
        for item in grid.get("rows") or []:
            if item.get("kind") != "row":
                continue
            texts = item.get("texts") or []
            joined = "".join(texts)
            if ("塔号" in joined or "杆塔" in joined) and any(k in joined for k in ("土质", "岩土", "地层", "地质条件")):
                col_map = _detect_survey_col_map(texts)
                continue

            if not col_map or "soil" not in col_map:
                continue

            def _get(k: str) -> str:
                i = col_map.get(k)
                return str(texts[i] or "").strip() if (i is not None and i < len(texts)) else ""

            t_raw = re.sub(r"\s+", "", _get("tower")).upper()
            if _TOWER_ID_RE.match(t_raw):
                cur_tower = t_raw
            elif t_raw:
                continue

            soil_raw = _get("soil")
            if not cur_tower or not soil_raw:
                continue

            m_rat = _NUM_RE.search(_get("ratio"))
            m_dep = _NUM_RE.search(_get("depth"))
            ratio_v = float(m_rat.group()) if m_rat else None
            depth_v = float(m_dep.group()) if m_dep else None
            terrain_s = _get("terrain")

            ev = make_evidence(
                "PDF勘测报告逐塔分层表", rel,
                page=p_idx + 1, bbox=item.get("bbox"),
                raw_text=f"{cur_tower} | {soil_raw.replace(chr(10), '; ')} | {terrain_s}"[:160],
            )
            raw_records.append({
                "tower": cur_tower,
                "soil_raw": soil_raw,
                "ratio_col": ratio_v,
                "depth_col": depth_v,
                "terrain": terrain_s,
                "groundwater": _get("groundwater"),
                "remark": _get("remark"),
                "place": _get("place"),
                "city": _get("city") or None,
                "county": _get("county") or None,
                "town": _get("town") or None,
                "village": _get("village") or None,
                "ev": ev,
            })

    return _parse_survey_table_records(
        raw_records,
        design_stage=design_stage,
        rules_cfg=rules_cfg,
        tower_fdn_depth_map=tower_fdn_depth_map,
        truncated_collector=truncated_collector,
    )


def parse_manual_soil_ratios(
    manual_source: str | dict | None,
    rel_path: str = "",
    *,
    cache_dir=None,
    rules_cfg: dict | None = None,
) -> dict[str, Any]:
    """从《设计说明书》主要技术经济指标 / 地质概况 / 工程地质 / 土质统计章节提取可研/初设全线土质比例（%）。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    sec_hints = (cfg.get("survey") or {}).get("manual_soil_ratio_sections") or [
        "主要技术经济指标", "地质概况", "工程地质", "土质统计", "土质分类",
    ]
    pages_text: list[tuple[int | None, str]] = []
    rel = str(rel_path or "").replace("\\", "/")

    if isinstance(manual_source, dict):
        rel = rel or str(manual_source.get("rel") or "")
        p_str = str(manual_source.get("path") or "")
        if p_str:
            manual_source = p_str
        else:
            manual_source = str(manual_source.get("text") or "")

    if isinstance(manual_source, str) and manual_source:
        if manual_source.lower().endswith(".pdf"):
            try:
                doc = cache.get_doc_features(manual_source, cache_dir=cache_dir)
                for idx, pg in enumerate(doc.get("pages") or []):
                    pages_text.append((idx + 1, str(pg.get("text") or "")))
            except Exception:  # noqa: BLE001
                pages_text = []
        else:
            pages_text.append((1, manual_source))

    best_items: list[dict[str, Any]] = []
    best_score = -1.0
    best_meta: dict[str, Any] = {"page": None, "section": "", "raw_text": "", "sum_pct": 0.0, "sum_ok": False, "rel": rel}

    for page_no, txt in pages_text:
        if not txt or ("%" not in txt and "％" not in txt):
            continue
        lines = txt.splitlines()
        for li, line in enumerate(lines):
            if "%" not in line and "％" not in line:
                continue
            window_ctx = "\n".join(lines[max(0, li - 4):min(len(lines), li + 3)])
            matched_sec = next((sh for sh in sec_hints if sh in window_ctx), "")
            if not matched_sec and not any(k in line for k in ("土质", "普通土", "坚土", "松砂石", "岩石", "泥水坑", "水坑")):
                continue
            # 跳过地形比例行（平地/丘陵/山地/高山）
            if any(tk in line for tk in ("丘陵", "一般山地", "高山大岭", "架线地形", "运输地形")):
                continue

            agg: dict[str, dict[str, Any]] = {}
            for raw_k, pct_s in _MANUAL_RATIO_ITEM_RE.findall(line):
                raw_clean = re.sub(r"^(?:其中|全线|沿线|基础|土质比例|土质分类|地质|为|占|[:：、，,；;])+", "", raw_k).strip()
                if not raw_clean or any(tk in raw_clean for tk in ("丘陵", "山地", "平地", "高山", "泥沼", "河网")):
                    continue
                std_soil, hit = map_standard_soil(raw_clean, rules_cfg=cfg)
                if not hit or not std_soil:
                    continue
                pct_v = round(float(pct_s), 2)
                if pct_v <= 0 or pct_v > 100:
                    continue
                if std_soil in agg:
                    agg[std_soil]["ratio_pct"] = round(agg[std_soil]["ratio_pct"] + pct_v, 2)
                    agg[std_soil]["raw_terms"].append(raw_clean)
                else:
                    agg[std_soil] = {
                        "std_soil": std_soil,
                        "raw_terms": [raw_clean],
                        "ratio_pct": pct_v,
                        "hit": True,
                    }
            if not agg:
                continue
            items = list(agg.values())
            tot = round(sum(it["ratio_pct"] for it in items), 2)
            sum_ok = abs(tot - 100.0) <= 0.1
            score = (10.0 if sum_ok else 0.0) + (5.0 if matched_sec else 0.0) + len(items)
            if score > best_score:
                best_score = score
                best_items = items
                best_meta = {
                    "page": page_no,
                    "section": matched_sec or "说明书正文",
                    "raw_text": line.strip()[:160],
                    "sum_pct": tot,
                    "sum_ok": sum_ok,
                    "rel": rel,
                }

    return {"items": best_items, **best_meta}


def _apply_llm_soil_normalization(rows: list[dict[str, Any]], llm_soil_fn, *, rules_cfg: dict | None = None) -> int:
    """对未命中标准 10 类词典的岩土描述批量调用 Tier 1 LLM (`tizi/prompts/llm_survey_soil_v1.md`)，强制标 `llm_pending`。"""
    if not callable(llm_soil_fn) or not rows:
        return 0
    unmapped_raws: list[str] = []
    for r in rows:
        pv_soil = (r.get("prov") or {}).get("基础土质.土质类型") or {}
        raw_s = str((r.get("out") or {}).get("基础土质.土质类型") or "").strip()
        if raw_s and raw_s not in VALID_SOIL_OPTIONS and pv_soil.get("status") != "confirmed":
            if raw_s not in unmapped_raws:
                unmapped_raws.append(raw_s)
    if not unmapped_raws:
        return 0

    llm_hits = 0
    try:
        m_res = llm_soil_fn(unmapped_raws) or {}
        llm_map = m_res.get("mappings") if isinstance(m_res, dict) else {}
        if isinstance(llm_map, list):
            llm_map = {str(it.get("raw") or ""): it for it in llm_map if isinstance(it, dict) and it.get("raw")}
        for r in rows:
            pv_soil = (r.get("prov") or {}).get("基础土质.土质类型") or {}
            raw_s = str((r.get("out") or {}).get("基础土质.土质类型") or "").strip()
            if raw_s in (llm_map or {}) and pv_soil.get("status") != "confirmed":
                info = llm_map[raw_s]
                std_s = info.get("std_soil")
                if std_s in VALID_SOIL_OPTIONS:
                    r["out"]["基础土质.土质类型"] = std_s
                    pv_soil["method"] = "llm_semantic"
                    pv_soil["status"] = "llm_pending"
                    pv_soil["conf"] = round(min(0.78, 0.58 + 0.20 * float(info.get("self_conf") or 0.85)), 3)
                    pv_soil["note"] = f"Tier 1 LLM 地质语义归一：「{raw_s}」→「{std_s}」（{info.get('reasoning') or '待确认'}）"
                    llm_hits += 1
                if info.get("land_kind") and not r["out"].get("塔基位土地性质"):
                    nlk, nlnote = _normalize_land_kind(info["land_kind"], raw_s, rules_cfg=rules_cfg)
                    r["out"]["塔基位土地性质"] = nlk
                    r["prov"]["塔基位土地性质"] = make_prov(
                        "llm_semantic",
                        conf=0.72 if nlk else 0.0,
                        status="llm_pending" if nlk else "pending",
                        machine_value=nlk,
                        note=nlnote or "LLM 语义初判土地性质，待确认",
                    )
    except Exception:  # noqa: BLE001
        pass
    return llm_hits


def _make_survey_row(
    *,
    tower,
    soil_val,
    soil_confirmed,
    soil_note,
    ratio=None,
    depth=None,
    land=None,
    raw_desc="",
    city=None,
    county=None,
    town=None,
    village=None,
    ev=None,
    method="extract",
    project_id=None,
    layer_idx=1,
    rules_cfg=None,
):
    """兼容旧单行构造入口，同时遵循 20261208 旱地红线与 V..AG 默认留空策略。"""
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    fill_explicit = bool((cfg.get("survey") or {}).get("fill_default_cols_explicitly", False))
    evs = [ev] if ev else []
    norm_land, land_note = _normalize_land_kind(land, raw_desc, rules_cfg=cfg)
    shallow_ground_soil = (
        soil_val
        if (fill_explicit and soil_confirmed and depth is not None and float(depth) <= 1.5)
        else None
    )
    out = {
        "杆塔号": tower,
        "基础土质.土质类型": soil_val,
        "基础土质.比例（%）": ratio,
        "基础土质.分层深(m)": depth,
        "青苗.种类": None,
        "青苗.占地面积（亩）": None,
        "青苗.占地类型": None,
        "挂果类林木.种类": None,
        "挂果类林木.类型": None,
        "挂果类林木.占地面积（亩）": None,
        "挂果类林木.占地类型": None,
        "非挂果类林木.种类": None,
        "非挂果类林木.类型": None,
        "非挂果类林木.占地面积（亩）": None,
        "非挂果类林木.占地类型": None,
        "塔基位土地性质": norm_land,
        "林地类型": None,
        "地点.州（市）": city,
        "地点.县（市、区）": county,
        "地点.镇（街道）": town,
        "地点.村（社区）": village,
        "临时占地林地面积": None,
        "挖土方式": None,
        "接地土质类型": shallow_ground_soil,
    }
    st_soil = "llm_pending" if method == "llm_semantic" else ("confirmed" if soil_confirmed else "pending")
    prov = {
        "杆塔号": make_prov("extract", conf=0.99, status="confirmed", machine_value=tower, evidences=evs),
        "基础土质.土质类型": make_prov(
            method,
            conf=0.92 if soil_confirmed and method != "llm_semantic" else 0.72,
            status=st_soil if soil_val else "pending",
            machine_value=soil_val, note=soil_note, formula_trace=soil_note, evidences=evs,
        ),
        "基础土质.比例（%）": make_prov(
            method,
            conf=0.95 if (ratio is not None and soil_confirmed) else (0.7 if ratio is not None else 0.0),
            status="confirmed" if (ratio is not None and soil_confirmed and method == "extract") else ("pending" if ratio is not None else "empty"),
            unit="%", machine_value=ratio, evidences=evs,
        ),
        "基础土质.分层深(m)": make_prov(
            method,
            conf=0.95 if depth is not None else 0.0,
            status="confirmed" if (depth is not None and soil_confirmed) else ("pending" if depth is not None else "empty"),
            unit="m", machine_value=depth, evidences=evs,
        ),
        "青苗.种类": make_prov("extract", conf=0.0, status="empty", machine_value=None, note="外业清点项"),
        "青苗.占地面积（亩）": make_prov("extract", conf=0.0, status="empty", unit="亩", machine_value=None, note="外业清点项"),
        "塔基位土地性质": make_prov(
            "derive",
            conf=0.75 if norm_land else 0.0,
            status="pending" if (norm_land or land_note) else "empty",
            machine_value=norm_land, note=land_note, evidences=evs,
        ),
        "林地类型": make_prov("extract", conf=0.0, status="empty", machine_value=None, note="外业清点项"),
        "地点.州（市）": make_prov(method, conf=0.9 if city else 0.0, status="confirmed" if city else "empty", machine_value=city, evidences=evs),
        "地点.县（市、区）": make_prov(method, conf=0.9 if county else 0.0, status="confirmed" if county else "empty", machine_value=county, evidences=evs),
        "地点.镇（街道）": make_prov(method, conf=0.9 if town else 0.0, status="confirmed" if town else "empty", machine_value=town, evidences=evs),
        "地点.村（社区）": make_prov(method, conf=0.9 if village else 0.0, status="confirmed" if village else "empty", machine_value=village, evidences=evs),
        "临时占地林地面积": make_prov("constant", conf=1.0, status="empty", machine_value=None, note="模板原生留空"),
        "挖土方式": make_prov("constant", conf=1.0, status="empty", machine_value=None, note="模板原生留空由造价软件读取内置默认"),
        "接地土质类型": make_prov(
            "derive" if shallow_ground_soil else "constant",
            conf=0.8 if shallow_ground_soil else 1.0,
            status="pending" if shallow_ground_soil else "empty",
            machine_value=shallow_ground_soil,
            note="浅表层(≤1.5m)土质候选，待核实" if shallow_ground_soil else "模板原生留空由造价软件读取内置默认",
            evidences=evs if shallow_ground_soil else [],
        ),
    }
    row_obj = {"row_id": f"{tower}#{layer_idx}", "tower_id": tower, "layer_idx": layer_idx, "out": out, "prov": prov}
    if project_id:
        row_obj["project_id"] = project_id
    return row_obj


_NO_BLAST_NOTE_RE = re.compile(
    r"([^。\n；;]{0,40}(?:禁止放炮|严禁放炮|禁止爆破|严禁爆破|不得放炮|不得爆破|全线禁爆|禁爆|不宜爆破)[^。\n；;]{0,20})"
)

# 补充云南常见乡镇/街道 → (州/市, 县/区) 反推词典（覆盖玉溪市江川区/红塔区/华宁县/通海县/澄江市等高频乡镇）
_EXTRA_TOWN_TO_PARENT: dict[str, tuple[str, str]] = {
    # 玉溪市江川区
    "星云街道": ("玉溪市", "江川区"),
    "宁海街道": ("玉溪市", "江川区"),
    "大街街道": ("玉溪市", "江川区"),
    "江城镇": ("玉溪市", "江川区"),
    "前卫镇": ("玉溪市", "江川区"),
    "九溪镇": ("玉溪市", "江川区"),
    "路居镇": ("玉溪市", "江川区"),
    "安化乡": ("玉溪市", "江川区"),
    "安化彝族乡": ("玉溪市", "江川区"),
    "雄关乡": ("玉溪市", "江川区"),
    # 玉溪市红塔区
    "玉兴街道": ("玉溪市", "红塔区"),
    "凤凰街道": ("玉溪市", "红塔区"),
    "玉带街道": ("玉溪市", "红塔区"),
    "北城街道": ("玉溪市", "红塔区"),
    "春和街道": ("玉溪市", "红塔区"),
    "李棋街道": ("玉溪市", "红塔区"),
    "大营街街道": ("玉溪市", "红塔区"),
    "研和街道": ("玉溪市", "红塔区"),
    "高仓街道": ("玉溪市", "红塔区"),
    "小石桥彝族乡": ("玉溪市", "红塔区"),
    "洛河彝族乡": ("玉溪市", "红塔区"),
    # 玉溪市华宁县 / 通海县 / 易门县 / 峨山县
    "宁州街道": ("玉溪市", "华宁县"),
    "盘溪镇": ("玉溪市", "华宁县"),
    "华溪镇": ("玉溪市", "华宁县"),
    "青龙镇": ("玉溪市", "华宁县"),
    "秀山街道": ("玉溪市", "通海县"),
    "杨广镇": ("玉溪市", "通海县"),
    "河西镇": ("玉溪市", "通海县"),
    "四街镇": ("玉溪市", "通海县"),
    "纳古镇": ("玉溪市", "通海县"),
    "龙泉街道": ("玉溪市", "易门县"),
    "双江街道": ("玉溪市", "峨山县"),
    # 昆明市补充
    "昆阳镇": ("昆明市", "晋宁区"),
    "晋城镇": ("昆明市", "晋宁区"),
    "古滇街道": ("昆明市", "晋宁区"),
    "化乐镇": ("昆明市", "晋宁区"),
}
_ADMIN_CITY_COUNTY_RE = re.compile(
    r"([\u4e00-\u9fff]{2,5}(?:市|州|自治州))\s*([\u4e00-\u9fff]{2,5}(?:区|县|市))"
)
_ADMIN_TOWER_RANGE_RE = re.compile(
    r"([\u4e00-\u9fff]{2,5}(?:区|县|市))境内[^。；;\n]{0,40}[（(]\s*(N?[A-Z]{1,2})(\d+)\s*[-～~—至]\s*(N?[A-Z]{1,2})?(\d+)\s*[）)]"
)


def _lookup_extra_town_parent(text: str) -> tuple[str, str, str] | None:
    """从乡镇名或含前缀噪声的地名（如「集成监测九溪镇」）中反推 (city, county, matched_town)。"""
    s = re.sub(r"\s+", "", str(text or ""))
    if not s:
        return None
    if s in _EXTRA_TOWN_TO_PARENT:
        c, co = _EXTRA_TOWN_TO_PARENT[s]
        return c, co, s
    for tw in sorted(_EXTRA_TOWN_TO_PARENT.keys(), key=len, reverse=True):
        if tw in s:
            c, co = _EXTRA_TOWN_TO_PARENT[tw]
            return c, co, tw
    return None


def _resolve_data_root_from_manual(manual_src: dict | str | None) -> str:
    if isinstance(manual_src, dict):
        p = str(manual_src.get("path") or "").strip()
        r = str(manual_src.get("rel") or "").replace("\\", "/").strip("/")
        if p and r:
            p_norm = p.replace("\\", "/")
            if p_norm.lower().endswith("/" + r.lower()):
                return p[: len(p) - len(r) - 1]
        if p and os.path.isfile(p):
            # 上溯最多两级常见卷册目录（一、综合部分）
            parent = os.path.dirname(p)
            grand = os.path.dirname(parent)
            if os.path.isdir(grand):
                return grand
            return parent
    return ""


def _detect_no_blast_constraint(
    *,
    no_blast_constraint: bool | str | None = None,
    config_notes_text: str = "",
    struct_pdf_path: str | None = None,
    tower_rows: list | None = None,
    foundation_rows: list | None = None,
    manual_src: dict | str | None = None,
    manual_text: str = "",
    cache_dir=None,
) -> tuple[bool, str, dict | None]:
    """从配置表表注/说明检测「禁止放炮/禁爆」约束，返回 `(active, reason_text, evidence)`。"""
    if isinstance(no_blast_constraint, bool):
        if no_blast_constraint:
            return True, "工程配置显式启用禁爆约束", None
        return False, "", None
    if isinstance(no_blast_constraint, str) and no_blast_constraint.strip():
        return True, no_blast_constraint.strip(), None

    # 1) 显式传入的配置表表注文本
    if config_notes_text:
        m = _NO_BLAST_NOTE_RE.search(str(config_notes_text))
        if m:
            snippet = re.sub(r"\s+", "", m.group(1))
            return True, f"配置表表注「{snippet}」", None

    # 2) 从配置表 PDF（显式路径或由 tower_rows/foundation_rows evidences + manual_src 反推）前 2 页提取表注
    cand_pdf = str(struct_pdf_path or "").strip()
    cand_rel = ""
    if not cand_pdf:
        data_root = _resolve_data_root_from_manual(manual_src)
        if data_root:
            for rows_src in (tower_rows or [], foundation_rows or []):
                for rr in rows_src[:10]:
                    prov = (rr.get("prov") or {}) if isinstance(rr, dict) else {}
                    for pv in prov.values():
                        for ev in (pv.get("evidences") or []) if isinstance(pv, dict) else []:
                            f_rel = str((ev or {}).get("file") or "").strip()
                            if f_rel and f_rel.lower().endswith(".pdf"):
                                full_p = os.path.join(data_root, f_rel.replace("/", os.sep))
                                if os.path.isfile(full_p):
                                    cand_pdf = full_p
                                    cand_rel = f_rel
                                    break
                        if cand_pdf:
                            break
                    if cand_pdf:
                        break
                if cand_pdf:
                    break

    if cand_pdf and os.path.isfile(cand_pdf):
        try:
            with pymupdf.open(cand_pdf) as doc:
                for pi in range(min(3, len(doc))):
                    ptxt = str(doc[pi].get_text("text") or "")
                    m = _NO_BLAST_NOTE_RE.search(ptxt)
                    if m:
                        snippet = re.sub(r"\s+", "", m.group(1))
                        ev = make_evidence(
                            "杆塔及基础配置明细表·表注",
                            cand_rel or os.path.basename(cand_pdf),
                            page=pi + 1,
                            raw_text=snippet,
                        )
                        return True, f"配置表表注「{snippet}」", ev
        except Exception:  # noqa: BLE001
            pass

    # 3) 检查说明书文本中的显式禁爆条款
    if manual_text:
        m = _NO_BLAST_NOTE_RE.search(str(manual_text))
        if m:
            snippet = re.sub(r"\s+", "", m.group(1))
            return True, f"设计说明「{snippet}」", None

    return False, "", None


def _extract_manual_admin_context(
    manual_src: dict | str | None,
    manual_text: str = "",
    basic_rows: list | None = None,
    elec_tower_data: dict | None = None,
) -> dict[str, Any]:
    """从说明书/基本信息/电气塔位表首页提取工程经过的 (市, 县) 列表及显式塔号区间行政区划映射。"""
    texts: list[str] = []
    if manual_text:
        texts.append(str(manual_text))
    if isinstance(manual_src, dict) and manual_src.get("path") and os.path.isfile(str(manual_src["path"])):
        try:
            with pymupdf.open(str(manual_src["path"])) as doc:
                for pi in range(min(15, len(doc))):
                    t = str(doc[pi].get_text("text") or "")
                    if any(k in t for k in ("行政区域", "境内", "经过", "工程概况")):
                        texts.append(t)
        except Exception:  # noqa: BLE001
            pass
    elif isinstance(manual_src, str) and manual_src and not manual_src.lower().endswith(".pdf"):
        texts.append(manual_src)

    if isinstance(elec_tower_data, dict):
        rel_et = ""
        for rec in (elec_tower_data.get("towers") or {}).values():
            if isinstance(rec, dict) and rec.get("rel"):
                rel_et = str(rec["rel"])
                break
        if rel_et:
            droot = _resolve_data_root_from_manual(manual_src)
            if droot:
                et_p = os.path.join(droot, rel_et.replace("/", os.sep))
                if os.path.isfile(et_p):
                    try:
                        with pymupdf.open(et_p) as doc:
                            for pi in range(min(3, len(doc))):
                                texts.append(str(doc[pi].get_text("text") or ""))
                    except Exception:  # noqa: BLE001
                        pass

    combined = "\n".join(texts)
    # 剥离折行断词（如「昆明市晋\n宁区」）
    compact_lines = re.sub(r"(?<=[\u4e00-\u9fff])\s*\n\s*(?=[\u4e00-\u9fff])", "", combined)

    pairs: list[tuple[str, str]] = []
    county_to_city: dict[str, str] = {}
    _BAD_CITY_PREF = ("工程", "线路", "公司", "供电", "电网", "变电", "开发", "行政", "区域", "经过", "主要", "设计", "建设")
    for m in _ADMIN_CITY_COUNTY_RE.finditer(compact_lines):
        city = m.group(1).strip()
        county = m.group(2).strip()
        if any(b in city or b in county for b in _BAD_CITY_PREF):
            continue
        if len(city) < 2 or len(county) < 2:
            continue
        pair = (city, county)
        if pair not in pairs:
            pairs.append(pair)
        county_to_city.setdefault(county, city)

    tower_ranges: list[tuple[str, int, int, str, str]] = []
    for m in _ADMIN_TOWER_RANGE_RE.finditer(compact_lines):
        county = m.group(1).strip()
        pref = m.group(2).upper()
        n1, n2 = int(m.group(3)), int(m.group(5))
        city = county_to_city.get(county, "")
        if not city:
            for c_p, co_p in pairs:
                if co_p == county:
                    city = c_p
                    break
        if city and county:
            tower_ranges.append((pref, min(n1, n2), max(n1, n2), city, county))

    # 若说明书提到唯一默认区县（或除去显式塔号区间后的剩余区县），记录为工程兜底区县
    non_range_pairs = [
        p for p in pairs
        if not any(tr[4] == p[1] for tr in tower_ranges)
    ]
    remainder_pair = non_range_pairs[0] if len(non_range_pairs) == 1 else (pairs[0] if len(pairs) == 1 else None)

    return {
        "pairs": pairs,
        "tower_ranges": tower_ranges,
        "remainder_pair": remainder_pair,
    }


def _apply_no_blast_override(
    rows: list[dict[str, Any]],
    reason: str,
    ev: dict | None = None,
) -> int:
    """P1-8：依据配置表禁爆/禁止放炮约束，将全部「岩石(爆破)」层覆写为「岩石(人凿)」并标 pending 写明依据。"""
    if not rows or not reason:
        return 0
    overridden = 0
    for r in rows:
        out = r.get("out") or {}
        prov = r.setdefault("prov", {})
        if out.get("基础土质.土质类型") != "岩石(爆破)":
            continue
        pv = prov.get("基础土质.土质类型")
        if isinstance(pv, dict) and (pv.get("method") == "manual" or pv.get("actor") == "human"):
            continue
        out["基础土质.土质类型"] = "岩石(人凿)"
        old_note = str((pv or {}).get("note") or "").strip()
        old_trace = str((pv or {}).get("formula_trace") or "").strip()
        old_evs = list((pv or {}).get("evidences") or [])
        if ev and ev not in old_evs:
            old_evs.append(ev)
        ov_note = f"依据{reason}禁爆约束，由「岩石(爆破)」覆写为「岩石(人凿)」（待人工核认）"
        new_note = f"{old_note}；{ov_note}" if old_note else ov_note
        new_trace = f"{old_trace} → 禁爆覆写：岩石(人凿)（{reason}）" if old_trace else f"禁爆覆写：岩石(爆破)→岩石(人凿)（{reason}）"
        prov["基础土质.土质类型"] = make_prov(
            str((pv or {}).get("method") or "derive"),
            conf=0.85,
            status="pending",
            machine_value="岩石(人凿)",
            note=new_note,
            formula_trace=new_trace,
            evidences=old_evs,
        )
        overridden += 1
    return overridden


def build_survey_sheet(
    *,
    survey_src: dict | None,
    tower_rows: list,
    rho_records: dict,
    rho_rel: str = "",
    default_city: str = "",
    cache_dir=None,
    llm_soil_fn=None,
    design_stage: str = "",
    manual_src: dict | str | None = None,
    manual_text: str = "",
    elec_tower_data: dict | None = None,
    basic_rows: list | None = None,
    foundation_rows: list | None = None,
    foundation_lib_rows: list | None = None,
    rules_cfg: dict | None = None,
    no_blast_constraint: bool | str | None = None,
    config_notes_text: str = "",
    struct_pdf_path: str | None = None,
) -> dict[str, Any]:
    """构建《勘测信息一览表》：
    - 可研/初设阶段：优先提取设计说明书土质比例填 `C` 列（Σ=100%），`D` 列留空；
    - 施设/施工图阶段：优先解析 `.docx`/`.pdf` 地勘附表1单格多行土层与地形地貌填 `D` 列，`C` 列留空；
    - 缺勘察报告优雅降级至电阻率报告岩土骨架；
    - 支持 Tier 1 LLM 语义归一（`llm_pending`）+ 行政区划与云南 2021 占地联动。
    """
    cfg = rules_cfg if isinstance(rules_cfg, dict) else load_aux_rules()
    yn_ver = str((cfg.get("yunnan_2021") or {}).get("version") or "yn_2021_trial")

    eff_stage = str(design_stage or "").strip()
    if not eff_stage and basic_rows:
        for br in basic_rows:
            st_cand = str((br.get("out") or {}).get("设计阶段") or "").strip()
            if st_cand:
                eff_stage = st_cand
                break
    if not eff_stage:
        eff_stage = "施工图预算"
    is_prelim = is_feasibility_or_prelim_stage(eff_stage)

    tower_pid_map: dict[str, str] = {}
    ordered_towers: list[str] = []
    for tr in tower_rows or []:
        tid = str((tr.get("out") or {}).get("杆塔号") or "").strip().upper()
        if tid:
            if tid not in tower_pid_map:
                ordered_towers.append(tid)
            if tr.get("project_id"):
                tower_pid_map[tid] = str(tr["project_id"])

    elec_towers = (elec_tower_data or {}).get("towers") or {}
    fb_admin = resolve_admin_hierarchy(default_city, fallback_city=default_city, rules_cfg=cfg)
    tower_fdn_depth_map = _resolve_tower_foundation_depth_map(foundation_rows, foundation_lib_rows)
    truncated_towers: list[dict[str, Any]] = []

    no_blast_active, no_blast_reason, no_blast_ev = _detect_no_blast_constraint(
        no_blast_constraint=no_blast_constraint,
        config_notes_text=config_notes_text,
        struct_pdf_path=struct_pdf_path,
        tower_rows=tower_rows,
        foundation_rows=foundation_rows,
        manual_src=manual_src,
        manual_text=manual_text,
        cache_dir=cache_dir,
    )
    manual_admin_ctx = _extract_manual_admin_context(
        manual_src=manual_src,
        manual_text=manual_text,
        basic_rows=basic_rows,
        elec_tower_data=elec_tower_data,
    )

    def _call_llm_soil(raw_list: list[str]):
        if not callable(llm_soil_fn):
            return {}
        try:
            sig = inspect.signature(llm_soil_fn).parameters
            if no_blast_active and ("no_blast_constraint" in sig or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.values())):
                return llm_soil_fn(raw_list, no_blast_constraint=no_blast_reason) or {}
        except (TypeError, ValueError):
            pass
        return llm_soil_fn(raw_list) or {}

    def _tower_range_admin(tid: str) -> tuple[str, str] | None:
        m_t = re.match(r"^(N?[A-Z]{1,2})(\d+)", str(tid or "").strip().upper())
        if not m_t:
            return None
        tp, tn = m_t.group(1), int(m_t.group(2))
        for rp, r1, r2, rc, rco in manual_admin_ctx.get("tower_ranges") or []:
            if rp == tp and r1 <= tn <= r2:
                return rc, rco
        return None

    def _has_admin_val(a: dict[str, Any] | None) -> bool:
        return bool(isinstance(a, dict) and any(a.get(k) for k in ("city", "county", "town", "village")))

    def _enrich_rows_with_project_and_admin(rows_list: list[dict[str, Any]]) -> None:
        # 预扫描同工程各塔已锁定的州/市/县上下文（同时支持标准字典、扩展云南乡镇反推及说明书塔号区间）
        seg_locked_ctx: dict[str, tuple[str, str]] = {}
        seen_probe: set[str] = set()
        for row in rows_list:
            out = row.get("out") or {}
            tid = str(row.get("tower_id") or out.get("杆塔号") or "").strip().upper()
            if not tid or tid in seen_probe:
                continue
            seen_probe.add(tid)
            seg_k = str(row.get("project_id") or tower_pid_map.get(tid) or "")
            if seg_k in seg_locked_ctx:
                continue
            if out.get("地点.州（市）") or out.get("地点.县（市、区）"):
                seg_locked_ctx[seg_k] = (str(out.get("地点.州（市）") or ""), str(out.get("地点.县（市、区）") or ""))
                continue
            erec_p = elec_towers.get(tid) or {}
            loc_p = str(erec_p.get("location_name") or erec_p.get("place_name") or out.get("地点.镇（街道）") or "").strip()
            if loc_p:
                adm_p = resolve_admin_hierarchy(
                    loc_p,
                    fallback_city=fb_admin.get("city") or "",
                    fallback_county=fb_admin.get("county") or "",
                    rules_cfg=cfg,
                )
                if not adm_p.get("ambiguous") and (adm_p.get("city") or adm_p.get("county")):
                    seg_locked_ctx[seg_k] = (str(adm_p.get("city") or ""), str(adm_p.get("county") or ""))
                    continue
                extra_p = _lookup_extra_town_parent(loc_p)
                if extra_p:
                    seg_locked_ctx[seg_k] = (extra_p[0], extra_p[1])
                    continue

        last_adm: dict[str, dict[str, Any]] = {}
        seen_first: set[str] = set()
        for row in rows_list:
            out = row.setdefault("out", {})
            prov = row.setdefault("prov", {})
            tid = str(row.get("tower_id") or out.get("杆塔号") or "").strip().upper()
            if not tid:
                continue
            row["tower_id"] = tid
            if tid in tower_pid_map and not row.get("project_id"):
                row["project_id"] = tower_pid_map[tid]
            if tid in seen_first:
                continue
            seen_first.add(tid)
            seg_k = str(row.get("project_id") or "")
            erec = elec_towers.get(tid) or {}
            loc_name = str(erec.get("location_name") or erec.get("place_name") or "").strip()
            existing_town = str(out.get("地点.镇（街道）") or "").strip()
            prev_adm = last_adm.get(seg_k) or {}
            locked_c, locked_co = seg_locked_ctx.get(seg_k, ("", ""))
            ctx_city = str(prev_adm.get("city") or locked_c or fb_admin.get("city") or "")
            ctx_county = str(prev_adm.get("county") or locked_co or fb_admin.get("county") or "")

            eff_loc = loc_name or existing_town
            if eff_loc:
                adm = resolve_admin_hierarchy(
                    eff_loc,
                    fallback_city=fb_admin.get("city") or "",
                    fallback_county=fb_admin.get("county") or "",
                    context_city=ctx_city,
                    context_county=ctx_county,
                    rules_cfg=cfg,
                )
                ev_loc = (
                    make_evidence(
                        "电气部分杆塔明细表·经过地名",
                        str(erec.get("rel") or ""),
                        page=erec.get("page"),
                        bbox=erec.get("location_bbox"),
                        raw_text=f"{tid} 经过地名：{loc_name}",
                    )
                    if loc_name else None
                )
                # P1-8：若标准表未识别该乡镇的市/县（如玉溪江川区星云街道/宁海街道/江城镇/前卫镇/九溪镇/安化乡），通过扩展词典反推补齐
                if not adm.get("ambiguous") and not (adm.get("city") and adm.get("county")):
                    extra_hit = _lookup_extra_town_parent(eff_loc)
                    if extra_hit:
                        adm = dict(adm)
                        adm["city"] = adm.get("city") or extra_hit[0]
                        adm["county"] = adm.get("county") or extra_hit[1]
                        if not adm.get("town"):
                            adm["town"] = extra_hit[2]
                        st_adm, conf_adm = "pending", 0.90
                        note_adm = f"由已知乡镇「{extra_hit[2]}」及工程行政区划上下文反推补全"
                        last_adm[seg_k] = adm
                    elif adm.get("city") or adm.get("county"):
                        st_adm, conf_adm = "confirmed", 0.95
                        note_adm = f"电气杆塔明细表经过地名「{eff_loc}」补全"
                        last_adm[seg_k] = adm
                    else:
                        # 尝试说明书塔号区间或剩余唯一行政区兜底
                        tr_pair = _tower_range_admin(tid) or manual_admin_ctx.get("remainder_pair")
                        if tr_pair:
                            adm = dict(adm)
                            adm["city"], adm["county"] = tr_pair[0], tr_pair[1]
                            st_adm, conf_adm = "pending", 0.85
                            note_adm = f"结合经过地名「{eff_loc}」与说明书行政区划上下文补全"
                            last_adm[seg_k] = adm
                        else:
                            st_adm, conf_adm = "confirmed", 0.95
                            note_adm = f"电气杆塔明细表经过地名「{eff_loc}」补全"
                elif adm.get("ambiguous"):
                    st_adm, conf_adm = "pending", 0.55
                    note_adm = str(adm.get("ambiguous_note") or f"经过地名「{eff_loc}」命中重名乡镇，待人工核选")
                else:
                    st_adm, conf_adm = "confirmed", 0.95
                    note_adm = f"电气杆塔明细表经过地名「{eff_loc}」补全"
                    if adm.get("city") or adm.get("county"):
                        last_adm[seg_k] = adm
            elif seg_k in last_adm and _has_admin_val(last_adm[seg_k]):
                adm = last_adm[seg_k]
                ev_loc = None
                st_adm, conf_adm, note_adm = "pending", 0.82, "由同段相邻杆塔经过地名顺延继承"
            elif locked_c or locked_co:
                # 双向继承：同工程后续杆塔已锁定州/市/县时（如 proj_2 后段有宁海街道），向同工程前序空塔回填
                adm = {"city": locked_c, "county": locked_co}
                ev_loc = None
                st_adm, conf_adm, note_adm = "pending", 0.82, "由同工程已识别乡镇上下文反推补全"
            elif _tower_range_admin(tid):
                rc, rco = _tower_range_admin(tid)
                adm = {"city": rc, "county": rco}
                ev_loc = None
                st_adm, conf_adm, note_adm = "pending", 0.85, "由设计说明书行政区划塔号区间补全"
            elif manual_admin_ctx.get("remainder_pair"):
                rc, rco = manual_admin_ctx["remainder_pair"]
                adm = {"city": rc, "county": rco}
                ev_loc = None
                st_adm, conf_adm, note_adm = "pending", 0.82, "由设计说明书工程行政区划上下文补全"
            elif _has_admin_val(fb_admin):
                adm = fb_admin
                ev_loc = None
                st_adm, conf_adm, note_adm = "pending", 0.85, "由工程所在地兜底补全"
            else:
                continue
            is_ambig = bool(adm.get("ambiguous"))
            for col_k, ak in (
                ("地点.州（市）", "city"),
                ("地点.县（市、区）", "county"),
                ("地点.镇（街道）", "town"),
                ("地点.村（社区）", "village"),
            ):
                if not out.get(col_k) and adm.get(ak):
                    out[col_k] = adm[ak]
                    prov[col_k] = make_prov(
                        "extract" if loc_name else "derive",
                        conf=conf_adm, status=st_adm,
                        machine_value=adm[ak], note=note_adm,
                        evidences=[ev_loc] if ev_loc else [],
                    )
                elif is_ambig and ak in ("city", "county") and not out.get(col_k):
                    prov[col_k] = make_prov(
                        "extract" if loc_name else "derive",
                        conf=0.0, status="pending",
                        machine_value=None, note=note_adm,
                        evidences=[ev_loc] if ev_loc else [],
                    )

    # 路径 A：可研 / 初设阶段优先提取《设计说明书》全线土质比例（填 C 列，D 列严格留空）
    if is_prelim and (manual_src or manual_text):
        m_src_eff = manual_text if manual_text else manual_src
        m_rel = (manual_src.get("rel", "") if isinstance(manual_src, dict) else "")
        m_res = parse_manual_soil_ratios(m_src_eff, rel_path=m_rel, cache_dir=cache_dir, rules_cfg=cfg)
        m_items = m_res.get("items") or []
        if m_items:
            ev_m = make_evidence(
                f"设计说明书·{m_res.get('section') or '地质概况'}",
                m_res.get("rel") or m_rel,
                page=m_res.get("page"),
                raw_text=m_res.get("raw_text") or "",
            )
            ratio_layers = [
                {
                    "raw_desc": "、".join(it["raw_terms"]),
                    "std_soil": it["std_soil"],
                    "hit": True,
                    "needs_pending": not m_res.get("sum_ok"),
                    "soil_note": f"设计说明书{m_res.get('section')}土质比例：{it['std_soil']} {it['ratio_pct']:g}%",
                    "ratio_pct": it["ratio_pct"],
                    "ratio_confirmed": bool(m_res.get("sum_ok")),
                    "ratio_note": (
                        f"全线土质比例合计 {m_res.get('sum_pct'):g}%（Σ=100%校验通过）"
                        if m_res.get("sum_ok")
                        else f"全线土质比例合计 {m_res.get('sum_pct'):g}% ≠ 100%，待人工核平"
                    ),
                    "depth_m": None,
                    "is_open_layer": False,
                    "depth_note": "",
                    "method": "extract",
                }
                for it in m_items
            ]
            rows_m: list[dict[str, Any]] = []
            target_tids = ordered_towers or ["全线"]
            for tid in target_tids:
                rows_m.extend(_build_tower_survey_rows(
                    tower=tid,
                    layers=ratio_layers,
                    terrain_desc="",
                    ev=ev_m,
                    method="extract",
                    design_stage=eff_stage,
                    project_id=tower_pid_map.get(tid),
                    rules_cfg=cfg,
                    truncated_collector=truncated_towers,
                ))
            _enrich_rows_with_project_and_admin(rows_m)
            nb_ov_m = _apply_no_blast_override(rows_m, no_blast_reason, no_blast_ev) if no_blast_active else 0
            return {
                "rows": rows_m,
                "missing_source": "",
                "source_files": [m_res["rel"]] if m_res.get("rel") else [],
                "meta": {
                    "mode": "manual_ratio",
                    "design_stage": eff_stage,
                    "land_formula_version": yn_ver,
                    "rows": len(rows_m),
                    "ratio_sum_pct": m_res.get("sum_pct"),
                    "llm_normalized": 0,
                    "fdn_depth_linked_towers": len(tower_fdn_depth_map),
                    "truncated_towers": truncated_towers,
                    "no_blast_active": no_blast_active,
                    "no_blast_reason": no_blast_reason,
                    "no_blast_overridden_rows": nb_ov_m,
                },
            }

    # 路径 B：施设（或具备地勘报告时）解析《岩土工程勘测/勘察报告》(.docx / .pdf)
    if survey_src and survey_src.get("path"):
        spath = str(survey_src["path"])
        srel = str(survey_src.get("rel") or "").replace("\\", "/")
        if spath.lower().endswith(".docx"):
            parsed = parse_survey_docx(
                spath,
                rel_path=srel,
                design_stage=eff_stage,
                rules_cfg=cfg,
                tower_fdn_depth_map=tower_fdn_depth_map,
                truncated_collector=truncated_towers,
            )
            mode_tag = "survey_docx"
        else:
            parsed = parse_survey_pdf(
                spath,
                rel_path=srel,
                cache_dir=cache_dir,
                design_stage=eff_stage,
                rules_cfg=cfg,
                tower_fdn_depth_map=tower_fdn_depth_map,
                truncated_collector=truncated_towers,
            )
            mode_tag = "survey_pdf"
        if parsed:
            llm_hits = _apply_llm_soil_normalization(parsed, llm_soil_fn, rules_cfg=cfg)
            # 若提供了 tower_rows，确保按杆塔明细表塔序补齐遗漏塔号（防 CHK-16 丢塔）
            if ordered_towers:
                parsed_by_tid: dict[str, list[dict[str, Any]]] = {}
                for pr in parsed:
                    pt = str(pr.get("tower_id") or (pr.get("out") or {}).get("杆塔号") or "").strip().upper()
                    parsed_by_tid.setdefault(pt, []).append(pr)
                aligned: list[dict[str, Any]] = []
                for tid in ordered_towers:
                    if tid in parsed_by_tid:
                        aligned.extend(parsed_by_tid[tid])
                    else:
                        rrec = (rho_records or {}).get(tid) or {}
                        raw_soil = str(rrec.get("soil") or "").strip()
                        std_s, hit = map_standard_soil(raw_soil, rules_cfg=cfg)
                        aligned.append(_make_survey_row(
                            tower=tid,
                            soil_val=std_s,
                            soil_confirmed=False,
                            soil_note=f"勘测报告附表未列 {tid}，暂标待补" + (f"（电阻率：{raw_soil}）" if raw_soil else ""),
                            ratio=None,
                            depth=None,
                            land=detect_land_kind(raw_soil, rules_cfg=cfg),
                            raw_desc=raw_soil,
                            city=default_city or None,
                            method="cross_doc_extract",
                            project_id=tower_pid_map.get(tid),
                            rules_cfg=cfg,
                        ))
                parsed = aligned
            _enrich_rows_with_project_and_admin(parsed)
            nb_ov_b = _apply_no_blast_override(parsed, no_blast_reason, no_blast_ev) if no_blast_active else 0
            return {
                "rows": parsed,
                "missing_source": "",
                "source_files": [srel] if srel else [],
                "meta": {
                    "mode": mode_tag,
                    "design_stage": eff_stage,
                    "land_formula_version": yn_ver,
                    "rows": len(parsed),
                    "llm_normalized": llm_hits,
                    "fdn_depth_linked_towers": len(tower_fdn_depth_map),
                    "truncated_towers": truncated_towers,
                    "no_blast_active": no_blast_active,
                    "no_blast_reason": no_blast_reason,
                    "no_blast_overridden_rows": nb_ov_b,
                },
            }

    # 路径 C：缺勘察报告优雅降级至电阻率报告岩土骨架（结合 Tier 1 LLM 语义归一）
    llm_soil_map: dict[str, dict] = {}
    if callable(llm_soil_fn):
        raw_descs = [
            str(((rho_records or {}).get((r.get("out") or {}).get("杆塔号")) or {}).get("soil") or "").strip()
            for r in (tower_rows or [])
        ]
        raw_descs = list(dict.fromkeys(d for d in raw_descs if d))
        if raw_descs:
            try:
                m_res = _call_llm_soil(raw_descs)
                raw_map = (m_res.get("mappings") or {}) if isinstance(m_res, dict) else {}
                if isinstance(raw_map, list):
                    llm_soil_map = {str(it.get("raw") or ""): it for it in raw_map if isinstance(it, dict) and it.get("raw")}
                elif isinstance(raw_map, dict):
                    llm_soil_map = raw_map
            except Exception:  # noqa: BLE001
                llm_soil_map = {}

    rows: list[dict[str, Any]] = []
    llm_used_cnt = 0
    for r in tower_rows or []:
        tid = str((r.get("out") or {}).get("杆塔号") or "").strip().upper()
        if not tid:
            continue
        rrec = (rho_records or {}).get(tid) or {}
        raw_soil = str(rrec.get("soil") or "").strip()
        llm_info = llm_soil_map.get(raw_soil) if raw_soil else None
        if llm_info and llm_info.get("std_soil") in VALID_SOIL_OPTIONS:
            std_soil = llm_info["std_soil"]
            hit = True
            land = llm_info.get("land_kind") or detect_land_kind(raw_soil, rules_cfg=cfg)
            used_llm_row = True
            llm_used_cnt += 1
        else:
            std_soil, hit = map_standard_soil(raw_soil, rules_cfg=cfg)
            land = detect_land_kind(raw_soil, rules_cfg=cfg)
            used_llm_row = False
        ev = make_evidence(
            "电阻率报告岩土说明", rho_rel,
            page=rrec.get("page"), bbox=rrec.get("bbox"),
            raw_text=rrec.get("raw_text") or f"{tid} | {raw_soil}",
        ) if rrec else None
        if used_llm_row:
            note = f"Tier 1 LLM 语义归一电阻率岩土「{raw_soil}」→「{std_soil}」（{llm_info.get('reasoning') or '缺勘察报告，请复核'}）"
        else:
            note = (
                f"缺勘察报告分层表；暂由电阻率报告「{raw_soil}」映射为「{std_soil}」，请补传勘察报告或复核"
                if hit else "缺岩土工程勘察报告逐塔分层附表，待补传"
            )
        rows.append(_make_survey_row(
            tower=tid,
            soil_val=std_soil,
            soil_confirmed=False,
            soil_note=note,
            ratio=100 if (std_soil and is_prelim) else (100 if std_soil else None),
            depth=None,
            land=land,
            raw_desc=raw_soil,
            city=default_city or None,
            ev=ev,
            method="llm_semantic" if used_llm_row else "cross_doc_extract",
            project_id=r.get("project_id"),
            rules_cfg=cfg,
        ))

    _enrich_rows_with_project_and_admin(rows)
    nb_ov_c = _apply_no_blast_override(rows, no_blast_reason, no_blast_ev) if no_blast_active else 0
    return {
        "rows": rows,
        "missing_source": "当前目录缺《岩土工程勘察报告》逐塔分层表；已依据《土壤电阻率报告》生成待复核土质骨架（标黄待核）",
        "source_files": [rho_rel] if rho_rel else [],
        "meta": {
            "mode": "rho_fallback",
            "design_stage": eff_stage,
            "land_formula_version": yn_ver,
            "rows": len(rows),
            "llm_normalized": llm_used_cnt,
            "fdn_depth_linked_towers": len(tower_fdn_depth_map),
            "truncated_towers": truncated_towers,
            "no_blast_active": no_blast_active,
            "no_blast_reason": no_blast_reason,
            "no_blast_overridden_rows": nb_ov_c,
        },
    }
