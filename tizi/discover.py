# -*- coding: utf-8 -*-
"""探查阶段：先弄清文件夹里有什么，再谈取数。

这是整条链路的第 0 步，也是之前缺的那一步。

原来的做法是人工先分析一遍，把「哪份文件提供什么字段」写进 sources.yaml，
系统只是照着执行。换个工程就得重来一遍，等于没有产品。

现在的顺序反过来了：

    扫描目录 → 判定每份文件是什么 → 探查表格结构 → 匹配字段 → 生成配置

产物就是原来的 sources / layout / mapping 三个配置，只不过由系统自己推导，
再交给人确认。

判定的依据是**结构特征优先、文件名辅助**——因为文件名叫什么不可控，
但「一行行对齐排列的文字」这个结构特征是客观的。
"""
import hashlib
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

try:
    import pymupdf
except ImportError:  # pragma: no cover - PyMuPDF 1.23.x 兼容
    import fitz as pymupdf

from . import cache as feat_cache

# ============================================================ 文件名线索
# 名字只是弱证据：命名习惯各院不同，所以只用来加分，不用来做最终判定。
NAME_HINTS = [
    ("table", ["明细表", "清册", "一览表", "汇总", "清单", "统计表", "跟开表",
               "参数表", "材料表", "设备表"]),
    ("doc", ["说明", "报告", "协议", "意见", "纪要", "函", "批复", "专章",
             "计算书", "任务书", "勘测", "勘察"]),
    ("drawing", ["图", "平面", "断面", "结构图", "组装图", "布置图", "示意图"]),
    ("budget", ["预算", "概算", "估算", "造价"]),
]

# 卷册目录也是线索：施工图按 综合/电气/结构/地质 分册，这个结构比较稳定
DIR_HINTS = [
    ("doc", ["综合"]),
    ("drawing", ["电气", "结构"]),
    ("doc", ["地质"]),
]


def _norm_name(s):
    return re.sub(r"[\s_\-（）()【】\[\]]+", "", s or "")


def _detect_design_stage(rel_or_name: str) -> tuple[str, int]:
    """识别分册设计阶段（竣工 > 变更 > 施工图/施设 > 初设 > 可研），防止初设/变更混放错选（ERR-1.1）。"""
    s = str(rel_or_name or "")
    if "竣工" in s:
        return "竣工图", 50
    if any(k in s for k in ("设计变更", "变更通知", "变更单", "洽商", "修改版")):
        return "设计变更", 40
    if any(k in s for k in ("施工图", "施设")):
        return "施工图", 30
    if any(k in s for k in ("初步设计", "初设")):
        return "初步设计", 20
    if any(k in s for k in ("可行性研究", "可研")):
        return "可研", 10
    return "", 25


def _volume_stem_for_conflict(name: str) -> str:
    stem = os.path.splitext(os.path.basename(name or ""))[0]
    stem = re.sub(r"(可行性研究|可研|初步设计|初设|施工图|竣工图|竣工|设计变更|变更版|修改版|V\d+(?:\.\d+)?)", "", stem, flags=re.IGNORECASE)
    return _norm_name(stem)


def name_score(name, kind):
    """文件名对这个类型的支持度，0~1。"""
    n = _norm_name(name)
    hits = 0
    for kw in dict(NAME_HINTS).get(kind, []):
        if kw in n:
            hits += 1
    return min(1.0, hits * 0.6)


# ============================================================ 结构信号
def _x_profile(words):
    """统计「哪几个横坐标反复出现」。

    表格的本质是：一大群文字对齐在少数几个 x 位置上。
    段落文字做不到这一点——每行的起始位置都在变。
    """
    per_row = {}
    for w in words:
        yc = round((w[1] + w[3]) / 2, 0)
        per_row.setdefault(yc, []).append(round((w[0] + w[2]) / 2, 0))

    if len(per_row) < 8:
        return 0.0, 0

    # 每个 x 位置被多少行用到
    cnt = Counter()
    for _y, xs in per_row.items():
        for x in set(xs):
            cnt[x] += 1

    rows = len(per_row)
    # 出现在 30% 以上行里的 x 位置，视为「列」
    cols = [x for x, c in cnt.items() if c >= max(3, rows * 0.3)]
    if not cols:
        return 0.0, 0

    # 列数够多、且覆盖率高的，才像表格
    cover = sum(cnt[x] for x in cols) / (rows * len(cols))
    score = min(1.0, len(cols) / 10) * min(1.0, cover)
    return round(score, 2), len(cols)


def _rows_of(words, tol=3.5):
    lines, cur = [], []
    for w in sorted(words, key=lambda x: ((x[1] + x[3]) / 2, x[0])):
        yc = (w[1] + w[3]) / 2
        if cur and abs(yc - cur[-1][0]) > tol:
            lines.append(cur)
            cur = []
        cur.append((yc, w))
    if cur:
        lines.append(cur)
    return lines


def _text_ratio(words):
    """词数 / 字符数，段落文字更碎，表格单元格里常是长串。"""
    if not words:
        return 0.0
    return sum(len(w[4]) for w in words) / max(len(words), 1)


def _ink(pg, doc):
    """用「最大图片像素」和「内容流字节」代替 get_drawings()。

    get_drawings() 对矢量图纸要 400ms 以上，一张 17490 条路径的图就是半秒，
    扫一百份图纸光这一步就要一分多钟。而这两项在 10ms 内给出同样的判断力：
      整页位图（扫描件）→ 图片像素极大
      矢量图纸          → 内容流很大、图片很小
    """
    big = 0
    try:
        for im in pg.get_images(full=True):
            big = max(big, (im[2] or 0) * (im[3] or 0))
    except Exception:  # noqa: BLE001
        pass
    size = 0
    try:
        for x in pg.get_contents():
            size += len(doc.xref_stream_raw(x) or b"")
    except Exception:  # noqa: BLE001
        pass
    return big, size


# ============================================================ 单文件探查
def _sample_pages(total, k=6):
    """跨页抽样。

    只读前几页会撞上封面和目录——那两页几乎没字，会把一份数据表
    误判成文档。所以前、中、后各取两页，覆盖面更接近全文。
    """
    if total <= k:
        return list(range(total))
    idx = {0, 1, total // 2, min(total // 2 + 1, total - 1),
           max(total - 3, 0), max(total - 2, 0)}
    return sorted(i for i in idx if 0 <= i < total)


