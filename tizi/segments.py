# -*- coding: utf-8 -*-
"""全局线路段主数据注册表（LineSegmentRegistry，修复 D-04 硬编码 A/D/E/F 前缀）。

支持任意设计院杆塔编号前缀（N[A-Z]、J/Z/T 等）与 LayoutProfile 显式映射，
通过“塔型电压线索 + 塔型单/双回特征 + 基本信息分段”动态绑定，满足 9 表外键 100% 一致。
"""
import re

_PREFIX_RE = re.compile(r"^(?:N([A-Z])|([A-Z]{1,2}))\d+", re.IGNORECASE)


def extract_tower_prefix(tower_id: str, tower_id_regex: str = "") -> str:
    tid = str(tower_id or "").strip().upper()
    if not tid:
        return ""
    if tower_id_regex:
        try:
            m = re.match(tower_id_regex, tid)
            if m and m.groups():
                return str(m.group(1) or "").upper()
        except re.error:
            pass
    m = _PREFIX_RE.match(tid)
    if not m:
        return ""
    return (m.group(1) or m.group(2) or "").upper()


def _strip_tower_version(ttype: str) -> str:
    """剥离南网/国网版本前缀（如 V3-1B2Y7 -> 1B2Y7、V2-2E1Y7-J2 -> 2E1Y7-J2）。"""
    t = str(ttype or "").strip().upper()
    return re.sub(r"^V\d+-", "", t)


_CIRCUIT_DIGIT_MAP = {
    "1": "单回路",
    "2": "双回路",
    "3": "三回路",
    "4": "四回路",
    "6": "六回路",
}

_KV_DIGIT_MAP = {
    "1": "110kV",
    "2": "220kV",
    "3": "330kV",
    "5": "500kV",
    "7": "750kV",
}

# 南网通用设计常用塔型模块 → 设计覆冰厚度（mm）兜底字典（仅当说明书未显式提取且目标工程存在匹配冰区子段时生效）
CSG_DEFAULT_MODULE_ICE_MAP = {
    "2E1Y7": 10.0,
    "2E2Y1": 10.0,
    "2E1Y5": 15.0,
    "2E2Y6": 15.0,
    "2E1Y9": 20.0,
    "2E2Y9": 20.0,
    "1B1Y4": 10.0,
    "1B2Y7": 10.0,
    "1B1Y5": 15.0,
    "1B2Y5": 15.0,
    "1B2Y6": 15.0,
    "1B1Y9": 20.0,
    "1B2Y9": 20.0,
}

_MODULE_CODE_RE = re.compile(r"(?:V\d+-)?([12357][A-Z]\d[A-Z]\d+)", re.IGNORECASE)
_ICE_MM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*mm", re.IGNORECASE)
_POLE_ICE_MODEL_RE = re.compile(r"(GF[JZ]|GJD|GZD|GFT|GG[JZ]|ZGF|JGF|钢管杆)", re.IGNORECASE)


def extract_tower_module(ttype: str) -> str:
    """从杆塔型号中提取标准模块代号（如 V3-2E1Y7-J2 -> 2E1Y7、V3-1B2Y7-Z1 -> 1B2Y7）。"""
    t = _strip_tower_version(ttype)
    if not t:
        return ""
    head = t.split("-", 1)[0]
    m = re.match(r"^([12357][A-Z]\d[A-Z0-9]*)", head)
    if m:
        return m.group(1)
    return ""


def _is_sgcc_legacy_code(raw_ttype: str) -> bool:
    """识别国网传统 3 位模块编码（无 V\\d+- 前缀且字母后仅跟 1 位模块号后即接 '-' 或结束，如 1E2-ZM1、2B2-SJ1、1B2-ZM1）。"""
    raw = str(raw_ttype or "").strip().upper()
    if not raw or re.match(r"^V\d+-", raw):
        return False
    # 国网 2005/2011 通用设计：<回路数 1/2/4><电压系列 B/D=110kV, E/G=220kV><模块号 1-9>[-塔型]
    return bool(re.match(r"^[124][BDEG]\d(?:-|$)", raw))


