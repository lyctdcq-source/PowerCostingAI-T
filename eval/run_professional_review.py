"""用 python -m eval.run_professional_review 回放已完成的提资会话。只写新输出目录。"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from eval.foundation_review import _write
from tizi.store import ProjectTiziStore
from tizi.harness.workspace import TiziWorkspace
from tizi.mcp import get_mcp_bridge
from tizi.skills.professional import run_review


def digest(store):
    data = json.dumps(store.to_dict(),sort_keys=True,ensure_ascii=False,default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("session","folder","out-dir","checks","store"):
        parser.add_argument("--"+name,type=Path,required=name!="store")
    args = parser.parse_args()
    def load(path):
        return json.loads(path.read_text(encoding="utf-8"))
    catalog = load(args.session/"01_catalog/catalog.json")
    checks = load(args.checks)
    if isinstance(checks,dict):
        checks = checks["checks"]
    store = ProjectTiziStore()
    store.load_dict(load(args.store or args.session/"08_store/workbook_v2.json"))
    before = digest(store)
    args.out_dir.mkdir(parents=True, exist_ok=False)
    ctx = SimpleNamespace(workspace=TiziWorkspace(args.out_dir),
                          pipeline=SimpleNamespace(data_root=args.folder),
                          emit=lambda event,**kw:print(kw.get("target",""),kw.get("summary") or kw.get("text",""),flush=True))
    result = run_review(ctx,store,checks,catalog,0,get_mcp_bridge())
    if before != digest(store):
        raise RuntimeError("复核改变了原始数据")
    pairs = result["comparisons"]
    _write(args.out_dir/"复读对照.csv",["文件","页","字段","原文","原上标","复读","复读置信度","结果","位置"],
           ((a["document"],a["page"],a["field"],a["raw"],a.get("exponent_reads"),b["raw"],
             b["score"],r["status"],a["bbox"]) for r in pairs for a,b in [r["readings"]]))
    keys = ["sheet","project_id","row_id","entity","field","reason","code"]
    _write(args.out_dir/"九表复核.csv",["工作表","工程","行号","实体","字段","提示","校验项"],
           ([item.get(k) for k in keys] for item in result["findings"]))
    summary = {k:result[k] for k in ("sheets","calls","readers","ocr_counts","destination")}
    summary.update(store_sha256=before, source_unchanged=True,
                   documents=len({r["readings"][0]["document"] for r in pairs}),
                   issues=dict(Counter(i["sheet"] for i in result["findings"])),
                   anchors={k:len(v) for k,v in result["anchors"].items()})
    ctx.workspace.write_json("summary.json",summary)
    print(json.dumps(summary,ensure_ascii=False))


if __name__ == "__main__":
    main()
