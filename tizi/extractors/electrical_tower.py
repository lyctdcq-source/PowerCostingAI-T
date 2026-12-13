# -*- coding: utf-8 -*-
"""《电气部分杆塔明细表》（塔位明细表）提取器——沟通记录 4.1/4.4/4.10/4.13 及 20261208 串型/勘测主资料。

真实工程中该分册通常为扫描图纸，没有文字层；本模块使用离线版面 OCR（tizi.ocr_layout）
得到带坐标的行，再按「塔号行 + 上下相邻行」与表头列区间规律还原逐塔事实：

- 塔号（N[A-Z]\\d+）与「杆塔型号及呼称高」（如 V3-2E1Y5-J4-30，拆分为型号 + 呼高）；
- 转角度数位于塔号行上方（与下方的中心桩位移交替成对出现），只取「左/右 度 分 秒」；
- 接地装置型号（保留末尾 A 后缀）与同行右侧埋深；
- 「被交叉跨（穿）越物名称」写在两塔之间的档距位置，按工程惯例归属大号塔；
- 「设备安装」（如故障定位装置1套），留作在线监测核对；
- 20261208 新增：
  - 「导线绝缘串」（型号 + 数量，区分含 X/V 悬垂串与含 N 耐张串，剔除 BN-/BX- 地线串）；
  - 「导线跳线串」（型号 + 串数，如 2T-07P(H)2、2GST-07P(H)2）；
  - 「防振锤个数」（导线/地线计数及 6×1、6×2 等乘积表达式求值）；
  - 「经过地名」（逐塔行政地名及坐标证据，供《勘测信息一览表》R~U 行政区划补全）。

所有字段都附 PDF 页码与坐标证据；OCR 识别值需经格式校验，校验不过的不输出。
"""
from __future__ import annotations

import re
import statistics

import pymupdf

from .. import ocr_layout

_DASHES = str.maketrans({"一": "-", "—": "-", "–": "-", "－": "-", "‐": "-", "−": "-", "_": "-"})
_BRACKETS = str.maketrans({"（": "(", "）": ")", "【": "(", "】": ")"})
_DECIMAL_MARKS = str.maketrans({"、": ".", "．": ".", "。": ".", "，": ".", ",": ".", "·": "."})
_TOWER_RE = re.compile(r"^N([A-Z])([0-9ILlOo|]{1,4})(?:\+\d)?$")
_MODEL_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{3,30}-(\d{2}(?:\.\d)?)$")
_GROUND_RE = re.compile(r"([12][DS])-?([NZ]\d{2})-?([FX]\d)(A?)")
_ANGLE_RE = re.compile(r"([左右])\D{0,2}(\d{1,3})\D{1,3}(\d{1,2})\D{1,3}(\d{1,2})?")
_CROSS_HINT_RE = re.compile(r"(跨|钻|穿越|下穿)")
_DEVICE_RE = re.compile(r"([\u4e00-\u9fa5]{2,12}装置)\s*(\d+)\s*套")

# 20261208 新增：导线绝缘串 / 导线跳线串 / 防振锤乘积 / 经过地名
_GND_STRING_PREFIX_RE = re.compile(r"^(?:[12]?(?:BN|BX|GN|GX|DN|DX)-|OPGW)", re.IGNORECASE)
_JUMPER_MODEL_RE = re.compile(r"^(?:[12346]?(?:GST|TX|T))-[A-Z0-9][A-Z0-9()\-]{1,28}$", re.IGNORECASE)
_TENS_MODEL_RE = re.compile(r"^(?:[12346]?N|SN)-[A-Z0-9][A-Z0-9()\-]{1,28}$", re.IGNORECASE)
_SUSP_MODEL_RE = re.compile(r"^(?:[12346]?[XV]|DS|SX|V)-[A-Z0-9][A-Z0-9()\-]{1,28}$", re.IGNORECASE)
_INLINE_STRING_QTY_RE = re.compile(
    r"^([A-Z0-9()\-]{4,32}?)(?:\s*[（(]\s*(\d+(?:\s*[×xX*]\s*\d+)?)\s*[串组个]?\s*[）)]|\s*[×xX*]\s*(\d+)|\s+(\d+(?:\s*[×xX*]\s*\d+)?)\s*[串组个]?)$",
    re.IGNORECASE,
)
_PRODUCT_TERM_RE = re.compile(r"(\d{1,3})\s*[×xX*]\s*(\d{1,3})")
_DAMPER_EXPR_RE = re.compile(r"^\s*(\d{1,3}(?:\s*[×xX*]\s*\d{1,3})?(?:\s*\+\s*\d{1,3}(?:\s*[×xX*]\s*\d{1,3})?)*)\s*[个套付]?\s*$")
_PLACE_SUFFIX_RE = re.compile(r"(?:省|市|州|区|县|镇|乡|街道|办事处|村委会|社区|村|屯|寨)")
_PLACE_BLACKLIST_RE = re.compile(
    r"(明细表|杆塔|导线|地线|防振|绝缘|跳线|接地|呼称|转角|跨|钻|穿越|下穿|装置|设计|校核|审核|批准|图号|比例|页|施工|线路工程|备注|说明|小计|合计)"
)


def _norm_digits(s: str) -> str:
    return s.replace("I", "1").replace("L", "1").replace("l", "1").replace("|", "1").replace("O", "0").replace("o", "0")