def _infer_circuit_from_tower_type(ttype: str) -> str:
    """精准解码塔型回路数：兼容南网 V3 标准码（先剥 ^V\\d+-，字母后数字为回路位）与国网传统码（如 1E2-ZM1/2B2-SJ1）。"""
    raw = str(ttype or "").strip().upper()
    t = _strip_tower_version(raw)
    if not t:
        return ""
    # 1) 南网/现代标准编码（含 V\d+- 前缀，或字母+回路数字后紧跟地区/冰区字母如 Y7/Y4/Y1/Y5/Y6/Y9）
    if re.match(r"^V\d+-", raw) or re.match(r"^[12357][A-Z][12346][A-Z]", t):
        m = re.match(r"^[12357][A-Z]([12346])", t)
        if m:
            return _CIRCUIT_DIGIT_MAP.get(m.group(1), "")
    # 2) 国网传统编码（如 1E2-ZM1=单回、2B2-SJ1=双回、1B2-ZM1=单回）：首码为回路数
    if _is_sgcc_legacy_code(raw):
        return _CIRCUIT_DIGIT_MAP.get(t[0], "")
    # 3) 通用标准编码：<电压首位 1/2/3/5/7><系列字母 A-Z><回路位 1/2/3/4/6>
    m = re.match(r"^[12357][A-Z]([12346])", t)
    if m:
        return _CIRCUIT_DIGIT_MAP.get(m.group(1), "")
    # 4) 中文/传统型式回退（仅当标准模块编码未命中时）
    if "四回" in t or re.search(r"(?:^|-)(?:SZ4|SJ4|SDJ4|SJC4)", t):
        return "四回路"
    if "三回" in t or re.search(r"(?:^|-)(?:SZ3|SJ3)", t):
        return "三回路"
    if "双回" in t or re.search(r"(?:^|-)(?:SZ2|SJ2|SDJ2|SJC2)|^[12357]S(?:-|$)", t):
        return "双回路"
    if "单回" in t or re.search(r"(?:^|-)(?:SZ1|SJ1|ZM1|JC1)|^[12357]D(?:-|$)", t):
        return "单回路"
    return ""


def _infer_kv_from_tower_type(ttype: str) -> str:
    """解码塔型电压等级：兼容南网 V3 标准码（1[A-Z]=110kV, 2[A-Z]=220kV, 5[A-Z]=500kV）与国网传统码（B/D=110kV, E/G=220kV）。"""
    raw = str(ttype or "").strip().upper()
    t = _strip_tower_version(raw)
    if not t:
        return ""
    # 1) 南网/现代标准编码（含 V\d+- 前缀，或带地区/冰区字母如 1B2Y7/2E1Y7）
    if re.match(r"^V\d+-", raw) or re.match(r"^[12357][A-Z][12346][A-Z]", t):
        m = re.match(r"^([12357])[A-Z]", t)
        if m:
            return _KV_DIGIT_MAP.get(m.group(1), "")
    # 2) 国网传统编码（如 1E2-ZM1=220kV、2B2-SJ1=110kV）：字母位 B/D=110kV, E/G=220kV
    if _is_sgcc_legacy_code(raw):
        return "110kV" if t[1] in ("B", "D") else "220kV"
    # 3) 通用标准编码
    m = re.match(r"^([12357])[A-Z]", t)
    if m:
        return _KV_DIGIT_MAP.get(m.group(1), "")
    m_kv = re.search(r"(1000|750|500|330|220|110|66|35)\s*KV", t)
    if m_kv:
        return f"{m_kv.group(1)}kV"
    if t.startswith("500"):
        return "500kV"
    if t.startswith("220"):
        return "220kV"
    if t.startswith("110"):
        return "110kV"
    if t.startswith("5"):
        return "500kV"
    return ""


def _parse_ice_mm(val) -> float | None:
    if val in (None, ""):
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        return v if 0.0 < v <= 100.0 else None
    m = _ICE_MM_RE.search(str(val))
    if m:
        v = float(m.group(1))
        return v if 0.0 < v <= 100.0 else None
    m2 = re.search(r"\d+(?:\.\d+)?", str(val))
    if m2:
        v = float(m2.group(0))
        return v if 0.0 < v <= 100.0 else None
    return None


def _merge_wrapped_prose_lines(text: str) -> str:
    """合并 PDF 文本流中被硬换行截断的正文句子（如「V3-2E1Y7 系列钢管杆...（离\\n地面10m）、覆冰厚度10mm」），保留独立标题行。"""
    raw_lines = str(text or "").splitlines()
    merged: list[str] = []
    heading_start_re = re.compile(r"^\s*(?:V\d+-|[12357][A-Z]\d[A-Z]\d+|表\s*\d|序\s*号|\d+\s*[.、)）])")
    for raw in raw_lines:
        line = raw.strip()
        if not line:
            merged.append("")
            continue
        if (
            merged
            and merged[-1]
            and not re.search(r"[。；;：:）)]$", merged[-1])
            and (
                re.search(r"[，,、。（(]$", merged[-1])
                or not heading_start_re.match(line)
            )
        ):
            merged[-1] = merged[-1] + line
        else:
            merged.append(line)
    return "\n".join(merged)


