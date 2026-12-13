"""只读提资校核。只接受调用方提供的当前工程片段，不访问文件、网络或全局会话。"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
import re
import unicodedata


def norm(value):
    return unicodedata.normalize("NFKC", str(value if value is not None else "")).strip().upper()


def number(value):
    if isinstance(value, bool) or not re.fullmatch(r"[+-]?\d{1,15}(?:\.\d{1,10})?", str(value)):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def result(status, **details):
    return {"status": status, "found": status in ("candidate", "agreement_pending", "balanced_reference"),
            "provenance": {"source": "调用方提供的工程记录", "destination": "reference_only"}, **details}


def records(args, key):
    rows = args.get(key)
    if not isinstance(rows, list) or len(rows) > 2000 or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"{key} 需要 0 至 2000 条记录")
    return rows


def valid_box(row):
    box = row.get("bbox")
    return (isinstance(box, (list,tuple)) and len(box) == 4 and
            all(type(v) in (float,int) and math.isfinite(v) for v in box)
            and box[2] > box[0] and box[3] > box[1])


def cross_verify(args):
    reads = records(args, "readings")
    if len(reads) < 2 or any(not valid_box(r) or not all(norm(r.get(k)) for k in
        ("engine","model","field","document","unit","value")) or type(r.get("page")) is not int
        or r["page"] < 1 for r in reads):
        return result("insufficient")
    first = reads[0]
    x,y,X,Y = first["bbox"]
    for r in reads[1:]:
        a,b,A,B = r["bbox"]
        overlap = max(0,min(A,X)-max(x,a))*max(0,min(B,Y)-max(y,b))
        if (any(first[k] != r[k] for k in ("page","field","document"))
                or overlap < .5*max((X-x)*(Y-y),(A-a)*(B-b))):
            return result("unaligned")
    units = {unicodedata.normalize("NFKC", str(r["unit"])).strip() for r in reads}
    values = {number(r["value"]) if number(r["value"]) is not None else norm(r["value"]) for r in reads}
    if len(units) != 1 or len(values) != 1:
        return result("conflict")
    if not units <= {"m3","m2","kg","t","m","km","mm","基","个","串","组","型号","件","套","%"}:
        return result("insufficient")
    if first["field"] == "concrete_header":
        if units != {"m3"} or values != {"混凝土"}:
            return result("insufficient")
    elif units != {"型号"} and number(first["value"]) is None:
        return result("insufficient")
    models = {re.sub(r"[-_\s]", "", norm(r["model"])) for r in reads}
    if len(models) < 2 or models & {"","UNKNOWN","AUTO","未知"}:
        return result("same_model")
    return result("agreement_pending", models=sorted(models), raw=first["value"], unit=first["unit"])


def lookup(args, kind):
    target = args.get("target") or {}
    if kind=="tower" and isinstance(target,dict) and target.get("mode")=="drawing_grid":
        from ..extractors.tower_scan import parse_grid
        grids = records(args,"rows")
        candidates = parse_grid(grids[0]) if len(grids)==1 else []
        return result("candidate" if candidates else "insufficient",candidates=candidates)
    fields = {"tower":("model","height","legs"),"foundation":("model",),
              "material":("name","spec","unit","basis")}[kind]
    if not isinstance(target,dict) or not all(norm(target.get(k)) for k in ("project",*fields)):
        return result("insufficient")
    def key(row, field):
        if field == "height":
            return number(row.get(field))
        if field == "unit":
            return unicodedata.normalize("NFKC",str(row.get(field,""))).strip()
        return norm(row.get(field))
    if kind == "tower" and (number(target["height"]) or 0) <= 0:
        return result("insufficient")
    subset = [r for r in records(args, "rows") if r.get("project") == target["project"]]
    hits = [r for r in subset if all(key(target,k)==key(r,k) for k in fields)]
    if kind == "foundation" and not hits and "(" in norm(target["model"]):
        base = norm(target["model"]).split("(",1)[0]
        if any(norm(r.get("model")) == base and r.get("source") for r in subset):
            return result("base_only", base=base)
    if kind == "tower":
        hits = [r for r in hits if (number(r.get("weight_t")) or 0)>0 and norm(r.get("source"))]
    if kind == "foundation":
        hits = [r for r in hits if norm(r.get("source"))]
    if not hits:
        return result("missing")
    if len(hits) > 1:
        return result("conflict", count=len(hits))
    return result("candidate", item=hits[0])


UNITS = {"kg":("mass",1),"t":("mass",1000),"m":("length",1),"km":("length",1000),
         "m3":("volume",1),"m2":("area",1), **{s:(s,1) for s in ("串","组","基","个","套","件")}}


def quantity(args):
    items = records(args, "parts")
    unit = unicodedata.normalize("NFKC", str(args.get("unit",""))).strip()
    expected = number(args.get("expected"))
    required = args.get("required")
    if not items or type(required) is not int or len(items)!=required or expected is None:
        return result("incomplete", included=len(items))
    if unit not in UNITS:
        return result("unit_mismatch")
    total = Decimal(0)
    for part in items:
        u = unicodedata.normalize("NFKC", str(part.get("unit",""))).strip()
        if u not in UNITS or UNITS[u][0]!=UNITS[unit][0]:
            return result("unit_mismatch")
        value = number(part.get("value"))
        if value is None:
            return result("incomplete")
        total += value * UNITS[u][1] / UNITS[unit][1]
    return result("balanced_reference" if total==expected else "difference",
                  total=str(total), delta=str(total-expected), unit=unit, included=len(items))


def evidence(args):
    query = norm(args.get("query"))
    if not query:
        return result("insufficient", hits=[])
    pattern = re.compile(r"(?<![A-Z0-9])"+re.escape(query)+r"(?![A-Z0-9]|\s*\(\d)")
    hits = [b for b in records(args,"blocks") if pattern.search(norm(b.get("text")))]
    return result("candidate" if hits else "missing", hits=hits[:10], total=len(hits))


def parse_blocks(args):
    tables, paragraphs = [], []
    for block in records(args,"blocks"):
        text = str(block.get("text") or "")
        if not text.strip():
            continue
        rows = block.get("rows")
        if not rows:
            rows = [line.strip().removeprefix("|").removesuffix("|").split("|") if "|" in line else line.split("\t")
                    for line in text.splitlines() if line.strip() and not re.fullmatch(r"[\s|:-]+",line)]
        if not isinstance(rows,list) or not all(isinstance(row,list) for row in rows):
            raise ValueError("表格行格式错误")
        if len(rows)>1 and len(rows[0])>1 and all(len(row)==len(rows[0]) for row in rows):
            tables.append({**block,"rows":rows})
        else:
            paragraphs.append(block)
    return result("candidate" if tables or paragraphs else "missing", tables=tables, paragraphs=paragraphs)


def revisions(args):
    versions = {}
    unknown = 0
    for row in records(args,"drawings"):
        project, number_, rev = (norm(row.get(k)) for k in ("project","number","revision"))
        if not (project and number_ and rev):
            unknown += 1
            continue
        versions.setdefault((project,number_),set()).add(rev)
    conflicts = [{"project":key[0],"number":key[1],"versions":sorted(v)} for key,v in versions.items() if len(v)>1]
    return result("conflict" if conflicts else "insufficient" if unknown or not versions else "candidate",
                  conflicts=conflicts, missing=unknown)


TOOLS = {
    "drawing_evidence_search": (evidence,"按实体精确检索工程文本块，返回页码和原始证据", "query blocks"),
    "document_parse_structured": (parse_blocks,"整理由本地解析器提供的文本块、制表符表格或 Markdown 表格", "blocks"),
    "ocr_cross_verify": (cross_verify,"以 document/page/field/bbox/model/engine/value/unit 比对不同识别读数","readings"),
    "tower_weight_lookup": (lambda a:lookup(a,"tower"),"按 project/model/height/legs 查重，target.mode=drawing_grid 时解析单页塔型或钢管杆重量表","target rows"),
    "foundation_variant_lookup": (lambda a:lookup(a,"foundation"),"按 project/model 查同名详图，母型仅作提示","target rows"),
    "material_spec_match": (lambda a:lookup(a,"material"),"按 project/name/spec/unit/basis 精确核对清册材料","target rows"),
    "quantity_reconcile": (quantity,"按 required 项数对 parts 分项 value/unit 校核 expected，不补缺项","parts unit expected required"),
    "drawing_revision_check": (revisions,"按 project/number 检查图纸 revision 冲突，不自动选版","drawings"),
}


def definitions(annotations):
    for name, (_,description,fields) in TOOLS.items():
        props = {}
        for field in fields.split():
            if field in ("rows","blocks","parts","readings","drawings"):
                props[field] = {"type":"array","items":{"type":"object"},"maxItems":2000}
            else:
                props[field] = {"type":{"target":"object","expected":"number","required":"integer"}.get(field,"string")}
        yield {"name":name,"description":description,"annotations":dict(annotations),
               "inputSchema":{"type":"object","properties":props,"required":fields.split(),"additionalProperties":False}}