def probe_pdf(path, max_pages=6):
    """打开一份 PDF，复用 PageFeatureCache 取特征，避免后续各表重复读文件。"""
    rec = {"path": path, "name": os.path.basename(path),
           "size": os.path.getsize(path) if os.path.exists(path) else 0,
           "pages": 0, "chars_pg": 0, "words_pg": 0, "draws_pg": 0,
           "scan_pages": 0, "scan_page_indices": [], "garbled_ratio": 0.0,
           "content_fp": "", "table_score": 0.0, "cols": 0, "page_size": None, "error": None}
    try:
        doc = feat_cache.get_doc_features(path)
        rec["content_fp"] = doc.get("fingerprint") or feat_cache.file_fingerprint(path)
        pages = doc["pages"]
        rec["pages"] = len(pages)
        scan_idxs = [
            p["page"] for p in pages
            if p.get("is_scanned") or (p.get("eff_n_words", p["n_words"]) <= 5 and p["big_img_px"] >= 1_000_000)
        ]
        rec["scan_pages"] = len(scan_idxs)
        rec["scan_page_indices"] = scan_idxs
        rec["garbled_ratio"] = round(max((float(p.get("garbled_ratio") or 0.0) for p in pages), default=0.0), 4)

        idx = _sample_pages(len(pages), max_pages)
        # 若为前部文字页 + 后部扫描续页混排册（如电气杆塔明细表），确保抽样覆盖有字表格页
        text_idxs = [i for i, p in enumerate(pages) if p.get("eff_n_words", p["n_words"]) >= 25]
        if text_idxs and scan_idxs and not any(i in text_idxs for i in idx):
            idx = sorted(set(idx[:max(1, max_pages - 2)] + text_idxs[:2]))

        n = max(len(idx), 1)
        chars = words = 0
        big_img = 0
        ink_max = 0
        best_score, best_cols = 0.0, 0
        page_scores = []
        for i in idx:
            pg = pages[i]
            ws = [
                w for w in pg["words"]
                if not feat_cache._BARCODE_WORD_RE.fullmatch(str(w[4]).strip())
            ]
            chars += pg["chars"]
            words += len(ws)
            big_img = max(big_img, pg["big_img_px"])
            ink_max = max(ink_max, pg["ink_bytes"])
            if rec["page_size"] is None:
                rec["page_size"] = [round(pg["width"]), round(pg["height"])]
            sc, cols = _x_profile(ws)
            page_scores.append((sc, cols, len(ws)))
            if sc > best_score:
                best_score, best_cols = sc, cols
        rec["chars_pg"] = round(chars / max(n, 1))
        rec["words_pg"] = round(words / max(n, 1))
        rec["big_img"] = big_img
        rec["ink_kb"] = round(ink_max / 1024)
        rec["table_score"] = best_score
        rec["cols"] = best_cols
        rec["sampled"] = [i + 1 for i in idx]
        # 图文扫描混排册按有效文字抽样页统计成表比例，避免后半本扫描页把整册从 table 挤出
        eff_scores = [(sc, c) for sc, c, nw in page_scores if nw >= 10] or [(sc, c) for sc, c, _ in page_scores]
        rec["table_ratio"] = round(
            sum(1 for sc, c in eff_scores if sc >= 0.35 and c >= 4) / max(len(eff_scores), 1), 2)
    except Exception as e:  # noqa: BLE001
        rec["error"] = f"{type(e).__name__}"
    return rec


def classify(rec):
    """判定文件类型。返回 (kind, confidence, evidence)。

    顺序很重要：先排除「根本读不出文字」的，再看像不像表格，
    最后才用文件名兜底。
    """
    ev = []
    wpg = rec.get("words_pg") or 0
    cpg = rec.get("chars_pg") or 0
    big = rec.get("big_img") or 0
    ink = rec.get("ink_kb") or 0
    tscore = rec.get("table_score") or 0
    cols = rec.get("cols") or 0

    if rec.get("error"):
        return "error", 0.0, [f"打不开：{rec['error']}"]

    if (rec.get("garbled_ratio") or 0.0) >= 0.25:
        ev.append(f"文字层含高比例私用区乱码（{round(rec['garbled_ratio'] * 100, 1)}%），降级走 OCR/视觉")
        return "scan", 0.85, ev

    # ① 无文字层：扫描件（整页位图）或矢量图（内容流大、图小）
    if wpg < 3:
        if big >= 1_000_000:
            ev.append(f"无文字层、整页位图 {big // 10000} 万像素")
            return "scan", 0.9, ev
        if ink >= 50:
            ev.append(f"无文字层、矢量内容 {ink} KB")
            return "drawing", 0.9, ev
        ev.append(f"无文字层、内容很少（{ink} KB）")
        return "scan", 0.5, ev

    # ② 有明显表格结构：列位置高度重复，而且不止一两页这样
    ratio = rec.get("table_ratio") or 0
    if tscore >= 0.35 and cols >= 4:
        ev.append(f"{round(ratio * 100)}% 的采样页像表格、约 {cols} 列")
        if ratio >= 0.5:
            ns = name_score(rec["name"], "table")
            if ns > 0:
                ev.append("文件名也像表格")
            return "table", round(min(0.95, 0.55 + tscore * 0.3 + ratio * 0.2), 2), ev
        # 大部分页面不成表：是文档里夹了几张参数表
        ev.append("多数页面不成表，按文档处理")

    # ③ 文字很多但不成表：文档
    if cpg >= 300:
        ev.append(f"{cpg} 字/页、列位置不成规律")
        return "doc", 0.8, ev

    # ④ 文字少、矢量内容多：图纸
    if ink >= 50 and cpg < 200:
        ev.append(f"{cpg} 字/页、矢量内容 {ink} KB")
        return "drawing", 0.7, ev

    # ⑤ 兜底：看名字
    for kind in ("table", "doc", "drawing", "budget"):
        if name_score(rec["name"], kind) >= 0.5:
            ev.append("只能靠文件名判断")
            return kind, 0.4, ev

    ev.append(f"{wpg} 词/页，结构不明显")
    return "doc", 0.3, ev


# ============================================================ 表头探查
def _infer_pattern(values):
    r"""从第一列的取值推断行识别正则。

    「NA1 / NA33 / AN0」这种要能一起匹配，所以连续数字统一放宽成 \d{1,3}——
    只按出现最多的字形生成 ^[A-Z][A-Z]\d$ 会把 NA33 漏掉，
    而漏行的代价比多认几行大得多。
    """
    vals = [v for v in values if v]
    if not vals:
        return "^.$", "空"

    def shape(s):
        out = []
        for ch in s:
            if ch.isdigit():
                out.append("9")
            elif ch.isascii() and ch.isalpha():
                out.append("A" if ch.isupper() else "a")
            elif "\u4e00" <= ch <= "\u9fff":
                out.append("H")
            else:
                out.append(ch)
        return "".join(out)

    def compress(sh):
        out, prev, cnt = [], None, 0
        for ch in sh:
            if ch == prev:
                cnt += 1
            else:
                if prev:
                    out.append((prev, cnt))
                prev, cnt = ch, 1
        out.append((prev, cnt))
        return out

    shapes = Counter(shape(v) for v in vals)
    sh = shapes.most_common(1)[0][0]

    rx = []
    for ch, cnt in compress(sh):
        if ch == "9":
            rx.append(r"\d{1,4}")
        elif ch == "A":
            rx.append(r"[A-Z]{1,3}" if cnt <= 3 else r"[A-Z]+")
        elif ch == "a":
            rx.append(r"[a-z]{1,3}")
        elif ch == "H":
            rx.append(r"[\u4e00-\u9fff]+")
        else:
            rx.append(re.escape(ch))
    return "^" + "".join(rx) + "$", sh


def _digit_ratio(words):
    """含数字的词占多少。表头几乎没数字，数据行满是数字。"""
    if not words:
        return 0.0
    return sum(1 for w in words if any(c.isdigit() for c in w[4])) / len(words)


def _avg_len(words):
    return sum(len(w[4]) for w in words) / max(len(words), 1)


def _cluster_x(xs, gap=6.0):
    """把 x 中心聚成一簇簇，每簇就是一个列的锚点。"""
    if not xs:
        return []
    xs = sorted(xs)
    groups = [[xs[0]]]
    for x in xs[1:]:
        if x - groups[-1][-1] <= gap:
            groups[-1].append(x)
        else:
            groups.append([x])
    return [sum(g) / len(g) for g in groups]


