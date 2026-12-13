"""九表专业复核。按轮次生成可追踪的只读建议，绝不直接修改工程。"""
from collections import Counter, defaultdict
from pathlib import Path
import re

from ..mcp.engineering import norm, number
from ..store import SHEET_ORDER


def review_project(store, checks, files, bridge, *, blocks=(), comparisons=(), weights=()):
    sheets = {}
    calls = {}
    findings = []

    def rows(sheet):
        return (store.get_sheet(sheet) or {}).get("rows") or []

    def call(name, **args):
        if bridge is None:
            return {}
        rec = calls.setdefault(name, {"success":0, "errors":0, "results":{}})
        if rec["errors"] >= 2:
            rec["skipped"] = rec.get("skipped",0)+1
            return {}
        try:
            res = bridge.call_tool("mcp__powercosting_domain__"+name, args, offline_mode=True)
            if res.ok and isinstance(res.data,dict) and res.data.get("status"):
                rec["success"] += 1
                status = res.data["status"]
                rec["results"][status] = rec["results"].get(status,0)+1
                return res.data
        except Exception:
            pass
        rec["errors"] += 1
        return {}

    def issue(sheet, row, key, reason, code):
        out = row.get("out") or {}
        findings.append({"sheet":sheet,"row_id":row.get("row_id"),"project_id":row.get("project_id"),
                         "entity":out.get("杆塔号") or out.get("基础型号") or out.get("材料名称"),
                         "field":key,"reason":reason,"code":code})

    for name in SHEET_ORDER:
        sheets[name] = {"rows":len(rows(name))}
    documents, drawings = Counter(), []
    for f in files:
        name = Path(str(f.get("name") or f.get("rel") or "")).name
        typ = next((k for k in ("编制说明","基础结构","基础施工","材料清册","配置明细","勘测","设计说明","一览图")
                    if k in name),"其他")
        documents[typ] += 1
        m = re.search(r"(?i)^(.+?)[-_ ](?:REV|版次|修订)[-_ ]?([A-Z0-9]+)(?:[._ -]|$)", name)
        title = f.get("titleblock") or {}
        drawings.append({"project":f.get("project_id") or title.get("project_name"),
                         "number":f.get("drawing_no") or title.get("drawing_no") or (m[1] if m else ""),
                         "revision":f.get("revision") or title.get("revision") or (m[2] if m else "")})
    revision = call("drawing_revision_check",drawings=drawings) if drawings else {}
    sheets["基本信息"].update(documents=dict(documents), revision_conflicts=revision.get("conflicts",[]),
                                missing_revision=revision.get("missing"))
    for row in rows("基本信息"):
        for key,p in (row.get("prov") or {}).items():
            if p.get("status")=="conflict":
                issue("基本信息",row,key,"回看原文及计量单位","CHK-02" if "亘长" in key else "")

    tower_rows = rows("杆塔明细表")
    missing_weight = []
    for r in tower_rows:
        o = r["out"]
        drawing = ((r.get("prov") or {}).get("杆塔.全重(t)") or {}).get("drawing_review")
        if o.get("杆塔.全重(t)") not in (None,""):
            if drawing and drawing["status"] == "mismatch":
                issue("杆塔明细表",r,"杆塔.全重(t)",drawing["reason"],"CHK-04" if re.search(
                    r"GF[JZ]|GJD",str(o.get("杆塔型号"))) else "CHK-03")
                findings[-1]["drawing_review"] = drawing
            continue
        tower = str(o.get("杆塔号") or "")
        missing_weight.append(tower)
        if drawing and not weights:
            issue("杆塔明细表",r,"杆塔.全重(t)",drawing["reason"],
                  "CHK-04" if re.search(r"GF[JZ]|GJD",str(o.get("杆塔型号"))) else "CHK-03")
            findings[-1]["drawing_review"] = drawing
            continue
        meta = r.get("meta") or {}
        target = {"project":r.get("project_id"),"model":o.get("杆塔型号"),
                  "height":r.get("call_height") or o.get("呼称高(m)") or meta.get("nominal_height_m"),
                  "legs":o.get("接腿组合") or meta.get("leg_config")}
        lookup = call("tower_weight_lookup",target=target,rows=list(weights)) if weights else {}
        issue("杆塔明细表",r,"杆塔.全重(t)",lookup.get("status","缺可核对的重量表"),"CHK-04" if
              "钢管杆" in str(o.get("杆塔类型") or o.get("杆塔.类型") or "") else "")
        if lookup.get("found"):
            findings[-1]["candidate"] = lookup["item"]
    sheets["杆塔明细表"]["missing_weight"] = missing_weight

    lib = store.get_sheet("基础库") or {}
    summary = (lib.get("meta") or {}).get("detail_parse") or {}
    specs = [{"model":e.get("model"),"source":e.get("file"),"project":e.get("project_id")}
             for e in summary.get("grid_events",[]) if e.get("status")=="ocr_pending"]
    missing, borrowed = [], []
    for r in rows("基础库"):
        o = r["out"]
        model = norm(o.get("基础型号"))
        # 旧图集未标单项工程的图纸只能作为本批次检索提示，不能成为某单项工程精确匹配。
        project = r.get("project_id")
        scoped = [item for item in specs if item["project"] and item["project"] == project]
        if scoped:
            match = call("foundation_variant_lookup",target={"project":project,"model":model},rows=scoped)
        else:
            unscoped = [dict(item,project="未分配图集") for item in specs if not item["project"]]
            match = call("foundation_variant_lookup",target={"project":"未分配图集","model":model},rows=unscoped)
        concrete = (r.get("prov") or {}).get("基础.砼量(m³)") or {}
        trace = re.search(r"基础详图\[([^\]]+)\]",str(concrete.get("formula_trace") or ""))
        source = norm(trace[1]) if trace else ""
        if any(o.get(k) in (None,"") for k in ("基础.砼量(m³)","基础钢筋量（kg）.HRB400","基础钢筋量（kg）.HPB300")):
            missing.append(model)
            issue("基础库",r,"基础型号","缺材料分项，按完整型号补图","CHK-08")
        elif source and source.split("(")[0] != model.split("(")[0]:
            borrowed.append(model)
            issue("基础库",r,"基础型号",f"引用图 {source} 与目标型号不同，核对图签及埋深，禁止直接替代","CHK-07")
        elif model in summary.get("base_reference_models",[]) or match.get("status")=="base_only":
            borrowed.append(model)
            issue("基础库",r,"基础型号","核对母图适用性与变体调整表","CHK-07")
    sheets["基础库"].update(missing_models=missing, base_reference_models=borrowed)
    totals = ("基础总砼量(参考m³)", "基础总钢筋(参考kg)")
    detail = rows("基础明细表")
    complete = 0
    for row in detail:
        miss = set()
        for col in totals:
            miss.update(((row.get("prov") or {}).get(col) or {}).get("missing_legs") or [])
        if not miss and all(row["out"].get(k) not in (None,"") for k in totals):
            complete += 1
        for leg in sorted(miss):
            issue("基础明细表",row,f"基础型号.{leg}腿","缺参，不能由全线差额反推","CHK-07")
    sheets["基础明细表"]["complete_reference"] = complete
    checks_by_code = {c.get("code"):c for c in checks}
    for col,code,u in zip(totals,("CHK-08","CHK-10"),("m³","kg")):
        c = checks_by_code.get(code) or {}
        if c.get("expect") is not None and detail:
            parts = [{"value":r["out"].get(col),"unit":u} for r in detail if r["out"].get(col) is not None]
            part_result = call("quantity_reconcile",parts=parts,required=len(detail),expected=c["expect"],
                               unit="t" if u=="kg" else "m³")
            sheets["基础明细表"][code] = part_result.get("status","unavailable")

    for name in ("结构设备材料表","电气设备材料表","光缆设备材料表"):
        grouped = defaultdict(list)
        for row in rows(name):
            o = row["out"]
            desc = {"section":o.get("线路段名称"),"name":o.get("材料名称"),"spec":o.get("规格型号") or o.get("规格"),"unit":o.get("单位"),
                    "basis":"净量" if "数量（不含损耗）" in o or "设计用量（不含损耗）" in o else "",
                    "project":row.get("project_id")}
            grouped[tuple(norm(x) for x in desc.values())].append((desc,row))
        dup = 0
        for group in grouped.values():
            if len(group)<2:
                continue
            res = call("material_spec_match",target=group[0][0],rows=[d for d,_ in group[1:]])
            if res.get("status") in ("candidate","conflict"):
                dup += 1
                for _,row in group:
                    issue(name,row,"材料名称","同规格同口径，核对分项归属，不自动合并","CHK-06")
        sheets[name]["repeat_groups"] = dup
    for row in rows("串型汇总表"):
        for key,qty in (("导线悬垂串","串数"),("导线耐张串","数量(组)"),("导线跳线串","串数"),("防振锤","数量（个）")):
            o = row["out"]
            if o.get(key+".型号") and number(o.get(key+"."+qty)) is None:
                issue("串型汇总表",row,key+"."+qty,"缺独立数量，禁止串组直接互换","CHK-13")
    for row in rows("勘测信息一览表"):
        o = row["out"]
        if not o.get("基础土质.土质类型") and o.get("杆塔号"):
            issue("勘测信息一览表",row,"基础土质.土质类型","核对同工程同段勘测报告","CHK-16")
    for row in rows("光缆设备材料表"):
        o = row["out"]
        label = norm(o.get("材料名称"))+" "+norm(o.get("规格型号"))
        if "OPGW" in label and "导引" not in label and o.get("单位") in ("km","m","千米","米"):
            issue("光缆设备材料表",row,"规格型号","核对地线位置、预留及引下是否重复计入","CHK-15")

    anchors = {}
    normalized = []
    for i in range(0,len(blocks),12):
        parsed = call("document_parse_structured",blocks=list(blocks[i:i+12]))
        normalized.extend(parsed.get("paragraphs",[]))
        normalized.extend(parsed.get("tables",[]))
    sheets["基本信息"]["parsed_blocks"] = len(normalized)
    for model in sorted(set(missing)):
        if normalized and model:
            anchors[model] = []
            for i in range(0,len(normalized),12):
                matches = call("drawing_evidence_search",query=model,blocks=normalized[i:i+12])
                anchors[model].extend(matches.get("hits",[]))
    comparisons_out = []
    for pair in comparisons:
        res = call("ocr_cross_verify",readings=pair)
        comparisons_out.append({"status":res.get("status","unavailable"),"readings":pair})
    return {"sheets":sheets,"calls":calls,"findings":findings,"anchors":anchors,
            "comparisons":comparisons_out,"destination":"reference_only"}