def normalize_tower_no(raw: str) -> str | None:
    s = str(raw or "").strip().upper().replace(" ", "")
    m = _TOWER_RE.match(s)
    if not m:
        return None
    digits = _norm_digits(m.group(2))
    if not digits.isdigit():
        return None
    return f"N{m.group(1)}{int(digits)}"


def normalize_model(raw: str) -> tuple[str, float | None] | None:
    """`V3一2EIY7一ZI一36` → (`V3-2E1Y7-Z1`, 36.0)。"""
    s = str(raw or "").strip().translate(_DASHES).upper().replace(" ", "")
    s = re.sub(r"['\"‘’“”`]", "", s)
    s = re.sub(r"-{2,}", "-", s)
    if "-" not in s:
        return None
    head, tail = s.rsplit("-", 1)
    tail = _norm_digits(tail)
    head = re.sub(r"(?<=[A-Z0-9])I(?=[A-Z0-9-]|$)", "1", head)
    head = re.sub(r"(?<=[0-9])O|O(?=[0-9])", "0", head)
    # 「Z1/J1」常被识别成「ZL/JL」
    head = re.sub(r"(?<=[JZ])L(?=$|-)", "1", head)
    if not re.fullmatch(r"\d{2}(?:\.\d)?", tail):
        return None
    if not re.search(r"[JZ]", head) or len(head) < 3:
        return None
    return head, float(tail)


def normalize_ground_model(raw: str) -> str | None:
    s = str(raw or "").strip().translate(_DASHES).upper().replace(" ", "")
    s = s.replace("O", "0").replace("I", "1")
    m = _GROUND_RE.search(s)
    if not m:
        return None
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}{m.group(4)}"


def parse_depth(raw: str) -> float | None:
    s = str(raw or "").strip().translate(_DECIMAL_MARKS).replace(" ", "")
    if re.fullmatch(r"[0-3]\.\d{1,2}", s):
        v = float(s)
        return v if 0.3 <= v <= 3.0 else None
    return None


def parse_angle(text: str):
    """`左9。07'16"` → (9.1211, '左9°07′16″')；无法完整解析返回 None。"""
    s = str(text or "").replace(" ", "")
    m = _ANGLE_RE.search(s)
    if not m:
        return None
    deg, mi = int(m.group(2)), int(m.group(3))
    sec = int(m.group(4)) if m.group(4) else 0
    if deg > 180 or mi >= 60 or sec >= 60:
        return None
    val = round(deg + mi / 60.0 + sec / 3600.0, 4)
    return val, f"{m.group(1)}{deg}°{mi:02d}′{sec:02d}″"


def parse_product_expr(raw: str) -> tuple[int, str] | None:
    """解析防振锤或串型数量表达式（如 `6×2`→`(12, '6×2')`、`6×1+6×2`→`(18, '6×1+6×2')`、`12`→`(12, '12')`）。"""
    s = str(raw or "").strip()
    if not s:
        return None
    s = s.replace(" ", "").replace("＊", "*").replace("Ｘ", "×").replace("ｘ", "×")
    m = _DAMPER_EXPR_RE.match(s)
    if not m:
        return None
    body = m.group(1)
    terms = [t.strip() for t in body.split("+") if t.strip()]
    total = 0
    norm_terms = []
    for term in terms:
        mp = _PRODUCT_TERM_RE.fullmatch(term)
        if mp:
            a, b = int(mp.group(1)), int(mp.group(2))
            if a <= 0 or b <= 0 or a * b > 400:
                return None
            total += a * b
            norm_terms.append(f"{a}×{b}")
        elif term.isdigit():
            v = int(term)
            if v <= 0 or v > 400:
                return None
            total += v
            norm_terms.append(str(v))
        else:
            return None
    if total <= 0:
        return None
    return total, "+".join(norm_terms)


def normalize_insulator_string_model(raw: str) -> tuple[str, str] | None:
    """识别并规范化导线绝缘串/跳线串型号，返回 `(model, role)`，role ∈ {'susp', 'tens', 'jump'}。

    排除接地型号（2D-N36-X4A）、杆塔型号（V3-2E1Y7-Z1-36）及地线串（BN-/BX-）。
    """
    s = str(raw or "").strip().translate(_DASHES).translate(_BRACKETS).upper()
    s = re.sub(r"['\"‘’“”`\s]", "", s)
    s = re.sub(r"-{2,}", "-", s)
    if not s or len(s) < 4 or "-" not in s:
        return None
    # 排除地线串、接地装置型号、杆塔型号
    if _GND_STRING_PREFIX_RE.match(s):
        return None
    if normalize_ground_model(s) is not None and re.fullmatch(r"[12][DS]-?[NZ]\d{2}-?[FX]\dA?", s):
        return None
    if normalize_model(s) is not None and re.search(r"-[JZ]\d", s):
        return None
    # 局部数字位 OCR 纠偏（不破坏字母标识符）
    s = re.sub(r"(?<=-)O(?=\d)", "0", s)
    s = re.sub(r"(?<=\d)O(?=\d|$|[P)])", "0", s)

    if _JUMPER_MODEL_RE.match(s):
        return s, "jump"
    if _TENS_MODEL_RE.match(s):
        return s, "tens"
    if _SUSP_MODEL_RE.match(s):
        return s, "susp"
    return None