def _find_data_band(lines, allow_gap=1):
    """找数据区：连续若干行，数字多、词多。

    允许中间跳过一两行——工程表里常插一条跨列的中文备注，
    它自己不成列，但把一页数据切成两半，一刀切会把起点推到中间去。

    返回 (起始行下标, 行数)。表头长什么样不用先知道：
    先把数据认出来，表头就是它上面那一块。
    """
    flags = []
    for line in lines:
        words = [w for _, w in line]
        # 0.25 而不是 0.5：材料表里型号、名称占多数，数字只有数量那几列
        flags.append(len(words) >= 4 and _digit_ratio(words) >= 0.25)

    best = (0, 0)
    i = 0
    n = len(flags)
    while i < n:
        if not flags[i]:
            i += 1
            continue
        j, gap = i, 0
        while j < n:
            if flags[j]:
                gap = 0
            else:
                gap += 1
                if gap > allow_gap:
                    break
            j += 1
        end = j - gap
        if end - i > best[1]:
            best = (i, end - i)
        i = j
    return best


def probe_table(path, max_pages=4, tol=3.5):
    """探查表格的结构。

    顺序上先认数据、再认表头，比反过来稳得多：

      1. 数据区 —— 连续多行、数字多、词数稳定；
      2. 列锚点 —— 把数据区所有词的 x 中心聚类，得到每一列的真实位置；
      3. 列名   —— 数据区上方那些行里的词，按 x 归到最近的一列，
                  多行表头（列名 + 单位 + 腿号）自然就拼起来了；
      4. 行正则 —— 用数据区第一列的取值推断。

    之所以不先找表头：中文工程表常见两三行表头，还有单位行和腿号子行，
    单行判断必错；而数据行的列位置是稳定且可聚类的。
    """
    out = {"ok": False, "headers": [], "columns": [], "body_top": 0,
           "row_pattern": None, "rows_per_page": 0, "sample": [],
           "header_rows": 0, "note": ""}
    try:
        doc = pymupdf.open(path)
    except Exception as e:  # noqa: BLE001
        out["note"] = f"打不开：{type(e).__name__}"
        return out

    cands = []
    for pno in range(min(len(doc), max_pages)):
        pg = doc[pno]
        lines = _rows_of(pg.get_text("words"), tol)
        if len(lines) < 8:
            continue
        start, run = _find_data_band(lines)
        if run >= 5:
            cands.append((run, pno, start, lines, pg.rect))

    if not cands:
        doc.close()
        out["note"] = "没找到成片的数据行，可能不是表格，或表格是矢量的"
        return out

    # 表头一般只在第一页出现，后面的页直接是数据。
    # 所以只要有第一页的候选就用它，哪怕它的数据行不是最多的。
    first = [c for c in cands if c[1] == 0]
    best = first[0] if first else max(cands, key=lambda c: c[0])
    run, pno, start, lines, rect = best
    data = lines[start:start + run]

    # 列锚点：数据区所有词的 x 中心聚类
    xs = []
    for line in data:
        for _, w in line:
            xs.append((w[0] + w[2]) / 2)
    anchors = _cluster_x(xs, gap=6.0)
    if len(anchors) < 4:
        doc.close()
        out["note"] = f"数据行只聚出 {len(anchors)} 列，列结构不清晰"
        return out

    # 列边界 = 相邻锚点中点
    edges = [0.0]
    for i in range(len(anchors) - 1):
        edges.append((anchors[i] + anchors[i + 1]) / 2)
    edges.append(float(rect.width))

    # 表头：从数据区往上找连续的低数字行，一旦遇到数据行就停。
    # 不设这个「遇数据即停」，会把上一页末尾的数据行也吸进来，
    # 列名就变成「杆塔序号 NA32」这种半截货。
    head_rows = []
    misses = 0
    for line in reversed(lines[max(0, start - 10):start]):
        words = [w for _, w in line]
        if len(words) < 2:
            continue
        if _digit_ratio(words) >= 0.4:
            misses += 1
            if misses >= 2:      # 连续碰到两行数据，说明已经越过表头
                break
            continue
        misses = 0
        if _avg_len(words) <= 1.05 and len(words) > 6:
            continue          # 标题被拆成单字，跳过
        head_rows.append(line)
    head_rows.reverse()

    head_words = [w for line in head_rows for _, w in line]
    hdr_rows = len(head_rows)

    labels = ["" for _ in anchors]
    for w in head_words:
        xc = (w[0] + w[2]) / 2
        k = min(range(len(anchors)), key=lambda i: abs(anchors[i] - xc))
        if abs(anchors[k] - xc) <= 60:
            labels[k] = (labels[k] + " " + w[4]).strip() if labels[k] else w[4]

    columns = []
    for i, a in enumerate(anchors):
        columns.append({
            "key": f"c{i + 1}",
            "label": labels[i] or f"第{i + 1}列",
            "x": round(a, 1),
            "x0": round(edges[i], 1),
            "x1": round(edges[i + 1], 1),
        })

    body_top = round(min(w[1] for _, w in data[0]) - 1, 1) if data else 0

    sample, firsts = [], []
    for line in data[:14]:
        cells = {}
        for _, w in sorted(line, key=lambda t: t[1][0]):
            xc = (w[0] + w[2]) / 2
            k = min(range(len(anchors)), key=lambda i: abs(anchors[i] - xc))
            cells[f"c{k + 1}"] = (cells.get(f"c{k + 1}", "") + w[4]).strip()
        if cells:
            sample.append([cells.get(c["key"], "") for c in columns])
            firsts.append(cells.get("c1", ""))

    pattern, shape = _infer_pattern(firsts)
    out.update({
        "ok": True,
        "headers": [{"text": c["label"], "x": c["x"]} for c in columns],
        "columns": columns,
        "body_top": body_top,
        "row_pattern": pattern,
        "pattern_shape": shape,
        "rows_per_page": run,
        "sample": sample,
        "header_page": pno + 1,
        "header_rows": hdr_rows,
        "note": "" if hdr_rows else "数据区上方没找到表头文字，列名需人工补",
    })
    doc.close()
    return out


# ============================================================ 目录扫描
def scan(root, limit=400):
    """遍历目录，返回每份 PDF 的探查记录。"""
    recs = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if not d.startswith(".")]
        for fn in sorted(fns):
            if not fn.lower().endswith(".pdf"):
                continue
            p = os.path.join(dp, fn)
            rec = probe_pdf(p)
            rec["rel"] = os.path.relpath(p, root)
            rec["dir"] = os.path.relpath(dp, root) if dp != root else ""
            kind, conf, ev = classify(rec)
            rec["kind"], rec["confidence"], rec["evidence"] = kind, conf, ev
            recs.append(rec)
            if len(recs) >= limit:
                return recs
    return recs


def fingerprint(root, recs):
    """目录指纹：文件数 + 路径 + 字节 + 全文内容指纹。"""
    h = hashlib.md5()
    h.update(str(len(recs)).encode())
    for r in sorted(recs, key=lambda x: x["rel"]):
        h.update(r["rel"].encode("utf-8", "ignore"))
        h.update(str(r.get("size", 0)).encode())
        h.update(str(r.get("content_fp", "")).encode("ascii", "ignore"))
    return h.hexdigest()[:12]


