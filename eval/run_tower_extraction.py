"""在同工程快照上回放杆塔图纸，输出复核清单，不更新工程。"""

import argparse
import json
from pathlib import Path

from eval.foundation_review import _write
from tizi.extractors.tower_scan import scan
from tizi.relation.tower_relations import (
    COL_MODEL,
    COL_WEIGHT,
    SHEET,
    apply_tower_overview_relation,
)
from tizi.store import ProjectTiziStore


def replay(folder, snapshot, dest):
    store = ProjectTiziStore()
    store.load_dict(json.loads(snapshot.read_text(encoding="utf-8")))
    rows = store.get_sheet(SHEET)["rows"]
    if not rows or not folder.is_dir():
        raise ValueError("需要工程图纸目录和含杆塔明细的同工程快照")

    def sources(pattern):
        return [
            {"path": str(f), "rel": f.relative_to(folder).as_posix()}
            for f in sorted(folder.rglob(pattern))
        ]

    drawings = sources("*杆塔型式一览图.pdf")
    if len(drawings) != 1:
        raise ValueError("请指定只含一份杆塔型式一览图的工程目录")
    overview = scan(drawings)
    poles = scan(sources("*钢管杆结构图.pdf"), pole=True)
    before = [row["out"].get(COL_WEIGHT) for row in rows]
    stats = apply_tower_overview_relation(store, {"models": overview}, poles)
    if before != [row["out"].get(COL_WEIGHT) for row in rows]:
        raise RuntimeError("复核改变了原始重量")
    records = []
    for row in rows:
        out = row["out"]
        prov = row["prov"].get(COL_WEIGHT) or {}
        ref = prov.get("drawing_review") or {}
        ev = ref.get("evidence") or {}
        records.append(
            [
                row.get("project_id"),
                out.get("杆塔号"),
                out.get(COL_MODEL),
                row.get("call_height"),
                out.get(COL_WEIGHT),
                prov.get("status"),
                ref.get("status"),
                ref.get("weight_t"),
                *ref.get("range_t", ["", ""]),
                ref.get("reason"),
                ev.get("file"),
                ev.get("page"),
                ev.get("bbox"),
                ev.get("raw_text"),
            ]
        )
    dest.mkdir(parents=True, exist_ok=True)
    header = [
        "项目",
        "杆塔号",
        "型号",
        "呼称高(m)",
        "原值(t)",
        "原状态",
        "复核状态",
        "图面档位(t)",
        "区间下限(t)",
        "区间上限(t)",
        "意见",
        "文件",
        "页",
        "坐标",
        "原文",
    ]
    _write(dest / "逐基塔重复核.csv", header, records)
    _write(
        dest / "优先核查.csv",
        header,
        [r for r in records if r[6] in ("mismatch", "blocked", "missing", "no_height")],
    )
    summary = {
        "rows": len(rows),
        "missing_before": sum(v in (None, "") for v in before),
        "overview": len(overview),
        "poles": len(poles),
        "review": stats["weight_scan"],
    }
    (dest / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("folder", "store", "out-dir"):
        parser.add_argument("--" + key, required=True, type=Path)
    args = parser.parse_args()
    print(replay(args.folder, args.store, args.out_dir))