def run_review(ctx, store, checks, catalog, round_idx, bridge):
    import os
    from .local_readers import read_note, reread, select_cells
    root = getattr(getattr(ctx,"pipeline",None),"data_root",None)
    readers = {}
    inputs = {}
    enabled = os.getenv("TIZI_PRO_REVIEW","").lower() in ("1","true","on")
    for name in ("paddle","mineru"):
        if not enabled or not root or not bridge or round_idx != 0:
            readers[name] = {"status":"skipped", "reason":"未启用" if not enabled else
                             "复访轮次，请查首轮" if round_idx else "缺目录或工具"}
            continue
        ctx.emit("activity",category="check",stage="validate",target=name,title="本地证据复读",
                 status="running",summary="仅比对，不修改原始提资")
        try:
            if name=="paddle":
                cells = select_cells((store.get_sheet("基础库") or {}).get("rows",[]), root)
                inputs[name] = reread(cells,root) if cells else []
            else:
                inputs[name] = read_note(root,catalog)
            n = len(inputs[name])
            readers[name] = {"status":"done" if n else "empty","count":n}
            if name=="paddle":
                readers[name]["available"] = len(cells)
        except Exception as exc:
            readers[name] = {"status":"error","reason":type(exc).__name__}
        info = readers[name]
        ctx.emit("activity",category="check",stage="validate",target=name,title="本地证据复读",
                 status="done" if info["status"]=="done" else "blocked",
                 summary=f"{name} · 取得 {info.get('count',0)} 项 · {info.get('reason','仅作参考')}")
    result = review_project(store,checks,catalog.get("files") or [],bridge,
                            blocks=inputs.get("mineru",[]), comparisons=inputs.get("paddle",[]),
                            weights=catalog.get("tower_weights") or [])
    result["readers"] = readers
    counts = Counter(i["code"] for i in result["findings"] if i["code"])
    result["references"] = [{"code":code,"status":"reference","evidence_id":f"review:{round_idx}:{code}",
                            "review_hints":count,"note":"复核提示数量，可能重复，不能作为工程量或签认依据"}
                           for code,count in counts.items()]
    result["ocr_counts"] = dict(Counter(c["status"] for c in result["comparisons"]))
    uri = f"06_constraints/professional_round_{round_idx}.json"
    ctx.workspace.write_json(uri,result)
    for tool, rec in result["calls"].items():
        ctx.emit("activity",category="mcp",stage="validate",target=tool,title="九表专业复核",
                 server="powercosting-domain-mcp",phase="called",status="blocked" if rec["errors"] else "done",
                 summary=f"成功 {rec['success']} 次 · 失败 {rec['errors']} 次 · 仅供复核",result=rec)
    lib = result["sheets"]["基础库"]
    for name,sheet in result["sheets"].items():
        if not sheet["rows"]:
            continue
        hints = sum(i["sheet"] == name for i in result["findings"])
        ctx.emit("activity",category="check",stage="validate",target=name,title="专业复核范围",
                 status="done",summary=f"{name} · 输入 {sheet['rows']} 行 · 复核提示 {hints} 条，非签认结论")
    if result["sheets"]["基本信息"]["revision_conflicts"]:
        ctx.emit("finding",stage="validate",level="warn",sheet="基本信息",text="同一工程图号存在多个版次，请核实有效版本。")
    if lib["missing_models"]:
        ctx.emit("finding",stage="validate",level="warn",sheet="基础库",
                 text="基础材料分项不全，请核对详图 · "+"、".join(lib["missing_models"][:12]))
    if result["comparisons"]:
        stats = result["ocr_counts"]
        ctx.emit("finding",stage="validate",sheet="基础库",level="warn" if stats.get("conflict") else "info",
                 text=f"复读 {len(result['comparisons'])} 格 · 一致待核 {stats.get('agreement_pending',0)} · 分歧 {stats.get('conflict',0)} · 详见 {uri}")
    return result