def extract_module_ice_map_from_text(text: str) -> dict[str, float]:
    """从设计说明书/杆塔规划文本中抽取「塔型模块 → 覆冰厚度(mm)」映射（如 2E1Y7 -> 10.0、2E1Y5 -> 15.0）。

    角钢塔模块存为 `mod`（如 `2E1Y7`），提及「钢管杆」的模块单独存为 `f"{mod}#POLE"`（如 `2E1Y7#POLE`），
    严禁钢管杆覆冰区静默覆盖同名角钢塔模块的冰区归属；且正文显式「覆冰/冰区」定义不被后续无「冰」字表题笔误覆盖。
    """
    out: dict[str, float] = {}
    explicit_ice_keys: set[str] = set()
    if not text:
        return out
    std_ice_vals = {5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0}
    clauses = re.split(r"[\n。；;]+", _merge_wrapped_prose_lines(text))
    for clause in clauses:
        c = clause.strip()
        if not c or "mm" not in c.lower():
            continue
        has_ice_kw = ("冰" in c)
        # 情况 A：同一子句中“<冰区mm> ... <模块1、模块2>”（按冰厚出现位置切分，防止跨冰区串绑）
        ice_matches = list(_ICE_MM_RE.finditer(c))
        if not ice_matches:
            continue
        clause_has_pole = ("钢管杆" in c)
        for idx, im in enumerate(ice_matches):
            val = float(im.group(1))
            if not (5.0 <= val <= 60.0):
                continue
            if not has_ice_kw and val not in std_ice_vals:
                continue
            # 检查冰厚右侧直到下一个冰厚之前的模块（如 "10mm冰区采用2E1Y7、2E2Y1模块"）
            right_end = ice_matches[idx + 1].start() if idx + 1 < len(ice_matches) else len(c)
            right_span = c[im.end():right_end]
            right_mods = _MODULE_CODE_RE.findall(right_span)
            # 检查冰厚左侧紧邻的模块（如 "2E1Y7（10mm冰区）" 或表格行 "V3-2E1Y5 | 15mm"）
            left_start = ice_matches[idx - 1].end() if idx > 0 else 0
            left_span = c[left_start:im.start()]
            left_mods = _MODULE_CODE_RE.findall(left_span)
            chosen_mods: list[str] = []
            chosen_span = ""
            if left_mods and not right_mods:
                chosen_mods, chosen_span = left_mods, left_span
            elif right_mods and not left_mods:
                chosen_mods, chosen_span = right_mods, right_span
            elif left_mods and right_mods:
                # 两侧都有模块时，若左侧紧邻括号/分隔符（距冰厚 <= 24 字）优先归左侧，否则归右侧
                last_left = list(_MODULE_CODE_RE.finditer(left_span))[-1]
                if len(left_span) - last_left.end() <= 24 and not re.search(r"[,，、]", left_span[last_left.end():]):
                    chosen_mods, chosen_span = left_mods, left_span
                else:
                    chosen_mods, chosen_span = right_mods, right_span
            if not chosen_mods:
                continue
            is_pole_entry = ("钢管杆" in chosen_span) or (clause_has_pole and len(ice_matches) == 1)
            for mod in chosen_mods:
                m_up = mod.upper()
                key = f"{m_up}#POLE" if is_pole_entry else m_up
                if key in explicit_ice_keys and not has_ice_kw:
                    continue
                out[key] = val
                if has_ice_kw:
                    explicit_ice_keys.add(key)
    return out


def extract_module_ice_map_from_manual(path: str, cache_dir=None) -> dict[str, float]:
    """从《施工图设计说明书》PDF 抽取「塔型模块 → 覆冰厚度(mm)」映射（复用 PageFeatureCache）。"""
    if not path:
        return {}
    try:
        from . import cache
        doc = cache.get_doc_features(path, cache_dir=cache_dir)
    except Exception:  # noqa: BLE001
        return {}
    chunks = []
    for pg in (doc.get("pages") or []):
        txt = pg.get("text") or ""
        if not txt:
            continue
        if any(k in txt for k in ("杆塔", "塔型", "模块", "覆冰", "冰区")) and "mm" in txt.lower():
            chunks.append(txt)
    if not chunks:
        return {}
    return extract_module_ice_map_from_text("\n".join(chunks))