def _parse_string_token(raw: str) -> tuple[str, str, int | None, str] | None:
    """解析单个可能包含内联数量的串型文本，返回 `(model, role, qty_or_None, expr)`。"""
    s = str(raw or "").strip()
    if not s:
        return None
    direct = normalize_insulator_string_model(s)
    if direct:
        return direct[0], direct[1], None, ""
    m = _INLINE_STRING_QTY_RE.match(s.translate(_DASHES).translate(_BRACKETS))
    if m:
        cand_mdl = m.group(1)
        qty_str = m.group(2) or m.group(3) or m.group(4) or ""
        norm = normalize_insulator_string_model(cand_mdl)
        if norm:
            pq = parse_product_expr(qty_str)
            if pq:
                return norm[0], norm[1], pq[0], pq[1]
            return norm[0], norm[1], None, ""
    return None


def normalize_location_name(raw: str) -> str | None:
    """校验并清洗《电气部分杆塔明细表》「经过地名」词条。"""
    s = re.sub(r"\s+", "", str(raw or "")).strip("：:,，。;；()（）[]【】")
    if not s or len(s) < 2 or len(s) > 32:
        return None
    if _PLACE_BLACKLIST_RE.search(s):
        return None
    if not _PLACE_SUFFIX_RE.search(s):
        return None
    # 至少包含 2 个汉字，且不含过多数字/英文编码
    zh_chars = re.findall(r"[\u4e00-\u9fa5]", s)
    if len(zh_chars) < 2 or len(re.findall(r"[A-Za-z0-9]", s)) > 3:
        return None
    return s


# ---------------------------------------------------------------- 交叉跨越语义解析
_OBSTACLE_PRIORITY = {
    "电气化铁路": 100, "一般铁路": 95, "高速公路(双向4车道以内)": 90, "高压电力线": 85,
    "河流(河宽50m以内)": 60, "一般公路(双向4车道以内)": 50, "低压线": 40, "弱电线": 35,
    "房屋(10m以下)": 30, "果园、经济作物": 20, "土路": 15,
}


def _method_of(text: str) -> tuple[str, bool]:
    """返回 (跨越方式母版合法词条, 是否未指明具体架体待人工确认)。支持全部 6 项跨越方式枚举（Q14）。"""
    if re.search(r"钻|穿越|下穿", text):
        return "穿越电力线", False
    if "羊角" in text:
        return "带羊角横担柱式跨越", False
    if "多柱" in text or "组合式" in text:
        return "多柱组合式跨越", False
    if "封网" in text or "索道" in text:
        return "无跨越架索道封网式跨越", False
    if "带电" in text:
        return "脚手架带电跨越", ("脚手架" not in text)
    return "脚手架普通跨越", ("脚手架" not in text)


def parse_crossing_text(text: str) -> list[dict]:
    """把「跨380V 2次，500kV(钻2次)」拆成模板枚举项列表。"""
    s = str(text or "").replace(" ", "").translate(str.maketrans({"（": "(", "）": ")", "，": ",", "；": ",", "。": ","}))
    items = []
    for part in [p for p in re.split(r",", s) if p]:
        m_cnt = re.search(r"(\d+)\s*[次处]", part)
        count = int(m_cnt.group(1)) if m_cnt else 1
        method, method_ambiguous = _method_of(part)
        kinds = []
        for m_kv in re.finditer(r"(\d{2,4})\s*[kK][vV]", part):
            kinds.append(("高压电力线", f"{int(m_kv.group(1))}kV"))
        if re.search(r"(380|220)\s*V(?![a-zA-Z])", part) and not kinds:
            kinds.append(("低压线", None))
        if "低压" in part:
            kinds.append(("低压线", None))
        if re.search(r"通信|通讯|弱电|光缆", part):
            kinds.append(("弱电线", None))
        if "高速" in part:
            kinds.append(("高速公路(双向4车道以内)", None))
        elif re.search(r"公路|国道|省道|县道", part):
            kinds.append(("一般公路(双向4车道以内)", None))
        if re.search(r"电气化铁路|高铁", part):
            kinds.append(("电气化铁路", None))
        elif "铁路" in part:
            kinds.append(("一般铁路", None))
        if re.search(r"河|江|沟渠", part):
            kinds.append(("河流(河宽50m以内)", None))
        if re.search(r"房|看护", part):
            kinds.append(("房屋(10m以下)", None))
        if re.search(r"土路|机耕路", part):
            kinds.append(("土路", None))
        if re.search(r"果园|经济作物|大棚", part):
            kinds.append(("果园、经济作物", None))
        seen = set()
        for obstacle, voltage in kinds:
            key = (obstacle, voltage)
            if key in seen:
                continue
            seen.add(key)
            items.append({
                "obstacle": obstacle,
                "voltage": voltage,
                "method": method,
                "method_ambiguous": method_ambiguous,
                "count": count,
                "raw": part,
            })
    return items


def main_crossing(items: list[dict]) -> dict | None:
    if not items:
        return None

    def rank(it):
        kv = int(re.sub(r"\D", "", it["voltage"] or "0") or 0)
        return (_OBSTACLE_PRIORITY.get(it["obstacle"], 10), kv, it["count"])

    return max(items, key=rank)


# ---------------------------------------------------------------- 版面还原
def _scanned_pages(pdf_path: str) -> list[int]:
    pages = []
    barcode_rx = re.compile(r"^\*[A-Z0-9-]+\*$")
    with pymupdf.open(pdf_path) as doc:
        for i, pg in enumerate(doc):
            words = [w for w in pg.get_text("words") if not barcode_rx.match(str(w[4]).strip())]
            if len(words) <= 5 and pg.get_images():
                pages.append(i)
    return pages


