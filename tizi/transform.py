# -*- coding: utf-8 -*-
"""阶段三：字段映射与领域转换器。"""
import re

_DMS = re.compile(r"(\d+)\s*[°度]\s*(\d+)?\s*[′分']?\s*(\d+(?:\.\d+)?)?\s*[″秒\"]?")
_DEC_DEG = re.compile(r"(-?\d+(?:\.\d+)?)\s*[°度]?$")
_TENSION_RE = re.compile(
    r"(-J[A-Z0-9]*|-SJ[A-Z0-9]*|-DJ[A-Z0-9]*|-ZJM[A-Z0-9]*|-FDJ[A-Z0-9]*|-N\d|GFJ|GJD)",
    re.IGNORECASE,
)


def segment(v):
    """NA1 -> A 段"""
    m = re.match(r"^N([A-Z])", str(v or "").strip().upper())
    return f"{m.group(1)} 段" if m else ""


def angle(v):
    """左:9°7′16″ / 左12°30′ / 12.5° -> 十进制度（兼容无秒度分与纯十进制度，ERR-3.5）。"""
    s = str(v or "").strip()
    if not s or s in ("-", "—", "/"):
        return None
    m = _DMS.search(s)
    if m and ("°" in s or "度" in s or "′" in s or "分" in s or "'" in s):
        d = int(m.group(1))
        mi = int(m.group(2)) if m.group(2) else 0
        sec = float(m.group(3)) if m.group(3) else 0.0
        if 0 <= d <= 180 and 0 <= mi < 60 and 0 <= sec < 60:
            return round(d + mi / 60.0 + sec / 3600.0, 4)
        return None
    s_clean = re.sub(r"^[左右:：\s]+", "", s)
    m_dec = _DEC_DEG.match(s_clean)
    if m_dec:
        fv = float(m_dec.group(1))
        if 0.0 <= abs(fv) <= 180.0:
            return round(abs(fv), 4)
    return None


def angle_tension_only(angle_raw, tower_type=""):
    """仅耐张塔保留十进制度转角；直线塔按模板要求强制留空。"""
    tt = str(tower_type or "")
    if tt and "GFZ" not in tt.upper() and _TENSION_RE.search(tt):
        return angle(angle_raw)
    if not tt:
        return angle(angle_raw)
    return None


def angle_dir(v):
    s = str(v or "")
    for k in ("左", "右"):
        if k in s:
            return k
    return ""


def uneven_legs(*vals):
    """四腿接腿偏移长度是否全等（兼容 '27-4.0m' 呼高+接腿复合写法，优先提取末尾 ±偏移量）。"""
    xs = []
    for v in vals:
        s = str(v or "").strip()
        if not s or s in ("-", "—"):
            continue
        m_off = re.search(r"([-+]\d+(?:\.\d+)?)\s*m?$", s, re.IGNORECASE)
        if m_off:
            xs.append(round(float(m_off.group(1)), 2))
            continue
        m = re.search(r"(-?\d+(?:\.\d+)?)", s)
        if m:
            xs.append(round(float(m.group(1)), 2))
    if len(xs) < 2:
        return ""
    return "否" if max(xs) == min(xs) else "是"


def first_nonempty(*vals):
    for v in vals:
        if str(v or "").strip() not in ("", "-", "—"):
            return str(v).strip()
    return ""


TRANSFORMS = {
    "first_nonempty": first_nonempty,
    "segment": segment,
    "angle": angle,
    "angle_tension_only": angle_tension_only,
    "angle_dir": angle_dir,
    "uneven_legs": uneven_legs,
}


def apply(rows, mapping):
    """为每一行生成标准字段，并记录每个值的来源。"""
    for r in rows:
        out, prov = {}, {}
        for col in mapping["columns"]:
            tgt = col["target"]
            srcs = col["from"] if isinstance(col["from"], list) else [col["from"]]
            raw = [r["cells"].get(s, "") for s in srcs]

            method = "derive" if ("transform" in col or len(srcs) > 1) else "extract"
            conf = 0.99 if method == "extract" else 1.0

            try:
                if "transform" in col:
                    fn = TRANSFORMS[col["transform"]]
                    val = fn(*raw) if len(raw) > 1 else fn(raw[0])
                else:
                    val = raw[0]
                    if col.get("cast") == "float":
                        val = float(val) if str(val).strip() not in ("", "-", "—") else None
            except Exception:  # noqa: BLE001
                val = None
                conf = 0.0

            if val in ("", None):
                val = None

            out[tgt] = val
            prov[tgt] = {
                "method": method,
                "source": "struct",
                "page": r["page"],
                "bbox": r.get("cell_bbox", {}).get(srcs[0]) or r["bbox"],
                "conf": conf,
                "status": "confirmed" if conf > 0 else "pending",
                "note": col.get("note", "").strip(),
                "machine_value": val,
            }
            if r.get("structured_source"):
                src = r["structured_source"]
                pv = prov[tgt]
                pv.update(source=src["kind"], engine=r["engine"], status="pending",
                          conf=min(conf, 0.75), bbox_kind="cell" if srcs[0] in r["cell_bbox"] else "row",
                          cell_ref=r["cell_refs"].get(srcs[0]), note="新载体候选，待核对原图和单位")
                if src["kind"] == "cad":
                    pv["cad_source"] = {**src, "file": r["source_file"], "preview_bbox": pv["bbox"]}
                    pv.update(page=None, bbox=None)
        r["out"] = out
        r["prov"] = prov
    return rows