def _seg_circuit_kind(seg: dict) -> str:
    """将《基本信息》线路段的回路类型归一化为 单回路 / 双回路 / 三回路 / 四回路 / 六回路。"""
    c = str(seg.get("circuit") or "")
    n = str(seg.get("name") or "")
    for src in (c, n):
        if "六回" in src:
            return "六回路"
        if "四回" in src:
            return "四回路"
        if "三回" in src:
            return "三回路"
        if "双回" in src:
            return "双回路"
        if "单回" in src:
            return "单回路"
    return ""


class LineSegmentRegistry:
    """统一管理全工程线路段主数据，并提供塔号前缀 / 逐塔精准路由 / 材料清册分册 → 标准线路段名称的映射。"""

    def __init__(self, segments=None, tower_id_regex: str = "", module_ice_map: dict | None = None):
        self.segments = []
        self.tower_id_regex = tower_id_regex or ""
        self.module_ice_map: dict[str, float] = {}
        for k, v in (module_ice_map or {}).items():
            iv = _parse_ice_mm(v)
            if k and iv is not None:
                self.module_ice_map[_strip_tower_version(k)] = iv
        for seg in segments or []:
            s = dict(seg)
            if "ice_mm" not in s:
                s["ice_mm"] = _parse_ice_mm(s.get("name"))
            self.segments.append(s)

    @classmethod
    def from_basic_and_towers(
        cls,
        basic_rows: list,
        raw_tower_rows: list,
        *,
        layout_profile: dict = None,
        module_ice_map: dict = None,
    ):
        """联合《基本信息》分段、结构册塔号前缀与可选 LayoutProfile，构建全书统一的线路段注册表。"""
        lp = layout_profile if isinstance(layout_profile, dict) else {}
        tower_id_regex = str(lp.get("tower_id_regex") or "")
        explicit_prefix_map = {
            str(k).upper(): str(v) for k, v in (lp.get("segment_prefix_map") or {}).items()
        }

        prefix_info = {}
        for r in raw_tower_rows or []:
            out = r.get("out") or {}
            cells = r.get("cells") or {}
            tid = str(out.get("杆塔号") or cells.get("tower_id") or cells.get("c1") or "").strip().upper()
            ttype = str(out.get("杆塔型号") or cells.get("tower_type") or cells.get("c2") or "").strip().upper()
            if re.match(r"^(AN\d+|GJ)", tid) or "GJ-" in ttype:
                continue
            p = extract_tower_prefix(tid, tower_id_regex=tower_id_regex)
            if not p:
                continue
            info = prefix_info.setdefault(p, {"count": 0, "kv_votes": {}, "circ_votes": {}})
            info["count"] += 1
            kv_hint = _infer_kv_from_tower_type(ttype)
            if kv_hint:
                info["kv_votes"][kv_hint] = info["kv_votes"].get(kv_hint, 0) + 1
            circ_hint = _infer_circuit_from_tower_type(ttype)
            if circ_hint:
                info["circ_votes"][circ_hint] = info["circ_votes"].get(circ_hint, 0) + 1

        for info in prefix_info.values():
            info["kv"] = max(info["kv_votes"].items(), key=lambda kv: kv[1])[0] if info["kv_votes"] else ""
            info["circuit"] = (
                max(info["circ_votes"].items(), key=lambda kv: kv[1])[0] if info["circ_votes"] else ""
            )

        segments = []
        if basic_rows:
            for idx, br in enumerate(basic_rows, 1):
                o = br.get("out") or {}
                name = str(o.get("线路段名称") or f"线路段{idx}").strip()
                kv = str(o.get("电压等级") or "220kV").strip()
                circuit = str(o.get("回路类型") or "单回路").strip()
                length_km = o.get("线路亘长（km）")
                ice_val = _parse_ice_mm(o.get("冰区（mm）"))
                if ice_val is None:
                    ice_val = _parse_ice_mm(br.get("ice_mm"))
                if ice_val is None:
                    m_ice_name = re.search(r"(\d+(?:\.\d+)?)\s*mm\s*冰区?", name, re.IGNORECASE)
                    if m_ice_name:
                        ice_val = float(m_ice_name.group(1))
                decl_codes = [
                    str(c).strip().upper()
                    for c in (br.get("circuit_codes") or br.get("codes") or [])
                    if str(c).strip()
                ]
                proj_id = str(br.get("project_id") or "").strip()
                proj_name = str(o.get("单项工程名称") or "").strip()
                sub_p_key = (
                    proj_id
                    if proj_id
                    else (
                        br.get("sub_project_idx")
                        if br.get("sub_project_idx") is not None
                        else (proj_name or name.split("·")[0])
                    )
                )
                segments.append({
                    "index": idx,
                    "name": name,
                    "kv": kv,
                    "circuit": circuit,
                    "length_km": length_km,
                    "ice_mm": ice_val,
                    "project_id": proj_id,
                    "project_name": proj_name,
                    "sub_project_idx": br.get("sub_project_idx"),
                    "sub_project_key": sub_p_key,
                    "declared_codes": decl_codes,
                    "prefixes": [],
                    "explicit_prefixes": [],
                })

            seg_by_name = {s["name"]: s for s in segments}
            by_sub_key = {}
            for s in segments:
                by_sub_key.setdefault(s.get("sub_project_key"), []).append(s)

            def _pick_sub_segment_for_prefix(cand_list, pcirc_str):
                if not cand_list:
                    return None
                if len(cand_list) == 1 or not pcirc_str:
                    return cand_list[0]
                is_dbl = ("双" in pcirc_str)
                matched = [s for s in cand_list if ("双" in (s.get("circuit") or "")) == is_dbl]
                return matched[0] if matched else cand_list[0]

            # 0) 优先按《基本信息》行已显式绑定的清册回路代号 circuit_codes 精确归属（支持 1 单项工程 → N 线路类型按回路精准分流）
            # 1) 其次应用 LayoutProfile / Model 语义对齐给出的显式前缀映射
            unassigned = []
            for p in sorted(prefix_info.keys()):
                mapped_name = explicit_prefix_map.get(p)
                if mapped_name and mapped_name in seg_by_name:
                    seg_by_name[mapped_name]["prefixes"].append(p)
                    seg_by_name[mapped_name]["explicit_prefixes"].append(p)
                    continue
                decl_hits = [s for s in segments if p in s.get("declared_codes", [])]
                if decl_hits:
                    chosen = _pick_sub_segment_for_prefix(decl_hits, prefix_info[p]["circuit"])
                    chosen["prefixes"].append(p)
                else:
                    unassigned.append(p)

            # 2) 按电压等级 × 回路特征 × 塔基规模动态归属（先按单项工程去重，严禁把同一工程的 10mm/15mm 冰区子行当两个工程分给不同回路）
            rep_segments = []
            seen_sub_keys = set()
            for s in segments:
                sk = (s["kv"], s.get("sub_project_key"))
                if sk in seen_sub_keys:
                    continue
                seen_sub_keys.add(sk)
                rep_segments.append(s)

            by_kv = {}
            for s in rep_segments:
                kv_num = re.search(r"\d+", s["kv"])
                key = f"{kv_num.group()}kV" if kv_num else s["kv"]
                by_kv.setdefault(key, []).append(s)

            # 按塔基数降序优先匹配主干段（同电压多段时，规模最大前缀优先落主段，双回优先落双回段）
            kv_groups_assigned = {}
            for p in sorted(unassigned, key=lambda code: (-prefix_info[code]["count"], code)):
                pkv = prefix_info[p]["kv"]
                pcirc = prefix_info[p]["circuit"]
                cands = by_kv.get(pkv) or rep_segments
                if not cands:
                    continue
                if len(cands) == 1:
                    rep = cands[0]
                    target_seg = _pick_sub_segment_for_prefix(by_sub_key.get(rep.get("sub_project_key"), [rep]), pcirc)
                    target_seg["prefixes"].append(p)
                    continue
                # 优先按回路类型（双回路 vs 单回路）过滤匹配（兼容单双回混架单项工程）
                is_double = ("双" in pcirc)
                circ_matches = [
                    s for s in cands
                    if any(("双" in (sub.get("circuit") or "")) == is_double for sub in by_sub_key.get(s.get("sub_project_key"), [s]))
                ]
                pool = circ_matches or cands
                if len(pool) == 1:
                    rep = pool[0]
                else:
                    # 同电压同回路多段：最大塔基前缀归首段（主干），其余前缀按序归后续 π 接/分支段
                    slot = min(kv_groups_assigned.get((pkv, is_double), 0), len(pool) - 1)
                    rep = pool[slot]
                    kv_groups_assigned[(pkv, is_double)] = slot + 1
                target_seg = _pick_sub_segment_for_prefix(by_sub_key.get(rep.get("sub_project_key"), [rep]), pcirc)
                target_seg["prefixes"].append(p)
        else:
            for idx, p in enumerate(sorted(prefix_info.keys()), 1):
                pkv = prefix_info[p]["kv"] or "未知电压"
                pcirc = prefix_info[p]["circuit"] or "单回路"
                segments.append({
                    "index": idx,
                    "name": f"{p}回（{pkv}线路段）" if prefix_info[p]["kv"] else f"{p}回线路段",
                    "kv": prefix_info[p]["kv"],
                    "circuit": pcirc,
                    "length_km": None,
                    "ice_mm": None,
                    "prefixes": [p],
                    "explicit_prefixes": [],
                })
            if not segments:
                segments.append({
                    "index": 1, "name": "线路段1", "kv": "220kV",
                    "circuit": "单回路", "length_km": None, "ice_mm": None,
                    "prefixes": [], "explicit_prefixes": [],
                })
        return cls(segments, tower_id_regex=tower_id_regex, module_ice_map=module_ice_map)

    def _project_key_of(self, seg: dict):
        if seg.get("project_id"):
            return seg["project_id"]
        if seg.get("sub_project_key") is not None:
            return seg["sub_project_key"]
        if seg.get("project_name"):
            return seg["project_name"]
        return seg.get("name") or seg.get("index")

    def _segments_by_project(self) -> list[tuple[object, list[dict]]]:
        grouped: dict[object, list[dict]] = {}
        order: list[object] = []
        for s in self.segments:
            pk = self._project_key_of(s)
            if pk not in grouped:
                grouped[pk] = []
                order.append(pk)
            grouped[pk].append(s)
        return [(pk, grouped[pk]) for pk in order]

    def _resolve_ice_for_tower(self, tower_type: str, ice_mm=None, module_ice_map: dict | None = None) -> float | None:
        explicit = _parse_ice_mm(ice_mm)
        if explicit is not None:
            return explicit
        raw_up = str(tower_type or "").strip().upper()
        t_clean = _strip_tower_version(tower_type)
        mod = extract_tower_module(tower_type)
        is_pole = bool(_POLE_ICE_MODEL_RE.search(raw_up))
        keys: list[str] = []
        if is_pole:
            for k in (
                f"{raw_up}#POLE" if raw_up else "",
                f"{t_clean}#POLE" if t_clean else "",
                f"{mod}#POLE" if mod else "",
            ):
                if k and k not in keys:
                    keys.append(k)
        for k in (raw_up, t_clean, mod):
            if k and k not in keys:
                keys.append(k)
        # 优先级：调用方显式映射 > 注册表说明书映射 > 南网通用模块标准兜底（钢管杆优先匹配 #POLE）
        for mapping in (module_ice_map or {}, self.module_ice_map or {}, CSG_DEFAULT_MODULE_ICE_MAP):
            if not mapping:
                continue
            norm_map = {_strip_tower_version(mk): _parse_ice_mm(mv) for mk, mv in mapping.items() if mk}
            for k in keys:
                if k in norm_map and norm_map[k] is not None:
                    return norm_map[k]
        return None

    def resolve_tower_segment(
        self,
        seg_code: str,
        tower_type: str = "",
        tower_id: str = "",
        ice_mm=None,
        module_ice_map: dict | None = None,
    ) -> dict:
        """两步逐塔精准路由：Step A 锁定所属单项工程 → Step B 在该工程 1..12 个子段内按回路/冰区精准落位。"""
        code = (seg_code or "").strip().upper()
        if not code and tower_id:
            code = extract_tower_prefix(tower_id, tower_id_regex=self.tower_id_regex)

        decoded_kv = _infer_kv_from_tower_type(tower_type)
        decoded_circ = _infer_circuit_from_tower_type(tower_type)
        decoded_ice = self._resolve_ice_for_tower(tower_type, ice_mm=ice_mm, module_ice_map=module_ice_map)

        def _make_result(seg: dict | None, *, ambiguous: bool, matched_by: str, reason: str, fallback_name: str = "") -> dict:
            if seg is not None:
                return {
                    "segment_name": str(seg.get("name") or fallback_name),
                    "project_id": str(seg.get("project_id") or ""),
                    "project_name": str(seg.get("project_name") or ""),
                    "ambiguous": bool(ambiguous),
                    "matched_by": matched_by,
                    "reason": reason,
                    "decoded_kv": decoded_kv,
                    "decoded_circuit": decoded_circ,
                    "decoded_ice_mm": decoded_ice,
                }
            return {
                "segment_name": fallback_name,
                "project_id": "",
                "project_name": "",
                "ambiguous": True,
                "matched_by": matched_by,
                "reason": reason,
                "decoded_kv": decoded_kv,
                "decoded_circuit": decoded_circ,
                "decoded_ice_mm": decoded_ice,
            }

        if not self.segments:
            return _make_result(
                None,
                ambiguous=True,
                matched_by="unresolved",
                reason="全局线路段注册表为空，待人工核认线路段归属",
                fallback_name="线路段1",
            )

        # 0) 若 LayoutProfile 显式将此前缀锁定到某具体线路段，优先尊重显式映射
        if code:
            exp_hits = [s for s in self.segments if code in (s.get("explicit_prefixes") or ())]
            if len(exp_hits) == 1:
                return _make_result(
                    exp_hits[0],
                    ambiguous=False,
                    matched_by="explicit_profile",
                    reason=f"按 LayoutProfile 显式前缀映射（{code} → {exp_hits[0]['name']}）",
                )

        # Step A：确定目标单项工程及其全部子线路段（1..12 行）
        proj_groups = self._segments_by_project()
        proj_segs: list[dict] = []
        step_a_via = ""

        if code:
            matched_pks = []
            for pk, segs in proj_groups:
                if any(code in (s.get("prefixes") or ()) or code in (s.get("declared_codes") or ()) for s in segs):
                    matched_pks.append((pk, segs))
            if len(matched_pks) == 1:
                proj_segs = matched_pks[0][1]
                step_a_via = f"回路前缀 {code}"
            elif len(matched_pks) > 1:
                # 极少见的多工程共用前缀：按电压 × 回路消歧
                narrowed = [
                    (pk, segs) for pk, segs in matched_pks
                    if not decoded_kv or any(decoded_kv in str(s.get("kv") or "") for s in segs)
                ]
                if len(narrowed) == 1:
                    proj_segs = narrowed[0][1]
                    step_a_via = f"回路前缀 {code} + 电压 {decoded_kv}"
                elif len(narrowed) > 1 and decoded_circ:
                    narrowed2 = [
                        (pk, segs) for pk, segs in narrowed
                        if any(_seg_circuit_kind(s) == decoded_circ for s in segs)
                    ]
                    if len(narrowed2) == 1:
                        proj_segs = narrowed2[0][1]
                        step_a_via = f"回路前缀 {code} + {decoded_kv}/{decoded_circ}"

        if not proj_segs:
            if len(proj_groups) == 1:
                proj_segs = proj_groups[0][1]
                step_a_via = "唯一单项工程"
            elif decoded_kv:
                kv_projs = [
                    (pk, segs) for pk, segs in proj_groups
                    if any(decoded_kv in str(s.get("kv") or "") for s in segs)
                ]
                if len(kv_projs) == 1:
                    proj_segs = kv_projs[0][1]
                    step_a_via = f"电压等级 {decoded_kv}"
                elif len(kv_projs) > 1 and decoded_circ:
                    circ_projs = [
                        (pk, segs) for pk, segs in kv_projs
                        if any(_seg_circuit_kind(s) == decoded_circ for s in segs)
                    ]
                    if len(circ_projs) == 1:
                        proj_segs = circ_projs[0][1]
                        step_a_via = f"电压 {decoded_kv} × {decoded_circ}"

        if not proj_segs:
            fb = self.for_tower_prefix(code)
            return _make_result(
                None,
                ambiguous=True,
                matched_by="unresolved",
                reason=f"塔号前缀 {code or '空'} 与塔型 {tower_type or '空'} 未能唯一匹配所属单项工程，待人工核认",
                fallback_name=fb,
            )

        # Step B：在所属单项工程的 1..12 个线路段内逐塔精准落位
        if len(proj_segs) == 1:
            return _make_result(
                proj_segs[0],
                ambiguous=False,
                matched_by="single_segment",
                reason=f"由{step_a_via}归属该单项工程唯一线路段",
            )

        pool = list(proj_segs)
        matched_dims: list[str] = []
        reason_parts: list[str] = [f"由{step_a_via}锁定单项工程"]

        # B1) 单/双回混架子段分流（如红早线双回段 vs 单回段）
        distinct_circs = {_seg_circuit_kind(s) for s in pool if _seg_circuit_kind(s)}
        if len(distinct_circs) > 1 and decoded_circ:
            c_pool = [s for s in pool if _seg_circuit_kind(s) == decoded_circ]
            if c_pool:
                pool = c_pool
                matched_dims.append("circuit")
                reason_parts.append(f"塔型 {tower_type} 解码为{decoded_circ}")
                if len(pool) == 1:
                    return _make_result(
                        pool[0],
                        ambiguous=False,
                        matched_by="circuit",
                        reason="，".join(reason_parts) + f" → 精准路由至「{pool[0]['name']}」",
                    )

        # B2) 多冰区子段分流（如 10mm / 15mm / 20mm 冰区）
        distinct_ices = {round(float(s["ice_mm"]), 1) for s in pool if s.get("ice_mm") is not None}
        if len(distinct_ices) > 1 and decoded_ice is not None:
            i_pool = [
                s for s in pool
                if s.get("ice_mm") is not None and abs(float(s["ice_mm"]) - float(decoded_ice)) < 0.5
            ]
            if i_pool:
                pool = i_pool
                matched_dims.append("ice_zone")
                mod_tag = extract_tower_module(tower_type) or tower_type
                reason_parts.append(f"模块 {mod_tag} 对应 {decoded_ice:g}mm 冰区")
                if len(pool) == 1:
                    mb = "circuit_and_ice" if len(matched_dims) == 2 else "ice_zone"
                    return _make_result(
                        pool[0],
                        ambiguous=False,
                        matched_by=mb,
                        reason="，".join(reason_parts) + f" → 精准路由至「{pool[0]['name']}」",
                    )

        # B3) 仍存在多个候选子段（无法唯一消歧）→ 暂落首段并标 pending
        cand_names = " / ".join(s["name"] for s in pool[:4])
        return _make_result(
            pool[0],
            ambiguous=True,
            matched_by="ambiguous_first",
            reason=(
                f"{'，'.join(reason_parts)}；该工程含多个可选子段（{cand_names}），"
                f"未能由塔型 {tower_type or '空'} 唯一区分对应子段，暂落首段「{pool[0]['name']}」待人工核认"
            ),
        )

    def all_names(self):
        return [s["name"] for s in self.segments]

    def for_tower_prefix(self, seg_code: str, default: str = "") -> str:
        code = (seg_code or "").strip().upper()
        for s in self.segments:
            if code and code in s.get("prefixes", []):
                return s["name"]
        if len(self.segments) == 1:
            return self.segments[0]["name"]
        if code and len(self.segments) > 1:
            return default or f"{code}段（待核归属）"
        return self.segments[0]["name"] if self.segments else (default or "线路段1")

    def project_for_segment(self, seg_name: str):
        """返回线路段对应的 (project_id, project_name)。"""
        target = str(seg_name or "").strip()
        for s in self.segments:
            if s.get("name") == target:
                return (str(s.get("project_id") or ""), str(s.get("project_name") or ""))
        return ("", "")

    def for_subproject_index(self, idx_1based: int, hint_text: str = "") -> str:
        """将材料清册中的第 idx_1based 个单项工程（或标题线索）映射到标准线路段名称（支持 1 单项工程 → N 线路类型，禁止取模绕回）。"""
        h = str(hint_text or "")
        for s in self.segments:
            if s.get("name") and s["name"] in h:
                return s["name"]
        if h:
            for s in self.segments:
                pn = str(s.get("project_name") or "").strip()
                if pn and pn in h:
                    return s["name"]

        # 按单项工程去重，避免 1 单项工程展开 N 个冰区/混架子段后导致 idx_1based 错位
        rep_segments = []
        seen_keys = set()
        for s in self.segments:
            sk = s.get("sub_project_key")
            if sk is None:
                sk = s.get("index")
            if sk in seen_keys:
                continue
            seen_keys.add(sk)
            rep_segments.append(s)

        explicit_idx_hits = [s for s in rep_segments if s.get("sub_project_idx") == idx_1based]
        if explicit_idx_hits:
            cand = explicit_idx_hits[0]
            if ("110kV" in h and "110" not in cand["kv"]) or ("220kV" in h and "220" not in cand["kv"]):
                for s in rep_segments:
                    if ("110kV" in h and "110" in s["kv"]) or ("220kV" in h and "220" in s["kv"]):
                        return s["name"]
            return cand["name"]

        if 1 <= idx_1based <= len(rep_segments):
            cand = rep_segments[idx_1based - 1]
            if ("110kV" in h and "110" not in cand["kv"]) or ("220kV" in h and "220" not in cand["kv"]):
                for s in rep_segments:
                    if ("110kV" in h and "110" in s["kv"]) or ("220kV" in h and "220" in s["kv"]):
                        return s["name"]
            return cand["name"]
        if 1 <= idx_1based <= len(self.segments):
            cand = self.segments[idx_1based - 1]
            if ("110kV" in h and "110" not in cand["kv"]) or ("220kV" in h and "220" not in cand["kv"]):
                for s in self.segments:
                    if ("110kV" in h and "110" in s["kv"]) or ("220kV" in h and "220" in s["kv"]):
                        return s["name"]
            return cand["name"]
        if h:
            kv_cands = [
                s for s in rep_segments
                if ("110kV" in h and "110" in s["kv"]) or ("220kV" in h and "220" in s["kv"])
            ]
            if len(kv_cands) == 1:
                return kv_cands[0]["name"]
        return f"单项工程{idx_1based}（待核归属）"

    def to_dict(self):
        return {"segments": self.segments, "tower_id_regex": self.tower_id_regex}