# ============================================================ 字段匹配
def load_template(path=None):
    """读模板字段表。没有就返回内置的一份，保证总能跑。"""
    import csv
    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    p = path or os.path.join(pkg_dir, "defaults", "data", "template_fields.csv")
    out = []
    try:
        with open(p, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                t = (row.get("target") or "").strip()
                if not t:
                    continue
                syn = [x.strip() for x in (row.get("synonyms") or "").split("|") if x.strip()]
                out.append({"target": t, "synonyms": syn,
                            "type": (row.get("type") or "text").strip()})
    except FileNotFoundError:
        out = [{"target": "杆塔号", "synonyms": ["塔号", "杆塔序号"], "type": "text"},
               {"target": "杆塔型号", "synonyms": ["塔型", "杆塔型式"], "type": "text"},
               {"target": "呼称高", "synonyms": ["呼高"], "type": "number"}]
    return out


def _extract_unit_hint(label: str) -> str:
    """在剥离括号前提取列头内显式标注的物理量单位（如 m / kg / t / mm / km / m³，ERR-3.2）。"""
    s = (label or "").replace("（", "(").replace("）", ")")
    m = re.search(r"\(([^()]{1,12})\)", s)
    if m:
        u = m.group(1).strip()
        if re.fullmatch(r"(?:t|kg|g|m|mm|cm|km|m3|m³|Ω·m|Ω\.m|°|%|基|套|串|根|处|次)", u, re.IGNORECASE):
            return u
    return ""


def _norm(s):
    """归一化：去括号内容、去单位、去空白和标点，全角转半角。

    「呼称高（m）」和「呼高(m)」要能对上，靠的就是这一步。
    """
    s = (s or "").replace("（", "(").replace("）", ")")
    s = re.sub(r"\(.*?\)", "", s)
    s = re.sub(r"[\s\-_·.,，、:：;；'\"“”]+", "", s)
    return s.lower()


def _score(col_label, cand):
    """一列名与一个候选词（字段名或同义词）的匹配度。"""
    a, b = _norm(col_label), _norm(cand)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a.startswith(b) or b.startswith(a):
        return 0.9 if min(len(a), len(b)) >= 3 else 0.7
    if b in a or a in b:
        return 0.8 if min(len(a), len(b)) >= 3 else 0.5
    import difflib
    r = difflib.SequenceMatcher(None, a, b).ratio()
    return round(r * 0.75, 2) if r >= 0.75 else 0.0


def match_fields(columns, template):
    """把探查到的列与目标字段配对，一对一，宁缺勿错。

    先给所有（列, 字段）打分，再按分数从高到低分配，
    这样不会出现「杆塔号」和「杆塔型号」抢同一列的情况。
    """
    pairs = []
    for ci, col in enumerate(columns):
        label = col.get("label") or ""
        if not label or label.startswith("第"):
            continue
        for t in template:
            best = _score(label, t["target"])
            method = "同名" if best >= 0.99 else "同义词"
            for syn in t["synonyms"]:
                s = _score(label, syn)
                if s > best:
                    best, method = s, "同义词"
            if best >= 0.75:
                pairs.append((best, ci, t["target"], method))

    pairs.sort(key=lambda x: -x[0])
    used_col, used_tgt, out = set(), set(), []
    for sc, ci, tgt, method in pairs:
        if ci in used_col or tgt in used_tgt:
            continue
        used_col.add(ci)
        used_tgt.add(tgt)
        hdr_lbl = columns[ci].get("label", "")
        out.append({"target": tgt, "column": columns[ci]["key"],
                    "header": hdr_lbl,
                    "unit_hint": _extract_unit_hint(hdr_lbl),
                    "score": round(sc, 2), "method": method})

    out.sort(key=lambda x: x["score"], reverse=True)

    missing = [t["target"] for t in template if t["target"] not in used_tgt]
    return out, missing


# ============================================================ 完整探查
# 派生字段：图纸上没有这一列，但能从别的列算出来。
# 这是领域知识，放在代码里，而不是让模型去猜。
DERIVED = {
    "线路段": {"from": "杆塔号", "transform": "segment",
               "note": "由杆塔号前缀切段，如 NA1 → A 段"},
    "转向前缀": {"from": "线路转角", "transform": "angle_dir",
                 "note": "从「左:9°7′」里取出左右方向"},
    "是否高低腿": {"from": "接腿高度A", "transform": "uneven_legs",
                   "note": "四条腿接腿高度不一致即为高低腿"},
}


CAD_EXTS = (".dxf", ".dwg")
SCAN_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".tif", ".tiff")


def _get_cad_integration_flags() -> tuple[bool, bool]:
    """读取 `rules.aux_20261208.yaml` `integrations` 开关，返回 `(cad_dxf_enabled, dwg_oda_enabled)`。"""
    try:
        from .aux_rules import load_aux_rules
        integ = (load_aux_rules() or {}).get("integrations") or {}
        if not isinstance(integ, dict):
            return True, True
        cad_cfg = integ.get("cad") if isinstance(integ.get("cad"), dict) else {}
        cad_enabled = bool(integ.get("enable_cad_dxf", True)) and bool(cad_cfg.get("enabled", True))
        dwg_enabled = cad_enabled and bool(cad_cfg.get("allow_dwg_via_local_oda", True))
        return cad_enabled, dwg_enabled
    except Exception:  # noqa: BLE001
        return True, True


def _file_sha256_short(path: str) -> str:
    h = hashlib.sha256()
    try:
        st = os.stat(path)
        h.update(f"{st.st_size}:{st.st_mtime_ns}:".encode("ascii"))
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()[:24]
    except OSError:
        return ""


def _infer_cad_role(name: str, rel: str = "", titleblock: dict | None = None) -> str:
    tb = titleblock or {}
    comb = f"{rel}/{name} {tb.get('drawing_title', '')} {tb.get('volume_no', '')} {tb.get('foundation_model', '')}"
    if "杆塔明细表" in comb and ("电气" in comb or "塔位" in comb):
        return "elec_tower"
    if any(k in comb for k in ("设备材料清册", "材料清册", "材料汇总", "材料表")):
        return "materials"
    if any(k in comb for k in ("基础施工图", "基础结构图", "基础详图")) or tb.get("foundation_model"):
        return "fdn_details"
    if any(k in comb for k in ("杆塔明细", "配置明细")):
        return "struct_tower"
    if any(k in comb for k in ("接地", "防雷")):
        return "grounding"
    if any(k in comb for k in ("交叉跨越", "敏感因素")):
        return "crossing"
    if any(k in comb for k in ("杆塔型式一览图", "杆塔一览图")):
        return "tower_overview"
    return "cad_drawing"


def probe_cad_file(path: str) -> dict:
    """安全探查单个 `.dxf`/`.dwg` CAD 载体（绝不误送 PyMuPDF）。"""
    ext = os.path.splitext(str(path or ""))[1].lower()
    is_dxf = ext == ".dxf"
    rec = {
        "path": path,
        "name": os.path.basename(path),
        "format": ext.lstrip("."),
        "size": os.path.getsize(path) if os.path.exists(path) else 0,
        "carrier": "N1_CAD_DXF" if is_dxf else "N1_CAD_DWG",
        "priority": 90 if is_dxf else 85,
        "kind": "drawing",
        "confidence": 0.96 if is_dxf else 0.88,
        "pages": 1,
        "tables": 0,
        "dimensions": 0,
        "titleblock": {},
        "cad_role": "cad_drawing",
        "content_fp": _file_sha256_short(path),
        "evidence": [],
        "error": None,
    }
    if is_dxf:
        from .extractors.cad_dxf import probe_dxf
        info = probe_dxf(path)
        rec["tables"] = int(info.get("tables") or 0)
        rec["dimensions"] = int(info.get("dimensions") or 0)
        rec["titleblock"] = info.get("titleblock") or {}
        rec["kind"] = info.get("kind") or "drawing"
        rec["error"] = info.get("error")
        ev = ["原生 CAD DXF 矢量载体（N1_CAD_DXF）"]
        if rec["tables"]:
            ev.append(f"检出 {rec['tables']} 张矢量表格")
        if rec["titleblock"]:
            ev.append("已读取图签 ATTRIB 属性")
        rec["evidence"] = ev
    else:
        from .extractors.cad_oda import detect_local_oda_converter
        oda = detect_local_oda_converter()
        rec["oda_available"] = bool(oda.get("available"))
        rec["kind"] = "table" if name_score(rec["name"], "table") >= 0.5 else "drawing"
        rec["evidence"] = [
            "原生 CAD DWG 矢量载体（N1_CAD_DWG，本机 ODA 已就绪）"
            if rec["oda_available"]
            else "原生 CAD DWG 矢量载体（N1_CAD_DWG，本机未装 ODA，建议安装免费 ODA 或另存 DXF/PDF）"
        ]
    rec["cad_role"] = _infer_cad_role(rec["name"], titleblock=rec.get("titleblock"))
    return rec