def _merge_angle_lines(lines: list[dict]) -> list[dict]:
    """转角常被 OCR 拆成「左29」「。28/39“」两段，按同一行合并。"""
    starts = [ln for ln in lines if re.match(r"^[左右]\d", ln["text"])]
    merged = []
    for st in starts:
        tail = [ln for ln in lines if ln is not st and abs(ln["y0"] - st["y0"]) <= 3.5
                and 0 <= ln["x0"] - st["x1"] <= 40]
        text = st["text"] + "".join(t["text"] for t in sorted(tail, key=lambda l: l["x0"]))
        merged.append({**st, "text": text, "x1": max([st["x1"]] + [t["x1"] for t in tail])})
    return merged


def _bbox(*items) -> list[float]:
    return [round(min(i["x0"] for i in items), 1), round(min(i["y0"] for i in items), 1),
            round(max(i["x1"] for i in items), 1), round(max(i["y1"] for i in items), 1)]


def _words(lines):
    for ln in lines:
        for w in ln["words"]:
            yield ln, w


def _detect_header_bands(lines: list[dict], first_tower_y: float) -> dict[str, tuple[float, float]]:
    """识别表头关键列 x 坐标区间（导线绝缘串 / 导线跳线串 / 防振锤[导线/地线] / 经过地名）。"""
    hdr_lines = [ln for ln in lines if ((ln["y0"] + ln["y1"]) / 2.0) < first_tower_y - 2.0]
    if not hdr_lines:
        return {}
    bands: dict[str, tuple[float, float]] = {}
    damper_hdr = None
    for ln in hdr_lines:
        txt = re.sub(r"\s+", "", str(ln.get("text") or ""))
        x0, x1 = float(ln["x0"]), float(ln["x1"])
        if any(k in txt for k in ("导线绝缘串", "绝缘子串", "绝缘串")) and "跳线" not in txt:
            bands["insulator"] = (x0 - 15.0, x1 + 60.0)
        elif any(k in txt for k in ("导线跳线串", "跳线串")):
            bands["jumper"] = (x0 - 15.0, x1 + 50.0)
        elif "防振锤" in txt:
            damper_hdr = (x0 - 20.0, x1 + 35.0, (ln["y0"] + ln["y1"]) / 2.0)
            bands["damper"] = (x0 - 20.0, x1 + 45.0)
        elif any(k in txt for k in ("经过地名", "地名", "所在地", "行政区")):
            bands["location"] = (x0 - 25.0, x1 + 45.0)

    if damper_hdr is not None:
        dx0, dx1, dy = damper_hdr
        sub_cond = None
        sub_gnd = None
        for ln in hdr_lines:
            cy = (ln["y0"] + ln["y1"]) / 2.0
            cx = (ln["x0"] + ln["x1"]) / 2.0
            if cy <= dy or cy > first_tower_y:
                continue
            if not (dx0 - 15.0 <= cx <= dx1 + 40.0):
                continue
            t = re.sub(r"\s+", "", str(ln.get("text") or ""))
            if "导线" in t:
                sub_cond = (float(ln["x0"]) - 12.0, float(ln["x1"]) + 18.0)
            elif "地线" in t or "光缆" in t:
                sub_gnd = (float(ln["x0"]) - 12.0, float(ln["x1"]) + 18.0)
        if sub_cond:
            bands["damper_conductor"] = sub_cond
            bands["damper"] = (min(bands["damper"][0], sub_cond[0]), max(bands["damper"][1], sub_cond[1]))
        if sub_gnd:
            bands["damper_ground"] = sub_gnd
            bands["damper"] = (min(bands["damper"][0], sub_gnd[0]), max(bands["damper"][1], sub_gnd[1]))
    return bands


def _in_band(ln: dict, band: tuple[float, float] | None) -> bool:
    if not band:
        return False
    cx = (float(ln["x0"]) + float(ln["x1"])) / 2.0
    return band[0] <= cx <= band[1]