def probe_scan_image(path: str) -> dict:
    """安全探查独立扫描图像文件（.png/.jpg/.tif），归类为 T0 扫描载体。"""
    ext = os.path.splitext(str(path or ""))[1].lower()
    img_size = None
    try:
        from PIL import Image
        with Image.open(path) as im:
            img_size = [int(im.width), int(im.height)]
    except Exception:  # noqa: BLE001
        pass
    return {
        "path": path,
        "name": os.path.basename(path),
        "format": ext.lstrip("."),
        "size": os.path.getsize(path) if os.path.exists(path) else 0,
        "carrier": "T0",
        "priority": 40,
        "kind": "scan",
        "confidence": 0.9,
        "pages": 1,
        "scan_pages": 1,
        "scan_page_indices": [0],
        "page_size": img_size,
        "content_fp": _file_sha256_short(path),
        "evidence": ["独立扫描图像文件（T0 整页/表格 OCR）"],
        "error": None,
    }


def build(root, template_path=None, progress=None, exclude_dirs=None):
    """完整探查：扫描 → 分类 → 探表格 → 匹配字段 → 给出配置草稿。

    exclude_dirs 用来排除自己的输出目录，避免把脱敏副本当成新图纸。
    """
    tpl = load_template(template_path)
    exclude_dirs = exclude_dirs or []
    ex_abs = {os.path.abspath(d) for d in exclude_dirs}

    recs = []
    native_files = []
    cad_files = []
    image_files = []
    seen_copy = {}
    seen_native_fp = set()
    seen_cad_fp = set()
    seen_img_fp = set()
    dup = 0
    pdf_paths = []
    native_paths = []
    cad_paths = []
    image_paths = []
    cad_enabled, dwg_enabled = _get_cad_integration_flags()
    allowed_cad_exts: tuple[str, ...] = (
        (".dxf", ".dwg") if dwg_enabled else ((".dxf",) if cad_enabled else ())
    )
    for dp, dns, fns in os.walk(root):
        # 自己生成的输出目录不参与探查，否则会把脱敏副本当成新图纸
        dns[:] = [d for d in dns
                  if not d.startswith(".")
                  and os.path.abspath(os.path.join(dp, d)) not in ex_abs]
        for fn in sorted(fns):
            low_fn = fn.lower()
            if fn.startswith("~$") or fn.startswith("."):
                continue
            p = os.path.join(dp, fn)
            if low_fn.endswith(".pdf"):
                pdf_paths.append((dp, fn, p))
            elif low_fn.endswith((".xlsx", ".xlsm", ".xls", ".docx")) and "提资单" not in fn:
                native_paths.append((dp, fn, p))
            elif allowed_cad_exts and low_fn.endswith(allowed_cad_exts) and "提资单" not in fn:
                cad_paths.append((dp, fn, p))
            elif low_fn.endswith(SCAN_IMAGE_EXTS) and "提资单" not in fn:
                image_paths.append((dp, fn, p))

    # PyMuPDF C 层共享 GIL，单线程顺序预探查避免线程争用并保持确定性排序
    probed_list = [probe_pdf(it[2]) for it in pdf_paths]

    for (dp, fn, p), rec in zip(pdf_paths, probed_list):
        rec["rel"] = os.path.relpath(p, root)
        rec["dir"] = os.path.relpath(dp, root) if dp != root else ""
        st_name, st_rank = _detect_design_stage(rec["rel"])
        rec["design_stage"] = st_name
        rec["stage_rank"] = st_rank

        # ERR-1.6：仅当全文 SHA256 内容指纹一致时才判定为副本去重，绝不误删同名同页不同内容的子工程图纸
        cfp = rec.get("content_fp") or feat_cache.file_fingerprint(p)
        prev = seen_copy.get(cfp)
        if prev is not None:
            dup += 1
            if len(rec["rel"]) >= len(prev["rel"]):
                continue
            recs.remove(next(r for r in recs if r is prev))
        seen_copy[cfp] = rec

        kind, conf, ev = classify(rec)
        rec["kind"], rec["confidence"], rec["evidence"] = kind, conf, ev
        recs.append(rec)
        if progress:
            progress(len(recs), rec)

    # 提升 5：识别目录下原生电子载体（.xlsx / .xls / .docx），赋予 N0_NATIVE 最高优先级元数据
    if native_paths:
        from .extractors.native_office import probe_native_office
        for dp, fn, p in native_paths:
            nrec = probe_native_office(p)
            nrec["rel"] = os.path.relpath(p, root).replace("\\", "/")
            nrec["dir"] = os.path.relpath(dp, root) if dp != root else ""
            nfp = nrec.get("content_fp") or ""
            if nfp and nfp in seen_native_fp:
                continue
            if nfp:
                seen_native_fp.add(nfp)
            native_files.append(nrec)

    # Tier 0 CAD 矢量图纸发现（.dxf / .dwg）
    if cad_paths:
        for dp, fn, p in cad_paths:
            crec = probe_cad_file(p)
            crec["rel"] = os.path.relpath(p, root).replace("\\", "/")
            crec["dir"] = os.path.relpath(dp, root) if dp != root else ""
            st_name, st_rank = _detect_design_stage(crec["rel"])
            crec["design_stage"] = st_name or str((crec.get("titleblock") or {}).get("stage") or "")
            crec["stage_rank"] = st_rank
            crec["cad_role"] = _infer_cad_role(fn, crec["rel"], crec.get("titleblock"))
            cfp = crec.get("content_fp") or ""
            if cfp and cfp in seen_cad_fp:
                dup += 1
                continue
            if cfp:
                seen_cad_fp.add(cfp)
            cad_files.append(crec)

    # 独立扫描图像文件发现（.png / .jpg / .tif）
    if image_paths:
        for dp, fn, p in image_paths:
            irec = probe_scan_image(p)
            irec["rel"] = os.path.relpath(p, root).replace("\\", "/")
            irec["dir"] = os.path.relpath(dp, root) if dp != root else ""
            st_name, st_rank = _detect_design_stage(irec["rel"])
            irec["design_stage"] = st_name
            irec["stage_rank"] = st_rank
            ifp = irec.get("content_fp") or ""
            if ifp and ifp in seen_img_fp:
                dup += 1
                continue
            if ifp:
                seen_img_fp.add(ifp)
            image_files.append(irec)

    # 多阶段版本混放检测（初设/施工图/变更/竣工同名卷册并存告警，ERR-1.1）
    by_vol_stem = {}
    for rec in recs:
        vstem = _volume_stem_for_conflict(rec.get("name") or "")
        if len(vstem) >= 3:
            by_vol_stem.setdefault(vstem, []).append(rec)
    version_conflicts = []
    for vstem, group in by_vol_stem.items():
        stages = {r.get("design_stage") for r in group if r.get("design_stage")}
        if len(stages) >= 2:
            version_conflicts.append({
                "volume_stem": vstem,
                "stages": sorted(stages),
                "files": [r["rel"] for r in group],
            })

    # 表格类才探查结构
    cands = []
    for rec in recs:
        if rec["kind"] != "table":
            continue
        pr = probe_table(rec["path"])
        matches, missing = ([], []) if not pr["ok"] else match_fields(pr["columns"], tpl)
        rec["probe"] = {k: pr.get(k) for k in
                        ("ok", "columns", "row_pattern", "body_top",
                         "rows_per_page", "sample", "header_rows",
                         "header_page", "note")}
        rec["matches"], rec["missing"] = matches, missing
        rec["match_score"] = len(matches)
        if pr["ok"]:
            cands.append(rec)

    # 保留已有 PDF 主表优先级。仅在缺少有效主表时尝试本地新载体。
    if not any(any(m["target"] == "杆塔号" for m in r["matches"]) for r in cands):
        from .structured_source import read_table
        for record in cad_files + image_files:
            try:
                candidate = read_table(record["path"], template=tpl)
            except Exception as exc:
                record.setdefault("evidence", []).append(f"主表候选不可用：{str(exc)[:140]}")
                continue
            cands.append({**record, **candidate})

    # 主数据源：必须优先命中「杆塔号/杆塔型号」主键列、优先更高设计阶段（施工图>初设）与结构册明细表（ERR-1.1, 1.3）
    def _primary_rank(r):
        mt = {m["target"] for m in (r.get("matches") or [])}
        has_tid = 1 if "杆塔号" in mt else 0
        has_ttype = 1 if "杆塔型号" in mt else 0
        clean_font = 1 if (r.get("garbled_ratio") or 0.0) < 0.1 else 0
        is_struct_tower = 1 if ("结构" in (r.get("rel") or "") and "杆塔明细表" in (r.get("name") or "")) else 0
        return (has_tid, has_ttype, clean_font, r.get("stage_rank", 25), is_struct_tower, r.get("match_score", 0))

    primary = max(cands, key=_primary_rank, default=None)

    counts = Counter(r["kind"] for r in recs)
    native_entries = [{k: nr.get(k) for k in
                       ("rel", "path", "name", "format", "carrier", "priority", "kind",
                        "confidence", "evidence", "tables", "pages", "native_role", "headers")}
                      for nr in native_files]
    cad_entries = [{k: cr.get(k) for k in
                    ("rel", "path", "name", "format", "carrier", "priority", "kind",
                     "confidence", "evidence", "tables", "dimensions", "pages", "cad_role",
                     "titleblock", "design_stage", "stage_rank", "oda_available", "error")
                    if k in cr}
                   for cr in cad_files]
    image_entries = [{k: ir.get(k) for k in
                      ("rel", "path", "name", "format", "carrier", "priority", "kind",
                       "confidence", "evidence", "pages", "scan_pages", "scan_page_indices",
                       "page_size", "design_stage", "stage_rank")}
                     for ir in image_files]
    pdf_entries = [{k: r.get(k) for k in
                    ("rel", "path", "name", "kind", "confidence", "evidence", "pages",
                     "scan_pages", "scan_page_indices", "garbled_ratio", "design_stage", "stage_rank",
                     "words_pg", "table_score", "table_ratio", "cols", "match_score")}
                   for r in recs]
    for ne in native_entries:
        counts[ne.get("kind") or "table"] += 1
    for ce in cad_entries:
        counts[ce.get("kind") or "drawing"] += 1
    for ie in image_entries:
        counts[ie.get("kind") or "scan"] += 1
    all_files = native_entries + cad_entries + pdf_entries + image_entries
    return {
        "root": os.path.abspath(root),
        "fingerprint": fingerprint(root, recs),
        "scanned": len(all_files),
        "duplicates": dup,
        "version_conflicts": version_conflicts,
        "counts": dict(counts),
        "files": all_files,
        "native_files": native_entries,
        "cad_files": cad_entries,
        "image_files": image_entries,
        "candidates": [{"rel": r["rel"], "name": r["name"],
                        "probe": r["probe"], "matches": r["matches"],
                        "missing": r["missing"], "match_score": r["match_score"]}
                       for r in cands],
        "primary": primary["rel"] if primary else None,
        "primary_fields": [m["target"] for m in primary["matches"]] if primary else [],
        "template": [t["target"] for t in tpl],
    }


def to_configs(profile):
    """把探查结果转成三份配置（sources / layout / mapping）。

    生成的键名是 c1..cN，与探查时的列一一对应；
    下游的 parse_table 只认这些 key，所以不需要再翻译一次。
    """
    prim = next((c for c in profile["candidates"] if c["rel"] == profile["primary"]), None)
    if not prim:
        raise ValueError("没有可用的主数据源")

    src_id = "primary"
    sources = []
    for i, c in enumerate(profile["candidates"]):
        sources.append({
            "id": src_id if c["rel"] == profile["primary"] else f"aux{i}",
            "name": c["name"],
            "path": c["rel"].replace("\\", "/"),
            "role": "主数据源" if c["rel"] == profile["primary"] else "参考/校验",
            "expect_carrier": "T2",
        })

    cols = prim["probe"]["columns"] or []
    layout = {
        "layout_id": "auto_" + (profile.get("fingerprint") or "0"),
        "source": src_id,
        "body_top": prim["probe"].get("body_top") or 0,
        "row_pattern": prim["probe"].get("row_pattern") or "^\\S+$",
        "row_key": prim["probe"].get("row_key") or (cols[0]["key"] if cols else "c1"),
        "row_tolerance": 3.5,
        "columns": [{"key": c["key"], "label": c.get("label", ""),
                     "x0": c["x0"], "x1": c["x1"]} for c in cols],
    }

    mapping_cols = []
    matched = {m["column"]: m for m in prim["matches"]}
    by_target = {m["target"]: m for m in prim["matches"]}

    for m in prim["matches"]:
        mapping_cols.append({"target": m["target"], "from": m["column"],
                             "note": f"自动匹配：{m['header']}（{m['method']}）"})

    # 派生字段：源列命中时补上
    for tgt, d in DERIVED.items():
        if tgt in by_target:
            continue
        if d["from"] in by_target:
            mapping_cols.append({
                "target": tgt, "from": by_target[d["from"]]["column"],
                "transform": d["transform"], "note": d["note"]})

    return {
        "sources": {"project": os.path.basename(profile["root"]) or "未命名工程",
                    "root": profile["root"].replace("\\", "/"),
                    "sources": sources},
        "layout": layout,
        "mapping": {"template": "自动识别", "layout": layout["layout_id"],
                    "columns": mapping_cols},
    }