def parse_page(lines: list[dict], page_no: int) -> dict:
    """解析单页 OCR 行，返回 {"title": str, "towers": [...], "crossings": [...]}。"""
    title = next((ln["text"] for ln in lines if "明细表" in ln["text"] and "杆塔" in ln["text"]), "")
    raw_towers = []
    for ln in lines:
        tid = normalize_tower_no(ln["text"])
        if tid:
            raw_towers.append({"tower_no": tid, "raw": ln["text"], "line": ln, "x0": float(ln["x0"]), "y": (ln["y0"] + ln["y1"]) / 2})
    # 抑制右侧跨越/备注列误识别的幻影塔号，仅保留位于左侧塔号主列的候选
    towers = []
    if raw_towers:
        xs_sorted = sorted(t["x0"] for t in raw_towers)
        anchor_x = xs_sorted[max(0, len(xs_sorted) // 4)]
        for t in sorted(raw_towers, key=lambda item: (item["y"], item["x0"])):
            if t["x0"] > anchor_x + 55.0:
                continue
            if towers and abs(t["y"] - towers[-1]["y"]) <= 8.0 and t["tower_no"] == towers[-1]["tower_no"]:
                continue
            towers.append(t)
    if not towers:
        return {"title": title, "towers": [], "crossings": []}

    gaps = [b["y"] - a["y"] for a, b in zip(towers, towers[1:]) if b["y"] - a["y"] > 5]
    spacing = statistics.median(gaps) if gaps else 37.0
    header_bands = _detect_header_bands(lines, towers[0]["y"])
    angle_lines = _merge_angle_lines(lines)
    used_ground = set()

    for t in towers:
        y, x_no = t["y"], t["line"]["x1"]
        row = [ln for ln in lines if abs((ln["y0"] + ln["y1"]) / 2 - y) <= spacing * 0.22 and ln is not t["line"]]
        row_wide = [ln for ln in lines if abs((ln["y0"] + ln["y1"]) / 2 - y) <= spacing * 0.36 and ln is not t["line"]]
        claimed_ids: set[int] = set()

        # 1) 杆塔型号及呼称高：塔号右侧第一个能解析的型号
        for ln in sorted(row, key=lambda l: l["x0"]):
            if ln["x0"] < x_no - 2:
                continue
            mdl = normalize_model(ln["text"])
            if mdl:
                t["model"], t["nominal_height"] = mdl
                t["model_raw"], t["model_bbox"] = ln["text"], _bbox(ln)
                claimed_ids.add(id(ln))
                break

        # 2) 接地型号 + 右侧埋深
        for ln in sorted(row, key=lambda l: l["x0"]):
            gm = normalize_ground_model(ln["text"])
            if gm and id(ln) not in used_ground:
                used_ground.add(id(ln))
                claimed_ids.add(id(ln))
                t["ground_model"], t["ground_raw"], t["ground_bbox"] = gm, ln["text"], _bbox(ln)
                deps = [d for d in row if 0 <= d["x0"] - ln["x1"] <= 60 and parse_depth(d["text"]) is not None]
                if deps:
                    d = min(deps, key=lambda d: d["x0"] - ln["x1"])
                    t["ground_depth"], t["depth_raw"], t["depth_bbox"] = parse_depth(d["text"]), d["text"], _bbox(d)
                    claimed_ids.add(id(d))
                break
        if "ground_model" not in t:
            raws = [ln for ln in row if re.search(r"[A-Z]{2,}\d", ln["text"].translate(_DASHES)) and 400 < ln["x0"] < 520]
            if raws:
                t["ground_unrecognized"] = raws[0]["text"]

        # 3) 转角：塔号行上方（中心桩位移在下方）
        cands = [a for a in angle_lines if -spacing * 0.48 <= (a["y0"] + a["y1"]) / 2 - y <= spacing * 0.05]
        if cands:
            a = min(cands, key=lambda a: abs((a["y0"] + a["y1"]) / 2 - y))
            parsed = parse_angle(a["text"])
            if parsed:
                t["angle"], t["angle_text"] = parsed
                t["angle_raw"], t["angle_bbox"] = a["text"], _bbox(a)

        # 4) 设备安装
        dev = [ln for ln in lines if abs((ln["y0"] + ln["y1"]) / 2 - y) <= spacing * 0.6 and _DEVICE_RE.search(ln["text"])]
        if dev:
            t["devices"] = [{"name": m.group(1), "qty": int(m.group(2))} for ln in dev for m in [_DEVICE_RE.search(ln["text"])]]
            for dln in dev:
                claimed_ids.add(id(dln))

        # 5) 20261208 新增：导线绝缘串（含 X/V 悬垂串与含 N 耐张串） & 导线跳线串（2T-/2GST-）
        insulator_strings = []
        jumper_strings = []
        row_sorted = sorted(row_wide, key=lambda l: (l["x0"], l["y0"]))
        for ln in row_sorted:
            if id(ln) in claimed_ids or ln["x0"] < x_no:
                continue
            parsed_str = _parse_string_token(ln["text"])
            if not parsed_str:
                continue
            s_mdl, s_role, s_qty, s_expr = parsed_str
            # 如果在表头识别到了跳线串列区间，强制归类为 jump
            if _in_band(ln, header_bands.get("jumper")):
                s_role = "jump"
            used_qty_ln = None
            if s_qty is None:
                # 查找同行/近行紧邻右侧的数量单元格（禁止越过防振锤列区间）
                damper_band = header_bands.get("damper")
                qty_cands = []
                for qln in row_sorted:
                    if qln is ln or id(qln) in claimed_ids:
                        continue
                    dx = float(qln["x0"]) - float(ln["x1"])
                    dy = abs(((qln["y0"] + qln["y1"]) / 2.0) - ((ln["y0"] + ln["y1"]) / 2.0))
                    if not (0 <= dx <= 85.0 and dy <= spacing * 0.25):
                        continue
                    if damper_band and _in_band(qln, damper_band):
                        continue
                    pq = parse_product_expr(qln["text"])
                    if pq:
                        qty_cands.append((dx, qln, pq))
                if qty_cands:
                    _, used_qty_ln, (s_qty, s_expr) = min(qty_cands, key=lambda item: item[0])
            claimed_ids.add(id(ln))
            if used_qty_ln is not None:
                claimed_ids.add(id(used_qty_ln))
                rec_bbox = _bbox(ln, used_qty_ln)
                rec_raw = f"{ln['text']} {used_qty_ln['text']}".strip()
            else:
                rec_bbox = _bbox(ln)
                rec_raw = ln["text"]
            entry = {
                "model": s_mdl,
                "qty": s_qty,
                "expr": s_expr or (str(s_qty) if s_qty is not None else ""),
                "raw": rec_raw,
                "bbox": rec_bbox,
            }
            if s_role == "jump":
                jumper_strings.append(entry)
            else:
                entry["kind"] = s_role  # "susp" | "tens"
                insulator_strings.append(entry)

        if insulator_strings:
            t["insulator_strings"] = insulator_strings
        if jumper_strings:
            t["jumper_strings"] = jumper_strings

        # 6) 20261208 新增：防振锤个数（导线 / 地线及 a×b 乘积求值）
        damper_cond = None
        damper_gnd = None
        damper_cond_expr = ""
        damper_gnd_expr = ""
        damper_lns = []

        # 6a) 行内显式带「导线/地线」标签或斜杠拆分（如 "6×2/2×2" 或 "导线6×2 地线2×2"）
        for ln in row_sorted:
            if id(ln) in claimed_ids:
                continue
            txt = str(ln.get("text") or "").strip()
            m_lbl_c = re.search(r"导线[:：]?\s*(\d{1,3}(?:\s*[×xX*]\s*\d{1,3})?)", txt)
            m_lbl_g = re.search(r"(?:地线|光缆)[:：]?\s*(\d{1,3}(?:\s*[×xX*]\s*\d{1,3})?)", txt)
            if m_lbl_c or m_lbl_g:
                if m_lbl_c:
                    pq = parse_product_expr(m_lbl_c.group(1))
                    if pq:
                        damper_cond, damper_cond_expr = pq
                if m_lbl_g:
                    pq = parse_product_expr(m_lbl_g.group(1))
                    if pq:
                        damper_gnd, damper_gnd_expr = pq
                damper_lns.append(ln)
                claimed_ids.add(id(ln))
                continue
            if "/" in txt and _PRODUCT_TERM_RE.search(txt):
                parts = [p.strip() for p in txt.split("/") if p.strip()]
                if len(parts) == 2:
                    p1 = parse_product_expr(parts[0])
                    p2 = parse_product_expr(parts[1])
                    if p1 and p2:
                        damper_cond, damper_cond_expr = p1
                        damper_gnd, damper_gnd_expr = p2
                        damper_lns.append(ln)
                        claimed_ids.add(id(ln))

        # 6b) 按表头防振锤列区间或同行独立乘积表达式（6×1 / 6×2 / 2×4）提取
        if damper_cond is None and damper_gnd is None:
            band_c = header_bands.get("damper_conductor")
            band_g = header_bands.get("damper_ground")
            band_d = header_bands.get("damper")
            if band_c or band_g or band_d:
                band_hits = []
                for ln in row_sorted:
                    if id(ln) in claimed_ids:
                        continue
                    if not (_in_band(ln, band_c) or _in_band(ln, band_g) or _in_band(ln, band_d)):
                        continue
                    pq = parse_product_expr(ln["text"])
                    if not pq:
                        continue
                    if band_c and _in_band(ln, band_c) and damper_cond is None:
                        damper_cond, damper_cond_expr = pq
                        damper_lns.append(ln)
                        claimed_ids.add(id(ln))
                    elif band_g and _in_band(ln, band_g) and damper_gnd is None:
                        damper_gnd, damper_gnd_expr = pq
                        damper_lns.append(ln)
                        claimed_ids.add(id(ln))
                    else:
                        band_hits.append((ln, pq))
                for ln, pq in band_hits:
                    if damper_cond is None:
                        damper_cond, damper_cond_expr = pq
                    elif damper_gnd is None:
                        damper_gnd, damper_gnd_expr = pq
                    damper_lns.append(ln)
                    claimed_ids.add(id(ln))
            else:
                # 无表头行时，收集未认领的乘积表达式（a×b）按 x 从左到右依次赋导线/地线防振锤
                prod_hits = []
                for ln in row_sorted:
                    if id(ln) in claimed_ids:
                        continue
                    if not _PRODUCT_TERM_RE.search(str(ln.get("text") or "")):
                        continue
                    pq = parse_product_expr(ln["text"])
                    if pq:
                        prod_hits.append((ln, pq))
                if prod_hits:
                    ln0, pq0 = prod_hits[0]
                    damper_cond, damper_cond_expr = pq0
                    damper_lns.append(ln0)
                    claimed_ids.add(id(ln0))
                    if len(prod_hits) >= 2:
                        ln1, pq1 = prod_hits[1]
                        damper_gnd, damper_gnd_expr = pq1
                        damper_lns.append(ln1)
                        claimed_ids.add(id(ln1))

        if damper_cond is not None or damper_gnd is not None:
            t["dampers"] = {
                "conductor": damper_cond,
                "ground": damper_gnd,
                "conductor_expr": damper_cond_expr,
                "ground_expr": damper_gnd_expr,
                "raw": " / ".join(str(x["text"]).strip() for x in damper_lns),
                "bbox": _bbox(*damper_lns) if damper_lns else None,
            }

        # 7) 20261208 新增：经过地名（供《勘测信息一览表》R~U 行政区划补全）
        loc_band = header_bands.get("location")
        loc_cands = []
        for ln in row_sorted:
            if id(ln) in claimed_ids:
                continue
            if loc_band and not _in_band(ln, loc_band):
                continue
            loc_clean = normalize_location_name(ln["text"])
            if loc_clean:
                loc_cands.append((ln, loc_clean))
        if not loc_cands and loc_band:
            # 表头区间已定位但行内未命中时，放宽至全行匹配地名后缀
            for ln in row_sorted:
                if id(ln) in claimed_ids:
                    continue
                loc_clean = normalize_location_name(ln["text"])
                if loc_clean:
                    loc_cands.append((ln, loc_clean))
        if loc_cands:
            best_ln, best_loc = max(loc_cands, key=lambda item: (len(item[1]), item[0]["x0"]))
            t["location_name"] = best_loc
            t["location_raw"] = best_ln["text"]
            t["location_bbox"] = _bbox(best_ln)

    # 交叉跨越：档距位置文字，归属下方（大号）塔
    crossings = []
    for ln in lines:
        txt = ln["text"]
        if not _CROSS_HINT_RE.search(txt) or ("次" not in txt and "处" not in txt):
            continue
        if "装置" in txt or "明细表" in txt or len(txt) > 40:
            continue
        items = parse_crossing_text(txt)
        if not items:
            continue
        cy = (ln["y0"] + ln["y1"]) / 2
        below = [t for t in towers if t["y"] > cy]
        owner = min(below, key=lambda t: t["y"]) if below else max(towers, key=lambda t: t["y"])
        prev = [t for t in towers if t["y"] <= cy]
        span_from = max(prev, key=lambda t: t["y"])["tower_no"] if prev else None
        crossings.append({"owner": owner["tower_no"], "span": f"{span_from or '?'}–{owner['tower_no']}",
                          "text": txt, "items": items, "bbox": _bbox(ln), "page": page_no,
                          "owner_rule": "below" if below else "page_end"})
    for t in towers:
        t.pop("line", None)
        t["page"] = page_no
    return {"title": title, "towers": towers, "crossings": crossings}


def structured_table_block_to_ocr_lines(table_block) -> tuple[list[dict], dict[tuple[int, int], list[float]]]:
    """将 `StructuredTableBlock` 转换为 `parse_page()` 可直接消费的精确单元格行列表与 `cell_bboxes`。"""
    lines: list[dict] = []
    cell_bboxes: dict[tuple[int, int], list[float]] = {}
    if table_block is None:
        return lines, cell_bboxes
    tbox = list(getattr(table_block, "bbox_pdf", None) or [0.0, 0.0, 800.0, 500.0])
    tx0, ty0, tx1, ty1 = (float(v) for v in tbox) if len(tbox) == 4 else (0.0, 0.0, 800.0, 500.0)
    n_rows = max(1, int(getattr(table_block, "rows", 1) or 1))
    n_cols = max(1, int(getattr(table_block, "cols", 1) or 1))
    cw = max(1.0, (tx1 - tx0) / n_cols) if tx1 > tx0 else 65.0
    rh = max(1.0, (ty1 - ty0) / n_rows) if ty1 > ty0 else 36.0

    for c in sorted(getattr(table_block, "cells", None) or [], key=lambda x: (int(x.row), int(x.col))):
        txt = str(getattr(c, "text", "") or "").strip()
        cb = getattr(c, "bbox_pdf", None)
        if cb and len(cb) == 4:
            x0, y0, x1, y1 = (round(float(v), 2) for v in cb)
        else:
            x0 = round(tx0 + int(c.col) * cw, 2)
            y0 = round(ty0 + int(c.row) * rh, 2)
            x1 = round(tx0 + (int(c.col) + max(1, int(c.colspan))) * cw, 2)
            y1 = round(ty0 + (int(c.row) + max(1, int(c.rowspan))) * rh, 2)
        if cb:
            cell_bboxes[(int(c.row), int(c.col))] = [x0, y0, x1, y1]
        if txt:
            lines.append({
                "text": txt,
                "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                "bbox_kind": "measured" if cb else "estimated",
                "row": int(c.row),
                "col": int(c.col),
                "rowspan": int(c.rowspan),
                "colspan": int(c.colspan),
            })
    return lines, cell_bboxes


def parse_structured_table_block(table_block, page_no: int | None = None) -> dict:
    """优先消费 `StructuredTableBlock`（含精确 `cell_bboxes`）解析电气杆塔明细表。"""
    eff_page = int(page_no) if page_no is not None else (int(getattr(table_block, "page_index", 0) or 0) + 1)
    lines, _cell_boxes = structured_table_block_to_ocr_lines(table_block)
    parsed = parse_page(lines, eff_page)
    eng = str(getattr(table_block, "engine", "") or "rapid_onnx_wired")
    tid = str(getattr(table_block, "table_id", "") or "")
    for t in parsed.get("towers") or []:
        t["engine"] = eng
        t["table_id"] = tid
        cboxes: dict[str, list[float]] = {}
        for k, bkey in (
            ("model", "model_bbox"),
            ("ground_model", "ground_bbox"),
            ("ground_depth", "depth_bbox"),
            ("angle", "angle_bbox"),
            ("location_name", "location_bbox"),
        ):
            if t.get(bkey):
                box = list(t[bkey])
                source = [ln for ln in lines if [ln[f] for f in ("x0", "y0", "x1", "y1")] == box]
                if len(source) == 1 and source[0]["bbox_kind"] == "measured":
                    cboxes[k] = box
                    t.setdefault("cell_refs", {})[k] = {"table_id": tid, **{
                        f: source[0][f] for f in ("row", "col", "rowspan", "colspan")
                    }}
                else:
                    t.setdefault("estimated_bboxes", {})[k] = box
                    t[bkey] = None
        if isinstance(t.get("dampers"), dict) and t["dampers"].get("bbox"):
            cboxes["dampers"] = list(t["dampers"]["bbox"])
        if cboxes:
            t["cell_bboxes"] = cboxes
    return parsed


def parse_electrical_tower_pdf(
    pdf_path: str,
    rel_path: str = "",
    *,
    cache_dir=None,
    use_structured_ocr: bool = False,
    ocr_router=None,
    rules_cfg: dict | None = None,
) -> dict:
    """返回 {"towers": {tower_no: record}, "pages": [...], "available": bool, "reason": str}。"""
    pages = _scanned_pages(pdf_path)
    if not pages:
        return {"towers": {}, "pages": [], "available": False, "reason": "未发现塔位明细扫描页"}

    cfg = rules_cfg if isinstance(rules_cfg, dict) else {}
    if not cfg:
        try:
            from ..aux_rules import load_aux_rules

            cfg = load_aux_rules() or {}
        except Exception:  # noqa: BLE001
            cfg = {}
    integ_cfg = cfg.get("integrations") if isinstance(cfg.get("integrations"), dict) else {}
    ocr_cfg = integ_cfg.get("ocr") if isinstance(integ_cfg.get("ocr"), dict) else {}
    ocr_pref = str(ocr_cfg.get("engine") or "auto").strip().lower()
    flag_allow_rapid = bool(integ_cfg.get("enable_rapid_onnx", False)) and ocr_pref not in ("winrt_only", "winrt_ocr")
    enable_struct = bool(use_structured_ocr or (ocr_router is not None) or flag_allow_rapid)
    structured_parsed: dict[int, dict] = {}
    fallback_pages: list[int] = list(pages)

    if enable_struct:
        try:
            router = ocr_router
            if router is None:
                from ..ocr_structured import StructuredOcrRouter

                router = StructuredOcrRouter(rules_cfg=cfg)
            has_engine = (ocr_router is not None) or (
                hasattr(router, "has_structured_engine") and router.has_structured_engine(require_tables=True)
            )
            if has_engine:
                for p in pages:
                    try:
                        result = router.parse_pdf_page(pdf_path, page_index=p, dpi=300, table_mode="wired", prefer_vector=False)
                    except Exception:
                        continue
                    good = []
                    for tbl in result.tables:
                        try:
                            header = "".join(c.text for c in tbl.cells if c.row < 3)
                            if "塔号" not in header or not any(k in header for k in ("型号", "塔型", "呼称高", "接地")):
                                continue
                            parsed = parse_structured_table_block(tbl, page_no=p + 1)
                            if any(t.get("tower_no") and (t.get("model") or t.get("ground_model"))
                                   for t in parsed["towers"]):
                                good.append(parsed)
                        except Exception:
                            continue
                    if good:
                        structured_parsed[p] = {
                            "title": good[0]["title"],
                            "towers": [dict(t, line_title=g["title"]) for g in good for t in g["towers"]],
                            "crossings": [c for g in good for c in g["crossings"]],
                        }
        except Exception:
            pass
        fallback_pages = [p for p in pages if p not in structured_parsed]

    ocr = {}
    if fallback_pages and ocr_layout.available():
        for p in fallback_pages:
            try:
                ocr.update(ocr_layout.ocr_pdf_pages(pdf_path, [p], cache_dir=cache_dir) or {})
            except Exception:
                continue
    missing_pages = []
    by_segment = {}
    towers: dict[str, dict] = {}
    titles = {}
    duplicates = []
    _SCORE_KEYS = (
        "model", "ground_model", "angle",
        "insulator_strings", "jumper_strings", "dampers", "location_name",
    )
    for p in pages:
        try:
            parsed = structured_parsed[p] if p in structured_parsed else parse_page(ocr.get(p) or [], p + 1)
        except Exception:
            missing_pages.append(p + 1)
            continue
        if not parsed.get("towers"):
            missing_pages.append(p + 1)
        titles[p + 1] = parsed["title"]
        for t in parsed["towers"]:
            t["rel"] = rel_path
            t.setdefault("line_title", parsed["title"])
            segment = by_segment.setdefault(t["line_title"], {})
            prev = segment.get(t["tower_no"])
            if not prev or sum(bool(t.get(k)) for k in _SCORE_KEYS) > sum(bool(prev.get(k)) for k in _SCORE_KEYS):
                segment[t["tower_no"]] = t
            t["from_ocr"] = True
            if t["tower_no"] in towers:
                duplicates.append(t["tower_no"])
                if sum(bool(t.get(k)) for k in _SCORE_KEYS) <= sum(
                        bool(towers[t["tower_no"]].get(k)) for k in _SCORE_KEYS):
                    continue
            t.setdefault("crossings", [])
            towers[t["tower_no"]] = t
        for c in parsed["crossings"]:
            c["rel"] = rel_path
            c["from_ocr"] = True
            towers.setdefault(c["owner"], {"tower_no": c["owner"], "page": c["page"], "rel": rel_path, "from_ocr": True}).setdefault(
                "crossings", []).append(c)

    # 剔除无任何业务载荷的孤立幻影塔号（如末页图签或页眉噪声误识 NA144）
    cleaned_towers: dict[str, dict] = {}
    for tid, rec in towers.items():
        has_payload = any(
            rec.get(k) for k in (
                "model", "ground_model", "ground_unrecognized", "angle", "crossings", "devices",
                "insulator_strings", "jumper_strings", "dampers", "location_name",
            )
        )
        if not has_payload:
            continue
        cleaned_towers[tid] = rec
    ambiguous = [key for key in cleaned_towers if sum(key in seg for seg in by_segment.values()) > 1]
    towers = {k: v for k, v in cleaned_towers.items() if k not in ambiguous}
    return {"towers": towers, "pages": [p + 1 for p in pages], "titles": titles,
            "duplicates": duplicates, "available": bool(cleaned_towers),
            "missing_pages": missing_pages, "fallback_pages": [p + 1 for p in fallback_pages],
            "by_segment": by_segment, "ambiguous_towers": ambiguous,
            "reason": "" if (ocr or structured_parsed) else "OCR 无结果"}