def write_configs(profile, out_dir):
    """把生成的配置落到磁盘，返回写出的文件路径。"""
    import yaml
    os.makedirs(out_dir, exist_ok=True)
    cfg = to_configs(profile)

    paths = {}
    for name, data in (("sources.yaml", cfg["sources"]),
                       ("layout.auto.yaml", cfg["layout"]),
                       ("mapping.auto.yaml", cfg["mapping"])):
        p = os.path.join(out_dir, name)
        with open(p, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
        paths[name] = p

    import json
    pf = os.path.join(out_dir, "profile.json")
    with open(pf, "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=1)
    paths["profile.json"] = pf
    return paths


def detect_aux_sources(files, root=""):
    """从目录探查文件列表中自动识别多源辅助施工图分册角色。

    返回 dict：rho / grounding / crossing / materials / manual / survey / foundation / fdn_details
    优先选择施工图/施设阶段《岩土工程勘测/勘察报告》(.docx/.pdf)，并识别含「基础施工图/基础结构图」子目录批量归入 fdn_details。
    """
    aux = {}
    foundation_list = []
    fdn_detail_list = []
    root_table_list = []
    steel_pole_list = []
    survey_candidates = []
    cad_source_list = []
    scan_image_list = []
    seen_fdn_paths = set()
    seen_fdn_detail_paths = set()
    seen_survey_paths = set()
    seen_cad_paths = set()
    seen_scan_img_paths = set()

    _FDN_DIR_HINTS = ("基础施工图", "基础结构图", "基础详图")
    _FDN_DETAIL_EXCLUDE = ("明细表", "编制说明", "护壁", "保护帽", "爬梯", "排水沟", "挡土墙", "跟开表", "根开表", "拉线盘", "螺栓", "目录", "封面")

    def _first_text(path, max_p=3):
        try:
            doc = feat_cache.get_doc_features(path)
            return "\n".join((p.get("text") or "")[:1200] for p in doc["pages"][:max_p])
        except Exception:  # noqa: BLE001
            return ""

    def _stage_rank_of(f_or_rel, name=""):
        if isinstance(f_or_rel, dict) and f_or_rel.get("stage_rank") is not None:
            return int(f_or_rel["stage_rank"])
        rel_s = f_or_rel.get("rel") or f_or_rel.get("name") or "" if isinstance(f_or_rel, dict) else str(f_or_rel or "")
        return _detect_design_stage(f"{rel_s}/{name}")[1]

    def _is_survey_name(name: str, rel: str = "") -> bool:
        comb = f"{rel}/{name}"
        if "电阻率" in comb or "提资单" in name:
            return False
        return any(k in name for k in ("勘测", "勘察", "岩土")) or ("地质" in name and "报告" in name)

    def _add_survey_cand(item: dict, stage_rank: int):
        ap = os.path.abspath(item["path"])
        if ap in seen_survey_paths:
            return
        seen_survey_paths.add(ap)
        nm = str(item.get("name") or "")
        low_nm = nm.lower()
        is_exact_report = 1 if ("岩土" in nm or "勘测报告" in nm or "勘察报告" in nm) else 0
        is_docx = 1 if low_nm.endswith(".docx") else 0
        survey_candidates.append(((stage_rank, is_exact_report, is_docx), item))

    def _is_cover_or_toc_pdf(path: str, pages_hint: int = 0) -> bool:
        """P2-2：轻量预检过滤 1 页封面/图纸文件目录 PDF（如《第二卷 基础施工图.pdf》），防误入 fdn_details。"""
        if not str(path or "").lower().endswith(".pdf"):
            return False
        if pages_hint and int(pages_hint) > 2:
            return False
        if not path or not os.path.isfile(path):
            return False
        try:
            with pymupdf.open(path) as doc:
                if len(doc) != 1:
                    return False
                txt = str(doc[0].get_text("text") or "")
            compact = re.sub(r"\s+", "", txt)
            if not compact:
                return False
            has_mat_signal = any(k in compact for k in ("混凝土", "钢筋", "HRB400", "HPB300", "材料汇总", "单腿", "工程量"))
            if has_mat_signal:
                return False
            if any(k in compact for k in ("图纸文件目录", "图纸目录", "卷册目录", "文件目录", "目录表", "封面")):
                return True
            bn = os.path.basename(path)
            if re.match(r"^第[一二三四五六七八九十\d]+[卷册]", bn) and not re.search(
                r"(?:WK|WZ|GZZ?|TW|LH?|DB|BF|TJ)\d{3,4}", compact, re.IGNORECASE
            ):
                return True
        except Exception:  # noqa: BLE001
            return False
        return False

    def _add_fdn(item: dict, *, is_detail: bool = False):
        if is_detail and _is_cover_or_toc_pdf(item.get("path") or "", int(item.get("pages") or 0)):
            return
        ap = os.path.abspath(item["path"])
        if ap not in seen_fdn_paths:
            seen_fdn_paths.add(ap)
            foundation_list.append(item)
        if is_detail and ap not in seen_fdn_detail_paths:
            seen_fdn_detail_paths.add(ap)
            fdn_detail_list.append(item)

    def _in_fdn_detail_dir(rel: str) -> bool:
        parent = os.path.dirname(str(rel or "").replace("\\", "/"))
        return any(h in parent for h in _FDN_DIR_HINTS)

    cad_enabled, dwg_enabled = _get_cad_integration_flags()
    allowed_cad_exts: tuple[str, ...] = (
        (".dxf", ".dwg") if dwg_enabled else ((".dxf",) if cad_enabled else ())
    )

    # 按设计阶段优先级排序（竣工 > 变更 > 施工图/施设 > 初设 > 可研），防止初设旧卷抢占同名辅助源槽位（ERR-1.1）
    sorted_files = sorted(
        files or [],
        key=lambda x: -_stage_rank_of(x),
    )
    for f in sorted_files:
        name = str(f.get("name") or "")
        rel = str(f.get("rel") or "").replace("\\", "/")
        path = f.get("path") or (os.path.join(root, rel) if root and rel else "")
        if not path or not os.path.isfile(path):
            continue
        item = {"name": name, "rel": rel, "path": path, "pages": f.get("pages") or 0}
        if f.get("format"):
            item["format"] = f.get("format")
        if f.get("carrier"):
            item["carrier"] = f.get("carrier")
        if f.get("titleblock"):
            item["titleblock"] = f.get("titleblock")
        low = name.lower()
        st_rank = _stage_rank_of(f)

        # 独立记录 CAD (.dxf/.dwg) 与独立扫描图 (.png/.jpg/.tif)，受 integrations.cad 开关控制，绝不干扰 PDF/Office 主槽位
        if low.endswith(CAD_EXTS):
            if not (allowed_cad_exts and low.endswith(allowed_cad_exts)):
                continue
            ap_c = os.path.abspath(path)
            if ap_c not in seen_cad_paths:
                seen_cad_paths.add(ap_c)
                c_item = dict(item)
                c_item["cad_role"] = f.get("cad_role") or _infer_cad_role(name, rel, f.get("titleblock"))
                cad_source_list.append(c_item)
            if _in_fdn_detail_dir(rel) and not any(ex in name for ex in _FDN_DETAIL_EXCLUDE):
                _add_fdn(item, is_detail=True)
            continue
        if low.endswith(SCAN_IMAGE_EXTS):
            ap_i = os.path.abspath(path)
            if ap_i not in seen_scan_img_paths:
                seen_scan_img_paths.add(ap_i)
                scan_image_list.append(item)
            continue

        if "杆塔明细表" in name and ("电气" in name or "塔位" in name) and "elec_tower" not in aux:
            aux["elec_tower"] = item
        elif ("杆塔型式一览图" in name or "杆塔一览图" in name) and "tower_overview" not in aux:
            aux["tower_overview"] = item
        elif (
            ("组装图" in name and any(k in name for k in ("绝缘子", "金具", "串")))
            or ("绝缘子串" in name and "图" in name)
        ) and "string_assembly" not in aux:
            aux["string_assembly"] = item
        elif ("停电" in name and "转供" in name) and "outage" not in aux:
            aux["outage"] = item
        elif "钢管杆结构图" in name:
            steel_pole_list.append(item)
        elif "电阻率" in name and "rho" not in aux:
            aux["rho"] = item
        elif ("接地" in name or "防雷" in name) and "grounding" not in aux:
            aux["grounding"] = item
        elif ("敏感因素" in name or "交叉跨越" in name) and "crossing" not in aux:
            aux["crossing"] = item
        elif ("设备材料清册" in name or "材料清册" in name or "材料汇总" in name) and "materials" not in aux:
            aux["materials"] = item
        elif _is_survey_name(name, rel):
            _add_survey_cand(item, st_rank)
        elif ("配置明细表" in name and "说明" in name) and "struct_note" not in aux:
            aux["struct_note"] = item
        elif ("跟开表" in name or "根开表" in name) and "明细表" not in name:
            _add_fdn(item, is_detail=False)
            root_table_list.append(item)
        elif low.endswith(".pdf") and _in_fdn_detail_dir(rel) and not any(ex in name for ex in _FDN_DETAIL_EXCLUDE):
            _add_fdn(item, is_detail=True)
        elif (("基础" in name or "础结构图" in name) and ("图" in name or "详图" in name)) and "明细表" not in name:
            is_det = ("结构图" in name or "详图" in name or "施工图" in name) and not any(ex in name for ex in _FDN_DETAIL_EXCLUDE)
            _add_fdn(item, is_detail=is_det)
        elif ("说明书" in name or "总说明" in name or "pilot_text" in low) and "manual" not in aux:
            aux["manual"] = item

    # 二次文本特征兜底（不依赖文件名，仅对 PDF 执行，避免误送原生 Office/CAD/图像至 PyMuPDF）
    for f in sorted_files:
        if f.get("carrier") in ("N0_NATIVE", "N1_CAD_DXF", "N1_CAD_DWG"):
            continue
        if not str(f.get("name") or f.get("path") or "").lower().endswith(".pdf"):
            continue
        rel = str(f.get("rel") or "").replace("\\", "/")
        path = f.get("path") or (os.path.join(root, rel) if root and rel else "")
        if not path or not os.path.isfile(path):
            continue
        item = {"name": f.get("name") or "", "rel": rel, "path": path, "pages": f.get("pages") or 0}
        if all(k in aux for k in ("rho", "grounding", "crossing", "materials", "manual", "string_assembly")) and survey_candidates:
            break
        head = _first_text(path, max_p=3)
        if not head:
            continue
        if "string_assembly" not in aux and ("绝缘子串" in head and "组装图" in head):
            aux["string_assembly"] = item
        if "rho" not in aux and ("土壤电阻率" in head and ("推荐" in head or "Ω" in head)):
            aux["rho"] = item
        if "grounding" not in aux and ("防雷接地" in head or "接地装置" in head) and re.search(r"[12][DS]-[ZN]\d{2}", head):
            aux["grounding"] = item
        if "crossing" not in aux and "重要交叉跨越" in head:
            aux["crossing"] = item
        if "materials" not in aux and ("设备材料清册" in head or "线路设备材料" in head):
            aux["materials"] = item
        if "manual" not in aux and ("施工图设计说明书" in head or "设计总说明" in head):
            aux["manual"] = item
        if any(k in head for k in ("岩土工程勘察报告", "岩土工程勘测报告", "土质分层")):
            _add_survey_cand(item, _stage_rank_of(f))

    if root and os.path.isdir(root):
        native_sources = {}
        from .extractors.native_office import probe_native_office
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if not d.startswith(".")]
            rel_dp = os.path.relpath(dp, root).replace("\\", "/") if dp != root else ""
            in_fdn_dir = any(h in rel_dp for h in _FDN_DIR_HINTS)
            for fn in sorted(fns):
                if fn.startswith("~$") or "提资单" in fn:
                    continue
                low_fn = fn.lower()
                p = os.path.join(dp, fn)
                rel = os.path.relpath(p, root).replace("\\", "/")
                if low_fn.endswith(".pdf") and in_fdn_dir and not any(ex in fn for ex in _FDN_DETAIL_EXCLUDE):
                    _add_fdn({"name": fn, "rel": rel, "path": p, "pages": 0}, is_detail=True)
                elif low_fn.endswith(".pdf") and "string_assembly" not in aux and (
                    ("组装图" in fn and any(k in fn for k in ("绝缘子", "金具", "串")))
                    or ("绝缘子串" in fn and "图" in fn)
                ):
                    aux["string_assembly"] = {"name": fn, "rel": rel, "path": p, "pages": 0}
                elif low_fn.endswith((".xlsx", ".xlsm", ".xls", ".docx")):
                    nrec = probe_native_office(p)
                    nrole = nrec.get("native_role") or "native_other"
                    item_n = {
                        "name": fn, "rel": rel, "path": p,
                        "pages": nrec.get("pages") or 0,
                        "format": nrec.get("format"),
                        "carrier": "N0_NATIVE",
                        "priority": 100,
                    }
                    if nrole != "native_other" and nrole not in native_sources:
                        native_sources[nrole] = item_n
                    if low_fn.endswith(".docx") and _is_survey_name(fn, rel):
                        _add_survey_cand(item_n, _stage_rank_of(rel, fn))
                elif allowed_cad_exts and low_fn.endswith(allowed_cad_exts):
                    ap_c = os.path.abspath(p)
                    if ap_c not in seen_cad_paths:
                        seen_cad_paths.add(ap_c)
                        crec = probe_cad_file(p)
                        item_c = {
                            "name": fn, "rel": rel, "path": p, "pages": 1,
                            "format": crec["format"], "carrier": crec["carrier"],
                            "cad_role": _infer_cad_role(fn, rel, crec.get("titleblock")),
                            "titleblock": crec.get("titleblock") or {},
                        }
                        cad_source_list.append(item_c)
                        if in_fdn_dir and not any(ex in fn for ex in _FDN_DETAIL_EXCLUDE):
                            _add_fdn(item_c, is_detail=True)
                elif low_fn.endswith(SCAN_IMAGE_EXTS):
                    ap_i = os.path.abspath(p)
                    if ap_i not in seen_scan_img_paths:
                        seen_scan_img_paths.add(ap_i)
                        scan_image_list.append({
                            "name": fn, "rel": rel, "path": p, "pages": 1,
                            "format": os.path.splitext(low_fn)[1].lstrip("."),
                            "carrier": "T0",
                        })
        if native_sources:
            aux["native_sources"] = native_sources

    if survey_candidates:
        survey_candidates.sort(key=lambda pair: pair[0], reverse=True)
        aux["survey"] = survey_candidates[0][1]
        if len(survey_candidates) > 1:
            aux["survey_candidates"] = [it for _, it in survey_candidates]

    if foundation_list:
        aux["foundation"] = foundation_list
    if fdn_detail_list:
        aux["fdn_details"] = fdn_detail_list
    if root_table_list:
        aux["root_tables"] = root_table_list
    if steel_pole_list:
        aux["steel_poles"] = steel_pole_list
    if cad_source_list:
        aux["cad_sources"] = cad_source_list
    if scan_image_list:
        aux["scan_images"] = scan_image_list
    return aux
