# -*- coding: utf-8 -*-
"""确定性提资管线（纯取数核心，无在线模型依赖）。

自提资引擎 engine/pipeline.py 迁入并适配：
  - 移除 Narrator 与所有在线模型调用，全程确定性执行；
  - 保留七步核心（目录探查、载体判定、解析、映射、规则补全、双源校验、导出）；
  - 支持通过可选进度回调 emit(kind, payload) 上报进度；
  - 提供 to_snapshot() / load_snapshot() 供会话作业无损落盘与跨会话恢复。
"""
import copy
import csv
import inspect
import logging
import os
import time
from datetime import datetime
from pathlib import Path

_LOG = logging.getLogger("tizi.pipeline")

import yaml

from . import carrier, discover, parse_table, rules, transform, validate, writer
from . import cache as feat_cache
from . import mapping as mapping_ov
from .aux_rules import load_aux_rules
from .harness.store import is_human_protected
from .provenance import make_prov
from .extractors import basic_info as basic_info_ext
from .extractors import crossing as crossing_ext
from .extractors import electrical_tower as electrical_tower_ext
from .extractors import foundation as foundation_ext
from .extractors import foundation_detail as foundation_detail_ext
from .extractors import grounding as grounding_ext
from .extractors import materials as materials_ext
from .extractors import outage_transfer as outage_transfer_ext
from .extractors import root_opening as root_opening_ext
from .extractors import strings as strings_ext
from .extractors import survey as survey_ext
from .extractors import tower_overview as tower_overview_ext
from .extractors import tower_v2
from .relation.anchor_bolt import apply_anchor_bolt_relation
from .relation.basic_relations import apply_basic_relations, parse_material_book_intro
from .relation.tower_relations import (
    apply_electrical_tower_relation,
    apply_online_monitor_relation,
    apply_tower_overview_relation,
)
from .segments import LineSegmentRegistry
from .store import _MAT_UNIT_OPTIONS, SHEET_SCHEMAS, ProjectTiziStore


def _safe_load_survey_relations():
    try:
        from .relation import survey_relations as _sr
        return _sr
    except Exception:  # noqa: BLE001
        return None


def _foundation_progress(rows, model_count):
    """建档、算出参考数、人工确认是不同状态。只统计同一塔位两项均有结果的行。"""
    cols = ("基础总砼量(参考m³)", "基础总钢筋(参考kg)")
    complete = [r for r in rows if all((r.get("out") or {}).get(k) not in (None, "") for k in cols)]
    reviewed = sum(all(((r.get("prov") or {}).get(k) or {}).get("status") == "confirmed" for k in cols)
                   for r in complete)
    level = "good" if rows and reviewed == len(rows) else "warn"
    return level, (f"基础库 {model_count} 型 · 明细 {len(rows)} 基 · 砼量和钢筋均有参考值 {len(complete)} 基"
                   f" · 其中待核 {len(complete)-reviewed} 基 · 缺参 {len(rows)-len(complete)} 基")


def _call_recalc_survey_land(store, *, project_id=None, target_towers=None) -> dict:
    sr = _safe_load_survey_relations()
    if sr is None or not hasattr(sr, "recalc_survey_land_area"):
        return {"ok": True, "updated_rows": 0, "elapsed_ms": 0.0}
    try:
        sig = inspect.signature(sr.recalc_survey_land_area).parameters
        kw = {}
        if "project_id" in sig and project_id:
            kw["project_id"] = project_id
        if "target_towers" in sig and target_towers is not None:
            kw["target_towers"] = target_towers
        res = sr.recalc_survey_land_area(store, **kw)
        return res if isinstance(res, dict) else {"ok": True, "updated_rows": 0, "elapsed_ms": 0.0}
    except Exception:  # noqa: BLE001
        return {"ok": False, "updated_rows": 0, "elapsed_ms": 0.0}


def _call_apply_survey_relations(store, *, elec_tower_data=None, manual_info=None) -> dict:
    sr = _safe_load_survey_relations()
    if sr is None:
        return {"ok": True, "updated_rows": 0}
    if hasattr(sr, "apply_survey_relations"):
        try:
            sig = inspect.signature(sr.apply_survey_relations).parameters
            kw = {}
            if "elec_tower_data" in sig:
                kw["elec_tower_data"] = elec_tower_data
            if "manual_info" in sig:
                kw["manual_info"] = manual_info
            res = sr.apply_survey_relations(store, **kw)
            return res if isinstance(res, dict) else {"ok": True, "updated_rows": 0}
        except Exception:  # noqa: BLE001
            pass
    return _call_recalc_survey_land(store)


def _sync_struct_meta_from_rows(store) -> dict:
    """修复 GAP-MAT-S02：按 template_row（R03+R04/R05+R06/R07/R08/R09/R10/R11/R12）精确同步《结构设备材料表》meta 基准。"""
    s_sd = store.get_sheet("结构设备材料表") or {}
    s_meta = s_sd.setdefault("meta", {})
    rows = s_sd.get("rows") or []
    by_tr: dict[int, float] = {}
    for sr in rows:
        so = sr.get("out") or {}
        q = so.get("数量（不含损耗）")
        if not isinstance(q, (int, float)) or isinstance(q, bool):
            continue
        qf = float(q)
        tr = sr.get("template_row")
        if tr is not None:
            try:
                by_tr[int(tr)] = qf
                continue
            except (TypeError, ValueError):
                pass
        # 无 template_row 时的精确 (材料名称, 规格) 兜底
        m_name = str(so.get("材料名称") or "").strip()
        m_spec = str(so.get("规格") or "").strip()
        if "角钢" in m_spec and ("含高强" in m_spec and "不含" not in m_spec):
            by_tr[3] = qf
        elif "角钢" in m_spec:
            by_tr[4] = qf
        elif "钢管" in m_spec and ("含高强" in m_spec and "不含" not in m_spec):
            by_tr[5] = qf
        elif "钢管" in m_spec or "钢管杆" in m_name:
            by_tr[6] = qf
        elif "护板" in m_spec or "护板" in m_name:
            by_tr[7] = qf
        elif "基础钢筋" in m_spec or ("钢筋" in m_name and "本体" in m_spec):
            by_tr[8] = qf
        elif "护壁钢筋" in m_spec or ("钢筋" in m_name and "护壁" in m_spec):
            by_tr[9] = qf
        elif "地脚螺栓" in m_name or "地脚螺栓" in m_spec:
            by_tr[10] = qf
        elif "基础本体" in m_spec or ("混凝土" in m_name and "本体" in m_spec):
            by_tr[11] = qf
        elif "基础护壁" in m_spec or ("混凝土" in m_name and "护壁" in m_spec):
            by_tr[12] = qf

    if 3 in by_tr or 4 in by_tr:
        s_meta["angle_tower_t"] = round(by_tr.get(3, 0.0) + by_tr.get(4, 0.0), 4)
    if 5 in by_tr or 6 in by_tr:
        s_meta["steel_pole_t"] = round(by_tr.get(5, 0.0) + by_tr.get(6, 0.0), 4)
    if 7 in by_tr:
        s_meta["guard_plate_t"] = round(by_tr[7], 4)
    if 8 in by_tr:
        s_meta["rebar_body_t"] = round(by_tr[8], 4)
    if 9 in by_tr:
        s_meta["rebar_wall_t"] = round(by_tr[9], 4)
    if 10 in by_tr:
        s_meta["anchor_bolt_t"] = round(by_tr[10], 4)
    if 11 in by_tr:
        s_meta["concrete_body_m3"] = round(by_tr[11], 4)
    if 12 in by_tr:
        s_meta["concrete_wall_m3"] = round(by_tr[12], 4)
    return s_meta


def _resolve(root, rel):
    """先按配置路径找，找不到就按文件名递归找。"""
    if not root or not rel:
        return None
    p = os.path.join(root, rel)
    if os.path.exists(p):
        return p
    base = os.path.basename(rel)
    for dp, _dn, fn in os.walk(root):
        if base in fn:
            return os.path.join(dp, base)
    return None


class Pipeline:
    def __init__(self, config_dir, data_root=None, out_dir=None, emit=None, project_root=None):
        self.config_dir = os.path.abspath(config_dir)
        self.project_root = os.path.abspath(project_root or os.path.dirname(self.config_dir))
        self.data_root = os.path.abspath(data_root) if data_root else None
        self.out_dir = os.path.abspath(out_dir or os.path.join(self.project_root, "out"))
        self.emit = emit or (lambda kind, payload=None: None)

        self.rows = []
        self.targets = []
        self.src_info = []
        self.map_stats = []
        self.rule_stats = []
        self.checks = []
        self.started = time.time()

        # 每一步的产物，供界面查看
        self.artifacts = {}
        # 人工修订：{(行序号, 列名): {"value", "old", "old_prov", "flag", "kind", "time"}}
        self.overrides = {}

        self.sources_cfg = self._load("sources.yaml")
        self.layout = self._load("layout.struct.yaml")
        self.mapping = self._load("mapping.tower.yaml")
        self.rule_cfg = self._load("rules.tower.yaml")

        self.mapping_base = copy.deepcopy(self.mapping)
        self.mapping_ov = mapping_ov.load(self.config_dir)
        self.mapping_stale = []
        self._apply_mapping_ov()

        self.cfg_mode = "manual"
        self.profile = None
        self.store = ProjectTiziStore()
        self.aux_sources = {}
        self.onboarding_cfg = {}
        self.layout_profiles = {}
        self.llm_hooks = {}
        self.workbook_checks = []
        self._validated = False
        self.cache_dir = os.environ.get("TIZI_CACHE_DIR") or os.path.join(os.path.dirname(self.project_root), "cache")
        feat_cache.set_cache_root(self.cache_dir)

        if not self.data_root and self.sources_cfg and self.sources_cfg.get("root"):
            self.data_root = os.path.normpath(
                os.path.join(self.project_root, self.sources_cfg["root"]))

    def _artifact(self, sid, title, kind, **kw):
        rec = {"id": sid, "title": title, "kind": kind}
        rec.update(kw)
        self.artifacts[sid] = rec
        return rec

    def _say(self, _step, _facts, fallback):
        self.emit("ai", {"text": fallback, "src": "template"})

    def _load(self, name):
        with open(os.path.join(self.config_dir, name), encoding="utf-8") as f:
            return yaml.safe_load(f)

    def _template_path(self):
        p = os.path.join(self.project_root, "data", "template_fields.csv")
        if os.path.isfile(p):
            return p
        return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "defaults", "data", "template_fields.csv")

    def source_rel(self, src_id):
        """把 prov.source 的逻辑标识（struct / primary / 数据表名）换成实际 PDF 相对路径。"""
        if not src_id:
            return ""
        s_str = str(src_id)
        if s_str.lower().endswith(".pdf"):
            return s_str.replace("\\", "/")
        try:
            ss = self.sources_cfg.get("sources") or []
        except Exception:  # noqa: BLE001
            return ""
        for item in ss:
            if item.get("id") == s_str:
                return str(item.get("path") or "").replace("\\", "/")
        layout_src = (self.layout or {}).get("source")
        for item in ss:
            if item.get("id") == layout_src:
                return str(item.get("path") or "").replace("\\", "/")
        for item in ss:
            if item.get("role") == "主数据源":
                return str(item.get("path") or "").replace("\\", "/")
        return ""

    def _emit_stream(self, event_kind, **data):
        """发出面向前端中间栏流式卡片的结构化实时事件（严禁暴露本地绝对路径）。"""
        payload = {"event": event_kind}
        payload.update(data)
        self.emit("stream", payload)

    def _sheet_summary_event(self, sheet_name):
        """即时采集某张工作表的实时行数、待复核/冲突数与覆盖率，推送至前端 3×3 矩阵。"""
        for s in self.store.sheet_summaries():
            if s.get("name") == sheet_name:
                self._emit_stream(
                    "sheet_ready",
                    sheet=sheet_name,
                    short_title=s.get("short_title") or sheet_name,
                    rows=s.get("rows", 0),
                    pending=s.get("pending", 0),
                    conflict=s.get("conflict", 0),
                    coverage=s.get("coverage", 0.0),
                    missing_source=s.get("missing_source") or "",
                )
                return s
        return None

    # ------------------------------------------------------------------
    def step0_discover(self, path=None):
        """⓪ 全目录探查：按文字载体和版式结构归类，并选出主数据源。"""
        self.emit("step_start", {"index": -1, "step": "discover"})
        self._emit_stream("stage_start", stage="discover", title="目录探查与去重")
        root = path or self.data_root
        if not root or not os.path.isdir(root):
            raise FileNotFoundError(f"图纸目录不存在：{root}")
        self.data_root = os.path.abspath(root)

        t0 = time.time()
        total = [0]

        def prog(n, rec):
            total[0] = n
            nm = (rec.get("name") or "")[:36]
            pgs = rec.get("pages") or 0
            self._emit_stream(
                "ticker",
                stage="discover",
                text=f"正在扫描第 {n} 份 PDF：{nm}" + (f"（{pgs} 页）" if pgs else ""),
            )
            if n % 8 == 0:
                self.emit("line", {"text": f"  已看 {n} 份 · {rec.get('name', '')[:34]}",
                                   "style": "dim"})

        prof = discover.build(
            self.data_root,
            template_path=self._template_path(),
            progress=prog,
            exclude_dirs=[self.out_dir, self.project_root],
        )
        dt = time.time() - t0
        counts = prof["counts"]
        kind_cn = {"drawing": "图纸", "table": "表格", "scan": "扫描件",
                   "doc": "文档", "other": "其它"}

        self.emit("tool", {
            "title": "目录探查", "meta": f"{prof['scanned']} 份 · {dt:.1f}s", "status": "完成",
            "rows": [
                {"name": "PDF 总数", "right": f"{prof['scanned']} 份"},
                {"name": "表格类", "right": f"{counts.get('table', 0)} 份"},
                {"name": "图纸类（矢量）", "right": f"{counts.get('drawing', 0)} 份"},
                {"name": "文档类", "right": f"{counts.get('doc', 0)} 份"},
                {"name": "扫描件", "right": f"{counts.get('scan', 0)} 份"},
                {"name": "可配对的主数据源", "right": f"{len(prof['candidates'])} 份"},
            ]})

        if not prof["primary"]:
            self.profile = prof
            self._artifact("discover", "目录探查", "table",
                           metrics=[{"k": "PDF 总数", "v": prof["scanned"]},
                                    {"k": "表格类", "v": counts.get("table", 0)}],
                           columns=["文件", "类型", "判据"],
                           rows=[[f["rel"], kind_cn.get(f["kind"], f["kind"]),
                                  "；".join(f.get("evidence") or [])[:60]]
                                 for f in prof["files"][:40]],
                           note="目录里没有可解析的表格类图纸，后续步骤无原料。")
            self.emit("artifact", {"id": "discover", "title": "目录探查"})
            reason = next((line for f in prof["files"] for line in f.get("evidence", [])
                           if isinstance(line, str) and line.startswith("主表候选不可用")), "")
            raise RuntimeError(reason or "未找到可解析的表格类图纸，无法继续")

        cfg = discover.to_configs(prof)
        self.profile = prof
        self.aux_sources = discover.detect_aux_sources(prof.get("files") or [], self.data_root)
        self.cfg_mode = "auto"
        self.sources_cfg = cfg["sources"]
        self.layout = cfg["layout"]
        self.mapping = cfg["mapping"]
        self.mapping_base = copy.deepcopy(cfg["mapping"])
        self._apply_mapping_ov()
        self.apply_onboarding_overrides()

        prim = next(c for c in prof["candidates"] if c["rel"] == prof["primary"])
        ncol = len(self.layout["columns"])
        nfield = len(self.mapping["columns"])
        missing = [t for t in prof["template"] if t not in
                   {c["target"] for c in self.mapping["columns"]}]

        self._artifact(
            "discover", "目录探查", "table",
            metrics=[{"k": "PDF 总数", "v": prof["scanned"]},
                     {"k": "表格类", "v": counts.get("table", 0)},
                     {"k": "主数据源", "v": prim["name"][:20]},
                     {"k": "自动对上字段", "v": f"{nfield} / {len(prof['template'])}"}],
            columns=["文件", "类型", "列数", "对上字段", "判据"],
            rows=[[f["rel"][-46:], kind_cn.get(f["kind"], f["kind"]),
                   f.get("cols") or "", f.get("match_score") or "",
                   "；".join(f.get("evidence") or [])[:40]] for f in prof["files"][:30]],
            note=f"只列前 30 份，全部 {prof['scanned']} 份的分类见探查明细。判据来自版式特征，不是文件名。")

        self._artifact(
            "discover_map", "自动字段匹配", "table",
            metrics=[{"k": "目标字段", "v": len(prof["template"])},
                     {"k": "已对上", "v": nfield},
                     {"k": "待补", "v": len(missing)}],
            columns=["提资单字段", "源表列名", "来源列", "方式"],
            rows=[[m["target"], m["header"], m["column"], m["method"]]
                  for m in prim["matches"]],
            note="同名优先，其次是同义词；一对一分配，不允许两列抢一个字段。")

        self.emit("artifact", {"id": "discover", "title": "目录探查"})
        self.emit("artifact", {"id": "discover_map", "title": "自动字段匹配"})
        total_pages = sum(int(f.get("pages") or 0) for f in (prof.get("files") or []))
        dup_cnt = int(prof.get("duplicates") or 0)
        if dup_cnt:
            self._emit_stream("finding", stage="discover", level="info",
                              text=f"自动识别并跳过 {dup_cnt} 份重复副本，防双倍计入")
        self._emit_stream(
            "stage_done",
            stage="discover",
            duration_ms=int(dt * 1000),
            summary=f"{prof['scanned']} 份 PDF（{total_pages} 页）· 表格类 {counts.get('table', 0)} 份",
            metrics={"files": prof["scanned"], "pages": total_pages,
                     "tables": counts.get("table", 0), "duplicates": dup_cnt},
        )
        self.emit("step_done", {"index": -1, "step": "discover",
                                "summary": f"{prof['scanned']} 份 · {nfield} 字段"})
        return {"scanned": prof["scanned"], "counts": counts,
                "primary": prof["primary"], "fields": nfield, "seconds": dt}

    # ------------------------------------------------------------------
    def step1_carrier(self, path=None):
        """① 载体判定：三行特征值决定走哪条管道。"""
        self.emit("step_start", {"index": 0, "step": "carrier"})
        self._emit_stream("stage_start", stage="carrier", title="载体分级判定")
        t0 = time.time()
        root = path or self.data_root
        self.data_root = os.path.abspath(root) if root else root

        src_info = []
        for s in self.sources_cfg["sources"]:
            p = _resolve(self.data_root, s["path"])
            rec = {"name": s["name"], "path_rel": s.get("path", ""),
                   "expect": s.get("expect_carrier"), "role": s.get("role", "")}
            if not p:
                rec.update({"error": "文件不存在"})
                src_info.append(rec)
                continue
            if s.get("skip_reason"):
                rec.update(carrier.probe(p))
                rec.update({"carrier": "跳过", "pipeline": "-", "skipped": True,
                            "reason": s["skip_reason"]})
                self._emit_stream("ticker", stage="carrier",
                                  text=f"载体判定：{s['name'][:32]} → 跳过（非主表格）")
                src_info.append(rec)
                continue

            m = carrier.inspect(p)
            rec.update(m)
            rec.update({"path": p})
            self._emit_stream("ticker", stage="carrier",
                              text=f"载体判定：{s['name'][:32]} → {m.get('carrier', '未知')}（{m.get('pages', 0)} 页）")
            src_info.append(rec)

        self.src_info = src_info
        usable = [x for x in src_info if not x.get("error") and not x.get("skipped")]
        t2 = [x for x in usable if x["carrier"] == "T2"]
        t3 = [x for x in usable if x["carrier"] == "T3"]
        skipped_cnt = len(src_info) - len(t2)
        if skipped_cnt > 0:
            self._emit_stream(
                "finding", stage="carrier", level="info",
                text=f"锁定 {len(t2)} 份 T2 坐标流进入自动建表；{skipped_cnt} 份矢量/非表图纸不猜数，支持框选取值",
            )

        self._say("载体判定", {},
                  f"其中 {len(t2)} 份是 T2 坐标流，可以直接按列重建；"
                  f"{len(t3)} 份是 T3 矢量路径，暂不自动取数；"
                  f"{len(src_info) - len(usable)} 份不纳入自动提取。")
        self._artifact(
            "carrier", "载体判定", "table",
            metrics=[{"k": "图纸总数", "v": len(src_info)},
                     {"k": "可自动提取", "v": len(usable)},
                     {"k": "未纳入", "v": len(src_info) - len(usable)}],
            columns=["文件", "载体", "页数", "字/页", "图/页", "采用的管线"],
            rows=[[x["name"], x.get("carrier", "—"), x.get("pages", ""),
                   round(x.get("chars_pg") or 0), round(x.get("draws_pg") or 0),
                   x.get("pipeline") or x.get("error") or x.get("reason") or ""]
                  for x in src_info],
            note="仅对 T2 文字坐标流执行自动表格解析。")
        self.emit("artifact", {"id": "carrier", "title": "载体判定"})
        self._emit_stream(
            "stage_done", stage="carrier", duration_ms=int((time.time() - t0) * 1000),
            summary=f"T2 可提 {len(t2)} 份 · 矢量/跳过 {skipped_cnt} 份",
        )
        self.emit("step_done", {"index": 0, "step": "carrier", "summary": f"{len(usable)} 份可用"})
        return {"sources": src_info, "usable": len(usable)}

    # ------------------------------------------------------------------
    @staticmethod
    def parse_cad_source_to_rows(
        cad_path: Path,
        layout: dict,
        *,
        work_dir: Path | None = None,
    ) -> list[dict]:
        """Tier 0 CAD 源直提适配器：自动完成 DWG→ODA→DXF 转码与 DXF 矢量网格重建，输出与 parse_table 同构的行记录。"""
        from .structured_source import read_table
        return read_table(cad_path, layout=layout)

    def step2_parse(self):
        """② 按版式模板还原表格（支持 Tier 0 CAD DXF/DWG 与 Tier 1 PDF 文字坐标流）。"""
        self.emit("step_start", {"index": 1, "step": "parse"})
        self._emit_stream("stage_start", stage="parse", title="主表坐标还原与字段映射")
        src = next((s for s in self.sources_cfg["sources"]
                    if s["id"] == self.layout["source"]), None)
        p = _resolve(self.data_root, src["path"]) if src else None
        if not p:
            raise FileNotFoundError(f"找不到 layout.source 指定的图纸：{src['path'] if src else '?'}")
        self._emit_stream("ticker", stage="parse",
                          text=f"正在按列边界与 y 聚类还原主表：{src['name'][:36]}…")

        if self.overrides:
            self.overrides.clear()
        # 重新解析时先清空下游旧字段与校验态，避免中间轮询读到未映射的新行时报 KeyError
        self.targets = []
        self.map_stats = []
        self.rule_stats = []
        self.checks = []
        self._validated = False

        t0 = time.time()
        struct_lp = (self.layout_profiles or {}).get("struct")
        if Path(p).suffix.lower() in (".dxf", ".dwg"):
            rows = self.parse_cad_source_to_rows(Path(p), self.layout, work_dir=Path(self.cache_dir) if self.cache_dir else None)
            cad_eng = (rows[0].get("engine") if rows else "") or ("oda_dxf" if Path(p).suffix.lower() == ".dwg" else "cad_dxf")
            self._emit_stream(
                "activity",
                category="engine",
                stage="parse",
                title="Tier 0 CAD 原生矢量表直提",
                target=cad_eng,
                server="tizi/extractors/cad_dxf.py",
                status="done",
                duration_ms=max(1, int((time.time() - t0) * 1000)),
                summary=f"从 {Path(p).name} 重建矢量网格 {len(rows)} 行，待人工核验",
                result=f"引擎：{cad_eng} · 字段数：{len(self.layout.get('columns') or [])}",
                source=Path(p).name,
            )
        elif Path(p).suffix.lower() in discover.SCAN_IMAGE_EXTS:
            from .structured_source import read_table
            rows = read_table(p, layout=self.layout)
            self._emit_stream("activity", category="engine", stage="parse", status="done",
                              target=rows[0]["engine"], title="扫描图像表格识别",
                              summary=f"已提取 {len(rows)} 行候选，待人工复核")
        else:
            rows = parse_table.parse(p, self.layout, layout_profile=struct_lp, cache_dir=self.cache_dir)
            self._emit_stream(
                "activity",
                category="engine",
                stage="parse",
                title="Tier 1 矢量 PDF 坐标流表格还原",
                target="pdf_vector_grid",
                server="PyMuPDF + GridCellExtractor",
                status="done",
                duration_ms=max(1, int((time.time() - t0) * 1000)),
                summary=f"解析 {Path(p).name} 还原主表 {len(rows)} 行（保留单元格级 bbox 坐标）",
                result=f"表头映射：{len(self.layout.get('columns') or [])} 列",
                source=Path(p).name,
            )
        dt = time.time() - t0
        self.rows = rows

        # 若 N2 学出经 5 行自检通过的异院 LayoutProfile，自动同步映射表字段（彻底打通 N2 -> N3）
        if isinstance(struct_lp, dict) and struct_lp.get("source") == "vlm_learned" and struct_lp.get("sanity_passed"):
            existing_targets = {c.get("target") for c in (self.mapping or {}).get("columns") or []}
            col_map = struct_lp.get("column_mapping") or {}
            extra_cols = []
            for _ci, cname in col_map.items():
                if cname and cname not in existing_targets:
                    extra_cols.append({
                        "target": cname,
                        "from": cname,
                        "note": f"VLM 跨院表头学习 ({struct_lp.get('institute_hint') or '新院版式'})",
                    })
                    existing_targets.add(cname)
            if extra_cols and isinstance(self.mapping, dict):
                self.mapping.setdefault("columns", []).extend(extra_cols)

        ncol = len(self.layout["columns"])
        self._emit_stream("ticker", stage="parse",
                          text=f"已还原主表 {len(rows)} 行 × {ncol} 列（{dt:.2f}s），执行模板字段映射…")
        keys = [c["key"] for c in self.layout["columns"]]
        preview = [[r["cells"].get(k, "") for k in keys] for r in rows[:12]]
        self._artifact(
            "parse", "解析表格", "table",
            metrics=[{"k": "还原行数", "v": len(rows)},
                     {"k": "列数", "v": ncol},
                     {"k": "耗时", "v": f"{dt:.2f}s"},
                     {"k": "版式模板", "v": self.layout["layout_id"]}],
            columns=keys, rows=preview,
            note=f"只显示前 {len(preview)} 行；行按 y 中心聚类还原，容差 {self.layout.get('row_tolerance')} pt。")
        self.emit("artifact", {"id": "parse", "title": "解析表格"})
        self.emit("step_done", {"index": 1, "step": "parse", "summary": f"{len(rows)} 行"})
        return {"rows": len(rows), "seconds": dt}

    # ------------------------------------------------------------------
    def step3_mapping(self):
        """③ 字段映射。"""
        self.emit("step_start", {"index": 2, "step": "mapping"})
        t0 = time.time()
        if not self.rows:
            raise RuntimeError("请先完成表格解析步骤")
        transform.apply(self.rows, self.mapping)
        self.targets = [c["target"] for c in self.mapping["columns"]]

        stats = []
        for col in self.mapping["columns"]:
            tgt = col["target"]
            filled = sum(1 for r in self.rows if r["out"].get(tgt) is not None)
            method = "推导" if ("transform" in col or isinstance(col["from"], list)) else "提取"
            stats.append({"target": tgt, "method": method,
                          "filled": filled, "empty": len(self.rows) - filled})
        self.map_stats = stats

        full = sum(1 for s in stats if s["filled"] == len(self.rows))
        self._artifact(
            "mapping", "字段映射", "table",
            metrics=[{"k": "目标字段", "v": len(stats)},
                     {"k": "整列有值", "v": full},
                     {"k": "部分缺失", "v": len(stats) - full}],
            columns=["提资单字段", "来源方式", "已填", "缺失", "填充率"],
            rows=[[x["target"], x["method"], x["filled"], x["empty"],
                   f"{(x['filled'] / max(len(self.rows), 1) * 100):.1f}%"]
                  for x in stats],
            note="空白不一定是解析失败——图纸上未列出的字段交给下一步规则补全或人工复核。")
        self.emit("artifact", {"id": "mapping", "title": "字段映射"})
        self._emit_stream(
            "stage_done", stage="parse", duration_ms=int((time.time() - t0) * 1000),
            summary=f"{len(self.rows)} 行坐标还原 · {len(stats)} 个核心字段映射",
        )
        self.emit("step_done", {"index": 2, "step": "mapping", "summary": f"{len(stats)} 个字段"})
        return {"columns": len(stats)}

    # ------------------------------------------------------------------
    def step4_rules(self):
        """④ 规则补全。"""
        self.emit("step_start", {"index": 3, "step": "rules"})
        if not self.targets:
            raise RuntimeError("请先完成字段映射步骤")
        self.rule_stats = rules.apply_rules(self.rows, self.rule_cfg, self.project_root)
        for s in self.rule_stats:
            if s["target"] not in self.targets:
                self.targets.append(s["target"])
        self.sync_workbook_sheets()
        miss = sum(s["miss"] for s in self.rule_stats)
        manual = len(self.overrides)
        self._artifact(
            "rules", "规则补全", "table",
            metrics=[{"k": "规则条数", "v": len(self.rule_stats)},
                     {"k": "待复核", "v": miss},
                     {"k": "人工已改", "v": manual}],
            columns=["字段", "规则类型", "命中", "待复核"],
            rows=[[x["target"], x["type"], x["ok"], x["miss"]] for x in self.rule_stats],
            note="待复核＝查表未命中或超出已知插值区间，按规则不外推留空。")
        self.emit("artifact", {"id": "rules", "title": "规则补全"})
        self.emit("step_done", {"index": 3, "step": "rules", "summary": f"待复核 {miss}"})
        return {"stats": self.rule_stats, "miss": miss}

    # ------------------------------------------------------------------
    def step5_validate(self):
        """⑤ 双源校验。"""
        self.emit("step_start", {"index": 4, "step": "validate"})
        self._emit_stream("stage_start", stage="validate", title="全工程双源交叉校验")
        t0 = time.time()
        if not self.rule_stats:
            raise RuntimeError("请先完成规则补全步骤")
        self.checks = validate.run_checks(self.rows, self.rule_cfg)
        if not self.workbook_checks and self.store.get_sheet("杆塔明细表").get("rows"):
            self.store.sync_project_metadata_and_links()
            self.recompute_workbook_checks()
        self._validated = True
        for chk in (self.workbook_checks or self.checks):
            self._emit_stream(
                "check_result",
                stage="validate",
                code=chk.get("code") or "CHK",
                name=chk.get("name") or "",
                actual=chk.get("actual"),
                expect=chk.get("expect"),
                unit=chk.get("unit") or "",
                rate=chk.get("rate", 0.0),
                ok=bool(chk.get("ok")),
                check_kind=chk.get("kind") or "normal",
                coverage=chk.get("coverage"),
                note=chk.get("note") or "",
            )
        bad = [c for c in self.checks if not c["ok"]]
        wb_list = self.workbook_checks or self.checks
        wb_ok = sum(1 for c in wb_list if c.get("ok"))
        self._artifact(
            "validate", "双源校验", "table",
            metrics=[{"k": "校验项", "v": len(self.checks)},
                     {"k": "通过", "v": len(self.checks) - len(bad)},
                     {"k": "超差", "v": len(bad)}],
            columns=["项目", "本表实得", "独立基准", "单位", "偏差", "结论"],
            rows=[[c["name"], round(c["actual"], 2), round(c["expect"], 2), c["unit"],
                   f"{c['rate'] * 100:.2f}%", "通过" if c["ok"] else "超差"]
                  for c in self.checks],
            note="基准值来自会话配置，不静默修改超差结论。")
        self.emit("artifact", {"id": "validate", "title": "双源校验"})
        self._emit_stream(
            "stage_done", stage="validate", duration_ms=int((time.time() - t0) * 1000),
            summary=f"{wb_ok}/{len(wb_list)} 项校验通过",
        )
        self.emit("step_done", {"index": 4, "step": "validate",
                                "summary": f"{len(self.checks) - len(bad)}/{len(self.checks)} 通过"})
        return {"checks": self.checks}

    # ------------------------------------------------------------------
    def step6_output(self):
        """⑥ 导出双版本与修订清单。"""
        self.emit("step_start", {"index": 5, "step": "export"})
        if not (self.checks or self.workbook_checks or getattr(self, "_validated", False)):
            raise RuntimeError("请先完成双源校验步骤")
        os.makedirs(self.out_dir, exist_ok=True)

        cells_total = max(1, len(self.rows) * len(self.targets))
        ok = pend = empty = 0
        for r in self.rows:
            for t in self.targets:
                v = r["out"].get(t)
                st = r.get("prov", {}).get(t, {}).get("status", "confirmed")
                if v is None:
                    empty += 1
                    if st == "pending":
                        pend += 1
                else:
                    ok += 1

        bundle = self.export_bundle()
        rate = ok / cells_total * 100 if cells_total else 0
        self._artifact(
            "export", "导出交付", "list",
            metrics=[{"k": "行数", "v": len(self.rows)},
                     {"k": "覆盖率", "v": f"{rate:.1f}%"},
                     {"k": "待复核", "v": pend},
                     {"k": "人工修订", "v": len(self.overrides)}],
            items=[{"name": "result.xlsx", "desc": "人工复核版：带底色、溯源清单与修订清单，日常交付用"},
                   {"name": "result.csv", "desc": f"{len(self.rows)} 行，人工复核版纯数据"},
                   {"name": "result_machine.xlsx", "desc": "机器原值版：人工改动已还原"},
                   {"name": "result_machine.csv", "desc": "机器原值版纯数据"},
                   {"name": "revision_log.csv", "desc": "逐格修订记录：原值 / 新值 / 类型 / 时间"},
                   {"name": "run_report.md", "desc": "本次运行记录，含校验与待复核清单"}],
            note="人工修订只覆盖人工复核版，机器原值版完整保留用于审计对照。")
        self.emit("artifact", {"id": "export", "title": "导出交付"})
        self.emit("step_done", {"index": 5, "step": "export", "summary": f"覆盖率 {rate:.1f}%"})
        return {"coverage": rate, "pending": pend, "empty": empty,
                "files": bundle["files"], "names": bundle["names"],
                "n_revisions": bundle["n_revisions"],
                "warnings": bundle.get("warnings", [])}

    # ------------------------------------------------------------------
    # 字段配对覆盖层
    def _template_fields(self):
        path = self._template_path()
        try:
            with open(path, encoding="utf-8-sig") as f:
                return list(csv.DictReader(f))
        except OSError:
            return []

    def _apply_mapping_ov(self):
        if not getattr(self, "mapping_ov", None):
            self.mapping_ov = {"pairs": {}, "excluded": [], "confirmed": []}
        numbers = {x["target"] for x in self._template_fields()
                   if (x.get("type") or "").strip() == "number"}
        base = getattr(self, "mapping_base", None) or self.mapping
        self.mapping, self.mapping_stale = mapping_ov.apply(
            base, self.layout, self.mapping_ov, numbers)

    def _mapping_recalc(self):
        """改配对后仅局部重算映射/规则/校验，保留已有人工作业格。"""
        if not self.rows:
            return
        saved = {}
        for (i, c), _rec in self.overrides.items():
            if 0 <= i < len(self.rows):
                r = self.rows[i]
                saved[(i, c)] = (r["out"].get(c),
                                 copy.deepcopy((r.get("prov") or {}).get(c)))

        transform.apply(self.rows, self.mapping)
        self.targets = [c["target"] for c in self.mapping["columns"]]
        self.rule_stats = rules.apply_rules(self.rows, self.rule_cfg, self.project_root)
        for s in self.rule_stats:
            if s["target"] not in self.targets:
                self.targets.append(s["target"])

        for (i, c), (val, prov) in saved.items():
            r = self.rows[i]
            r["out"][c] = val
            if prov is not None:
                r.setdefault("prov", {})[c] = prov
            else:
                r.get("prov", {}).pop(c, None)

        self.checks = validate.run_checks(self.rows, self.rule_cfg)
        self.sync_workbook_sheets()
        self._validated = True
        self.map_stats = [
            {"target": col["target"],
             "method": "推导" if ("transform" in col or isinstance(col["from"], list)) else "提取",
             "filled": sum(1 for r in self.rows
                           if r["out"].get(col["target"]) is not None),
             "empty": sum(1 for r in self.rows
                          if r["out"].get(col["target"]) is None)}
            for col in self.mapping["columns"]]

    def mapping_state(self):
        tpl = self._template_fields()
        ov = self.mapping_ov
        by_tgt = {c["target"]: c for c in self.mapping["columns"]}
        rule_tgts = {s["target"] for s in (self.rule_stats or [])}

        used = {}
        for c in self.mapping["columns"]:
            srcs = c["from"] if isinstance(c["from"], list) else [c["from"]]
            for s in srcs:
                used.setdefault(s, []).append(c["target"])

        columns = []
        for c in self.layout["columns"]:
            k = c["key"]
            samples = [str(r["cells"].get(k) or "").strip()[:14]
                       for r in self.rows[:6] if str(r["cells"].get(k) or "").strip()]
            columns.append({
                "key": k, "label": c.get("label") or c.get("name") or k,
                "filled": sum(1 for r in self.rows
                              if str(r["cells"].get(k) or "").strip()),
                "total": len(self.rows), "samples": samples[:3],
                "used_by": used.get(k, [])})

        wanted = [{"target": x["target"], "type": x.get("type") or "text",
                   "synonyms": [s for s in (x.get("synonyms") or "").split("|") if s]}
                  for x in tpl]
        known = {w["target"] for w in wanted}
        for t in self.targets:
            if t not in known:
                wanted.append({"target": t, "type": "text", "synonyms": []})

        fields = []
        for w in wanted:
            t = w["target"]
            col = by_tgt.get(t)
            derived = bool(col and ("transform" in col or isinstance(col["from"], list)))
            if t in ov["excluded"]:
                state = "excluded"
            elif t in ov["pairs"]:
                state = "manual"
            elif derived:
                state = "derived"
            elif col is not None:
                state = "confirmed" if t in ov["confirmed"] else "auto"
            elif t in rule_tgts:
                state = "rule"
            else:
                state = "unmapped"

            src = (col or {}).get("from")
            src_key = src[0] if isinstance(src, list) else src
            vals = [(r.get("out") or {}).get(t) for r in self.rows[:6]
                    if (r.get("out") or {}).get(t) not in (None, "")]
            fields.append({
                "target": t, "type": w["type"], "state": state,
                "from": src_key,
                "from_label": mapping_ov.label_of(self.layout, src_key) if src_key else "",
                "method": (col or {}).get("note", "") or (
                    "规则补全" if state == "rule" else ""),
                "filled": sum(1 for r in self.rows
                              if (r.get("out") or {}).get(t) not in (None, "")),
                "total": len(self.rows),
                "samples": [str(v)[:14] for v in vals[:3]],
                "editable": state not in ("derived", "rule"),
                "suggestions": (mapping_ov.suggest(t, w["synonyms"], self.layout,
                                                   used.keys(), limit=4)
                                if state in ("unmapped", "excluded") else []),
            })

        def cnt(s):
            return sum(1 for f in fields if f["state"] == s)

        return {
            "ok": True, "cfg_mode": self.cfg_mode,
            "layout_id": self.layout["layout_id"],
            "columns": columns, "fields": fields,
            "stale": list(self.mapping_stale or []),
            "summary": {
                "total": len(fields), "auto": cnt("auto"), "manual": cnt("manual"),
                "confirmed": cnt("confirmed"), "derived": cnt("derived"),
                "rule": cnt("rule"), "excluded": cnt("excluded"),
                "unmapped": cnt("unmapped"),
                "needs_review": cnt("auto") + cnt("unmapped"),
            },
        }

    def apply_mapping(self, action, target="", key="", label=""):
        if not self.rows or not (self.checks or self.workbook_checks or getattr(self, "_validated", False)):
            return False, "请先完成目录解析与校验，再来确认字段配对", None
        actions = {"set", "unset", "confirm", "exclude", "include",
                   "confirm_all", "reset"}
        if action not in actions:
            return False, "未知的配对操作", None
        allowed = {f["target"] for f in self.mapping_state()["fields"]
                   if f["editable"]}
        ov = self.mapping_ov
        pairs, excluded, confirmed = (dict(ov["pairs"]), list(ov["excluded"]),
                                      list(ov["confirmed"]))

        if action == "reset":
            self.mapping_ov = {"pairs": {}, "excluded": [], "confirmed": []}
            msg = "已恢复机器自动配对，人工判断全部清除"
        elif action == "confirm_all":
            confirmed = [f["target"] for f in self.mapping_state()["fields"]
                         if f["state"] in ("auto", "confirmed")]
            self.mapping_ov = {"pairs": pairs, "excluded": excluded,
                               "confirmed": confirmed}
            msg = f"已确认全部 {len(confirmed)} 个自动配对"
        else:
            if target not in allowed:
                return False, f"「{target}」不能改配对（规则补全或字段不存在）", None
            keys = {c["key"] for c in self.layout["columns"]}
            if action == "set":
                if key not in keys:
                    return False, "源表列不存在，请重新选择", None
                pairs[target] = {"key": key,
                                 "label": label or mapping_ov.label_of(self.layout, key)}
                if target in excluded:
                    excluded.remove(target)
                confirmed = [x for x in confirmed if x != target]
                msg = f"「{target}」改配到「{pairs[target]['label']}」"
            elif action == "unset":
                pairs.pop(target, None)
                confirmed = [x for x in confirmed if x != target]
                if target in excluded:
                    excluded.remove(target)
                msg = f"「{target}」回到机器结论"
            elif action == "confirm":
                if target in pairs:
                    return False, "人工指定的配对无需再确认", None
                if target not in confirmed:
                    confirmed.append(target)
                if target in excluded:
                    excluded.remove(target)
                msg = f"已确认「{target}」的自动配对"
            elif action == "exclude":
                pairs.pop(target, None)
                confirmed = [x for x in confirmed if x != target]
                if target not in excluded:
                    excluded.append(target)
                msg = f"「{target}」标记为本工程无此数据"
            elif action == "include":
                if target in excluded:
                    excluded.remove(target)
                msg = f"「{target}」取消排除"
            else:
                return False, "未知的配对操作", None

            self.mapping_ov = {"pairs": pairs, "excluded": excluded,
                               "confirmed": confirmed}

        try:
            mapping_ov.save(self.config_dir, self.mapping_ov)
        except OSError as e:
            return False, f"配对没能保存：{e}", None
        self._apply_mapping_ov()
        self._mapping_recalc()
        return True, msg, self.mapping_state()

    # ------------------------------------------------------------------
    def export_bundle(self):
        if not (self.checks or self.workbook_checks or getattr(self, "_validated", False)):
            raise RuntimeError("请先完成双源校验，再导出")
        cells_total = max(1, len(self.rows) * len(self.targets))
        ok = pend = empty = 0
        for r in self.rows:
            for t in self.targets:
                v = r["out"].get(t)
                st = r.get("prov", {}).get(t, {}).get("status", "confirmed")
                if v is None:
                    empty += 1
                    if st == "pending":
                        pend += 1
                else:
                    ok += 1
        ctx = {
            "project": self.sources_cfg["project"], "template": self.mapping["template"],
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "sources": self.src_info, "n_rows": len(self.rows),
            "layout_id": self.layout["layout_id"], "row_pattern": self.layout["row_pattern"],
            "map_stats": self.map_stats, "rule_stats": self.rule_stats, "checks": self.checks,
            "cells_total": cells_total, "cells_ok": ok,
            "cells_pending": pend, "cells_empty": empty,
        }
        return writer.export_pair(self.rows, self.targets, self.overrides, self.out_dir, ctx)

    # ------------------------------------------------------------------
    # 多表工作簿同步与全工程交叉校验（CHK-01 ~ CHK-06）
    def sync_workbook_sheets(self):
        """基于已解析主表与多源辅助分册，构建全局线路段注册表并刷新全部 9 张工作表与 CHK-01~08 校验。"""
        if not self.rows:
            return
        if not self.aux_sources and self.profile:
            self.aux_sources = discover.detect_aux_sources(
                self.profile.get("files") or [], self.data_root or "",
            )
        self.apply_onboarding_overrides()
        struct_rel = self.source_rel("struct")

        # 0) 优先解析《基本信息》并建立全局唯一 LineSegmentRegistry，保证全工作簿 9 表外键 100% 一致
        t_basic = time.time()
        self._emit_stream("stage_start", stage="workbook_basic", title="基本信息与线路段注册")
        self._emit_stream("ticker", stage="workbook_basic", text="正在从《施工图设计说明书》受控抽取线路段概况与运距地形…")
        man_src = self.aux_sources.get("manual")
        basic_rows = []
        if man_src and os.path.isfile(man_src["path"]):
            bres = basic_info_ext.parse_basic_info_pdf(
                man_src["path"], rel_path=man_src.get("rel", ""),
                cache_dir=self.cache_dir,
                llm_extract_fn=(self.llm_hooks or {}).get("basic_info"),
            )
            basic_rows = bres["rows"]
            self.store.set_sheet(
                "基本信息", basic_rows,
                missing_source="" if basic_rows else "说明书未匹配到线路概况段，请手动补充",
                source_files=bres["source_files"],
                meta=bres["meta"],
            )
        else:
            self.store.set_sheet("基本信息", [], missing_source="当前目录缺《施工图设计说明书》PDF")

        # 0b) 《基本信息》多源属性关系：《线路设备材料清册》P10 互校/兜底 + 《线路停电及转供电报告》发电机转供
        self._mat_intro = None
        mat_src0 = self.aux_sources.get("materials")
        if mat_src0 and os.path.isfile(mat_src0.get("path") or ""):
            try:
                self._mat_intro = parse_material_book_intro(
                    mat_src0["path"], rel_path=mat_src0.get("rel", ""), cache_dir=self.cache_dir,
                )
            except Exception as exc:  # noqa: BLE001
                self._emit_stream("finding", stage="workbook_basic", level="warn", sheet="基本信息",
                                  text=f"材料清册编制说明解析异常：{exc}")
        outage_info = None
        outage_src = self.aux_sources.get("outage")
        if outage_src and os.path.isfile(outage_src.get("path") or ""):
            self._emit_stream("ticker", stage="workbook_basic", text="正在从《线路停电及转供电报告》提取发电机转供台班与价格…")
            try:
                outage_info = outage_transfer_ext.parse_outage_transfer_pdf(
                    outage_src["path"], rel_path=outage_src.get("rel", ""), cache_dir=self.cache_dir,
                )
            except Exception as exc:  # noqa: BLE001
                self._emit_stream("finding", stage="workbook_basic", level="warn", sheet="基本信息",
                                  text=f"停电及转供电报告解析异常：{exc}")
        self._basic_rel_report = apply_basic_relations(
            self.store, mat_intro=self._mat_intro, outage_info=outage_info,
        )
        self.apply_onboarding_province()
        self.store.sync_project_metadata_and_links()
        basic_rows = self.store.get_sheet("基本信息").get("rows") or []
        if self._basic_rel_report.get("fallback_built"):
            self._emit_stream(
                "finding", stage="workbook_basic", level="info", sheet="基本信息",
                text=f"未检出《施工图设计说明书》，已由《线路设备材料清册》编制说明自动兜底构建 {len(basic_rows)} 个线路段",
            )
        if self._basic_rel_report.get("generator_vehicle_qty"):
            self._emit_stream(
                "finding", stage="workbook_basic", level="good", sheet="基本信息",
                text=f"已从《线路停电及转供电报告》提取发电车转供 {self._basic_rel_report['generator_vehicle_qty']:g} 台班",
            )

        self.segment_registry = LineSegmentRegistry.from_basic_and_towers(basic_rows, self.rows)
        self._sheet_summary_event("基本信息")
        sum_km = round(sum(
            float((r.get("out") or {}).get("线路亘长（km）"))
            for r in basic_rows
            if isinstance((r.get("out") or {}).get("线路亘长（km）"), (int, float))
        ), 3)
        if basic_rows:
            self._emit_stream(
                "finding", stage="workbook_basic", level="good", sheet="基本信息",
                text=f"建立全局线路段主数据：{len(basic_rows)} 个线路段（总亘长 {sum_km} km），9 表外键统一对齐",
            )
            # 捕获《基本信息》多源/量纲冲突红格并即时冒泡
            for r_idx, br in enumerate(basic_rows):
                provs = br.get("prov") or {}
                out = br.get("out") or {}
                for col_k, pv in provs.items():
                    if (pv or {}).get("status") == "conflict":
                        self._emit_stream(
                            "finding", stage="workbook_basic", level="conflict",
                            sheet="基本信息", row=r_idx, col=col_k,
                            text=f"捕获冲突：基本信息 · {col_k}（{out.get(col_k)}），建议点击裁决采纳",
                        )
                        break
        self._emit_stream(
            "stage_done", stage="workbook_basic",
            duration_ms=int((time.time() - t_basic) * 1000),
            summary=f"{len(basic_rows)} 个线路段" + (f" · 总亘长 {sum_km} km" if sum_km else ""),
        )

        # 1) 《杆塔明细表》V2 + 一源三表材料清册
        t_tm = time.time()
        self._emit_stream("stage_start", stage="workbook_tower_mat", title="杆塔明细与一源三表材料清册")
        self._emit_stream("ticker", stage="workbook_tower_mat", text="正在联动防雷接地、土壤电阻率与塔型库构建《杆塔明细表》…")
        tv2 = tower_v2.build_tower_sheet_v2(
            rows=self.rows,
            layout=self.layout,
            struct_rel=struct_rel,
            aux_sources=self.aux_sources,
            project_root=self.project_root,
            cache_dir=self.cache_dir,
            segment_registry=self.segment_registry,
            layout_profiles=self.layout_profiles,
            llm_crossing_fn=(self.llm_hooks or {}).get("crossing"),
        )
        self.store.set_sheet(
            "杆塔明细表", tv2["rows"],
            source_files=tv2["source_files"],
            meta=tv2["stats"],
        )
        self.store.excluded_gantries = tv2["excluded_gantries"]
        self._tower_v2_cache = tv2
        self._sheet_summary_event("杆塔明细表")
        if tv2["excluded_gantries"]:
            g_ids = "、".join(g.get("tower_id", "") for g in tv2["excluded_gantries"][:4])
            self._emit_stream(
                "finding", stage="workbook_tower_mat", level="info", sheet="杆塔明细表",
                text=f"自动剥离 {len(tv2['excluded_gantries'])} 基变电站门型构架（{g_ids}），不混入线路杆塔基数",
            )

        # 1b) 属性关系：《电气部分杆塔明细表》为主资料（接地型号/埋深、交叉跨越、转角与型号互校）
        self._elec_tower_report = self._apply_electrical_tower_relation()
        # 1c) 属性关系：《全线杆塔型式一览图》+《钢管杆结构图》（基础正面根开 mm→m、钢管杆实重与缺项全重补齐）
        self._tower_overview_report = self._apply_tower_overview_relation()

        # 2) 一源三表——《线路设备材料清册》→ 结构/电气/光缆设备材料表（同源 LineSegmentRegistry + 常规跨越统计）
        self._material_cache = None
        self._conv_crossings = []
        mat_src = self.aux_sources.get("materials")
        n_mat_total = 0
        if mat_src and os.path.isfile(mat_src["path"]):
            self._emit_stream("ticker", stage="workbook_tower_mat",
                              text=f"正在从《{mat_src.get('name', '设备材料清册')[:26]}》一源三表切分结构/电气/光缆材料…")
            mat_kwargs = {
                "rel_path": mat_src.get("rel", ""),
                "cache_dir": self.cache_dir,
                "segment_registry": self.segment_registry,
                "layout_profile": (self.layout_profiles or {}).get("materials"),
                "llm_classify_fn": (self.llm_hooks or {}).get("materials"),
            }
            try:
                _mat_params = inspect.signature(materials_ext.parse_materials_pdf).parameters
            except (TypeError, ValueError):
                _mat_params = {}
            _mat_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _mat_params.values())
            if "tower_rows" in _mat_params or _mat_var_kw:
                mat_kwargs["tower_rows"] = tv2["rows"]
            mres = materials_ext.parse_materials_pdf(mat_src["path"], **mat_kwargs)
            self._material_cache = mres
            self._conv_crossings = crossing_ext.parse_material_book_crossings(
                mat_src["path"], rel_path=mat_src.get("rel", ""), cache_dir=self.cache_dir,
            )
            struct_meta_in = dict(mres.get("benchmarks") or {})
            if isinstance(mres.get("per_project_struct_bench"), dict) and "per_project_struct_bench" not in struct_meta_in:
                struct_meta_in["per_project_struct_bench"] = mres["per_project_struct_bench"]
            self.store.set_sheet(
                "结构设备材料表", mres["structural_rows"],
                source_files=mres["source_files"], meta=struct_meta_in,
            )
            self._sheet_summary_event("结构设备材料表")
            # 2a-hs) 按结构清册钢材牌号回填《杆塔明细表》AQ 是否含高强钢 / AR 高强钢型号
            try:
                from .relation import tower_relations as _tower_rel_mod
                _hs_fn = getattr(_tower_rel_mod, "apply_tower_high_strength_relation", None)
                if callable(_hs_fn):
                    self._high_strength_report = _hs_fn(
                        self.store,
                        per_project_struct_bench=struct_meta_in.get("per_project_struct_bench"),
                    )
            except Exception:  # noqa: BLE001
                pass
            self.store.set_sheet(
                "电气设备材料表", mres["electrical_rows"],
                source_files=mres["source_files"],
                meta={"count": len(mres["electrical_rows"]), "conventional_crossings": len(self._conv_crossings)},
            )
            self._sheet_summary_event("电气设备材料表")
            self.store.set_sheet(
                "光缆设备材料表", mres["optical_rows"],
                source_files=mres["source_files"], meta={"count": len(mres["optical_rows"])},
            )
            self._sheet_summary_event("光缆设备材料表")
            # 2b) 多输入关系计算：每基地脚螺栓重（清册分回路总重 ÷ 同口径有效塔基数 → 回填《杆塔明细表》H 列）
            bolt_report = apply_anchor_bolt_relation(
                self.store,
                mres.get("struct_raw_items") or [],
                segment_registry=self.segment_registry,
            )
            self._anchor_bolt_report = bolt_report
            if bolt_report["filled"] or bolt_report["pending"] or bolt_report["conflicts"]:
                self._sheet_summary_event("杆塔明细表")
                computed_parts = [
                    f"{g['scope_label']} {g['per_tower_kg']:.2f} kg/基（{g['tower_count']}基）"
                    for g in bolt_report["groups"] if g["status"] == "computed"
                ]
                if computed_parts:
                    self._emit_stream(
                        "finding", stage="workbook_tower_mat", level="good", sheet="杆塔明细表",
                        text=f"按属性关系回填每基地脚螺栓重 {bolt_report['filled']} 基：" + "、".join(computed_parts),
                    )
                for g in bolt_report["groups"]:
                    if g["status"] != "computed":
                        self._emit_stream(
                            "finding", stage="workbook_tower_mat", level="warn", sheet="杆塔明细表",
                            text=f"地脚螺栓关系暂停计算（{g['scope_label']}）：{g['note']}",
                        )
            # 2c) 在线监测装置独立块（清册电气材料表在线监测条目 → 《杆塔明细表》BC:BF 独立游标 + 组件 SUM(BD)）
            _mon_kwargs = {"intro_summary": (self._mat_intro or {}).get("monitor_summary")}
            try:
                if "segment_registry" in inspect.signature(apply_online_monitor_relation).parameters:
                    _mon_kwargs["segment_registry"] = self.segment_registry
            except (TypeError, ValueError):
                pass
            mon_report = apply_online_monitor_relation(
                self.store,
                mres.get("electrical_rows") or [],
                **_mon_kwargs,
            )
            self._online_monitor_report = mon_report
            if mon_report["device_types"]:
                self._emit_stream(
                    "finding", stage="workbook_tower_mat", level="good", sheet="杆塔明细表",
                    text=(f"提取在线监测装置 {mon_report['device_types']} 类共 {mon_report['total_qty']} 套"
                          f"（已同步 {mon_report['components']} 项安装组件数量合计）"),
                )
            n_mat_total = len(mres["structural_rows"]) + len(mres["electrical_rows"]) + len(mres["optical_rows"])
            # 冒泡量纲保护 / 单位换算专业提示
            for r_idx, sr in enumerate(mres["structural_rows"]):
                pv = (sr.get("prov") or {}).get("数量（不含损耗）") or {}
                if pv.get("status") == "pending" and "量纲" in (pv.get("note") or ""):
                    mname = (sr.get("out") or {}).get("名称及规格") or "结构项"
                    self._emit_stream(
                        "finding", stage="workbook_tower_mat", level="warn",
                        sheet="结构设备材料表", row=r_idx, col="数量（不含损耗）",
                        text=f"拦截量纲差异：{mname} 原清册单位与模板不一致，已标黄待复核",
                    )
                    break
            km_cnt = sum(
                1 for er in mres["electrical_rows"]
                if any(
                    tag in ((er.get("prov") or {}).get("设计用量（不含损耗）") or {}).get("formula_trace", "")
                    for tag in ("m→km", "m→千米")
                )
            )
            if km_cnt:
                self._emit_stream(
                    "finding", stage="workbook_tower_mat", level="info", sheet="电气设备材料表",
                    text=f"架空导地线已完成 {km_cnt} 项 m→km 换算并严格剥离施工损耗与备用量",
                )
        else:
            for sname in ("结构设备材料表", "电气设备材料表", "光缆设备材料表"):
                self.store.set_sheet(sname, [], missing_source="当前目录缺设备材料清册 PDF")
                self._sheet_summary_event(sname)
        self._emit_stream(
            "stage_done", stage="workbook_tower_mat",
            duration_ms=int((time.time() - t_tm) * 1000),
            summary=f"有效杆塔 {len(tv2['rows'])} 基 · 三表材料 {n_mat_total} 项",
        )

        # 3) 《串型汇总表》+《基础明细表》与《基础库》+《勘测信息一览表》（先建基础再建勘测以支撑云南 2021 占地联动）
        t_sf = time.time()
        self._emit_stream("stage_start", stage="workbook_str_fdn", title="串型汇总、勘测土质与基础库联动")
        self._emit_stream("ticker", stage="workbook_str_fdn", text="正在融合电气杆塔明细表与材料清册生成《串型汇总表》…")
        n_str = 0
        elec_tower_data = getattr(self, "_elec_tower_data", None)
        if self._material_cache or (isinstance(elec_tower_data, dict) and elec_tower_data.get("towers")):
            str_kwargs = {
                "llm_classifications": (self._material_cache or {}).get("llm_classifications"),
            }
            try:
                _str_params = inspect.signature(strings_ext.build_strings_sheet).parameters
            except (TypeError, ValueError):
                _str_params = {}
            if "elec_tower_data" in _str_params:
                str_kwargs["elec_tower_data"] = elec_tower_data
            if "tower_rows" in _str_params:
                str_kwargs["tower_rows"] = tv2["rows"]
            if "basic_rows" in _str_params:
                str_kwargs["basic_rows"] = basic_rows
            if "segment_registry" in _str_params:
                str_kwargs["segment_registry"] = self.segment_registry
            sres = strings_ext.build_strings_sheet(
                (self._material_cache or {}).get("electrical_rows") or [],
                (self._material_cache or {}).get("optical_rows") or [],
                **str_kwargs,
            )
            n_str = len(sres["rows"])
            self.store.set_sheet(
                "串型汇总表", sres["rows"],
                source_files=sres.get("source_files") or [], meta=sres.get("meta") or {},
            )
        else:
            self.store.set_sheet("串型汇总表", [], missing_source="当前目录缺电气杆塔明细表及设备材料清册 PDF，无法汇总串型")
        self._sheet_summary_event("串型汇总表")

        # 4) 《基础明细表》与《基础库》（常规管线保持 skip_foundation_library=True 快速运行，支持按需触发详图解析）
        self._emit_stream("ticker", stage="workbook_str_fdn", text="正在提取 4 腿《基础明细表》与首卷护壁/声波透射配置…")
        fdn_detail_specs = {}
        retaining_walls = {}
        snote_src = (self.aux_sources or {}).get("struct_note")
        if snote_src and os.path.isfile(snote_src.get("path") or ""):
            try:
                retaining_walls = foundation_detail_ext.parse_retaining_wall_pdf(
                    snote_src["path"], rel_path=snote_src.get("rel", ""), cache_dir=self.cache_dir,
                )
            except Exception as exc:  # noqa: BLE001
                self._emit_stream("finding", stage="workbook_str_fdn", level="warn", sheet="基础明细表",
                                  text=f"护壁工程量明细表解析异常：{exc}")
        struct_abs = _resolve(self.data_root, struct_rel) if (self.data_root and struct_rel) else None
        default_outcrop_m = foundation_detail_ext.detect_default_outcrop_m(struct_abs, cache_dir=self.cache_dir) if struct_abs else None

        aux_rules = load_aux_rules()
        fdn_rules = aux_rules.get("foundation") or {}
        preserve_variants = bool(fdn_rules.get("preserve_bracketed_variants", True))
        auto_extract_drawings = bool(fdn_rules.get("auto_extract_when_drawings_present", True))
        valid_fdn_detail_files = [
            f for f in ((self.aux_sources or {}).get("fdn_details") or [])
            if isinstance(f, dict) and f.get("path") and os.path.isfile(str(f["path"]))
        ]
        has_fdn_drawings = bool(valid_fdn_detail_files)

        manual_lib_only = bool(SHEET_SCHEMAS.get("基础库", {}).get("manual_template_only"))
        fdn_kwargs = {
            "tower_v2_rows": tv2["rows"],
            "layout": self.layout,
            "struct_rel": struct_rel,
            "project_root": self.project_root,
            "fdn_detail_specs": fdn_detail_specs,
            "retaining_walls": retaining_walls,
            "default_outcrop_m": default_outcrop_m,
        }
        try:
            _fdn_params = inspect.signature(foundation_ext.build_foundation_sheets).parameters
        except (TypeError, ValueError):
            _fdn_params = {}
        _fdn_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _fdn_params.values())
        if "skip_foundation_library" in _fdn_params or _fdn_var_kw:
            fdn_kwargs["skip_foundation_library"] = manual_lib_only
        if "preserve_bracketed_variants" in _fdn_params or _fdn_var_kw:
            fdn_kwargs["preserve_bracketed_variants"] = preserve_variants
        if "struct_pdf_path" in _fdn_params and struct_abs and os.path.isfile(struct_abs):
            fdn_kwargs["struct_pdf_path"] = struct_abs
        if "notes_pdf_path" in _fdn_params and snote_src and os.path.isfile(snote_src.get("path") or ""):
            fdn_kwargs["notes_pdf_path"] = snote_src["path"]
        if "cache_dir" in _fdn_params:
            fdn_kwargs["cache_dir"] = self.cache_dir

        fres = foundation_ext.build_foundation_sheets(**fdn_kwargs)
        lib_rows_built = [] if manual_lib_only else list(fres.get("lib_rows") or [])
        lib_meta = dict(fres.get("meta") or {})
        if manual_lib_only:
            lib_meta["manual_template_only"] = True
            lib_meta["mode"] = "manual_template_only"
        else:
            lib_meta["mode"] = "auto_extracted" if lib_rows_built else "manual_template_only"
        lib_meta["has_detail_drawings"] = has_fdn_drawings
        self.store.set_sheet(
            "基础明细表", fres["detail_rows"],
            source_files=fres["source_files"], meta=fres["meta"],
        )
        self.store.set_sheet(
            "基础库", lib_rows_built,
            source_files=[] if manual_lib_only else fres["source_files"],
            meta=lib_meta,
        )
        # 双模自动提取：若目录中检出《基础施工图》且规则开启 auto_extract_when_drawings_present，自动提取进入 auto_extracted 模式
        if has_fdn_drawings and auto_extract_drawings:
            self._emit_stream("ticker", stage="workbook_str_fdn", text=f"检出 {len(valid_fdn_detail_files)} 份基础施工图，正在自动解析《基础库》…")
            try:
                detail_result = self.parse_foundation_details_on_demand(
                    vlm_gateway=getattr(self, "vlm_gateway", None),
                    _recompute_checks=False,
                )
                if not detail_result.get("ok"):
                    self._emit_stream("finding", stage="workbook_str_fdn", level="warn", sheet="基础库",
                                      text=detail_result.get("message") or "基础详图未成功解析，请核对图纸")
            except Exception as exc:  # noqa: BLE001
                self._emit_stream("finding", stage="workbook_str_fdn", level="warn", sheet="基础库",
                                  text=f"基础施工图自动解析降级为空库模式：{exc}")
            lib_sd_after = self.store.get_sheet("基础库") or {}
            lib_rows_built = list(lib_sd_after.get("rows") or [])
            lib_meta = dict(lib_sd_after.get("meta") or {})
        effective_manual_only = manual_lib_only and not (
            str(lib_meta.get("mode") or "") == "auto_extracted" and bool(lib_rows_built)
        )
        foundation_ext.recalc_foundation_links(self.store)
        self._sheet_summary_event("基础明细表")
        self._sheet_summary_event("基础库")

        # 5) 《勘测信息一览表》（传入说明书/电气塔位经过地名/基本信息/基础明细与基础库）
        self._emit_stream("ticker", stage="workbook_str_fdn", text="正在构建《勘测信息一览表》逐塔土质分层与云南2021占地…")
        design_stage0 = next(
            (str((br.get("out") or {}).get("设计阶段") or "").strip() for br in basic_rows if (br.get("out") or {}).get("设计阶段")),
            "",
        )
        surv_kwargs = {
            "survey_src": self.aux_sources.get("survey"),
            "tower_rows": tv2["rows"],
            "rho_records": tv2.get("rho_records") or {},
            "rho_rel": (self.aux_sources.get("rho") or {}).get("rel", ""),
            "cache_dir": self.cache_dir,
            "llm_soil_fn": (self.llm_hooks or {}).get("survey"),
        }
        try:
            _surv_params = inspect.signature(survey_ext.build_survey_sheet).parameters
        except (TypeError, ValueError):
            _surv_params = {}
        if "design_stage" in _surv_params:
            surv_kwargs["design_stage"] = design_stage0
        if "manual_src" in _surv_params:
            surv_kwargs["manual_src"] = self.aux_sources.get("manual")
        if "elec_tower_data" in _surv_params:
            surv_kwargs["elec_tower_data"] = elec_tower_data
        if "basic_rows" in _surv_params:
            surv_kwargs["basic_rows"] = basic_rows
        if "foundation_rows" in _surv_params:
            surv_kwargs["foundation_rows"] = fres["detail_rows"]
        if "foundation_lib_rows" in _surv_params:
            surv_kwargs["foundation_lib_rows"] = lib_rows_built
        surv_res = survey_ext.build_survey_sheet(**surv_kwargs)
        self.store.set_sheet(
            "勘测信息一览表", surv_res["rows"],
            missing_source=surv_res["missing_source"],
            source_files=surv_res["source_files"],
            meta=surv_res["meta"],
        )
        self._sheet_summary_event("勘测信息一览表")
        if surv_res["missing_source"]:
            self._emit_stream(
                "finding", stage="workbook_str_fdn", level="warn", sheet="勘测信息一览表",
                text=surv_res["missing_source"],
            )

        if effective_manual_only:
            self._emit_stream(
                "finding", stage="workbook_str_fdn", level="good", sheet="基础明细表",
                text=f"已提取 {len(fres['detail_rows'])} 基《基础明细表》；《基础库》按规范免自动提取（支持一键解析基础施工图或模板手动维护）",
            )
            self._emit_stream(
                "stage_done", stage="workbook_str_fdn",
                duration_ms=int((time.time() - t_sf) * 1000),
                summary=f"串型 {n_str} · 勘测 {len(surv_res['rows'])} · 基础明细 {len(fres['detail_rows'])} 基",
            )
        else:
            level, progress_text = _foundation_progress(self.store.get_sheet("基础明细表")["rows"], len(lib_rows_built))
            self._emit_stream(
                "finding", stage="workbook_str_fdn", level=level, sheet="基础库", text=progress_text,
            )
            self._emit_stream(
                "stage_done", stage="workbook_str_fdn",
                duration_ms=int((time.time() - t_sf) * 1000),
                summary=f"串型 {n_str} · 勘测 {len(surv_res['rows'])} · {progress_text}",
            )

        self.store.sync_project_metadata_and_links()
        _call_apply_survey_relations(self.store, elec_tower_data=elec_tower_data)
        self.recompute_workbook_checks()

    def parse_foundation_details_on_demand(
        self, *, models=None, project_id=None, vlm_gateway=None, _recompute_checks: bool = True
    ) -> dict:
        """按需触发《第二卷 基础施工图PDF》详图解析并写入《基础库》（双模切换：模板免提 → 自动提取），严禁覆盖人工修订格。"""
        if not self.aux_sources and self.profile:
            self.aux_sources = discover.detect_aux_sources(
                self.profile.get("files") or [], self.data_root or "",
            )
        fdn_files = list((self.aux_sources or {}).get("fdn_details") or [])
        valid_files = [
            f for f in fdn_files
            if isinstance(f, dict) and f.get("path") and os.path.isfile(str(f["path"]))
        ]
        lib_sd = self.store.get_sheet("基础库")
        lib_rows = lib_sd.setdefault("rows", [])
        lib_meta = lib_sd.setdefault("meta", {})
        if not valid_files:
            return {
                "ok": True,
                "added_rows": 0,
                "updated_rows": 0,
                "total_rows": len(lib_rows),
                "message": "当前资料目录未检出《基础施工图》PDF，基础库保持模板手动模式（可点击「一键带入已引用型号」后补录或粘贴）",
                "checks": list(self.workbook_checks or []),
            }

        # 收集目标基础型号（按 foundation_ext.build_foundation_library_rows 契约构造 dict[str, list] 映射与护壁型号集）
        filter_models = {
            str(m).strip().replace("（", "(").replace("）", ")").upper()
            for m in (models or [])
            if str(m or "").strip()
        }
        unique_models_map: dict[str, list] = {}
        unique_models_disp: list[str] = []
        models_with_wall: set[str] = set()
        proj_ids_by_model: dict[str, list[str]] = {}
        fdn_det_rows = (self.store.get_sheet("基础明细表") or {}).get("rows") or []
        for fr in fdn_det_rows:
            f_pid = str(fr.get("project_id") or "").strip()
            if project_id and f_pid and f_pid != str(project_id).strip():
                continue
            fout = fr.get("out") or {}
            fprov = fr.get("prov") or {}
            for lg in ("A", "B", "C", "D"):
                raw = str(fout.get(f"基础型号.{lg}腿") or "").strip().replace("（", "(").replace("）", ")")
                if not raw:
                    continue
                up = raw.upper()
                if filter_models and up not in filter_models:
                    continue
                if up not in unique_models_map:
                    unique_models_map[up] = []
                    unique_models_disp.append(raw)
                evs_leg = (fprov.get(f"基础型号.{lg}腿") or {}).get("evidences") or []
                for ev_it in evs_leg:
                    if isinstance(ev_it, dict) and len(unique_models_map[up]) < 4:
                        if ev_it not in unique_models_map[up]:
                            unique_models_map[up].append(ev_it)
                w_conc = fout.get(f"有筋护壁砼.{lg}腿")
                if isinstance(w_conc, (int, float)) and not isinstance(w_conc, bool) and float(w_conc) > 0:
                    models_with_wall.add(up)
                    models_with_wall.add(up.split("(", 1)[0].strip())
                if f_pid:
                    proj_ids_by_model.setdefault(up, [])
                    if f_pid not in proj_ids_by_model[up]:
                        proj_ids_by_model[up].append(f_pid)
        for lr in lib_rows:
            raw = str((lr.get("out") or {}).get("基础型号") or "").strip().replace("（", "(").replace("）", ")")
            up = raw.upper()
            if raw and (not filter_models or up in filter_models) and up not in unique_models_map:
                evs_lr = ((lr.get("prov") or {}).get("基础型号") or {}).get("evidences") or []
                unique_models_map[up] = [e for e in evs_lr[:4] if isinstance(e, dict)]
                unique_models_disp.append(raw)

        # 提取基础代号图例字典（供未知前缀基础类型精准推断）
        legend_map: dict[str, str] = {}
        parse_legend_fn = getattr(foundation_detail_ext, "parse_foundation_type_legend", None)
        if callable(parse_legend_fn):
            snote_src = (self.aux_sources or {}).get("struct_note")
            struct_rel_l = self.source_rel("struct")
            struct_abs_l = _resolve(self.data_root, struct_rel_l) if (self.data_root and struct_rel_l) else None
            for cand_pdf in (
                (snote_src.get("path") if isinstance(snote_src, dict) else None),
                struct_abs_l,
            ):
                if cand_pdf and os.path.isfile(str(cand_pdf)):
                    try:
                        l_res = parse_legend_fn(str(cand_pdf), cache_dir=self.cache_dir)
                        if isinstance(l_res, dict) and l_res:
                            legend_map.update(l_res)
                    except Exception as exc:  # noqa: BLE001
                        _LOG.warning("parse_foundation_type_legend(%s) failed: %s", cand_pdf, exc)

        std_lib = {}
        load_std_fn = getattr(foundation_ext, "load_std_foundation_lib", None)
        if callable(load_std_fn):
            try:
                std_lib = load_std_fn(self.project_root, include_static_csv=False) or {}
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("load_std_foundation_lib failed: %s", exc)
                std_lib = {}

        # 调用 foundation_detail_ext 解析基础详图 PDF
        detail_specs: dict = {}
        grid_events = []

        def detail_progress(index, total, code):
            self._emit_stream("ticker", stage="workbook_str_fdn",
                              text=f"基础详图 OCR {index}/{total} · {code}，正在核对单位与材料分项")

        parse_batch = getattr(foundation_detail_ext, "parse_foundation_detail_pdfs", None)
        if callable(parse_batch):
            try:
                sig = inspect.signature(parse_batch).parameters
                has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.values())
                pkw = {}
                if "cache_dir" in sig or has_var_kw:
                    pkw["cache_dir"] = self.cache_dir
                if ("vlm_gateway" in sig or has_var_kw) and vlm_gateway is not None:
                    pkw["vlm_gateway"] = vlm_gateway
                    if "use_vlm" in sig or has_var_kw:
                        pkw["use_vlm"] = True
                if "grid_events" in sig:
                    pkw["grid_events"] = grid_events
                if "progress_cb" in sig:
                    pkw["progress_cb"] = detail_progress
                res_specs = parse_batch(valid_files, **pkw)
                if isinstance(res_specs, dict):
                    detail_specs = res_specs
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "added_rows": 0,
                    "updated_rows": 0,
                    "total_rows": len(lib_rows),
                    "message": f"基础施工图解析失败：{exc}",
                    "checks": list(self.workbook_checks or []),
                }
        else:
            parse_one = getattr(foundation_detail_ext, "parse_foundation_detail_pdf", None)
            if callable(parse_one):
                for vf in valid_files:
                    try:
                        one = parse_one(vf["path"], rel_path=vf.get("rel", ""), cache_dir=self.cache_dir)
                        if isinstance(one, dict):
                            detail_specs.update(one)
                    except Exception as exc:  # noqa: BLE001
                        _LOG.warning("parse_foundation_detail_pdf(%s) failed: %s", vf.get("rel"), exc)
                        continue

        # 使用 foundation_ext.build_foundation_library_rows（完整保留 47 列尺寸与来源详图 evidences），禁止静默吞错
        built_rows: list[dict] = []
        built_meta: dict = {}
        build_fn = getattr(foundation_ext, "build_foundation_library_rows", None)
        if callable(build_fn):
            try:
                sig = inspect.signature(build_fn).parameters
                has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.values())
                bkw: dict = {"unique_models": unique_models_map}
                if "detail_specs" in sig or has_var_kw:
                    bkw["detail_specs"] = detail_specs
                if "std_lib" in sig or has_var_kw:
                    bkw["std_lib"] = std_lib
                if "models_with_wall" in sig or has_var_kw:
                    bkw["models_with_wall"] = models_with_wall
                if "legend_map" in sig or has_var_kw:
                    bkw["legend_map"] = legend_map
                if "rules_cfg" in sig or has_var_kw:
                    bkw["rules_cfg"] = load_aux_rules()
                if "project_ids_by_model" in sig or has_var_kw:
                    bkw["project_ids_by_model"] = proj_ids_by_model
                ret = build_fn(**bkw)
                if isinstance(ret, tuple) and len(ret) >= 1:
                    built_rows = list(ret[0] or [])
                    if len(ret) >= 2 and isinstance(ret[1], dict):
                        built_meta = dict(ret[1])
                elif isinstance(ret, list):
                    built_rows = list(ret)
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("build_foundation_library_rows failed: %s", exc, exc_info=True)
                self._emit_stream(
                    "finding", stage="workbook_str_fdn", level="warn", sheet="基础库",
                    text=f"基础库 47 列详图构建异常（已记录日志并降级回退）：{exc}",
                )
                built_rows = []
        if not built_rows and detail_specs:
            # 轻量回退：仅当 build_foundation_library_rows 不可用或异常时启用
            target_models = unique_models_disp or sorted(detail_specs.keys())
            for m_disp in target_models:
                m_up = m_disp.upper()
                m_base = m_up.split("(")[0].strip()
                spec = detail_specs.get(m_up) or detail_specs.get(m_base)
                if not isinstance(spec, dict):
                    continue
                out_m = {"基础型号": m_disp}
                prov_m = {"基础型号": make_prov("extract", conf=0.98, status="confirmed", machine_value=m_disp)}
                for src_k, dst_k in (
                    ("fdn_type", "基础类型"),
                    ("基础类型", "基础类型"),
                    ("concrete_m3", "基础.砼量(m³)"),
                    ("基础.砼量(m³)", "基础.砼量(m³)"),
                    ("hrb400_kg", "基础钢筋量（kg）.HRB400"),
                    ("基础钢筋量（kg）.HRB400", "基础钢筋量（kg）.HRB400"),
                    ("hpb300_kg", "基础钢筋量（kg）.HPB300"),
                    ("基础钢筋量（kg）.HPB300", "基础钢筋量（kg）.HPB300"),
                    ("concrete_grade", "混凝土标号"),
                    ("混凝土标号", "混凝土标号"),
                ):
                    if spec.get(src_k) not in (None, "") and dst_k not in out_m:
                        out_m[dst_k] = spec[src_k]
                        prov_m[dst_k] = make_prov(
                            "extract", conf=float(spec.get("conf") or 0.9),
                            status=str(spec.get("status") or ("confirmed" if spec.get("verified") and m_up == m_base else "pending")),
                            machine_value=spec[src_k],
                            note=str(spec.get("note") or "基础施工图解析提取"),
                        )
                built_rows.append({"row_id": m_disp, "base_model": m_base, "out": out_m, "prov": prov_m})

        existing_by_key = {
            str((lr.get("out") or {}).get("基础型号") or "").strip().replace("（", "(").replace("）", ")").upper(): lr
            for lr in lib_rows
            if (lr.get("out") or {}).get("基础型号")
        }
        added_rows = 0
        updated_rows = 0
        grid_conflicts = {event["model"]: event["reason"] for event in grid_events if event["status"] == "conflict"}
        for br in built_rows:
            b_out = br.get("out") or {}
            b_prov = br.get("prov") or {}
            m_key = str(b_out.get("基础型号") or "").strip().replace("（", "(").replace("）", ")").upper()
            if not m_key:
                continue
            reason = grid_conflicts.get(m_key)
            if not reason and m_key not in detail_specs:
                reason = grid_conflicts.get(m_key.split("(", 1)[0])
            if reason:
                for field in ("基础.砼量(m³)", "基础钢筋量（kg）.HRB400", "基础钢筋量（kg）.HPB300", "混凝土标号"):
                    b_out[field] = None
                    b_prov[field] = make_prov("extract", status="conflict", conf=0.0,
                                              machine_value=None, note=f"详图识别冲突，需人工复核。{reason}")
            if m_key not in existing_by_key:
                lib_rows.append(br)
                existing_by_key[m_key] = br
                added_rows += 1
            else:
                cur = existing_by_key[m_key]
                cur_out = cur.setdefault("out", {})
                cur_prov = cur.setdefault("prov", {})
                changed_any = False
                for col_k, col_v in b_out.items():
                    if col_k in ("基础型号", "所属单项工程"):
                        continue
                    if is_human_protected(cur_prov.get(col_k)):
                        continue
                    if reason and (b_prov.get(col_k) or {}).get("status") == "conflict":
                        if cur_out.get(col_k) is not None or cur_prov.get(col_k) != b_prov[col_k]:
                            cur_out[col_k] = None
                            cur_prov[col_k] = copy.deepcopy(b_prov[col_k])
                            changed_any = True
                        continue
                    if col_v not in (None, ""):
                        b_pv = b_prov.get(col_k)
                        cur_pv = cur_prov.get(col_k) or {}
                        need_ev_refresh = bool(
                            isinstance(b_pv, dict)
                            and b_pv.get("evidences")
                            and (not cur_pv.get("evidences") or (
                                col_k in ("基础类型", "混凝土标号") and
                                (cur_pv.get("status"), cur_pv.get("method")) != (b_pv.get("status"), b_pv.get("method"))
                            ) or (
                                any(e.get("engine") == "rapid_onnx_grid" for e in b_pv["evidences"])
                                and b_pv != cur_pv
                            ))
                        )
                        if cur_out.get(col_k) != col_v or need_ev_refresh:
                            cur_out[col_k] = col_v
                            if col_k in b_prov:
                                cur_prov[col_k] = copy.deepcopy(b_prov[col_k])
                            changed_any = True
                    elif cur_out.get(col_k) in (None, "") and isinstance(b_prov.get(col_k), dict):
                        if b_prov[col_k].get("status") == "pending" and (cur_prov.get(col_k) or {}).get("status") != "pending":
                            cur_prov[col_k] = copy.deepcopy(b_prov[col_k])
                            changed_any = True
                if br.get("base_model") and not cur.get("base_model"):
                    cur["base_model"] = br["base_model"]
                if br.get("project_ids") and not cur.get("project_ids"):
                    cur["project_ids"] = list(br["project_ids"])
                if changed_any:
                    updated_rows += 1

        if added_rows or updated_rows or lib_rows:
            lib_meta.update(built_meta)
            lib_meta["unique_models"] = len(lib_rows)
            lib_meta["mode"] = "auto_extracted"
            lib_meta["manual_template_only"] = False
            lib_meta["has_detail_drawings"] = True
            lib_sd["source_files"] = sorted({
                *(lib_sd.get("source_files") or []),
                *(str(vf.get("rel") or vf.get("name") or "") for vf in valid_files if vf.get("rel") or vf.get("name")),
            })
            if hasattr(self.store, "bump_revision"):
                self.store.bump_revision()
        foundation_ext.recalc_foundation_links(self.store)
        if _recompute_checks:
            self.store.sync_project_metadata_and_links()
            _call_recalc_survey_land(self.store, project_id=project_id)
            self.recompute_workbook_checks()
        direct = [spec for spec in detail_specs.values() if not spec.get("alias_of")]
        pending = [e for e in grid_events if e["status"] == "ocr_pending"]
        conflicts = [e for e in grid_events if e["status"] == "conflict"]
        errors = [e for e in grid_events if e["status"] == "error"]
        unreadable = sum(bool(e.get("cushion_unreadable")) for e in pending)
        summary = {
            "files": len(valid_files), "parsed_models": len(direct), "grid_candidates": len(pending),
            "grid_conflicts": len(conflicts), "grid_errors": len(errors), "cushion_unreadable": unreadable,
        }
        keys = ("基础.砼量(m³)", "基础钢筋量（kg）.HRB400", "基础钢筋量（kg）.HPB300")
        missing, borrowed = [], []
        for row in lib_rows:
            out = row.get("out") or {}
            model = str(out.get("基础型号") or "").strip().replace("（", "(").replace("）", ")").upper()
            if not model:
                continue
            if any(out.get(key) in (None, "") for key in keys):
                missing.append(model)
            elif "(" in model and model not in detail_specs and model.split("(")[0] in detail_specs:
                if any(not is_human_protected((row.get("prov") or {}).get(key)) for key in keys):
                    borrowed.append(model)
        summary.update(missing_models=missing, base_reference_models=borrowed)
        lib_meta["detail_parse"] = {**summary, "grid_events": grid_events}
        msg = (f"已扫描 {len(valid_files)} 份基础施工图，识别 {len(direct)} 个详图型号，"
               f"新增 {added_rows} 型、更新 {updated_rows} 型，当前基础库共 {len(lib_rows)} 型")
        if grid_events:
            msg += (f"。逐格识别 {len(pending)} 页为单源待核，垫层未读清 {unreadable} 页，"
                    f"冲突拦截 {len(conflicts)} 页，引擎异常 {len(errors)} 页")
        if borrowed:
            msg += f"。{len(borrowed)} 个埋深变体需核对母图适用性"
        if missing:
            msg += f"。缺参 {len(missing)} 型，请核对 " + "、".join(missing[:3])
        if conflicts:
            msg += "。请核对 " + "、".join(f"{e['model']}（{e['reason']}）" for e in conflicts[:3])
        self._emit_stream("finding", stage="workbook_str_fdn", sheet="基础库",
                          level="warn" if grid_events or not direct else "info", text=msg)
        return {
            "ok": True,
            "detail_parse": summary,
            "added_rows": added_rows,
            "updated_rows": updated_rows,
            "total_rows": len(lib_rows),
            "message": msg,
            "checks": list(self.workbook_checks or []),
        }

    def apply_unassigned_struct_split(self, *, template_rows=None) -> dict:
        """一键按建议权重将《结构设备材料表》混编未分配余量（unassigned_qty > 0）拆分落位至各单项工程 by_project。"""
        from .template_writer import compute_unassigned_struct_suggestions

        suggestions = compute_unassigned_struct_suggestions(self.store)
        target_trs: set[int] | None = None
        if template_rows is not None:
            parsed_trs: set[int] = set()
            for item in template_rows:
                s = str(item or "").strip().lstrip("Rr")
                if s.isdigit():
                    parsed_trs.add(int(s))
            target_trs = parsed_trs

        struct_sd = self.store.get_sheet("结构设备材料表") or {}
        struct_rows = struct_sd.get("rows") or []
        row_by_tr: dict[int, dict] = {}
        row_by_id: dict[str, dict] = {}
        for idx, sr in enumerate(struct_rows):
            tr_v = sr.get("template_row")
            if tr_v is not None:
                try:
                    row_by_tr[int(tr_v)] = sr
                except (TypeError, ValueError):
                    pass
            rid = str(sr.get("row_id") or "").strip()
            if rid:
                row_by_id[rid] = sr

        updated_rows = 0
        split_items: list[dict] = []
        skipped_protected: list[dict] = []

        for sug in suggestions:
            tr_no = int(sug.get("template_row") or 0)
            if target_trs is not None and tr_no not in target_trs:
                continue
            unassigned = float(sug.get("unassigned_qty") or 0.0)
            if unassigned <= 1e-6:
                continue
            sr = row_by_tr.get(tr_no) or row_by_id.get(str(sug.get("row_id") or "").strip())
            if sr is None:
                continue

            so = sr.setdefault("out", {})
            sprov = sr.setdefault("prov", {})
            if is_human_protected(sprov.get("数量（不含损耗）")) or is_human_protected(sprov.get("by_project")):
                skipped_protected.append({
                    "row_id": str(sug.get("row_id") or ""),
                    "template_row": tr_no,
                    "name": sug.get("name") or "",
                    "reason": "human_protected",
                })
                continue

            allocs = list(sug.get("suggestions") or [])
            if not allocs:
                continue

            by_proj = sr.get("by_project") if isinstance(sr.get("by_project"), dict) else {}
            # 保护已人工锁定的单工程条目，仅对未锁定工程按比例归一化分配余量
            unprotected_allocs = []
            for al in allocs:
                pid = str(al.get("project_id") or "").strip()
                if not pid:
                    continue
                prev_ent = by_proj.get(pid)
                if isinstance(prev_ent, dict) and (
                    is_human_protected(prev_ent.get("prov"))
                    or prev_ent.get("method") == "manual"
                    or prev_ent.get("actor") == "human"
                    or prev_ent.get("protected")
                ):
                    continue
                unprotected_allocs.append(al)

            if not unprotected_allocs:
                skipped_protected.append({
                    "row_id": str(sug.get("row_id") or ""),
                    "template_row": tr_no,
                    "name": sug.get("name") or "",
                    "reason": "all_projects_human_protected",
                })
                continue

            weight_sum = sum(max(0.0, float(a.get("weight_ratio") or 0.0)) for a in unprotected_allocs)
            if weight_sum <= 1e-9:
                norm_weights = [1.0 / len(unprotected_allocs)] * len(unprotected_allocs)
            else:
                norm_weights = [max(0.0, float(a.get("weight_ratio") or 0.0)) / weight_sum for a in unprotected_allocs]

            # 精确余量配平，确保各工程增量之和严格等于 unassigned（防 CHK-06 舍入漂移）
            added_qtys: list[float] = []
            running_sum = 0.0
            last_pos_idx = len(unprotected_allocs) - 1
            for i_w in range(len(unprotected_allocs) - 1, -1, -1):
                if norm_weights[i_w] > 0:
                    last_pos_idx = i_w
                    break
            for i_w, w_val in enumerate(norm_weights):
                if i_w == last_pos_idx:
                    q_part = round(max(0.0, unassigned - running_sum), 4)
                else:
                    q_part = round(unassigned * w_val, 3)
                    running_sum += q_part
                added_qtys.append(q_part)

            basis_label = str(sug.get("basis_label") or "建议权重")
            unit_str = str(sug.get("unit") or so.get("单位") or "")
            default_sup = str(so.get("供货方") or "").strip()
            trace_parts: list[str] = []
            item_allocs_out: list[dict] = []

            for al, w_val, add_q in zip(unprotected_allocs, norm_weights, added_qtys):
                pid = str(al.get("project_id") or "").strip()
                pname = str(al.get("project_name") or pid).strip()
                prev_ent = by_proj.get(pid) if isinstance(by_proj.get(pid), dict) else {}
                prev_qty = float(prev_ent["qty"]) if isinstance(prev_ent.get("qty"), (int, float)) and not isinstance(prev_ent.get("qty"), bool) else 0.0
                new_qty = round(prev_qty + add_q, 4)
                sup = str(prev_ent.get("supplier") or default_sup).strip()
                part_trace = f"{basis_label}({w_val * 100:.1f}%)拆分未分配余量 {unassigned:g}{unit_str} → +{add_q:g}{unit_str}"
                prev_trace = str(prev_ent.get("trace") or "").strip()
                by_proj[pid] = {
                    **prev_ent,
                    "qty": new_qty,
                    "supplier": sup,
                    "status": "pending",
                    "weight_ratio": round(w_val, 4),
                    "basis": str(sug.get("basis") or ""),
                    "basis_label": basis_label,
                    "formula_trace": part_trace,
                    "trace": f"{prev_trace}；{part_trace}" if prev_trace else part_trace,
                }
                trace_parts.append(f"{pname}={new_qty:g}{unit_str}({w_val * 100:.1f}%)")
                item_allocs_out.append({
                    "project_id": pid,
                    "project_name": pname,
                    "weight_ratio": round(w_val, 4),
                    "added_qty": add_q,
                    "qty": new_qty,
                    "status": "pending",
                })

            sr["by_project"] = by_proj
            sr["unassigned_qty"] = 0.0
            full_trace = f"{basis_label}一键拆分未分配余量 {unassigned:g}{unit_str}：" + "；".join(trace_parts)
            cur_pv = sprov.get("数量（不含损耗）") if isinstance(sprov.get("数量（不含损耗）"), dict) else {}
            sprov["数量（不含损耗）"] = {
                **cur_pv,
                "method": cur_pv.get("method") or "derive",
                "conf": min(float(cur_pv.get("conf") or 0.85), 0.85),
                "status": "pending",
                "machine_value": cur_pv.get("machine_value", so.get("数量（不含损耗）")),
                "formula_trace": full_trace,
                "note": f"已按{basis_label}一键拆分未分配余量至各单项工程（待造价员核对签认）",
            }
            updated_rows += 1
            split_items.append({
                "row_id": str(sug.get("row_id") or ""),
                "template_row": tr_no,
                "name": sug.get("name") or "",
                "spec": sug.get("spec") or "",
                "unit": unit_str,
                "unassigned_qty": round(unassigned, 4),
                "basis": str(sug.get("basis") or ""),
                "basis_label": basis_label,
                "formula_trace": full_trace,
                "allocations": item_allocs_out,
            })

        _sync_struct_meta_from_rows(self.store)
        struct_sd.setdefault("meta", {})["unassigned_struct_suggestions"] = compute_unassigned_struct_suggestions(self.store)
        self.store.sync_project_metadata_and_links()
        self.workbook_checks = self.recompute_workbook_checks()
        msg = (
            f"已按建议权重拆分 {updated_rows} 项未分配结构材料至各单项工程（已标黄 pending 待核对确认）"
            if updated_rows
            else (
                f"未拆分任何结构材料（{len(skipped_protected)} 项受人工确认保护已跳过）"
                if skipped_protected
                else "当前无待拆分的未分配结构材料余量"
            )
        )
        return {
            "ok": True,
            "updated_rows": updated_rows,
            "split_items": split_items,
            "skipped_protected": skipped_protected,
            "message": msg,
            "checks": list(self.workbook_checks or []),
        }

    def on_sheet_cell_edited(self, sheet_name: str, row_idx: int, col_key: str, *, old_val=None):
        """DAG 增量联动钩子：编辑任意主表单元格后毫秒级联动重算下游表与基准，返回派生单元格清单。"""
        import re as _re
        derived_cells: list[dict] = []

        # 按客户规范，《基础库》处于模板手动空库态时绝不自动追加 pending 空行；
        # 仅在双模已切入 auto_extracted 或显式非 manual_template_only 时追加，并按配置保留括号桩长变体（如 WK1490(8.5)）
        if sheet_name == "基础明细表" and str(col_key or "").startswith("基础型号."):
            lib_sd = self.store.get_sheet("基础库") or {}
            lib_meta = lib_sd.get("meta") if isinstance(lib_sd.get("meta"), dict) else {}
            schema_manual_only = bool(SHEET_SCHEMAS.get("基础库", {}).get("manual_template_only"))
            is_auto_lib = (
                (not schema_manual_only)
                or (str(lib_meta.get("mode") or "") == "auto_extracted" and lib_meta.get("manual_template_only") is False)
            )
            if is_auto_lib:
                fd_rows = (self.store.get_sheet("基础明细表") or {}).get("rows") or []
                if 0 <= int(row_idx) < len(fd_rows):
                    m_raw = str((fd_rows[int(row_idx)].get("out") or {}).get(col_key) or "").strip()
                    m_norm = m_raw.replace("（", "(").replace("）", ")").strip() if m_raw else ""
                    m_base = m_norm.split("(")[0].strip().upper() if m_norm else ""
                    preserve_variants = bool(
                        (load_aux_rules().get("foundation") or {}).get("preserve_bracketed_variants", True)
                    )
                    m_disp = m_norm if preserve_variants else m_base
                    m_key_up = m_disp.upper() if m_disp else ""
                    if m_key_up:
                        lib_rows = lib_sd.setdefault("rows", [])
                        existing = {
                            str((lr.get("out") or {}).get("基础型号") or "").strip().replace("（", "(").replace("）", ")").upper()
                            for lr in lib_rows
                        }
                        if m_key_up not in existing and (preserve_variants or m_base not in existing):
                            lib_rows.append({
                                "row_id": m_disp,
                                "base_model": m_base,
                                "out": {"基础型号": m_disp},
                                "prov": {
                                    "基础型号": make_prov("manual", conf=1.0, status="confirmed", machine_value=m_disp),
                                    "基础.砼量(m³)": make_prov("extract", conf=0.0, status="pending", machine_value=None, note="新增基础型号，请补充单腿砼量与钢筋"),
                                },
                            })

        if sheet_name == "杆塔明细表":
            t_rows = (self.store.get_sheet("杆塔明细表") or {}).get("rows") or []
            if 0 <= int(row_idx) < len(t_rows):
                tr = t_rows[int(row_idx)]
                tout = tr.setdefault("out", {})
                tprov = tr.setdefault("prov", {})
                tid = str(tout.get("杆塔号") or "").strip()
                if col_key == "杆塔类型" and tout.get("杆塔类型") == "钢管杆" and tout.get("是否高低腿") in (None, ""):
                    tout["是否高低腿"] = "否"
                    tprov["是否高低腿"] = make_prov("derive", conf=0.95, status="confirmed", machine_value="否")
                elif col_key == "接地装置.型号":
                    gm = str(tout.get("接地装置.型号") or "").strip()
                    g_lib = {}
                    g_src = (self.aux_sources or {}).get("grounding")
                    if g_src and os.path.isfile(g_src.get("path") or ""):
                        try:
                            g_lib = grounding_ext.parse_grounding_pdf(g_src["path"], cache_dir=self.cache_dir) or {}
                        except Exception:  # noqa: BLE001
                            g_lib = {}
                    g_hit = g_lib.get(gm) or g_lib.get(gm.upper())
                    if g_hit:
                        if not is_human_protected(tprov.get("接地装置.长度（m）")) and g_hit.get("length_m") is not None:
                            tout["接地装置.长度（m）"] = g_hit["length_m"]
                            tprov["接地装置.长度（m）"] = make_prov("multi_join_lookup", conf=0.95, status="confirmed", machine_value=g_hit["length_m"])
                        if not is_human_protected(tprov.get("接地装置.常规接地镀锌接地材料重量（t）")) and g_hit.get("weight_t") is not None:
                            tout["接地装置.常规接地镀锌接地材料重量（t）"] = g_hit["weight_t"]
                            tprov["接地装置.常规接地镀锌接地材料重量（t）"] = make_prov("multi_join_lookup", conf=0.95, status="confirmed", machine_value=g_hit["weight_t"])
                    else:
                        std_ok = bool(gm and _re.match(r"^(?:[12][DS]-[NZ]\d+-X\d+[A-Z]?|EC\d+(?:-\d+)?|T?M\d+|R\d+|J\d+|Φ\d+|圆钢|放射)", gm, _re.IGNORECASE))
                        if not std_ok:
                            for gk in ("接地装置.长度（m）", "接地装置.常规接地镀锌接地材料重量（t）"):
                                if not is_human_protected(tprov.get(gk)):
                                    tout[gk] = None
                                    tprov[gk] = make_prov("derive", conf=0.0, status="pending", machine_value=None, note=f"特殊或未收录接地型号 {gm or '空'}，已清空旧圆钢推导长重")
                elif col_key in ("基数", "杆塔型号", "杆塔号", "线路段名称"):
                    fdn_rows_sync = (self.store.get_sheet("基础明细表") or {}).get("rows") or []
                    if col_key == "杆塔号":
                        old_tid = str(old_val or "").strip()
                        if old_tid and tid != old_tid:
                            for fr in fdn_rows_sync:
                                fout = fr.get("out") or {}
                                fprov = fr.setdefault("prov", {})
                                if str(fout.get("杆塔号") or "").strip() == old_tid and not is_human_protected(fprov.get("杆塔号")):
                                    fout["杆塔号"] = tout.get("杆塔号")
                    elif col_key == "线路段名称" and tid:
                        for fr in fdn_rows_sync:
                            fout = fr.get("out") or {}
                            fprov = fr.setdefault("prov", {})
                            if str(fout.get("杆塔号") or "").strip() == tid and not is_human_protected(fprov.get("线路段名称")):
                                fout["线路段名称"] = tout.get("线路段名称")
                    elif col_key == "基数" and tid:
                        for fr in fdn_rows_sync:
                            fout = fr.get("out") or {}
                            fprov = fr.setdefault("prov", {})
                            if str(fout.get("杆塔号") or "").strip() == tid and not is_human_protected(fprov.get("基数")):
                                fout["基数"] = tout.get("基数")
                    mat_cache = getattr(self, "_material_cache", None) or {}
                    if col_key in ("基数", "杆塔型号", "杆塔号") and mat_cache.get("struct_raw_items"):
                        try:
                            apply_anchor_bolt_relation(
                                self.store, mat_cache["struct_raw_items"], segment_registry=getattr(self, "segment_registry", None),
                            )
                        except Exception:  # noqa: BLE001
                            pass

        if sheet_name in ("基础库", "基础明细表", "杆塔明细表"):
            foundation_ext.recalc_foundation_links(self.store)

        if sheet_name == "基本信息" and col_key == "线路段名称" and old_val not in (None, ""):
            b_rows = (self.store.get_sheet("基本信息") or {}).get("rows") or []
            if 0 <= int(row_idx) < len(b_rows):
                new_seg = (b_rows[int(row_idx)].get("out") or {}).get("线路段名称")
                if new_seg not in (None, "") and str(new_seg) != str(old_val):
                    for fk_sheet in ("杆塔明细表", "基础明细表", "串型汇总表", "电气设备材料表", "光缆设备材料表"):
                        for sr in ((self.store.get_sheet(fk_sheet) or {}).get("rows") or []):
                            so = sr.get("out") or {}
                            sp = sr.get("prov") or {}
                            if so.get("线路段名称") == old_val and not is_human_protected(sp.get("线路段名称")):
                                so["线路段名称"] = new_seg

        # #3b DAG 联动：编辑《基本信息》地线1型号/地线2型号 → 自动刷新《串型汇总表》地线防振锤归属（严守 is_human_protected）
        if sheet_name == "基本信息" and col_key in ("地线1型号", "地线2型号"):
            str_rows_sync = (self.store.get_sheet("串型汇总表") or {}).get("rows") or []
            b_rows_sync = (self.store.get_sheet("基本信息") or {}).get("rows") or []
            refresh_gw_fn = getattr(strings_ext, "refresh_ground_wire_damper_targets", None)
            if str_rows_sync and callable(refresh_gw_fn):
                try:
                    refresh_gw_fn(str_rows_sync, b_rows_sync)
                except Exception:  # noqa: BLE001
                    pass

        if sheet_name in (
            "基本信息", "杆塔明细表", "基础明细表", "基础库",
            "串型汇总表", "勘测信息一览表", "结构设备材料表", "电气设备材料表", "光缆设备材料表",
        ):
            self.store.sync_project_metadata_and_links()

        if sheet_name == "结构设备材料表" and col_key == "数量（不含损耗）":
            _sync_struct_meta_from_rows(self.store)

        # #6b DAG 联动：编辑《结构设备材料表》合同单价含税（E列）→ 按分税率规则自动反算 F 列不含税单价（标 pending + formula_trace，守 is_human_protected）
        if sheet_name == "结构设备材料表" and col_key == "合同单价含税（元）":
            aux_rules = load_aux_rules()
            mat_rules = aux_rules.get("materials") or {}
            if bool(mat_rules.get("auto_derive_untaxed_price_on_edit", True)):
                s_rows = (self.store.get_sheet("结构设备材料表") or {}).get("rows") or []
                if 0 <= int(row_idx) < len(s_rows):
                    sr = s_rows[int(row_idx)]
                    sout = sr.setdefault("out", {})
                    sprov = sr.setdefault("prov", {})
                    tax_incl_val = sout.get("合同单价含税（元）")
                    derived_key = "合同单价不含税（元）"
                    prior = sprov.get(derived_key) or {}
                    if (tax_incl_val in ("", None) and prior.get("method") == "derive"
                            and not is_human_protected(prior)):
                        sout[derived_key] = None
                        sprov[derived_key] = make_prov("derive", status="empty", machine_value=None,
                                                       note="含税价已清空，原换算结果失效")
                        derived_cells.append({"sheet": sheet_name, "row": row_idx, "column": derived_key, "value": None})
                    if (
                        isinstance(tax_incl_val, (int, float))
                        and not isinstance(tax_incl_val, bool)
                        and not is_human_protected(sprov.get("合同单价不含税（元）"))
                    ):
                        tr_no = int(sr.get("template_row") or (int(row_idx) + 3))
                        derive_fn = getattr(materials_ext, "derive_struct_untaxed_price", None)
                        untaxed_val = None
                        tax_rate = None
                        f_trace = ""
                        if callable(derive_fn):
                            try:
                                untaxed_val, tax_rate, f_trace = derive_fn(tr_no, float(tax_incl_val), rules_cfg=aux_rules)
                            except Exception:  # noqa: BLE001
                                untaxed_val = None
                        if untaxed_val is None:
                            tr_rates = mat_rules.get("tax_rates") if isinstance(mat_rules.get("tax_rates"), dict) else {}
                            tax_rate = float(tr_rates.get("concrete", 0.03) if 11 <= tr_no <= 18 else tr_rates.get("default", 0.13))
                            untaxed_val = round(float(tax_incl_val) / (1.0 + tax_rate), 2)
                            f_trace = f"{float(tax_incl_val):g} ÷ (1 + {tax_rate * 100:g}%) = {untaxed_val:.2f} 元"
                        sout["合同单价不含税（元）"] = untaxed_val
                        sprov["合同单价不含税（元）"] = make_prov(
                            "derive",
                            conf=0.92,
                            status="pending",
                            machine_value=untaxed_val,
                            formula_trace=f_trace,
                            note=f"由 E 列含税单价按 {((tax_rate or 0.0) * 100):g}% 税率自动推导，请造价员核对确认",
                        )
                        derived_cells.append({
                            "sheet": "结构设备材料表",
                            "row": int(row_idx),
                            "column": "合同单价不含税（元）",
                            "value": untaxed_val,
                            "tax_rate": tax_rate,
                            "formula_trace": f_trace,
                        })

        # #3c DAG 增量联动：编辑《勘测信息一览表》青苗/林木种类或占地类型（临时/永久）→ 精准重算该塔单基封顶面积
        _survey_land_edit_cols = {
            "青苗.种类", "青苗.占地类型",
            "挂果类林木.种类", "挂果类林木.占地类型",
            "非挂果类林木.种类", "非挂果类林木.占地类型",
        }
        if sheet_name == "勘测信息一览表" and col_key in _survey_land_edit_cols:
            sv_rows = (self.store.get_sheet("勘测信息一览表") or {}).get("rows") or []
            if 0 <= int(row_idx) < len(sv_rows):
                sv_r = sv_rows[int(row_idx)]
                tid_sv = str((sv_r.get("out") or {}).get("杆塔号") or sv_r.get("tower_id") or "").strip()
                _call_recalc_survey_land(self.store, target_towers=[tid_sv] if tid_sv else None)
        # DAG 增量联动：当《基础库》尺寸列、《杆塔明细表》根开/塔型、《基础明细表》型号或《基本信息》电压/阶段变更时，
        # 毫秒级触发《勘测信息一览表》云南 2021 永久/临时占地重算（严格尊重 is_human_protected）
        _fdn_dim_cols = {
            "基础型号", "基础类型",
            "原状土.基础直径(m)", "重力式.底板宽(m)", "重力式.立柱宽(m)", "灌注桩.桩直径(m)",
        }
        _should_recalc_survey = (
            (sheet_name == "基础库" and col_key in _fdn_dim_cols)
            or (sheet_name == "杆塔明细表" and col_key in ("基础正面根开（m）", "基础侧面根开（m）", "杆塔类型", "线路段名称", "杆塔号"))
            or (sheet_name == "基础明细表" and str(col_key or "").startswith("基础型号."))
            or (sheet_name == "基本信息" and col_key in ("电压等级", "设计阶段", "回路类型", "省份和地区"))
        )
        if _should_recalc_survey and ((self.store.get_sheet("勘测信息一览表") or {}).get("rows")):
            _call_recalc_survey_land(self.store)
        self.store.bump_revision()
        return derived_cells

    # ------------------------------------------------------------------
    def _apply_electrical_tower_relation(self):
        """读取《电气部分杆塔明细表》（扫描件走离线 OCR）并按属性关系并入《杆塔明细表》。"""
        src = (self.aux_sources or {}).get("elec_tower")
        if not src or not os.path.isfile(src.get("path") or ""):
            return None
        self._emit_stream("ticker", stage="workbook_tower_mat",
                          text="正在识别《电气部分杆塔明细表》（主资料）：接地型号与埋深、交叉跨越、转角互校…")
        try:
            elec = electrical_tower_ext.parse_electrical_tower_pdf(src["path"], src.get("rel", ""), cache_dir=self.cache_dir)
        except Exception as exc:  # noqa: BLE001 主资料识别失败时保留原结果
            self._emit_stream("finding", stage="workbook_tower_mat", level="warn", sheet="杆塔明细表",
                              text=f"《电气部分杆塔明细表》识别失败，保留备选来源结果：{exc}")
            return {"error": str(exc)}
        if not elec.get("towers"):
            self._emit_stream("finding", stage="workbook_tower_mat", level="warn", sheet="杆塔明细表",
                              text=f"《电气部分杆塔明细表》未取得塔位数据（{elec.get('reason') or '无结果'}），保留备选来源结果")
            return {"reason": elec.get("reason")}
        self._elec_tower_data = elec
        g_src = (self.aux_sources or {}).get("grounding")
        ground_lib, ground_rel = {}, ""
        if g_src and os.path.isfile(g_src.get("path") or ""):
            ground_lib = grounding_ext.parse_grounding_pdf(g_src["path"], cache_dir=self.cache_dir)
            ground_rel = g_src.get("rel", "")
        rep = apply_electrical_tower_relation(self.store, elec, ground_lib, ground_rel)
        rep["pages"] = elec.get("pages")
        self._sheet_summary_event("杆塔明细表")
        self._emit_stream(
            "finding", stage="workbook_tower_mat", level="good", sheet="杆塔明细表",
            text=(f"电气塔位表对账 {rep['matched']}/{rep['rows']} 基：型号一致 {rep['model_agree']}、待核 {len(rep['model_mismatch'])}；"
                  f"接地型号按主资料写入 {rep['ground_set']} 基（更正推导值 {rep['ground_changed']} 基）；"
                  f"交叉跨越落位 {rep['crossing_rows']} 基（多项待确认 {rep['crossing_multi']}）"),
        )
        return rep

    def _apply_tower_overview_relation(self):
        """读取《基础正面根开表》《全线杆塔型式一览图》及《钢管杆结构图》，回填基础正面根开与钢管杆/缺项全重。"""
        ov_src = (self.aux_sources or {}).get("tower_overview")
        pole_srcs = (self.aux_sources or {}).get("steel_poles") or []
        root_srcs = (self.aux_sources or {}).get("root_tables") or []
        if (not ov_src or not os.path.isfile(ov_src.get("path") or "")) and not pole_srcs and not root_srcs:
            return None
        overview = None
        if ov_src and os.path.isfile(ov_src.get("path") or ""):
            self._emit_stream("ticker", stage="workbook_tower_mat",
                              text="正在识别《全线杆塔型式一览图》：提取各塔型基础正面根开（mm→m）与耗钢区间…")
            try:
                overview = tower_overview_ext.parse_tower_overview_pdf(
                    ov_src["path"], ov_src.get("rel", ""), cache_dir=self.cache_dir,
                )
            except Exception as exc:  # noqa: BLE001
                self._emit_stream("finding", stage="workbook_tower_mat", level="warn", sheet="杆塔明细表",
                                  text=f"《全线杆塔型式一览图》识别失败：{exc}")
        steel_poles = {}
        if pole_srcs:
            self._emit_stream("ticker", stage="workbook_tower_mat",
                              text=f"正在识别 {len(pole_srcs)} 份《钢管杆结构图》总图：提取根径与单基总重…")
            try:
                steel_poles = tower_overview_ext.parse_steel_pole_pdfs(pole_srcs, cache_dir=self.cache_dir)
            except Exception as exc:  # noqa: BLE001
                self._emit_stream("finding", stage="workbook_tower_mat", level="warn", sheet="杆塔明细表",
                                  text=f"《钢管杆结构图》识别失败：{exc}")
        root_tables = {}
        if root_srcs:
            self._emit_stream("ticker", stage="workbook_tower_mat",
                              text=f"正在识别 {len(root_srcs)} 份《基础正面根开表》：提取各呼称高正面根开…")
            try:
                root_tables = root_opening_ext.parse_root_opening_pdfs(root_srcs, cache_dir=self.cache_dir)
            except Exception as exc:  # noqa: BLE001
                self._emit_stream("finding", stage="workbook_tower_mat", level="warn", sheet="杆塔明细表",
                                  text=f"《基础正面根开表》识别失败：{exc}")
        call_heights = {}
        for r in self.rows or []:
            out_r = r.get("out") or {}
            tid = str(out_r.get("杆塔号") or out_r.get("杆号") or "").strip().upper()
            ch = tower_v2._to_float(out_r.get("呼称高"))
            if tid and ch is not None:
                call_heights[tid] = ch
        rep = apply_tower_overview_relation(self.store, overview, steel_poles, call_heights, root_tables=root_tables)
        if rep.get("weight_scan"):
            counts = rep["weight_scan"]
            self._emit_stream("finding",stage="workbook_tower_mat",level="warn",sheet="杆塔明细表",
                text=f"塔重匹配 · 图面离散档 {counts.get('discrete',0)} 基 · 仅耗钢区间 {counts.get('range',0)} 基 · "
                     f"缺依据或拦截 {sum(counts.get(k,0) for k in ('missing','blocked','no_height'))} 基 · "
                     f"现值与图面不符 {counts.get('mismatch',0)} 基 · 详见全重列证据，待核接腿及附件")
        if rep["root_filled"] or rep["weight_filled"] or rep["pole_weight_updated"]:
            self._sheet_summary_event("杆塔明细表")
            self._emit_stream(
                "finding", stage="workbook_tower_mat", level="good", sheet="杆塔明细表",
                text=(f"按属性关系回填基础正面根开 {rep['root_filled']}/{rep['rows']} 基"
                      + (f"（含钢管杆根径 {rep['pole_root_filled']} 基）" if rep["pole_root_filled"] else "")
                      + (f"；校准钢管杆单基总重 {rep['pole_weight_updated']} 基、补齐缺重 {rep['weight_filled']} 基"
                         if (rep["pole_weight_updated"] or rep["weight_filled"]) else "")),
            )
        return rep

    # ------------------------------------------------------------------
    def recompute_workbook_checks(self, store=None):
        """重算工作簿级交叉校验（CHK-01 ~ CHK-12）。支持传入只读副本 store 进行无副作用预演。"""
        target_store = store if store is not None else self.store
        checks = []
        tower_rows = target_store.get_sheet("杆塔明细表").get("rows") or []
        n_towers = len(tower_rows)
        n_gantries = len(target_store.excluded_gantries or [])

        # 从 rule_cfg 获取独立基准值（如有）
        expect_by_name = {c.get("name"): c for c in (self.rule_cfg or {}).get("crosschecks") or []}

        # 单项工程维度聚合（供 CHK-01 / CHK-03 / CHK-04 / CHK-09 产出 per_project 明细）
        basic = target_store.get_sheet("基本信息")
        basic_projects_meta = (basic.get("meta") or {}).get("projects")
        basic_projects_meta = basic_projects_meta if isinstance(basic_projects_meta, dict) else {}
        struct_meta = (target_store.get_sheet("结构设备材料表") or {}).get("meta") or {}
        per_proj_bench = struct_meta.get("per_project_struct_bench")
        per_proj_bench = per_proj_bench if isinstance(per_proj_bench, dict) else {}

        ordered_pids: list[str] = []
        proj_names: dict[str, str] = {}
        for pid, p_ent in basic_projects_meta.items():
            if isinstance(p_ent, dict):
                ordered_pids.append(pid)
                proj_names[pid] = str(p_ent.get("project_name") or pid).strip()
        towers_by_pid: dict[str, list[dict]] = {pid: [] for pid in ordered_pids}
        for tr in tower_rows:
            t_pid = str(tr.get("project_id") or "").strip() or "_unassigned"
            if t_pid not in towers_by_pid:
                ordered_pids.append(t_pid)
                towers_by_pid[t_pid] = []
                proj_names[t_pid] = str((tr.get("out") or {}).get("单项工程名称") or ("未归属工程" if t_pid == "_unassigned" else t_pid)).strip()
            towers_by_pid[t_pid].append(tr)
        for b_pid, b_val in per_proj_bench.items():
            if b_pid not in towers_by_pid and isinstance(b_val, dict):
                ordered_pids.append(b_pid)
                towers_by_pid[b_pid] = []
                proj_names[b_pid] = str(b_val.get("project_name") or b_pid).strip()

        def _lookup_proj_bench(pid: str, pname: str) -> dict:
            if pid in per_proj_bench and isinstance(per_proj_bench[pid], dict):
                return per_proj_bench[pid]
            if pname:
                for bv in per_proj_bench.values():
                    if isinstance(bv, dict) and str(bv.get("project_name") or "").strip() == pname:
                        return bv
            return {}

        # CHK-01 杆塔总基数（剔除门型构架后；优先接入说明书/清册提取的 total_towers 与 per_project_towers 基准）
        basic_meta_chk = basic.get("meta") or {}
        per_proj_towers_meta = basic_meta_chk.get("per_project_towers")
        per_proj_towers_meta = per_proj_towers_meta if isinstance(per_proj_towers_meta, dict) else {}
        tower_cnt_source = str(basic_meta_chk.get("tower_count_source") or "").strip()

        chk01_per_proj = []
        per_proj_exp_vals: list[float] = []
        all_projs_have_exp = bool(ordered_pids)
        for pid in ordered_pids:
            p_rows = towers_by_pid.get(pid) or []
            pname = proj_names.get(pid, pid)
            b_ent = _lookup_proj_bench(pid, pname)
            p_exp = per_proj_towers_meta.get(pid)
            if not isinstance(p_exp, (int, float)) or isinstance(p_exp, bool):
                p_meta_ent = basic_projects_meta.get(pid) if isinstance(basic_projects_meta.get(pid), dict) else {}
                p_exp = p_meta_ent.get("tower_count")
            if not isinstance(p_exp, (int, float)) or isinstance(p_exp, bool):
                p_exp = b_ent.get("tower_count")
            p_exp_f = float(p_exp) if isinstance(p_exp, (int, float)) and not isinstance(p_exp, bool) and float(p_exp) > 0 else None
            if p_exp_f is not None:
                per_proj_exp_vals.append(p_exp_f)
            else:
                all_projs_have_exp = False
            p_act = float(len(p_rows))
            n_pole_p = sum(1 for r in p_rows if (r.get("out") or {}).get("杆塔类型") == "钢管杆")
            n_ang_p = len(p_rows) - n_pole_p
            p_ok = (p_act == p_exp_f) if p_exp_f is not None else (len(p_rows) > 0)
            p_note = (
                f"实提 {len(p_rows)} 基 vs 基准 {p_exp_f:g} 基（角钢塔 {n_ang_p} / 钢管杆 {n_pole_p}）"
                if p_exp_f is not None
                else f"角钢塔 {n_ang_p} 基 / 钢管杆 {n_pole_p} 基"
            )
            chk01_per_proj.append({
                "project_id": pid,
                "project_name": pname,
                "actual": p_act,
                "expect": p_exp_f,
                "unit": "基",
                "ok": p_ok,
                "note": p_note,
            })

        c_cnt = expect_by_name.get("塔位总数")
        meta_tot_towers = basic_meta_chk.get("total_towers")
        chk01_baseline_src = None
        if isinstance(meta_tot_towers, (int, float)) and not isinstance(meta_tot_towers, bool) and float(meta_tot_towers) > 0:
            exp_cnt = float(meta_tot_towers)
            chk01_baseline_src = tower_cnt_source or "说明书/材料清册塔基数基准"
        elif all_projs_have_exp and per_proj_exp_vals:
            exp_cnt = round(sum(per_proj_exp_vals), 2)
            chk01_baseline_src = tower_cnt_source or "分单项工程塔基数基准合计"
        elif c_cnt and c_cnt.get("expect") is not None:
            exp_cnt = float(c_cnt["expect"])
            chk01_baseline_src = str(c_cnt.get("source") or "规则配置独立基准")
        else:
            exp_cnt = None
        diff_cnt = round(n_towers - exp_cnt, 2) if exp_cnt is not None else None
        rate_cnt = abs(diff_cnt) / exp_cnt if exp_cnt else 0.0
        ok_cnt = diff_cnt == 0
        chk01_note_parts = [
            f"已剥离 {n_gantries} 基变电站门型构架（进 excluded_gantries 审计列表）" if n_gantries else "无构架混入"
        ]
        if chk01_baseline_src:
            chk01_note_parts.append(f"基准：{chk01_baseline_src}")
        checks.append({
            "code": "CHK-01",
            "name": "线路杆塔总基数（已剔除构架）",
            "actual": float(n_towers),
            "expect": exp_cnt,
            "diff": diff_cnt,
            "rate": rate_cnt,
            "tolerance": 0.0,
            "unit": "基",
            "ok": ok_cnt,
            "kind": "missing_baseline" if exp_cnt is None else "normal",
            "required_for_export": bool(exp_cnt is not None and not ok_cnt),
            "baseline_source": chk01_baseline_src,
            "n": n_towers,
            "note": "；".join(chk01_note_parts),
            "per_project": chk01_per_proj,
        })

        def check_total(code, name, actual, rule_name, unit, n, actual_source, tolerance, *, absolute=False, baseline=None):
            configured = expect_by_name.get(rule_name) or {}
            evidence = baseline or ({"value": configured.get("expect"), "source": configured["source"]}
                                    if configured.get("source") else {})
            expect = evidence.get("value")
            if expect is not None:
                expect = float(expect)
            diff = round(actual - expect, 4) if expect is not None else None
            rate = (abs(diff) / abs(expect) if expect else 0.0) if diff is not None else None
            ok = diff is not None and (abs(diff) <= tolerance if absolute else
                                       (rate <= tolerance if expect else diff == 0))
            return {"code": code, "name": name, "actual": actual, "expect": expect,
                    "diff": diff, "rate": rate, "unit": unit, "n": n, "ok": ok,
                    "tolerance": tolerance, "tolerance_unit": unit if absolute else "%",
                    "kind": "missing_baseline" if expect is None else "normal",
                    "required_for_export": bool(expect is not None and not ok),
                    "actual_source": actual_source, "baseline_source": evidence.get("source"),
                    "note": "已汇总，缺独立基准" if expect is None else f"基准：{evidence['source']}"}

        seg_lens = [r["out"].get("线路亘长（km）") for r in basic["rows"]
                    if isinstance(r["out"].get("线路亘长（km）"), (int, float))]
        if seg_lens:
            checks.append(check_total(
                "CHK-02", "分段亘长与总亘长闭环", round(sum(seg_lens), 3),
                "工程线路总亘长", "km", len(seg_lens), "基本信息各线路段", 0.01, absolute=True,
                baseline=basic["meta"].get("independent_total_length"),
            ))

        # CHK-03 角钢塔耗钢量 & CHK-04 钢管杆耗钢量 & CHK-05 接地钢材总重
        angle_wt = 0.0
        pole_wt = 0.0
        ground_wt = 0.0
        g_cnt = 0
        for r in tower_rows:
            out = r.get("out") or {}
            wt = out.get("杆塔.全重(t)")
            if isinstance(wt, (int, float)):
                if out.get("杆塔类型") == "钢管杆":
                    pole_wt += wt
                else:
                    angle_wt += wt
            gw = out.get("接地装置.常规接地镀锌接地材料重量（t）")
            if isinstance(gw, (int, float)):
                ground_wt += gw
                g_cnt += 1

        # 优先使用《结构设备材料表》从清册实提的总量作为 CHK-03 / CHK-04 独立基准，其次回落 per_project_struct_bench / rule_cfg
        mat_angle_bench = struct_meta.get("angle_tower_t")
        if mat_angle_bench is None and per_proj_bench:
            _pp_a = [float(v["angle_tower_t"]) for v in per_proj_bench.values() if isinstance(v, dict) and isinstance(v.get("angle_tower_t"), (int, float))]
            if _pp_a:
                mat_angle_bench = round(sum(_pp_a), 3)
        mat_pole_bench = struct_meta.get("steel_pole_t")
        if mat_pole_bench is None and per_proj_bench:
            _pp_p = [float(v["steel_pole_t"]) for v in per_proj_bench.values() if isinstance(v, dict) and isinstance(v.get("steel_pole_t"), (int, float))]
            if _pp_p:
                mat_pole_bench = round(sum(_pp_p), 3)

        c_ang = expect_by_name.get("角钢塔耗钢合计")
        exp_a = float(mat_angle_bench) if mat_angle_bench else (float(c_ang["expect"]) if c_ang else None)
        if exp_a:
            tol_a = float(c_ang.get("tolerance", 0.02)) if c_ang else 0.02
            diff_a = round(angle_wt - exp_a, 2)
            rate_a = abs(diff_a) / exp_a if exp_a else 0.0
            ok_a = rate_a <= tol_a + 1e-9
            ang_missing_rows = [
                r for r in tower_rows
                if (r.get("out") or {}).get("杆塔类型") != "钢管杆"
                and not isinstance((r.get("out") or {}).get("杆塔.全重(t)"), (int, float))
            ]
            ang_ack = bool(
                not ok_a
                and ang_missing_rows
                and angle_wt <= exp_a * (1.0 + tol_a + 1e-9)
                and all(is_human_protected((r.get("prov") or {}).get("杆塔.全重(t)")) for r in ang_missing_rows)
            )
            # P1-9：全线角钢塔均已取到型式一览图最长腿重（无缺重）且偏高处于高低腿折减合理区间（+1%~+18%）时，降级为可签批提示，避免硬死锁正式导出
            is_max_leg_overestimate = bool(
                not ok_a
                and not ang_missing_rows
                and diff_a > 0
                and 0.01 <= rate_a <= 0.18 + 1e-9
            )
            chk03_per_proj = []
            for pid in ordered_pids:
                p_rows = [r for r in (towers_by_pid.get(pid) or []) if (r.get("out") or {}).get("杆塔类型") != "钢管杆"]
                pname = proj_names.get(pid, pid)
                p_act = round(sum(float((r.get("out") or {}).get("杆塔.全重(t)")) for r in p_rows if isinstance((r.get("out") or {}).get("杆塔.全重(t)"), (int, float))), 2)
                b_ent = _lookup_proj_bench(pid, pname)
                b_val = b_ent.get("angle_tower_t")
                p_exp = round(float(b_val), 2) if isinstance(b_val, (int, float)) else None
                if p_exp is not None:
                    p_diff = round(p_act - p_exp, 2)
                    p_rate = abs(p_diff) / p_exp if p_exp > 0 else (0.0 if abs(p_diff) <= 0.01 else 1.0)
                    p_ok = p_rate <= tol_a + 1e-9
                    if p_ok:
                        p_note = f"闭合（差值 {p_diff:+.2f} t）"
                    elif is_max_leg_overestimate and p_diff > 0 and p_rate <= 0.18 + 1e-9:
                        p_note = f"型式一览图最长腿重偏高提示 +{p_diff:.2f} t（+{p_rate * 100:.1f}%，可签批）"
                    else:
                        p_note = f"偏差 {p_diff:+.2f} t（{p_rate * 100:.1f}%）"
                else:
                    p_ok = True
                    p_note = f"角钢塔 {len(p_rows)} 基（无分工程清册基准）"
                chk03_per_proj.append({
                    "project_id": pid,
                    "project_name": pname,
                    "actual": p_act,
                    "expect": p_exp,
                    "unit": "t",
                    "ok": p_ok,
                    "note": p_note,
                })
            chk03_kind = (
                "acknowledged_incomplete" if ang_ack
                else ("incomplete" if (not ok_a and ang_missing_rows)
                      else ("warn" if is_max_leg_overestimate else "normal"))
            )
            chk03_note = (
                f"型式一览图最长腿重偏高提示（可签批）：全部角钢塔均已取重，合计偏高 +{rate_a * 100:.1f}%（+{diff_a:.2f} t），处于高低腿折减合理区间（+1%~+18%）"
                if is_max_leg_overestimate
                else ("本表角钢塔全重合计 vs 材料清册结构表实提角钢塔总重" if mat_angle_bench else "本表角钢塔全重合计 vs 独立基准")
            )
            checks.append({
                "code": "CHK-03",
                "name": "角钢塔耗钢总量",
                "actual": round(angle_wt, 2),
                "expect": round(exp_a, 2),
                "diff": diff_a,
                "rate": rate_a,
                "tolerance": tol_a,
                "unit": "t",
                "ok": ok_a,
                "kind": chk03_kind,
                "required_for_export": bool(not ok_a and not ang_ack and not is_max_leg_overestimate),
                "signoff_advisory": is_max_leg_overestimate,
                "n": sum(1 for r in tower_rows if (r.get("out") or {}).get("杆塔类型") != "钢管杆"),
                "note": chk03_note,
                "per_project": chk03_per_proj,
            })

        c_pole = expect_by_name.get("钢管杆耗钢合计")
        exp_p = float(mat_pole_bench) if mat_pole_bench else (float(c_pole["expect"]) if c_pole else None)
        if exp_p:
            tol_p = float(c_pole.get("tolerance", 0.02)) if c_pole else 0.02
            diff_p = round(pole_wt - exp_p, 2)
            rate_p = abs(diff_p) / exp_p if exp_p else 0.0
            poles_all = [r for r in tower_rows if (r.get("out") or {}).get("杆塔类型") == "钢管杆"]
            missing_pole_objs = [
                r for r in poles_all
                if not isinstance((r.get("out") or {}).get("杆塔.全重(t)"), (int, float))
            ]
            missing_poles = [
                f"{(r.get('out') or {}).get('杆塔号')}({(r.get('out') or {}).get('杆塔型号') or '未知型'})"
                for r in missing_pole_objs
            ]
            covered_poles = len(poles_all) - len(missing_poles)
            ok_p = rate_p <= tol_p + 1e-9
            incomplete_p = (not ok_p) and bool(missing_poles)
            pole_ack = bool(
                incomplete_p
                and pole_wt <= exp_p * (1.0 + tol_p + 1e-9)
                and all(is_human_protected((r.get("prov") or {}).get("杆塔.全重(t)")) for r in missing_pole_objs)
            )
            note_p = (
                f"已统计 {covered_poles}/{len(poles_all)} 基；缺重塔基：{'、'.join(missing_poles[:5])}"
                + ("等" if len(missing_poles) > 5 else "")
                + f"，补齐缺重后可闭合差值 {abs(diff_p):.2f} t"
                if incomplete_p
                else "本表钢管杆全重 vs 材料清册钢管杆总重"
            )
            chk04_per_proj = []
            for pid in ordered_pids:
                p_rows = [r for r in (towers_by_pid.get(pid) or []) if (r.get("out") or {}).get("杆塔类型") == "钢管杆"]
                pname = proj_names.get(pid, pid)
                p_act = round(sum(float((r.get("out") or {}).get("杆塔.全重(t)")) for r in p_rows if isinstance((r.get("out") or {}).get("杆塔.全重(t)"), (int, float))), 2)
                b_ent = _lookup_proj_bench(pid, pname)
                b_val = b_ent.get("steel_pole_t")
                p_exp = round(float(b_val), 2) if isinstance(b_val, (int, float)) else None
                if p_exp is not None:
                    p_diff = round(p_act - p_exp, 2)
                    p_rate = abs(p_diff) / p_exp if p_exp > 0 else (0.0 if abs(p_diff) <= 0.01 else 1.0)
                    p_ok = p_rate <= tol_p + 1e-9
                    p_note = f"闭合（差值 {p_diff:+.2f} t）" if p_ok else f"偏差 {p_diff:+.2f} t（{p_rate * 100:.1f}%）"
                else:
                    p_ok = True
                    p_note = f"钢管杆 {len(p_rows)} 基（无分工程清册基准）"
                chk04_per_proj.append({
                    "project_id": pid,
                    "project_name": pname,
                    "actual": p_act,
                    "expect": p_exp,
                    "unit": "t",
                    "ok": p_ok,
                    "note": p_note,
                })
            checks.append({
                "code": "CHK-04",
                "name": "钢管杆耗钢总量",
                "actual": round(pole_wt, 2),
                "expect": round(exp_p, 2),
                "diff": diff_p,
                "rate": rate_p,
                "tolerance": tol_p,
                "unit": "t",
                "ok": ok_p,
                "kind": "acknowledged_incomplete" if pole_ack else ("incomplete" if incomplete_p else "normal"),
                "required_for_export": bool(not ok_p and not pole_ack),
                "coverage": round(covered_poles / max(len(poles_all), 1), 4),
                "participants": [
                    {"sheet": "杆塔明细表", "row_idx": idx, "col_key": "杆塔.全重(t)"}
                    for idx, row in enumerate(tower_rows)
                    if row["out"].get("杆塔类型") == "钢管杆"
                    and isinstance(row["out"].get("杆塔.全重(t)"), (int, float))
                ],
                "n": len(poles_all),
                "note": note_p,
                "per_project": chk04_per_proj,
            })

        if g_cnt > 0:
            # 升级 CHK-05（P1-5）：严格剔除非镀锌接地项（柔性接地模块/生态成套接地/复合阳极/接地刀闸等），生态/特种接地塔单独分母对账
            _NON_GALV_GROUND_EX = (
                "降阻剂", "警示", "标志", "测试", "石墨",
                "柔性接地", "接地模块", "模块", "生态", "复合阳极", "阳极",
                "接地刀闸", "刀闸", "开关", "铜覆钢", "铜包钢", "防腐", "阴极保护", "防盗",
            )
            _ECO_GROUND_TOWER_HINTS = (
                "生态", "柔性", "模块", "石墨", "复合阳极", "铜覆钢", "铜包钢", "特殊接地", "非镀锌",
            )

            def _is_eco_ground_tower(tr: dict) -> bool:
                to = tr.get("out") or {}
                if isinstance(to.get("接地装置.常规接地镀锌接地材料重量（t）"), (int, float)):
                    return False
                tp = tr.get("prov") or {}
                gm = str(to.get("接地装置.型号") or "").strip()
                hg = str(to.get("水平接地体.类型") or "").strip()
                gn = str((tp.get("接地装置.常规接地镀锌接地材料重量（t）") or {}).get("note") or "")
                combo_t = f"{gm} {hg} {gn}"
                return any(h in combo_t for h in _ECO_GROUND_TOWER_HINTS)

            _e_rows_g = (target_store.get_sheet("电气设备材料表") or {}).get("rows") or []
            elec_ground_total_t = 0.0
            elec_ground_by_pid: dict[str, float] = {}
            elec_ground_hits = 0
            excluded_non_galv_cnt = 0
            for er in _e_rows_g:
                eo = er.get("out") or {}
                m_name = str(eo.get("材料名称") or "").strip()
                m_spec = str(eo.get("规格型号") or "").strip()
                combo_g = f"{m_name}{m_spec}"
                cat = str(er.get("item_category") or "").strip().lower()
                if any(ex in combo_g for ex in _NON_GALV_GROUND_EX):
                    if cat == "grounding" or "接地" in combo_g:
                        excluded_non_galv_cnt += 1
                    continue
                is_ground = (
                    cat == "grounding"
                    or any(k in combo_g for k in ("接地", "镀锌圆钢", "镀锌扁钢", "镀锌角钢", "接地极", "接地体"))
                )
                if not is_ground:
                    continue
                q_val = eo.get("设计用量（不含损耗）")
                if not isinstance(q_val, (int, float)) or isinstance(q_val, bool) or float(q_val) <= 0:
                    continue
                unit_s = str(eo.get("单位") or "").strip().lower()
                wt_t = None
                if unit_s in ("t", "吨"):
                    wt_t = float(q_val)
                elif unit_s in ("kg", "千克", "公斤"):
                    wt_t = float(q_val) / 1000.0
                elif isinstance(eo.get("单重（kg）"), (int, float)) and not isinstance(eo.get("单重（kg）"), bool):
                    wt_t = float(q_val) * float(eo["单重（kg）"]) / 1000.0
                if wt_t is not None and wt_t > 0:
                    elec_ground_hits += 1
                    elec_ground_total_t += wt_t
                    e_pid = str(er.get("project_id") or "").strip() or "_unassigned"
                    elec_ground_by_pid[e_pid] = elec_ground_by_pid.get(e_pid, 0.0) + wt_t

            eco_g_cnt = sum(1 for r in tower_rows if _is_eco_ground_tower(r))
            conv_g_denom = max(n_towers - eco_g_cnt, 1)

            g_baseline = (
                {"value": round(elec_ground_total_t, 3), "source": "电气设备材料表（常规镀锌接地材料合计，已剔除非镀锌模块/生态/刀闸）"}
                if elec_ground_hits > 0 and elec_ground_total_t > 0
                else None
            )
            ground_check = check_total(
                "CHK-05", "接地装置镀锌材料总重", round(ground_wt, 3),
                "接地装置镀锌材料总重", "t", g_cnt, "杆塔明细逐基接地重量", 0.03,
                baseline=g_baseline,
            )
            ground_check["coverage"] = round(min(g_cnt / conv_g_denom, 1.0), 4)
            ground_check["eco_ground_towers"] = eco_g_cnt
            ground_check["excluded_non_galv_items"] = excluded_non_galv_cnt
            if ground_check["expect"] is not None and g_cnt < (n_towers - eco_g_cnt):
                ground_check.update(
                    ok=False, kind="incomplete", required_for_export=True,
                    note=f"常规镀锌接地重量仅覆盖 {g_cnt}/{n_towers - eco_g_cnt} 基" + (f"（另 {eco_g_cnt} 基生态/特种接地塔单独对账）" if eco_g_cnt else ""),
                )
            elif eco_g_cnt > 0 and ground_check.get("note"):
                ground_check["note"] = f"{ground_check['note']}（另 {eco_g_cnt} 基生态/特种接地塔单独对账，不污染常规镀锌分母）"
            chk05_per_proj = []
            for pid in ordered_pids:
                p_rows = towers_by_pid.get(pid) or []
                pname = proj_names.get(pid, pid)
                p_eco_cnt = sum(1 for r in p_rows if _is_eco_ground_tower(r))
                p_conv_denom = len(p_rows) - p_eco_cnt
                p_gvals = [
                    float((r.get("out") or {}).get("接地装置.常规接地镀锌接地材料重量（t）"))
                    for r in p_rows
                    if isinstance((r.get("out") or {}).get("接地装置.常规接地镀锌接地材料重量（t）"), (int, float))
                ]
                p_act = round(sum(p_gvals), 3)
                p_exp = round(elec_ground_by_pid[pid], 3) if pid in elec_ground_by_pid else None
                eco_sfx = f"，含 {p_eco_cnt} 基生态/特种接地单列" if p_eco_cnt else ""
                if p_exp is not None:
                    p_diff = round(p_act - p_exp, 3)
                    p_rate = abs(p_diff) / p_exp if p_exp > 0 else 0.0
                    p_ok = p_rate <= 0.03 + 1e-9 and len(p_gvals) >= p_conv_denom
                    p_note = (
                        f"闭合（差值 {p_diff:+.3f} t{eco_sfx}）"
                        if p_ok
                        else f"偏差 {p_diff:+.3f} t（覆盖 {len(p_gvals)}/{p_conv_denom} 常规基{eco_sfx}）"
                    )
                else:
                    p_ok = len(p_gvals) >= p_conv_denom
                    p_note = f"已覆盖 {len(p_gvals)}/{p_conv_denom} 常规基（无分工程电气清册接地基准{eco_sfx}）"
                chk05_per_proj.append({
                    "project_id": pid,
                    "project_name": pname,
                    "actual": p_act,
                    "expect": p_exp,
                    "eco_ground_towers": p_eco_cnt,
                    "unit": "t",
                    "ok": p_ok,
                    "note": p_note,
                })
            ground_check["per_project"] = chk05_per_proj
            checks.append(ground_check)

        # CHK-06 升级：清册三表投射、单位换算、结构表 sum(by_project)==total 与行级单重自校
        e_rows = (target_store.get_sheet("电气设备材料表") or {}).get("rows") or []
        o_rows = (target_store.get_sheet("光缆设备材料表") or {}).get("rows") or []
        s_rows = (target_store.get_sheet("结构设备材料表") or {}).get("rows") or []
        s_filled = sum(1 for r in s_rows if (r.get("out") or {}).get("数量（不含损耗）") is not None)
        if e_rows or o_rows or s_filled:
            sub_chks = (getattr(self, "_material_cache", None) or {}).get("subtotal_checks") or []
            bad_sub = [x for x in sub_chks if not x.get("ok")]
            # 1) 结构表 sum(by_project) + unassigned_qty == total_qty 守恒核查
            by_proj_bad: list[str] = []
            scale_bad: list[str] = []
            for sr in s_rows:
                so = sr.get("out") or {}
                q_tot = so.get("数量（不含损耗）")
                if not isinstance(q_tot, (int, float)) or isinstance(q_tot, bool):
                    continue
                q_tot_f = float(q_tot)
                tr_no = int(sr.get("template_row") or 0)
                lbl = f"R{tr_no:02d}({so.get('规格') or so.get('材料名称') or ''})" if tr_no else str(so.get("规格") or so.get("材料名称") or "")
                bp = sr.get("by_project")
                if isinstance(bp, dict) and bp:
                    bp_sum = sum(
                        float(v.get("qty"))
                        for v in bp.values()
                        if isinstance(v, dict) and isinstance(v.get("qty"), (int, float)) and not isinstance(v.get("qty"), bool)
                    )
                    un_q = sr.get("unassigned_qty")
                    un_qf = float(un_q) if isinstance(un_q, (int, float)) and not isinstance(un_q, bool) else 0.0
                    if abs((bp_sum + un_qf) - q_tot_f) > max(0.02, abs(q_tot_f) * 0.005):
                        by_proj_bad.append(f"{lbl}: 分工程({bp_sum:g})+未分配({un_qf:g})≠总计({q_tot_f:g})")
                # 2) 单基平均钢材/钢筋量异常检测（拦截 kg→t 漏换算导致放大 1000 倍）
                if n_towers > 0 and str(so.get("单位") or "").strip().lower() in ("t", "吨"):
                    per_t = q_tot_f / float(n_towers)
                    if tr_no in (7, 8, 9) and per_t > 50.0:
                        scale_bad.append(f"{lbl}单基均值 {per_t:.1f}t>50t（疑漏 kg→t 换算）")
                    elif tr_no == 10 and per_t > 10.0:
                        scale_bad.append(f"{lbl}单基均值 {per_t:.1f}t>10t（疑漏 kg→t 换算）")
            # 3) 电气/光缆行级单重自校（qty × unit_wt ≈ total_wt，±2%）
            wt_mismatches: list[str] = []
            for s_lbl, m_rows in (("电气", e_rows), ("光缆", o_rows)):
                for mr in m_rows:
                    uwc = mr.get("unit_wt_check")
                    if isinstance(uwc, dict) and uwc.get("checked") and uwc.get("ok") is False:
                        mo = mr.get("out") or {}
                        wt_mismatches.append(f"{s_lbl}:{mo.get('材料名称') or ''}/{mo.get('规格型号') or ''}")
            blocking_06 = bool(bad_sub or by_proj_bad or scale_bad)
            ok_06 = not blocking_06 and len(wt_mismatches) == 0
            note_parts = [f"电气 {len(e_rows)} 条 · 光缆 {len(o_rows)} 条 · 结构汇总 {s_filled}/26 项"]
            if getattr(self, "_conv_crossings", None):
                note_parts.append(f"清册常规跨越 {len(self._conv_crossings)} 项")
            if sub_chks:
                note_parts.append(f"小计校验 {len(sub_chks) - len(bad_sub)}/{len(sub_chks)} 通过")
            if by_proj_bad:
                note_parts.append("分工程守恒异常：" + "；".join(by_proj_bad[:3]))
            if scale_bad:
                note_parts.append("量纲异常：" + "；".join(scale_bad[:3]))
            if wt_mismatches:
                note_parts.append(f"行级单重偏离(>2%) {len(wt_mismatches)} 项（{', '.join(wt_mismatches[:3])}）")
            checks.append({
                "code": "CHK-06",
                "name": "设备材料清册三表投射、单位换算与分章平衡",
                "actual": float(len(e_rows) + len(o_rows) + s_filled),
                "expect": float(len(e_rows) + len(o_rows) + s_filled),
                "diff": float(-(len(bad_sub) + len(by_proj_bad) + len(scale_bad))),
                "rate": 0.0 if not blocking_06 else round((len(bad_sub) + len(by_proj_bad) + len(scale_bad)) / max(len(sub_chks) + s_filled, 1), 4),
                "tolerance": 0.005,
                "unit": "项",
                "ok": ok_06,
                "kind": "normal" if ok_06 else ("warn" if not blocking_06 else "blocking"),
                "required_for_export": blocking_06,
                "n": len(e_rows) + len(o_rows) + s_filled,
                "unit_wt_mismatches": wt_mismatches,
                "by_project_mismatches": by_proj_bad,
                "note": " · ".join(note_parts),
            })

        # CHK-07 塔型与基础四腿物理完整性校验（容差 0%，任何 1 基腿数异常必须拦截）
        fdn_rows = (target_store.get_sheet("基础明细表") or {}).get("rows") or []
        if fdn_rows and tower_rows:
            kind_by_tid = {(r.get("out") or {}).get("杆塔号"): (r.get("out") or {}).get("杆塔类型") for r in tower_rows}
            ok_phys = 0
            bad_tids = []
            unack_bad = 0
            for fr in fdn_rows:
                fo = fr.get("out") or {}
                fp = fr.get("prov") or {}
                tid = fo.get("杆塔号")
                leg_models = [fo.get(f"基础型号.{k}腿") for k in ("A", "B", "C", "D") if fo.get(f"基础型号.{k}腿")]
                legs_cnt = len(leg_models)
                is_pole = (kind_by_tid.get(tid) == "钢管杆")
                is_combined_fdn = (legs_cnt == 1 and str(leg_models[0]).upper().startswith("LH"))
                if (is_pole and legs_cnt >= 1) or is_combined_fdn or (not is_pole and legs_cnt == 4):
                    ok_phys += 1
                else:
                    bad_tids.append(f"{tid}({legs_cnt}腿)")
                    if not all(is_human_protected(fp.get(f"基础型号.{k}腿")) for k in "ABCD"):
                        unack_bad += 1
            diff_p7 = ok_phys - len(fdn_rows)
            rate_p7 = abs(diff_p7) / max(len(fdn_rows), 1)
            ok_p7 = diff_p7 == 0
            checks.append({
                "code": "CHK-07",
                "name": "塔型与基础腿数物理完整性",
                "actual": float(ok_phys),
                "expect": float(len(fdn_rows)),
                "diff": float(diff_p7),
                "rate": round(rate_p7, 4),
                "tolerance": 0.0,
                "unit": "基",
                "ok": ok_p7,
                "required_for_export": bool(not ok_p7 and unack_bad > 0),
                "n": len(fdn_rows),
                "note": "全部角钢塔 4 腿齐全、钢管杆独桩齐全" if not bad_tids else f"腿数异常：{', '.join(bad_tids[:6])}{'等' if len(bad_tids) > 6 else ''}",
            })

        # CHK-08 升级：基础库 + 基础明细表 L..O 本体附加砼 vs 结构设备材料表 R11（双态自适应 + per_project）
        def _struct_row_by_tr(tr_no: int):
            for _sr in s_rows:
                if _sr.get("template_row") == tr_no:
                    return _sr
            return None

        _r11_row = _struct_row_by_tr(11)
        _r08_row = _struct_row_by_tr(8)
        _r07_row = _struct_row_by_tr(7)

        conc_bench = struct_meta.get("concrete_body_m3")
        if conc_bench is None and _r11_row:
            _q11 = (_r11_row.get("out") or {}).get("数量（不含损耗）")
            if isinstance(_q11, (int, float)) and not isinstance(_q11, bool):
                conc_bench = float(_q11)
        # P1-7b：支持 struct_meta 锯齿砼独立建账（若 materials.py 尚未从 R11 剥离则在 CHK-08 口径扣减，已剥离则绝不二次扣减）
        _sawtooth_raw = struct_meta.get("sawtooth_m3")
        sawtooth_m3 = float(_sawtooth_raw) if isinstance(_sawtooth_raw, (int, float)) and not isinstance(_sawtooth_raw, bool) and float(_sawtooth_raw) > 0 else 0.0
        sawtooth_by_pid = struct_meta.get("sawtooth_m3_by_project") if isinstance(struct_meta.get("sawtooth_m3_by_project"), dict) else {}
        sawtooth_already_excluded = bool(struct_meta.get("sawtooth_excluded_from_r11"))
        if conc_bench is not None and sawtooth_m3 > 0 and not sawtooth_already_excluded:
            conc_bench = round(max(0.0, float(conc_bench) - sawtooth_m3), 3)

        lib_rows_all = (target_store.get_sheet("基础库") or {}).get("rows") or []
        is_manual_empty_lib = bool(SHEET_SCHEMAS.get("基础库", {}).get("manual_template_only")) and len(lib_rows_all) == 0
        lib_by_model = {}
        for lr in lib_rows_all:
            mk = str((lr.get("out") or {}).get("基础型号") or "").strip().replace("（", "(").replace("）", ")").upper()
            if mk:
                lib_by_model[mk] = lr

        def _lookup_lib_row(raw_m: str):
            m_norm = str(raw_m or "").strip().replace("（", "(").replace("）", ")").upper()
            if not m_norm:
                return None
            if m_norm in lib_by_model:
                return lib_by_model[m_norm]
            m_base = m_norm.split("(")[0].strip()
            return lib_by_model.get(m_base)

        def _row_fdn_conc_with_extra(fr: dict) -> tuple[float | None, bool, float]:
            """返回 (该塔含本体附加砼后的总砼量, 是否完整覆盖, 该塔本体附加砼小计)。"""
            fo = fr.get("out") or {}
            fp = fr.get("prov") or {}
            extra_legs = sum(
                float(fo.get(f"本体附加砼.{lg}腿"))
                for lg in "ABCD"
                if isinstance(fo.get(f"本体附加砼.{lg}腿"), (int, float)) and not isinstance(fo.get(f"本体附加砼.{lg}腿"), bool)
            )
            col = "基础总砼量(参考m³)"
            if fo.get(col) is not None and (fp.get(col) or {}).get("missing_legs") == []:
                val = float(fo[col])
                # recalc_foundation_links (method=="rollup") 已累加 L..O 本体附加砼，避免重复叠加；非 rollup 手填值且不含附加时补加
                if (fp.get(col) or {}).get("method") != "rollup" and extra_legs > 0:
                    val += extra_legs
                return round(val, 3), True, round(extra_legs, 3)
            if (fp.get(col) or {}).get("missing_legs"):
                return None, False, round(extra_legs, 3)
            # 若尚未执行 rollup 但基础库已齐全，按 基础库 C + 基础明细表 L..O 实时计算
            legs = [lg for lg in "ABCD" if str(fo.get(f"基础型号.{lg}腿") or "").strip()]
            if not legs:
                return None, False, round(extra_legs, 3)
            acc = 0.0
            for lg in legs:
                lr = _lookup_lib_row(fo.get(f"基础型号.{lg}腿"))
                c_val = (lr.get("out") or {}).get("基础.砼量(m³)") if lr else None
                if not isinstance(c_val, (int, float)) or isinstance(c_val, bool):
                    return None, False, round(extra_legs, 3)
                ex_lg = fo.get(f"本体附加砼.{lg}腿")
                acc += float(c_val) + (float(ex_lg) if isinstance(ex_lg, (int, float)) and not isinstance(ex_lg, bool) else 0.0)
            return round(acc, 3), True, round(extra_legs, 3)

        if fdn_rows:
            if is_manual_empty_lib:
                basis = ({"value": conc_bench, "source": "结构设备材料表 R11（基础本体砼）"}
                         if conc_bench is not None else None)
                checks.append({
                    "code": "CHK-08",
                    "name": "基础本体混凝土跨表守恒",
                    "actual": 0.0,
                    "expect": float(conc_bench) if conc_bench is not None else None,
                    "diff": None,
                    "rate": None,
                    "tolerance": 0.05,
                    "tolerance_unit": "%",
                    "unit": "m³",
                    "n": 0,
                    "coverage": 0.0,
                    "ok": True,
                    "kind": "skipped_manual_lib",
                    "required_for_export": False,
                    "actual_source": "基础库（模板手动维护）",
                    "baseline_source": basis["source"] if basis else None,
                    "participants": [],
                    "note": "基础库按客户规范免自动提取（模板手动维护），人工录入或解析施工图后自动激活核算",
                })
            else:
                col = "基础总砼量(参考m³)"
                verified = []
                fdn_conc_sum = 0.0
                extra_conc_total = 0.0
                fdn_conc_by_pid: dict[str, float] = {}
                fdn_cov_by_pid: dict[str, int] = {}
                fdn_tot_by_pid: dict[str, int] = {}
                for row in fdn_rows:
                    f_pid = str(row.get("project_id") or "").strip() or "_unassigned"
                    fdn_tot_by_pid[f_pid] = fdn_tot_by_pid.get(f_pid, 0) + 1
                    c_tot, is_ok, ex_c = _row_fdn_conc_with_extra(row)
                    if is_ok and c_tot is not None:
                        verified.append(row)
                        fdn_conc_sum += c_tot
                        extra_conc_total += ex_c
                        fdn_conc_by_pid[f_pid] = fdn_conc_by_pid.get(f_pid, 0.0) + c_tot
                        fdn_cov_by_pid[f_pid] = fdn_cov_by_pid.get(f_pid, 0) + 1
                fdn_conc_sum = round(fdn_conc_sum, 2)
                covered = len(verified)
                incomplete = covered < len(fdn_rows)
                basis = ({"value": conc_bench, "source": "结构设备材料表 R11（基础本体含附加砼）"}
                         if conc_bench is not None else None)
                check = check_total("CHK-08", "基础本体混凝土跨表守恒", fdn_conc_sum,
                                    "基础本体混凝土总量", "m³", covered, "基础库+基础明细L..O附加砼合计", 0.05,
                                    baseline=basis)
                used_models = {
                    str(row["out"].get(f"基础型号.{leg}腿") or "").strip().replace("（", "(").replace("）", ")").upper()
                    for row in verified for leg in "ABCD"
                }
                used_models.discard("")
                used_bases = {m.split("(")[0].strip() for m in used_models}
                check["participants"] = [
                    {"sheet": "基础库", "row_idx": idx, "col_key": "基础.砼量(m³)"}
                    for idx, row in enumerate(lib_rows_all)
                    if (
                        str(row["out"].get("基础型号") or "").strip().replace("（", "(").replace("）", ")").upper() in used_models
                        or str(row["out"].get("基础型号") or "").strip().replace("（", "(").replace("）", ")").upper() in used_bases
                    )
                    and row["out"].get("基础.砼量(m³)") is not None
                ]
                check.update(coverage=round(covered / len(fdn_rows), 4))
                if sawtooth_m3 > 0:
                    check["sawtooth_m3"] = round(sawtooth_m3, 3)
                    if check.get("note"):
                        check["note"] = f"{check['note']}（锯齿砼 {sawtooth_m3:.2f} m³ 已单列不计入本体对比）"
                if extra_conc_total > 0 and check.get("note"):
                    check["note"] = f"{check['note']}（已叠加本体附加砼 {extra_conc_total:.2f} m³）"
                if incomplete:
                    unverified_rows = [r for r in fdn_rows if r not in verified]
                    missing_models = set()
                    all_missing_ack = True
                    for ur in unverified_rows:
                        uo = ur.get("out") or {}
                        up = (ur.get("prov") or {}).get(col) or {}
                        if is_human_protected(up):
                            continue
                        mlegs = up.get("missing_legs") or [lg for lg in "ABCD" if str(uo.get(f"基础型号.{lg}腿") or "").strip()]
                        if not mlegs:
                            all_missing_ack = False
                            break
                        for lg in mlegs:
                            m_raw = str(uo.get(f"基础型号.{lg}腿") or "").strip().upper()
                            lr = _lookup_lib_row(m_raw)
                            if not lr or not is_human_protected((lr.get("prov") or {}).get("基础.砼量(m³)")):
                                all_missing_ack = False
                                break
                            missing_models.add(m_raw)
                    not_exceeding = conc_bench is None or fdn_conc_sum <= float(conc_bench) * 1.05 + 1e-9
                    if all_missing_ack and not_exceeding:
                        check.update(
                            ok=False,
                            kind="acknowledged_incomplete",
                            required_for_export=False,
                            note=f"完整塔位 {covered}/{len(fdn_rows)} 基（缺图型号 {', '.join(sorted(missing_models))} 已由人工确认留空放行）",
                        )
                    else:
                        check.update(
                            ok=False, kind="incomplete", required_for_export=True,
                            note=f"完整塔位 {covered}/{len(fdn_rows)} 基，缺项详见基础明细",
                        )
                chk08_per_proj = []
                r11_bp = (_r11_row.get("by_project") if isinstance(_r11_row, dict) else None) or {}
                for pid in ordered_pids:
                    pname = proj_names.get(pid, pid)
                    p_act = round(fdn_conc_by_pid.get(pid, 0.0), 2)
                    p_cov = fdn_cov_by_pid.get(pid, 0)
                    p_tot = fdn_tot_by_pid.get(pid, 0)
                    b_ent = _lookup_proj_bench(pid, pname)
                    b_val = b_ent.get("concrete_body_m3")
                    if b_val is None and isinstance(r11_bp.get(pid), dict):
                        b_val = r11_bp[pid].get("qty")
                    p_exp = round(float(b_val), 2) if isinstance(b_val, (int, float)) else None
                    p_saw_raw = sawtooth_by_pid.get(pid) if pid in sawtooth_by_pid else b_ent.get("sawtooth_m3")
                    p_saw = float(p_saw_raw) if isinstance(p_saw_raw, (int, float)) and not isinstance(p_saw_raw, bool) and float(p_saw_raw) > 0 else 0.0
                    if p_exp is not None and p_saw > 0 and not sawtooth_already_excluded:
                        p_exp = round(max(0.0, p_exp - p_saw), 2)
                    if p_exp is not None and p_exp > 0:
                        p_diff = round(p_act - p_exp, 2)
                        p_rate = abs(p_diff) / p_exp
                        p_ok = p_rate <= 0.05 + 1e-9 and p_cov == p_tot
                        p_note = f"闭合（{p_cov}/{p_tot} 基，差值 {p_diff:+.2f} m³）" if p_ok else f"偏差 {p_diff:+.2f} m³（{p_rate * 100:.1f}%，{p_cov}/{p_tot} 基）"
                    else:
                        p_ok = p_cov == p_tot
                        p_note = f"覆盖 {p_cov}/{p_tot} 基（无分工程 R11 基准）"
                    chk08_per_proj.append({
                        "project_id": pid, "project_name": pname,
                        "actual": p_act, "expect": p_exp, "unit": "m³", "ok": p_ok, "note": p_note,
                    })
                check["per_project"] = chk08_per_proj
                pending_count = sum(((r.get("prov") or {}).get("基础总砼量(参考m³)") or {}).get("status") == "pending"
                                    for r in verified)
                check["pending_towers"] = pending_count
                if pending_count:
                    check["note"] = (check.get("note") or "") + f"（含 {pending_count} 基待核参考值）"
                checks.append(check)

        # CHK-09 地脚螺栓总重跨表闭环（《杆塔明细表》逐基合计 vs 《结构设备材料表》R10 基准）
        bolt_bench = struct_meta.get("anchor_bolt_t")
        if bolt_bench is None and per_proj_bench:
            _pp_b = [float(v["anchor_bolt_t"]) for v in per_proj_bench.values() if isinstance(v, dict) and isinstance(v.get("anchor_bolt_t"), (int, float))]
            if _pp_b:
                bolt_bench = round(sum(_pp_b), 3)
        if bolt_bench is not None and tower_rows:
            bolt_vals = [
                float((r.get("out") or {}).get("地脚螺栓（kg）"))
                for r in tower_rows
                if isinstance((r.get("out") or {}).get("地脚螺栓（kg）"), (int, float))
            ]
            bolt_sum_t = round(sum(bolt_vals) / 1000.0, 3)
            bolt_cov = len(bolt_vals)
            bolt_check = check_total(
                "CHK-09", "地脚螺栓总重跨表守恒", bolt_sum_t,
                "地脚螺栓总量", "t", bolt_cov, "杆塔明细逐基合计", 0.01,
                absolute=True,
                baseline={"value": bolt_bench, "source": "结构设备材料表 R10（地脚螺栓）"},
            )
            bolt_check["coverage"] = round(bolt_cov / len(tower_rows), 4)
            if bolt_cov < len(tower_rows):
                missing_bolt_rows = [
                    r for r in tower_rows
                    if not isinstance((r.get("out") or {}).get("地脚螺栓（kg）"), (int, float))
                ]
                bolt_ack = bool(
                    bolt_sum_t <= float(bolt_bench) + 0.01 + 1e-9
                    and all(is_human_protected((r.get("prov") or {}).get("地脚螺栓（kg）")) for r in missing_bolt_rows)
                )
                bolt_check.update(
                    ok=False,
                    kind="acknowledged_incomplete" if bolt_ack else "incomplete",
                    required_for_export=not bolt_ack,
                    note=f"已回填 {bolt_cov}/{len(tower_rows)} 基，其余塔基待核实清册覆盖范围",
                )
            chk09_per_proj = []
            for pid in ordered_pids:
                p_rows = towers_by_pid.get(pid) or []
                pname = proj_names.get(pid, pid)
                p_bvals = [
                    float((r.get("out") or {}).get("地脚螺栓（kg）"))
                    for r in p_rows
                    if isinstance((r.get("out") or {}).get("地脚螺栓（kg）"), (int, float))
                ]
                p_act = round(sum(p_bvals) / 1000.0, 3)
                b_ent = _lookup_proj_bench(pid, pname)
                b_val = b_ent.get("anchor_bolt_t")
                p_exp = round(float(b_val), 3) if isinstance(b_val, (int, float)) else None
                if p_exp is not None:
                    p_diff = round(p_act - p_exp, 3)
                    p_ok = abs(p_diff) <= 0.01 + 1e-9 and len(p_bvals) == len(p_rows)
                    p_note = (
                        f"已回填 {len(p_bvals)}/{len(p_rows)} 基，差值 {p_diff:+.3f} t"
                    )
                else:
                    p_ok = len(p_bvals) == len(p_rows)
                    p_note = f"已回填 {len(p_bvals)}/{len(p_rows)} 基（无分工程清册基准）"
                chk09_per_proj.append({
                    "project_id": pid,
                    "project_name": pname,
                    "actual": p_act,
                    "expect": p_exp,
                    "unit": "t",
                    "ok": p_ok,
                    "note": p_note,
                })
            bolt_check["per_project"] = chk09_per_proj
            checks.append(bolt_check)

        # CHK-10 升级：基础本体钢筋总重跨表守恒（双态自适应 + R08 与 R07+R08 双基准防护板重复计材价 + per_project）
        rebar_bench = struct_meta.get("rebar_body_t")
        if rebar_bench is None and _r08_row:
            _q08 = (_r08_row.get("out") or {}).get("数量（不含损耗）")
            if isinstance(_q08, (int, float)) and not isinstance(_q08, bool):
                rebar_bench = float(_q08)
        guard_plate_t = struct_meta.get("guard_plate_t")
        if guard_plate_t is None and _r07_row:
            _q07 = (_r07_row.get("out") or {}).get("数量（不含损耗）")
            if isinstance(_q07, (int, float)) and not isinstance(_q07, bool):
                guard_plate_t = float(_q07)

        if rebar_bench is not None and fdn_rows:
            r08_val = float(rebar_bench)
            r07_val = float(guard_plate_t) if isinstance(guard_plate_t, (int, float)) and float(guard_plate_t) > 0 else 0.0
            r07_r08_val = round(r08_val + r07_val, 3) if r07_val > 0 else None
            if is_manual_empty_lib:
                checks.append({
                    "code": "CHK-10",
                    "name": "基础本体钢筋跨表守恒",
                    "actual": 0.0,
                    "expect": r08_val,
                    "diff": None,
                    "rate": None,
                    "tolerance": 0.05,
                    "tolerance_unit": "%",
                    "unit": "t",
                    "n": 0,
                    "coverage": 0.0,
                    "ok": True,
                    "kind": "skipped_manual_lib",
                    "required_for_export": False,
                    "actual_source": "基础库（模板手动维护）",
                    "baseline_source": "结构设备材料表 R08（基础钢筋）",
                    "dual_benchmark": {"R08": r08_val, "R07_plus_R08": r07_r08_val},
                    "participants": [],
                    "note": "基础库按客户规范免自动提取（模板手动维护），人工录入或解析施工图后自动激活核算",
                })
            else:
                r_col = "基础总钢筋(参考kg)"
                r_verified = []
                rebar_sum_kg = 0.0
                rebar_by_pid_t: dict[str, float] = {}
                rebar_cov_by_pid: dict[str, int] = {}
                rebar_tot_by_pid: dict[str, int] = {}
                for row in fdn_rows:
                    f_pid = str(row.get("project_id") or "").strip() or "_unassigned"
                    rebar_tot_by_pid[f_pid] = rebar_tot_by_pid.get(f_pid, 0) + 1
                    ro = row.get("out") or {}
                    rp = row.get("prov") or {}
                    if ro.get(r_col) is not None and (rp.get(r_col) or {}).get("missing_legs") == []:
                        kg_v = float(ro[r_col])
                        r_verified.append(row)
                        rebar_sum_kg += kg_v
                        rebar_by_pid_t[f_pid] = rebar_by_pid_t.get(f_pid, 0.0) + kg_v / 1000.0
                        rebar_cov_by_pid[f_pid] = rebar_cov_by_pid.get(f_pid, 0) + 1
                    elif not (rp.get(r_col) or {}).get("missing_legs"):
                        legs = [lg for lg in "ABCD" if str(ro.get(f"基础型号.{lg}腿") or "").strip()]
                        if legs:
                            acc_kg = 0.0
                            all_ok = True
                            for lg in legs:
                                lr = _lookup_lib_row(ro.get(f"基础型号.{lg}腿"))
                                hrb = (lr.get("out") or {}).get("基础钢筋量（kg）.HRB400") if lr else None
                                hpb = (lr.get("out") or {}).get("基础钢筋量（kg）.HPB300") if lr else None
                                if isinstance(hrb, (int, float)) and isinstance(hpb, (int, float)):
                                    acc_kg += float(hrb) + float(hpb)
                                else:
                                    all_ok = False
                                    break
                            if all_ok:
                                r_verified.append(row)
                                rebar_sum_kg += acc_kg
                                rebar_by_pid_t[f_pid] = rebar_by_pid_t.get(f_pid, 0.0) + acc_kg / 1000.0
                                rebar_cov_by_pid[f_pid] = rebar_cov_by_pid.get(f_pid, 0) + 1

                rebar_sum_t = round(rebar_sum_kg / 1000.0, 3)
                r_cov = len(r_verified)
                rate_r08 = abs(rebar_sum_t - r08_val) / r08_val if r08_val > 0 else 0.0
                rate_r0708 = (abs(rebar_sum_t - r07_r08_val) / r07_r08_val) if (r07_r08_val and r07_r08_val > 0) else None
                use_dual = bool(r07_r08_val is not None and rate_r0708 is not None and rate_r0708 < rate_r08)
                chosen_bench = r07_r08_val if use_dual else r08_val
                chosen_src = (
                    f"结构设备材料表 R07+R08（护板 {r07_val:g}t + 基础钢筋 {r08_val:g}t）"
                    if use_dual
                    else "结构设备材料表 R08（基础钢筋）"
                )
                r_check = check_total(
                    "CHK-10", "基础本体钢筋跨表守恒", rebar_sum_t,
                    "基础本体钢筋总量", "t", r_cov, "基础明细完整塔位四腿钢筋合计", 0.05,
                    baseline={"value": chosen_bench, "source": chosen_src},
                )
                r_check["coverage"] = round(r_cov / len(fdn_rows), 4)
                r_check["dual_benchmark"] = {
                    "R08": r08_val,
                    "R08_rate": round(rate_r08, 4),
                    "R07_plus_R08": r07_r08_val,
                    "R07_plus_R08_rate": round(rate_r0708, 4) if rate_r0708 is not None else None,
                    "matched_basis": "R07+R08" if use_dual else "R08",
                }
                if r07_r08_val is not None:
                    r_check["note"] = (
                        f"双基准核对：vs R08({r08_val:g}t) 偏差 {rate_r08 * 100:.1f}%，vs R07+R08({r07_r08_val:g}t) 偏差 {rate_r0708 * 100:.1f}%；"
                        "导入造价软件时注意核查护板计价口径，严防在基础库钢筋与结构表 R07 重复计材价"
                    )
                if r_cov < len(fdn_rows):
                    r_unverified = [r for r in fdn_rows if r not in r_verified]
                    r_ack = True
                    for ur in r_unverified:
                        uo = ur.get("out") or {}
                        up = (ur.get("prov") or {}).get(r_col) or {}
                        if is_human_protected(up):
                            continue
                        mlegs = up.get("missing_legs") or [lg for lg in "ABCD" if str(uo.get(f"基础型号.{lg}腿") or "").strip()]
                        if not mlegs:
                            r_ack = False
                            break
                        for lg in mlegs:
                            lr = _lookup_lib_row(uo.get(f"基础型号.{lg}腿"))
                            if not lr or not (
                                is_human_protected((lr.get("prov") or {}).get("基础钢筋量（kg）.HRB400"))
                                or is_human_protected((lr.get("prov") or {}).get("基础.砼量(m³)"))
                            ):
                                r_ack = False
                                break
                    r_ack = bool(r_ack and rebar_sum_t <= float(chosen_bench) * 1.05 + 1e-9)
                    r_check.update(
                        ok=False,
                        kind="acknowledged_incomplete" if r_ack else "incomplete",
                        required_for_export=not r_ack,
                        note=f"完整塔位 {r_cov}/{len(fdn_rows)} 基，缺项详见基础库/基础明细",
                    )
                chk10_per_proj = []
                r08_bp = (_r08_row.get("by_project") if isinstance(_r08_row, dict) else None) or {}
                r07_bp = (_r07_row.get("by_project") if isinstance(_r07_row, dict) else None) or {}
                for pid in ordered_pids:
                    pname = proj_names.get(pid, pid)
                    p_act = round(rebar_by_pid_t.get(pid, 0.0), 3)
                    p_cov = rebar_cov_by_pid.get(pid, 0)
                    p_tot = rebar_tot_by_pid.get(pid, 0)
                    b_ent = _lookup_proj_bench(pid, pname)
                    p_r08 = b_ent.get("rebar_body_t")
                    if p_r08 is None and isinstance(r08_bp.get(pid), dict):
                        p_r08 = r08_bp[pid].get("qty")
                    p_r07 = b_ent.get("guard_plate_t")
                    if p_r07 is None and isinstance(r07_bp.get(pid), dict):
                        p_r07 = r07_bp[pid].get("qty")
                    p_exp = round(float(p_r08), 3) if isinstance(p_r08, (int, float)) else None
                    p_exp_dual = round(p_exp + float(p_r07), 3) if (p_exp is not None and isinstance(p_r07, (int, float)) and float(p_r07) > 0) else None
                    if p_exp is not None and p_exp > 0:
                        r1 = abs(p_act - p_exp) / p_exp
                        r2 = abs(p_act - p_exp_dual) / p_exp_dual if p_exp_dual else None
                        best_r = min(r1, r2) if r2 is not None else r1
                        p_ok = best_r <= 0.05 + 1e-9 and p_cov == p_tot
                        p_note = f"闭合（{p_cov}/{p_tot} 基，最小偏差 {best_r * 100:.1f}%）" if p_ok else f"偏差 {best_r * 100:.1f}%（{p_cov}/{p_tot} 基）"
                    else:
                        p_ok = p_cov == p_tot
                        p_note = f"覆盖 {p_cov}/{p_tot} 基（无分工程 R08 基准）"
                    chk10_per_proj.append({
                        "project_id": pid, "project_name": pname,
                        "actual": p_act, "expect": p_exp, "expect_r07_r08": p_exp_dual,
                        "unit": "t", "ok": p_ok, "note": p_note,
                    })
                r_check["per_project"] = chk10_per_proj
                pending_count = sum(((r.get("prov") or {}).get(r_col) or {}).get("status") == "pending"
                                    for r in r_verified)
                r_check["pending_towers"] = pending_count
                if pending_count:
                    r_check["note"] = (r_check.get("note") or "") + f"（含 {pending_count} 基待核参考值）"
                checks.append(r_check)

        # CHK-11 基础有筋护壁混凝土跨表守恒（即使 wall_legs 为空也必须运行校验，严禁静默跳过 100% 漏提）
        wall_conc_bench = struct_meta.get("concrete_wall_m3")
        if wall_conc_bench is not None and float(wall_conc_bench) > 0 and fdn_rows:
            wall_legs = [
                sum(float(row["out"][f"有筋护壁砼.{lg}腿"]) for lg in "ABCD"
                    if isinstance(row["out"].get(f"有筋护壁砼.{lg}腿"), (int, float)))
                for row in fdn_rows
                if any(isinstance(row["out"].get(f"有筋护壁砼.{lg}腿"), (int, float)) for lg in "ABCD")
            ]
            wall_sum_m3 = round(sum(wall_legs), 3)
            w_check = check_total(
                "CHK-11", "基础护壁混凝土跨表守恒", wall_sum_m3,
                "基础护壁混凝土总量", "m³", len(wall_legs), "基础明细逐腿有筋护壁砼合计", 0.03,
                baseline={"value": wall_conc_bench, "source": "结构设备材料表 R12（基础护壁）"},
            )
            w_check["coverage"] = round(len(wall_legs) / len(fdn_rows), 4)
            if not wall_legs:
                w_check.update(
                    ok=False,
                    kind="incomplete",
                    required_for_export=True,
                    note=f"清册存在基础护壁砼基准 {float(wall_conc_bench):g} m³，但《基础明细表》尚未提取到有筋护壁砼",
                )
            checks.append(w_check)

        # CHK-12 地形比例横向闭合校验（优先按单项工程 meta.projects 三块地形逐项校验，兼容旧 meta.terrain_blocks 与行内地形，超 100% 阻断导出）
        t_keys = ("丘陵（%）", "泥沼（%）", "一般山地（%）", "河网（%）", "高山大岭（%）", "峻岭（%）", "沙漠（%）")
        t_checked = 0
        bad_segs = []
        basic_meta_all = basic.get("meta") or {}
        proj_meta_map = basic_meta_all.get("projects") if isinstance(basic_meta_all.get("projects"), dict) else {}
        if proj_meta_map:
            for pid, pinfo in proj_meta_map.items():
                if not isinstance(pinfo, dict):
                    continue
                p_lbl = str(pinfo.get("project_name") or pid).strip()
                p_tbs = pinfo.get("terrain_blocks") or {}
                if not isinstance(p_tbs, dict):
                    continue
                for b_name, b_vals in p_tbs.items():
                    if not isinstance(b_vals, dict):
                        continue
                    vals = [float(b_vals[k]) for k in t_keys if isinstance(b_vals.get(k), (int, float)) and not isinstance(b_vals.get(k), bool)]
                    if not vals:
                        continue
                    t_checked += 1
                    s_pct = round(sum(vals), 2)
                    if s_pct > 100.1 or s_pct < 0.0:
                        bad_segs.append(f"{p_lbl}·{b_name}({s_pct:g}%)")
        else:
            t_blocks_meta = basic_meta_all.get("terrain_blocks") or {}
            if isinstance(t_blocks_meta, dict) and t_blocks_meta:
                for b_name, b_vals in t_blocks_meta.items():
                    if not isinstance(b_vals, dict):
                        continue
                    vals = [float(b_vals[k]) for k in t_keys if isinstance(b_vals.get(k), (int, float))]
                    if not vals:
                        continue
                    t_checked += 1
                    s_pct = round(sum(vals), 2)
                    if s_pct > 100.1 or s_pct < 0.0:
                        bad_segs.append(f"{b_name}({s_pct:g}%)")
            if basic["rows"]:
                for br in basic["rows"]:
                    bo = br.get("out") or {}
                    vals = [float(bo[k]) for k in t_keys if isinstance(bo.get(k), (int, float))]
                    if not vals:
                        continue
                    t_checked += 1
                    s_pct = round(sum(vals), 2)
                    if s_pct > 100.1 or s_pct < 0.0:
                        bad_segs.append(f"{bo.get('线路段名称', '段')}({s_pct:g}%)")
        if t_checked > 0:
            ok_12 = len(bad_segs) == 0
            checks.append({
                "code": "CHK-12",
                "name": "地形比例横向闭合（≤100%，余数为平地）",
                "actual": float(t_checked - len(bad_segs)),
                "expect": float(t_checked),
                "diff": float(-len(bad_segs)),
                "rate": round(len(bad_segs) / max(t_checked, 1), 4),
                "tolerance": 0.0,
                "unit": "段",
                "ok": ok_12,
                "required_for_export": not ok_12,
                "n": t_checked,
                "note": "全部线路段地形百分比闭合（架线/运输/杆塔三块一致）" if ok_12 else f"地形超限：{', '.join(bad_segs)}",
            })

        # ------------------------------------------------------------------
        # 新增 CHK-13 ~ CHK-17（20261208 剩余六表跨表闭合与合规校验矩阵）
        # ------------------------------------------------------------------
        import re as _re_chk

        def _circuit_factor(circ_str: str) -> int:
            s = str(circ_str or "")
            if any(k in s for k in ("四回", "4回")):
                return 4
            if any(k in s for k in ("三回", "3回")):
                return 3
            if any(k in s for k in ("双回", "2回")):
                return 2
            return 1

        def _bundle_count(bundle_str) -> int:
            s = str(bundle_str or "").strip()
            if not s:
                return 1
            for token, n_b in (("八", 8), ("六", 6), ("四", 4), ("三", 3), ("双", 2), ("二", 2), ("单", 1)):
                if token in s:
                    return n_b
            m_b = _re_chk.search(r"(\d+)", s)
            return max(1, int(m_b.group(1))) if m_b else 1

        def _parse_kv_int(kv_str) -> int | None:
            m_kv = _re_chk.search(r"(500|220|110|35)", str(kv_str or ""))
            return int(m_kv.group(1)) if m_kv else None

        # CHK-13 串型与防振锤双源对账及串/组/个防翻倍校验（#5b 扩展四维分工程明细）
        str_rows = (target_store.get_sheet("串型汇总表") or {}).get("rows") or []
        if str_rows:
            str_susp_sum = 0.0
            str_tens_sum = 0.0
            str_jump_sum = 0.0
            str_damp_sum = 0.0
            has_double_tens_model = False
            str_susp_by_pid: dict[str, float] = {}
            str_tens_by_pid: dict[str, float] = {}
            str_jump_by_pid: dict[str, float] = {}
            str_damp_by_pid: dict[str, float] = {}
            dual_conflicts: list[str] = []

            for sr in str_rows:
                so = sr.get("out") or {}
                sp = sr.get("prov") or {}
                s_pid = str(sr.get("project_id") or "").strip() or "_unassigned"
                sq = so.get("导线悬垂串.串数")
                tq = so.get("导线耐张串.数量(组)")
                jq = so.get("导线跳线串.串数")
                dq = so.get("防振锤.数量（个）")
                if isinstance(sq, (int, float)) and not isinstance(sq, bool):
                    str_susp_sum += float(sq)
                    str_susp_by_pid[s_pid] = str_susp_by_pid.get(s_pid, 0.0) + float(sq)
                if isinstance(tq, (int, float)) and not isinstance(tq, bool):
                    str_tens_sum += float(tq)
                    str_tens_by_pid[s_pid] = str_tens_by_pid.get(s_pid, 0.0) + float(tq)
                if isinstance(jq, (int, float)) and not isinstance(jq, bool):
                    str_jump_sum += float(jq)
                    str_jump_by_pid[s_pid] = str_jump_by_pid.get(s_pid, 0.0) + float(jq)
                if isinstance(dq, (int, float)) and not isinstance(dq, bool):
                    str_damp_sum += float(dq)
                    str_damp_by_pid[s_pid] = str_damp_by_pid.get(s_pid, 0.0) + float(dq)
                t_mod = str(so.get("导线耐张串.型号") or "").strip().upper()
                if t_mod and (_re_chk.match(r"^2[A-Z]*N", t_mod) or "双联" in t_mod):
                    has_double_tens_model = True
                for ck in ("导线悬垂串.串数", "导线耐张串.数量(组)", "导线跳线串.串数", "防振锤.数量（个）"):
                    pv_c = sp.get(ck) or {}
                    if pv_c.get("status") == "conflict" and not is_human_protected(pv_c):
                        dual_conflicts.append(f"{ck}={so.get(ck)}")

            mat_damp_sum = 0.0
            mat_damp_by_pid: dict[str, float] = {}
            mat_damp_units: set[str] = set()
            mat_ins_susp = 0.0
            mat_ins_tens = 0.0
            mat_ins_jump = 0.0
            mat_ins_susp_by_pid: dict[str, float] = {}
            mat_ins_tens_by_pid: dict[str, float] = {}
            mat_ins_jump_by_pid: dict[str, float] = {}
            for mr in (*e_rows, *o_rows):
                mo = mr.get("out") or {}
                m_name = str(mo.get("材料名称") or "")
                m_spec = str(mo.get("规格型号") or "")
                m_unit = str(mo.get("单位") or "").strip()
                cat = str(mr.get("item_category") or "").strip().lower()
                mq = mo.get("设计用量（不含损耗）")
                if not isinstance(mq, (int, float)) or isinstance(mq, bool) or float(mq) <= 0:
                    continue
                m_pid = str(mr.get("project_id") or "").strip() or "_unassigned"
                if cat == "damper" or "防振锤" in m_name or _re_chk.match(r"^FR[A-Z0-9\-]*", m_spec.strip().upper()):
                    mat_damp_sum += float(mq)
                    mat_damp_by_pid[m_pid] = mat_damp_by_pid.get(m_pid, 0.0) + float(mq)
                    if m_unit:
                        mat_damp_units.add(m_unit)
                elif (cat == "insulator" or "绝缘" in m_name or "悬垂串" in m_name or "耐张串" in m_name or "跳线串" in m_name) and m_unit not in ("片",):
                    if "跳线" in m_name or _re_chk.search(r"(?:^|\b)\d*T[-]", m_spec.upper()):
                        mat_ins_jump += float(mq)
                        mat_ins_jump_by_pid[m_pid] = mat_ins_jump_by_pid.get(m_pid, 0.0) + float(mq)
                    elif "耐张" in m_name or _re_chk.search(r"(?:^|\b)\d*N[-]", m_spec.upper()):
                        mat_ins_tens += float(mq)
                        mat_ins_tens_by_pid[m_pid] = mat_ins_tens_by_pid.get(m_pid, 0.0) + float(mq)
                    elif "悬垂" in m_name or _re_chk.search(r"(?:^|\b)\d*[XV][-]", m_spec.upper()):
                        mat_ins_susp += float(mq)
                        mat_ins_susp_by_pid[m_pid] = mat_ins_susp_by_pid.get(m_pid, 0.0) + float(mq)

            chk13_issues: list[str] = []
            doubling_alert = False
            # 维度 A：防振锤对账 + 套/付 vs 个 2 倍差拦截
            if mat_damp_sum > 0 and str_damp_sum > 0:
                d_ratio = str_damp_sum / mat_damp_sum
                if 1.85 <= d_ratio <= 2.15 or 0.45 <= d_ratio <= 0.55:
                    doubling_alert = True
                    chk13_issues.append(
                        f"防振锤 2 倍差告警：串型表 {str_damp_sum:g} 个 vs 清册 {mat_damp_sum:g}({'/'.join(sorted(mat_damp_units)) or '单位'})，请核查「套/付」是否等于 2 个（成对）"
                    )
                elif abs(str_damp_sum - mat_damp_sum) > 0.01:
                    chk13_issues.append(f"防振锤差异：串型表 {str_damp_sum:g} vs 清册设计量 {mat_damp_sum:g}")
            # 维度 B：绝缘子串对账 + 双联耐张「组」防翻倍
            if mat_ins_tens > 0 and str_tens_sum > 0:
                t_ratio = str_tens_sum / mat_ins_tens
                if 1.85 <= t_ratio <= 2.15:
                    doubling_alert = True
                    chk13_issues.append(f"耐张串 2 倍差告警：串型表 {str_tens_sum:g} 组 vs 清册 {mat_ins_tens:g}，疑将双联单联数×2误填为组")
                elif abs(str_tens_sum - mat_ins_tens) > 0.01:
                    chk13_issues.append(f"耐张串差异：串型表 {str_tens_sum:g} vs 清册 {mat_ins_tens:g}")
            if mat_ins_susp > 0 and str_susp_sum > 0 and abs(str_susp_sum - mat_ins_susp) > 0.01:
                chk13_issues.append(f"悬垂串差异：串型表 {str_susp_sum:g} vs 清册 {mat_ins_susp:g}")
            if mat_ins_jump > 0 and str_jump_sum > 0 and abs(str_jump_sum - mat_ins_jump) > 0.01:
                chk13_issues.append(f"跳线串差异：串型表 {str_jump_sum:g} vs 清册 {mat_ins_jump:g}")

            # 理论耐张组数 & 直线塔悬垂串合理性（结合杆塔明细表）
            if tower_rows:
                seg_circ = {
                    str((br.get("out") or {}).get("线路段名称") or "").strip(): _circuit_factor((br.get("out") or {}).get("回路类型"))
                    for br in (basic.get("rows") or [])
                }
                theory_tens_groups = 0.0
                theory_susp_strings = 0.0
                for tr in tower_rows:
                    to = tr.get("out") or {}
                    t_mod = str(to.get("杆塔型号") or "").strip().upper()
                    seg_n = str(to.get("线路段名称") or "").strip()
                    cf = seg_circ.get(seg_n, 2 if _re_chk.match(r"^2", t_mod) else 1)
                    ang = to.get("转角")
                    is_tens = bool(
                        _re_chk.search(r"[-_](?:S?J|DJ|N|G?FJ|GDJ)\d*", t_mod)
                        or (isinstance(ang, (int, float)) and abs(float(ang)) > 0.1)
                    )
                    if is_tens:
                        theory_tens_groups += 6.0 * cf
                    else:
                        theory_susp_strings += 3.0 * cf
                if has_double_tens_model and theory_tens_groups >= 6 and str_tens_sum > 0:
                    ratio_th = str_tens_sum / theory_tens_groups
                    if 1.8 <= ratio_th <= 2.25:
                        doubling_alert = True
                        chk13_issues.append(
                            f"双联耐张组数翻倍告警：填报 {str_tens_sum:g} 组 ≈ 理论耐张组数({theory_tens_groups:g}组)的 {ratio_th:.2f} 倍，疑误按单联×2计列"
                        )
                if theory_susp_strings >= 12 and str_susp_sum > 0:
                    s_th_ratio = str_susp_sum / theory_susp_strings
                    if s_th_ratio > 2.2 or s_th_ratio < 0.35:
                        chk13_issues.append(
                            f"悬垂串与直线塔基数偏离：填报 {str_susp_sum:g} 串 vs 理论参考 {theory_susp_strings:g} 串"
                        )
            if dual_conflicts:
                chk13_issues.append(f"存在 {len(dual_conflicts)} 项双源冲突待裁决")

            chk13_per_proj = []
            for pid in ordered_pids:
                pname = proj_names.get(pid, pid)
                p_ss = round(str_susp_by_pid.get(pid, 0.0), 2)
                p_ms = round(mat_ins_susp_by_pid.get(pid, 0.0), 2) if pid in mat_ins_susp_by_pid else None
                p_st = round(str_tens_by_pid.get(pid, 0.0), 2)
                p_mt = round(mat_ins_tens_by_pid.get(pid, 0.0), 2) if pid in mat_ins_tens_by_pid else None
                p_sj = round(str_jump_by_pid.get(pid, 0.0), 2)
                p_mj = round(mat_ins_jump_by_pid.get(pid, 0.0), 2) if pid in mat_ins_jump_by_pid else None
                p_sd = round(str_damp_by_pid.get(pid, 0.0), 2)
                p_md = round(mat_damp_by_pid.get(pid, 0.0), 2) if pid in mat_damp_by_pid else None

                p_ok_s = True if p_ms is None else (abs(p_ss - p_ms) <= 0.01)
                p_ok_t = True if p_mt is None else (abs(p_st - p_mt) <= 0.01)
                p_ok_j = True if p_mj is None else (abs(p_sj - p_mj) <= 0.01)
                p_ok_d = True if p_md is None else (abs(p_sd - p_md) <= 0.01)
                dims_13 = {
                    "悬垂串": {"actual": p_ss, "expect": p_ms, "unit": "串", "ok": p_ok_s},
                    "耐张串": {"actual": p_st, "expect": p_mt, "unit": "组", "ok": p_ok_t},
                    "跳线串": {"actual": p_sj, "expect": p_mj, "unit": "串", "ok": p_ok_j},
                    "防振锤": {"actual": p_sd, "expect": p_md, "unit": "个", "ok": p_ok_d},
                }
                p_ok = p_ok_s and p_ok_t and p_ok_j and p_ok_d
                bad_dim_notes = [
                    f"{dk}差异 {dv['actual']:g} vs {dv['expect']:g}{dv['unit']}"
                    for dk, dv in dims_13.items()
                    if not dv["ok"] and dv["expect"] is not None
                ]
                if bad_dim_notes:
                    p_note = "；".join(bad_dim_notes)
                elif p_md is not None:
                    p_note = "防振锤与串型四维双源闭合"
                else:
                    p_note = f"悬垂{p_ss:g}串/耐张{p_st:g}组/跳线{p_sj:g}串/防振锤{p_sd:g}个（无分工程清册对账）"
                chk13_per_proj.append({
                    "project_id": pid, "project_name": pname,
                    "actual": p_sd, "expect": p_md, "unit": "个",
                    "ok": p_ok,
                    "dimensions": dims_13,
                    "悬垂串": dims_13["悬垂串"],
                    "耐张串": dims_13["耐张串"],
                    "跳线串": dims_13["跳线串"],
                    "防振锤": dims_13["防振锤"],
                    "note": p_note,
                })

            ok_13 = len(chk13_issues) == 0
            checks.append({
                "code": "CHK-13",
                "name": "串型与防振锤双源对账及串/组/个防翻倍",
                "actual": round(str_damp_sum if mat_damp_sum > 0 else (str_susp_sum + str_tens_sum + str_jump_sum + str_damp_sum), 2),
                "expect": round(mat_damp_sum, 2) if mat_damp_sum > 0 else None,
                "diff": round(str_damp_sum - mat_damp_sum, 2) if mat_damp_sum > 0 else 0.0,
                "rate": round(abs(str_damp_sum - mat_damp_sum) / mat_damp_sum, 4) if mat_damp_sum > 0 else 0.0,
                "tolerance": 0.0,
                "unit": "个" if mat_damp_sum > 0 else "项",
                "ok": ok_13,
                "kind": "conflict" if (doubling_alert or not ok_13) else "normal",
                "required_for_export": False,
                "n": len(str_rows),
                "doubling_alert": doubling_alert,
                "per_project": chk13_per_proj,
                "note": "串型汇总表与材料清册/塔数对账通过" if ok_13 else "；".join(chk13_issues),
            })

        def _is_shared_circuit_sum_row(br: dict, cf_val: int) -> bool:
            """判断混架共塔双回/多回分段行的线路亘长是否已为多回路合计（避免 CHK-14/15 重复翻倍计算）。"""
            if cf_val <= 1:
                return False
            ccodes = br.get("circuit_codes")
            if isinstance(ccodes, (list, tuple)) and len({str(c).strip() for c in ccodes if str(c).strip()}) >= 2:
                return True
            len_note = str(((br.get("prov") or {}).get("线路亘长（km）") or {}).get("note") or "")
            if "混架" in len_note and ("双回" in len_note or "多回" in len_note):
                return True
            return False

        # CHK-14 电气导线设计长度与基本信息闭合（排除铝包钢绞线/JLB/GJ/LBGJ 普通地线 + 修复混架共塔双回重复翻倍；[0.98, 1.15] 通过，<0.85 或 >1.35 阻断）
        basic_rows_all = basic.get("rows") or []
        if basic_rows_all and e_rows:
            theory_by_pid_model: dict[tuple[str, str], float] = {}
            theory_by_pid: dict[str, float] = {}
            has_conductor_spec = False
            for br in basic_rows_all:
                bo = br.get("out") or {}
                b_len = bo.get("线路亘长（km）")
                if not isinstance(b_len, (int, float)) or isinstance(b_len, bool) or float(b_len) <= 0:
                    continue
                c_mod = str(bo.get("导线型号") or "").strip().upper()
                b_bun = bo.get("导线分裂数")
                if not c_mod and b_bun in (None, ""):
                    continue
                has_conductor_spec = True
                b_pid = str(br.get("project_id") or "").strip() or "_unassigned"
                cf = _circuit_factor(bo.get("回路类型"))
                eff_cf = 1 if _is_shared_circuit_sum_row(br, cf) else cf
                bn = _bundle_count(b_bun)
                l_th = float(b_len) * eff_cf * 3.0 * bn
                theory_by_pid[b_pid] = theory_by_pid.get(b_pid, 0.0) + l_th
                if c_mod:
                    theory_by_pid_model[(b_pid, c_mod)] = theory_by_pid_model.get((b_pid, c_mod), 0.0) + l_th

            actual_wire_by_pid: dict[str, float] = {}
            actual_wire_by_pid_model: dict[tuple[str, str], float] = {}
            for er in e_rows:
                eo = er.get("out") or {}
                m_name = str(eo.get("材料名称") or "")
                m_spec = str(eo.get("规格型号") or "").strip().upper()
                cat = str(er.get("item_category") or "").strip().lower()
                is_ground_wire = (
                    "铝包钢绞线" in (m_name + m_spec)
                    or bool(_re_chk.match(r"^(?:JLB|GJ|LBGJ)", m_spec))
                    or any(ex in (m_name + m_spec) for ex in ("地线", "避雷线", "OPGW", "ADSS", "光缆", "跳线", "引流", "引下", "护线条", "预绞丝", "绑线"))
                )
                is_main_cond = (
                    (cat == "wire" or any(k in m_name for k in ("导线", "钢芯铝绞线", "铝包钢芯", "铝合金绞线", "铝绞线")))
                    and not is_ground_wire
                )
                if not is_main_cond:
                    continue
                q_val = eo.get("设计用量（不含损耗）")
                if not isinstance(q_val, (int, float)) or isinstance(q_val, bool) or float(q_val) <= 0:
                    continue
                unit_s = str(eo.get("单位") or "").strip().lower()
                if unit_s in ("km", "千米"):
                    km_v = float(q_val)
                elif unit_s in ("m", "米"):
                    km_v = float(q_val) / 1000.0
                else:
                    continue
                e_pid = str(er.get("project_id") or "").strip() or "_unassigned"
                actual_wire_by_pid[e_pid] = actual_wire_by_pid.get(e_pid, 0.0) + km_v
                if m_spec:
                    actual_wire_by_pid_model[(e_pid, m_spec)] = actual_wire_by_pid_model.get((e_pid, m_spec), 0.0) + km_v

            tot_th_14 = round(sum(theory_by_pid.values()), 3)
            tot_act_14 = round(sum(actual_wire_by_pid.values()), 3)
            if has_conductor_spec and tot_th_14 > 0 and tot_act_14 > 0:
                ratio_14 = round(tot_act_14 / tot_th_14, 4)
                chk14_per_proj = []
                any_block_14 = False
                any_warn_14 = False
                for pid, p_th in theory_by_pid.items():
                    pname = proj_names.get(pid, pid)
                    p_act = round(actual_wire_by_pid.get(pid, 0.0), 3)
                    p_ratio = round(p_act / p_th, 4) if p_th > 0 else 0.0
                    p_block = p_ratio < 0.85 or p_ratio > 1.35
                    p_ok = 0.98 <= p_ratio <= 1.15
                    if p_block:
                        any_block_14 = True
                    elif not p_ok:
                        any_warn_14 = True
                    chk14_per_proj.append({
                        "project_id": pid, "project_name": pname,
                        "actual": p_act, "expect": round(p_th, 3), "ratio": p_ratio, "unit": "km",
                        "ok": p_ok,
                        "note": f"比值 {p_ratio:.3f}（{'正常[0.98,1.15]' if p_ok else ('严重越界阻断' if p_block else '偏离告警')}）",
                    })
                if ratio_14 < 0.85 or ratio_14 > 1.35:
                    any_block_14 = True
                elif not (0.98 <= ratio_14 <= 1.15):
                    any_warn_14 = True
                ok_14 = not any_block_14 and not any_warn_14
                checks.append({
                    "code": "CHK-14",
                    "name": "电气导线设计长度与基本信息闭合",
                    "actual": tot_act_14,
                    "expect": tot_th_14,
                    "diff": round(tot_act_14 - tot_th_14, 3),
                    "rate": round(abs(ratio_14 - 1.0), 4),
                    "ratio": ratio_14,
                    "tolerance": 0.15,
                    "unit": "km",
                    "ok": ok_14,
                    "kind": "blocking" if any_block_14 else ("warn" if any_warn_14 else "normal"),
                    "required_for_export": any_block_14,
                    "n": len(theory_by_pid),
                    "per_project": chk14_per_proj,
                    "note": (
                        f"主导线设计用量 {tot_act_14:g} km / 理论基线 {tot_th_14:g} km = {ratio_14:.3f}（正常区间 [0.98, 1.15]）"
                        + (" · 严重越界(<0.85或>1.35)，请核查分裂数/回路数或 m→km 换算" if any_block_14 else "")
                    ),
                })

        # CHK-15 OPGW 光缆设计长度与基本信息地线配置闭合（严格剔除导引光缆；短线 <3km 放宽上限至 1.45 或 +0.6km；#7 增补导引光缆与 OPGW 芯数核查）
        if basic_rows_all:
            is_lead_in_fn = getattr(materials_ext, "is_lead_in_optical_item", None)
            extract_core_fn = getattr(materials_ext, "extract_opgw_core_count", None)

            def _extract_core_safe(spec_text: str) -> int | None:
                if callable(extract_core_fn):
                    try:
                        val_c = extract_core_fn(spec_text)
                        if isinstance(val_c, int) and val_c > 0:
                            return val_c
                    except Exception:  # noqa: BLE001
                        pass
                s_c = str(spec_text or "").upper()
                m_c = _re_chk.search(r"OPGW[-_\s]*(\d{1,3})[A-Z]", s_c) or _re_chk.search(r"(\d{1,3})\s*芯", s_c)
                if m_c:
                    try:
                        c_i = int(m_c.group(1))
                        if 2 <= c_i <= 288:
                            return c_i
                    except ValueError:
                        pass
                return None

            def _is_lead_in_safe(name_s: str, spec_s: str, cat_s: str) -> bool:
                if callable(is_lead_in_fn):
                    try:
                        if is_lead_in_fn(name_s, spec_s):
                            return True
                    except Exception:  # noqa: BLE001
                        pass
                if cat_s == "lead_in":
                    return True
                combo = f"{name_s} {spec_s}"
                if any(ex in combo for ex in ("接头盒", "接续盒", "余缆", "防振锤", "线夹", "夹具", "耐张", "悬垂", "配线架")):
                    return False
                return any(k in combo for k in ("导引光缆", "进站光缆", "普通非金属光缆", "普通光缆"))

            opgw_theory_by_pid: dict[str, float] = {}
            opgw_seg_len_by_pid: dict[str, float] = {}
            basic_lead_in_len_by_pid: dict[str, float] = {}
            basic_aq_cores_by_pid: dict[str, set[int]] = {}
            basic_opgw_cores_by_pid: dict[str, set[int]] = {}
            for br in basic_rows_all:
                bo = br.get("out") or {}
                b_pid = str(br.get("project_id") or "").strip() or "_unassigned"
                for lk in ("导引光缆敷设.导引光缆1长度（km）", "导引光缆敷设.导引光缆2长度（km）"):
                    lv = bo.get(lk)
                    if isinstance(lv, (int, float)) and not isinstance(lv, bool) and float(lv) > 0:
                        basic_lead_in_len_by_pid[b_pid] = basic_lead_in_len_by_pid.get(b_pid, 0.0) + float(lv)
                aq_raw = bo.get("OPGW架设.全程测量芯数")
                aq_int: int | None = None
                if isinstance(aq_raw, (int, float)) and not isinstance(aq_raw, bool) and int(aq_raw) > 0:
                    aq_int = int(round(float(aq_raw)))
                elif isinstance(aq_raw, str) and aq_raw.strip():
                    m_aq = _re_chk.search(r"(\d{1,3})", aq_raw)
                    if m_aq:
                        aq_int = int(m_aq.group(1))
                if aq_int and aq_int > 0:
                    basic_aq_cores_by_pid.setdefault(b_pid, set()).add(aq_int)
                for gk in ("地线1型号", "地线2型号"):
                    g_txt = str(bo.get(gk) or "")
                    if "OPGW" in g_txt.upper():
                        gc = _extract_core_safe(g_txt)
                        if gc:
                            basic_opgw_cores_by_pid.setdefault(b_pid, set()).add(gc)

                b_len = bo.get("线路亘长（km）")
                if not isinstance(b_len, (int, float)) or isinstance(b_len, bool) or float(b_len) <= 0:
                    continue
                n_opgw = sum(
                    1 for gk in ("地线1型号", "地线2型号")
                    if "OPGW" in str(bo.get(gk) or "").upper()
                )
                if n_opgw <= 0:
                    continue
                cf_15 = _circuit_factor(bo.get("回路类型"))
                phys_len = (float(b_len) / float(cf_15)) if _is_shared_circuit_sum_row(br, cf_15) else float(b_len)
                opgw_theory_by_pid[b_pid] = opgw_theory_by_pid.get(b_pid, 0.0) + phys_len * n_opgw
                opgw_seg_len_by_pid[b_pid] = opgw_seg_len_by_pid.get(b_pid, 0.0) + phys_len

            opgw_act_by_pid: dict[str, float] = {}
            mat_opgw_cores_by_pid: dict[str, set[int]] = {}
            lead_in_mat_by_pid: dict[str, float] = {}
            for orow in o_rows:
                oo = orow.get("out") or {}
                m_name = str(oo.get("材料名称") or "")
                m_spec = str(oo.get("规格型号") or "")
                m_spec_u = m_spec.upper()
                cat = str(orow.get("item_category") or "").strip().lower()
                q_val = oo.get("设计用量（不含损耗）")
                o_pid = str(orow.get("project_id") or "").strip() or "_unassigned"
                has_pos_q = isinstance(q_val, (int, float)) and not isinstance(q_val, bool) and float(q_val) > 0
                unit_s = str(oo.get("单位") or "").strip().lower()
                km_v = None
                if has_pos_q:
                    if unit_s in ("km", "千米"):
                        km_v = float(q_val)
                    elif unit_s in ("m", "米"):
                        km_v = float(q_val) / 1000.0

                if _is_lead_in_safe(m_name, m_spec, cat):
                    if has_pos_q:
                        lead_in_mat_by_pid[o_pid] = lead_in_mat_by_pid.get(o_pid, 0.0) + (km_v if km_v is not None else float(q_val))
                    continue

                # 严格仅计 OPGW 本体，剔除导引光缆、ADSS、普通进站光缆、接头盒、金具、防振锤
                if any(ex in (m_name + m_spec_u) for ex in ("导引", "ADSS", "普通光缆", "进站光缆", "接头盒", "接续盒", "余缆", "防振锤", "耐张", "悬垂", "线夹", "引下", "配线架")):
                    continue
                is_opgw = (cat == "opgw") or ("OPGW" in (m_name.upper() + m_spec_u))
                if not is_opgw:
                    continue
                mc = _extract_core_safe(m_spec) or _extract_core_safe(m_name)
                if mc:
                    mat_opgw_cores_by_pid.setdefault(o_pid, set()).add(mc)
                if km_v is None:
                    continue
                opgw_act_by_pid[o_pid] = opgw_act_by_pid.get(o_pid, 0.0) + km_v

            # #7 子项：导引光缆缺失核查 & OPGW 芯数与基本信息 AQ 列一致性核查
            lead_in_hints: list[str] = []
            core_count_mismatches: list[str] = []
            all_opt_pids = sorted(
                set(opgw_theory_by_pid.keys())
                | set(lead_in_mat_by_pid.keys())
                | set(basic_aq_cores_by_pid.keys())
                | set(mat_opgw_cores_by_pid.keys())
            )
            for pid in all_opt_pids:
                pname = proj_names.get(pid, pid)
                if lead_in_mat_by_pid.get(pid, 0.0) > 0 and basic_lead_in_len_by_pid.get(pid, 0.0) <= 0:
                    lead_in_hints.append(
                        f"{pname}：《光缆设备材料表》存在导引光缆({lead_in_mat_by_pid[pid]:g}km)，但《基本信息》导引光缆长度(AV..AY)为 0/空，请核实补录"
                    )
                aq_set = basic_aq_cores_by_pid.get(pid) or set()
                mat_c_set = mat_opgw_cores_by_pid.get(pid) or set()
                bas_c_set = basic_opgw_cores_by_pid.get(pid) or set()
                ref_c_set = mat_c_set or bas_c_set
                if aq_set and ref_c_set and not (aq_set <= ref_c_set):
                    core_count_mismatches.append(
                        f"{pname}：OPGW 型号芯数({sorted(ref_c_set)}芯)与《基本信息》AQ列(OPGW架设.全程测量芯数={sorted(aq_set)}芯)不一致，请核对"
                    )
                elif mat_c_set and bas_c_set and not (mat_c_set & bas_c_set):
                    core_count_mismatches.append(
                        f"{pname}：光缆材料表 OPGW 芯数({sorted(mat_c_set)}芯)与《基本信息》地线型号芯数({sorted(bas_c_set)}芯)不一致，请核对"
                    )

            if opgw_theory_by_pid or lead_in_hints or core_count_mismatches:
                tot_opgw_th = round(sum(opgw_theory_by_pid.values()), 3)
                tot_opgw_act = round(sum(opgw_act_by_pid.values()), 3)
                zero_opgw_block = tot_opgw_th > 0 and tot_opgw_act <= 0
                any_warn_15 = bool(core_count_mismatches)
                chk15_per_proj = []
                for pid, p_th in opgw_theory_by_pid.items():
                    pname = proj_names.get(pid, pid)
                    p_act = round(opgw_act_by_pid.get(pid, 0.0), 3)
                    p_seg_len = opgw_seg_len_by_pid.get(pid, p_th)
                    is_short = p_seg_len < 3.0
                    p_ratio = round(p_act / p_th, 4) if p_th > 0 else 0.0
                    if p_act <= 0:
                        p_ok = False
                        zero_opgw_block = True
                        p_note = f"配置了 OPGW（理论 {p_th:g} km）但《光缆设备材料表》OPGW 数量为 0，疑误分至电气表"
                    elif is_short:
                        p_ok = (1.00 <= p_ratio <= 1.45) or (p_act >= p_th - 1e-6 and p_act <= p_th + 0.6 + 1e-6)
                        if not p_ok:
                            any_warn_15 = True
                        p_note = f"短线路(<3km)比值 {p_ratio:.3f}（{p_act:g}/{p_th:g} km，容差≤1.45或+0.6km）"
                    else:
                        p_ok = 1.00 <= p_ratio <= 1.25
                        if not p_ok:
                            any_warn_15 = True
                        p_note = f"比值 {p_ratio:.3f}（{p_act:g}/{p_th:g} km，正常区间 [1.00, 1.25]）"
                    chk15_per_proj.append({
                        "project_id": pid, "project_name": pname,
                        "actual": p_act, "expect": round(p_th, 3), "ratio": p_ratio, "short_line": is_short,
                        "unit": "km", "ok": p_ok, "note": p_note,
                    })
                ok_15 = (not zero_opgw_block) and (not any_warn_15)
                ratio_15 = round(tot_opgw_act / tot_opgw_th, 4) if tot_opgw_th > 0 else 0.0
                base_note_15 = (
                    "基本信息配置了 OPGW 但《光缆设备材料表》OPGW 设计用量为 0，阻断导出（请排查光缆是否误分入电气表）"
                    if zero_opgw_block
                    else (
                        f"OPGW 设计用量 {tot_opgw_act:g} km / 理论基线 {tot_opgw_th:g} km = {ratio_15:.3f}（已剔除导引光缆）"
                        if tot_opgw_th > 0
                        else "光缆设备材料表导引光缆/芯数一致性核查"
                    )
                )
                extra_15_notes = [*core_count_mismatches, *lead_in_hints]
                if extra_15_notes:
                    base_note_15 = f"{base_note_15}（审阅提示：{'；'.join(extra_15_notes)}）"
                checks.append({
                    "code": "CHK-15",
                    "name": "OPGW 光缆设计长度与基本信息地线配置闭合",
                    "actual": tot_opgw_act,
                    "expect": tot_opgw_th,
                    "diff": round(tot_opgw_act - tot_opgw_th, 3),
                    "rate": round(abs(ratio_15 - 1.0), 4),
                    "ratio": ratio_15,
                    "tolerance": 0.25,
                    "unit": "km",
                    "ok": ok_15,
                    "kind": "blocking" if zero_opgw_block else ("warn" if any_warn_15 else "normal"),
                    "required_for_export": zero_opgw_block,
                    "n": len(opgw_theory_by_pid) or len(all_opt_pids),
                    "per_project": chk15_per_proj,
                    "lead_in_hints": lead_in_hints,
                    "core_count_mismatches": core_count_mismatches,
                    "review_hints": extra_15_notes,
                    "note": base_note_15,
                })

        # CHK-16 勘测塔号覆盖、土质阶段互斥与云南 2021 占地封顶/量纲核查（#4 复用 survey_relations 单一真源）
        surv_rows = (target_store.get_sheet("勘测信息一览表") or {}).get("rows") or []
        if surv_rows:
            aux_rules_16 = load_aux_rules()
            yn_rules_16 = aux_rules_16.get("yunnan_2021") or {}
            sr_mod_16 = _safe_load_survey_relations()
            resolve_pillar_fn = getattr(sr_mod_16, "resolve_tower_pillar_width", None) if sr_mod_16 else None
            calc_perm_fn = getattr(sr_mod_16, "calc_yn2021_permanent_area_mu", None) if sr_mod_16 else None
            is_feas_fn = getattr(sr_mod_16, "is_feasibility_or_prelim_stage", None) if sr_mod_16 else None

            _YN_TEMP_CAP: dict[int, float] = {35: 0.92, 110: 1.40, 220: 2.56, 500: 3.13}
            raw_t21 = yn_rules_16.get("table_2_1_temp_mu")
            if isinstance(raw_t21, dict):
                for k_kv, v_cap in raw_t21.items():
                    kv_i = _parse_kv_int(k_kv)
                    if kv_i is not None and isinstance(v_cap, (int, float)):
                        _YN_TEMP_CAP[kv_i] = float(v_cap)
            perm_valid_rng = yn_rules_16.get("permanent_area_valid_range_mu") or [0.02, 1.50]
            perm_min_mu = float(perm_valid_rng[0]) if len(perm_valid_rng) >= 2 else 0.02
            perm_max_mu = float(perm_valid_rng[1]) if len(perm_valid_rng) >= 2 else 1.50
            perm_block_max_mu = float(yn_rules_16.get("permanent_area_blocking_max_mu") or 5.0)

            # 电压等级与设计阶段按 project_id 索引
            kv_by_pid = {
                pid: _parse_kv_int(pinfo.get("voltage_kv"))
                for pid, pinfo in basic_projects_meta.items()
                if isinstance(pinfo, dict)
            }
            stage_by_pid = {
                pid: str(pinfo.get("design_stage") or "").strip()
                for pid, pinfo in basic_projects_meta.items()
                if isinstance(pinfo, dict)
            }
            province_by_pid = {}
            for br in basic_rows_all:
                b_pid = str(br.get("project_id") or "").strip()
                province_by_pid[b_pid] = str((br.get("out") or {}).get("省份和地区") or "").strip()
                if b_pid and b_pid not in kv_by_pid:
                    kv_by_pid[b_pid] = _parse_kv_int((br.get("out") or {}).get("电压等级"))
                if b_pid and not stage_by_pid.get(b_pid):
                    stage_by_pid[b_pid] = str((br.get("out") or {}).get("设计阶段") or "").strip()

            # 杆塔正面/侧面根开索引（用于校核云南 2021 表7.1 永久占地单基上限）
            sole_pid = next(iter(province_by_pid)) if len(province_by_pid) == 1 else ""
            def survey_key(row):
                return (str(row.get("project_id") or "").strip() or sole_pid,
                        str((row.get("out") or {}).get("杆塔号") or row.get("tower_id") or "").strip().upper())

            root_by_tid, side_root_by_tid = {}, {}
            tower_id_set = set()
            for tr in tower_rows:
                key = survey_key(tr)
                if not key[1]:
                    continue
                tower_id_set.add(key)
                for column, index in (("基础正面根开（m）", root_by_tid), ("基础侧面根开（m）", side_root_by_tid)):
                    rk = (tr.get("out") or {}).get(column)
                    if type(rk) in (int, float) and rk > 0:
                        index[key] = float(rk)
            surv_by_tid = {}
            for sr in surv_rows:
                key = survey_key(sr)
                if key[1]:
                    surv_by_tid.setdefault(key, []).append(sr)
            details_by_pid, lib_by_pid = {}, {}
            for fr in fdn_rows:
                details_by_pid.setdefault(survey_key(fr)[0], []).append(fr)
            for lr in lib_rows_all:
                lib_by_pid.setdefault(survey_key(lr)[0], []).append(lr)

            surv_id_set = set(surv_by_tid.keys())
            missing_tids = sorted(tower_id_set - surv_id_set) if tower_id_set else []
            extra_tids = sorted(surv_id_set - tower_id_set) if tower_id_set else []

            stage_bad: list[str] = []
            temp_cap_bad: list[str] = []
            perm_cap_bad: list[str] = []
            dim_block_tids: list[str] = []
            forest_q_missing: list[str] = []
            forest_v_hints: list[str] = []

            coverage = dict(verified=0, abnormal=0, missing=len(surv_rows)-sum(map(len, surv_by_tid.values())), not_applicable=0)
            affected_towers = []
            for key, grp in surv_by_tid.items():
                t_pid, tid = key
                province = province_by_pid.get(t_pid, "")
                kv_v = kv_by_pid.get(t_pid)
                t_stage = stage_by_pid.get(t_pid, "")
                before_bad = sum(map(len, (stage_bad, temp_cap_bad, perm_cap_bad, dim_block_tids)))
                incomplete = not t_stage or not province or key in extra_tids
                outside = bool(province and "云南" not in province)
                ambiguous = not province or not t_stage
                incomplete |= ambiguous
                is_feas_stage = (
                    bool(is_feas_fn(t_stage))
                    if callable(is_feas_fn)
                    else any(k in t_stage for k in ("可研", "可行性", "初设", "初步设计"))
                )
                c_vals: list[float] = []
                d_vals: list[float] = []
                temp_sum = 0.0
                perm_sum = 0.0
                forest_temp_sum = 0.0
                has_forest_ind = False
                has_q = False
                has_v = False
                for r in grp:
                    ro = r.get("out") or {}
                    cv = ro.get("基础土质.比例（%）")
                    dv = ro.get("基础土质.分层深(m)")
                    if isinstance(cv, (int, float)) and not isinstance(cv, bool):
                        c_vals.append(float(cv))
                    if isinstance(dv, (int, float)) and not isinstance(dv, bool):
                        d_vals.append(float(dv))
                    # 跨 F/J/N 汇总临时/永久占地
                    for area_k, type_k, is_forest_col in (
                        ("青苗.占地面积（亩）", "青苗.占地类型", False),
                        ("挂果类林木.占地面积（亩）", "挂果类林木.占地类型", True),
                        ("非挂果类林木.占地面积（亩）", "非挂果类林木.占地类型", True),
                    ):
                        av = ro.get(area_k)
                        tv = str(ro.get(type_k) or "").strip()
                        if ro.get(area_k.split(".")[0] + ".种类") and (tv not in ("临时", "永久") or av is None):
                            incomplete = True
                        if isinstance(av, (int, float)) and not isinstance(av, bool) and float(av) > 0:
                            avf = float(av)
                            if tv == "临时":
                                temp_sum += avf
                                if is_forest_col:
                                    forest_temp_sum += avf
                            elif tv == "永久":
                                perm_sum += avf
                    if str(ro.get("塔基位土地性质") or "").strip() == "林地" or ro.get("挂果类林木.种类") or ro.get("非挂果类林木.种类"):
                        has_forest_ind = True
                    if str(ro.get("林地类型") or "").strip():
                        has_q = True
                    vv = ro.get("临时占地林地面积")
                    if isinstance(vv, (int, float)) and not isinstance(vv, bool) and float(vv) > 0:
                        has_v = True

                # 阶段二选一互斥：同一塔严禁同时填 C 与 D；填 C 时之和应为 100%
                if c_vals and d_vals:
                    stage_bad.append(f"{tid}(C/D同时非空)")
                elif c_vals and abs(sum(c_vals) - 100.0) > 0.15:
                    stage_bad.append(f"{tid}(ΣC={sum(c_vals):g}%≠100%)")

                # 量纲守卫：单基 > 5 亩阻断导出（防漏除 666.67）
                if perm_sum > perm_block_max_mu or temp_sum > perm_block_max_mu:
                    dim_block_tids.append(f"{tid}(永久{perm_sum:g}/临时{temp_sum:g}亩)")
                # 单基临时封顶（云南 2021 表 2.1）
                t_cap = _YN_TEMP_CAP.get(kv_v)
                incomplete |= temp_sum > 0 and t_cap is None
                if not outside and not ambiguous and t_cap is not None and temp_sum > t_cap + 0.01:
                    temp_cap_bad.append(f"{tid}({temp_sum:.3f}>{t_cap:.2f}亩)")
                # 单基永久封顶（云南 2021 表 7.1，可研/初设阶段跳过施工图逐基公式误报；复用 survey_relations 单一真源）
                if not outside and not ambiguous and perm_sum > 0 and not is_feas_stage:
                    pillar_w: float | None = None
                    if callable(resolve_pillar_fn):
                        try:
                            pw_res = resolve_pillar_fn(
                                tid, details_by_pid.get(t_pid, []), lib_by_pid.get(t_pid) or lib_by_pid.get("", []),
                                rules_cfg=aux_rules_16)
                            if isinstance(pw_res, tuple):
                                pillar_w = pw_res[0]
                            elif isinstance(pw_res, (int, float)):
                                pillar_w = float(pw_res)
                        except Exception:  # noqa: BLE001
                            pillar_w = None
                    else:
                        grav_col = str((aux_rules_16.get("survey") or {}).get("gravity_pillar_width_col") or "重力式.立柱宽(m)")
                        for fr in details_by_pid.get(t_pid, []):
                            fo = fr.get("out") or {}
                            if str(fo.get("杆塔号") or "").strip() != tid:
                                continue
                            ws_list = []
                            for lg in "ABCD":
                                lr = _lookup_lib_row(fo.get(f"基础型号.{lg}腿"))
                                if not lr:
                                    continue
                                lo = lr.get("out") or {}
                                for pk in ("灌注桩.桩直径(m)", "原状土.基础直径(m)", grav_col, "重力式.立柱宽(m)", "重力式.底板宽(m)"):
                                    pv_w = lo.get(pk)
                                    if isinstance(pv_w, (int, float)) and not isinstance(pv_w, bool) and float(pv_w) > 0:
                                        ws_list.append(float(pv_w))
                                        break
                            if ws_list:
                                pillar_w = sum(ws_list) / len(ws_list)
                            break

                    if key in root_by_tid and pillar_w is not None and pillar_w > 0:
                        p_cap: float | None = None
                        if callable(calc_perm_fn):
                            try:
                                cp_res = calc_perm_fn(
                                    root_by_tid[key], pillar_w, side_root_by_tid.get(key), rules_cfg=aux_rules_16,
                                )
                                p_cap = cp_res[0] if isinstance(cp_res, tuple) else cp_res
                            except Exception:  # noqa: BLE001
                                p_cap = None
                        if p_cap is None:
                            p_cap = ((root_by_tid[key] + pillar_w + 2.0) ** 2) / 666.67
                        if perm_sum > float(p_cap) + 0.005:
                            perm_cap_bad.append(f"{tid}({perm_sum:.4f}>{float(p_cap):.4f}亩)")
                    else:
                        incomplete = True
                    if (key not in root_by_tid or not pillar_w) and (perm_sum > perm_max_mu or perm_sum < perm_min_mu):
                        perm_cap_bad.append(f"{tid}(永久{perm_sum:.4f}亩越[{perm_min_mu},{perm_max_mu}])")

                if sum(map(len, (stage_bad, temp_cap_bad, perm_cap_bad, dim_block_tids))) > before_bad:
                    state = "abnormal"
                elif outside or not (c_vals or d_vals or perm_sum or temp_sum or incomplete):
                    state = "not_applicable"
                else:
                    state = "missing" if incomplete else "verified"
                coverage[state] += len(grp)
                if state in ("abnormal", "missing"):
                    affected_towers.append({"tower": tid, "project_id": t_pid, "state": state})
                if has_forest_ind and not has_q:
                    forest_q_missing.append(tid)
                if forest_temp_sum > 0 and not has_v:
                    forest_v_hints.append(tid)

            chk16_issues: list[str] = []
            if missing_tids or extra_tids:
                chk16_issues.append(f"塔号覆盖偏差：缺 {len(missing_tids)} 基、多余 {len(extra_tids)} 基")
            if stage_bad:
                chk16_issues.append(f"土质C/D阶段互斥异常：{', '.join(stage_bad[:4])}")
            if dim_block_tids:
                chk16_issues.append(f"量纲错误阻断(>5亩，疑漏除666.67)：{', '.join(dim_block_tids[:4])}")
            if temp_cap_bad:
                chk16_issues.append(f"超单基临时占地封顶(表2.1)：{', '.join(temp_cap_bad[:4])}")
            if perm_cap_bad:
                chk16_issues.append(f"超单基永久占地封顶(表7.1)：{', '.join(perm_cap_bad[:4])}")
            hints_16: list[str] = []
            if forest_q_missing:
                hints_16.append(f"{len(forest_q_missing)} 基涉林塔位缺 Q 林地类型")
            if forest_v_hints:
                hints_16.append(f"{len(forest_v_hints)} 基含林木临时占地(J/N)但 V 列留空，请核实森林植被恢复费计取口径或点击「同步林木临时占地至V列」")

            block_16 = len(dim_block_tids) > 0
            ok_16 = len(chk16_issues) == 0
            note_16 = (
                f"已执行勘测与占地检查，缺参 {coverage['missing']} 行，不适用 {coverage['not_applicable']} 行"
                if ok_16
                else "；".join(chk16_issues)
            )
            if hints_16:
                note_16 = f"{note_16}（提示：{'；'.join(hints_16)}）"
            checks.append({
                "code": "CHK-16",
                "name": "勘测塔号覆盖、土质阶段互斥与云南2021占地核查",
                "actual": float(len(surv_id_set)),
                "expect": float(len(tower_id_set)) if tower_id_set else float(len(surv_id_set)),
                "diff": float(len(surv_id_set) - len(tower_id_set)) if tower_id_set else 0.0,
                "rate": round(abs(len(surv_id_set) - len(tower_id_set)) / max(len(tower_id_set), 1), 4) if tower_id_set else 0.0,
                "tolerance": 0.0,
                "unit": "基",
                "ok": ok_16,
                "kind": "blocking" if block_16 else ("warn" if not ok_16 else "normal"),
                "required_for_export": block_16,
                "n": len(surv_id_set),
                "forest_q_missing": forest_q_missing,
                "forest_v_hints": forest_v_hints,
                "dim_blocking_towers": dim_block_tids,
                "coverage": coverage,
                "affected_towers": affected_towers,
                "thresholds": {"single_tower_max_mu": perm_block_max_mu, "soil_pct_tolerance": 0.15},
                "rules_version": yn_rules_16.get("version"),
                "note": note_16,
            })

        # CHK-17 剩余六表母版下拉枚举与基础库三选一尺寸组互斥扫描
        _AUX6_SHEETS = ("串型汇总表", "基础库", "勘测信息一览表", "结构设备材料表", "电气设备材料表", "光缆设备材料表")
        aux6_total_rows = sum(len((target_store.get_sheet(s) or {}).get("rows") or []) for s in _AUX6_SHEETS)
        if aux6_total_rows > 0:
            invalid_enum_hits: list[str] = []
            mutex_hits: list[str] = []
            _FDN_DIM_GROUPS = (
                ("原状土", ("原状土.基础全高(m)", "原状土.基础直径(m)", "原状土.扩大头高度(m)")),
                ("重力式", ("重力式.底板长(m)", "重力式.底板宽(m)", "重力式.基础深度(m)", "重力式.立柱宽(m)")),
                ("灌注桩", ("灌注桩.桩直径(m)", "灌注桩.桩长(m)")),
            )
            _accepted_units_norm = {str(u).strip() for u in _MAT_UNIT_OPTIONS}
            for sname in _AUX6_SHEETS:
                sc = SHEET_SCHEMAS.get(sname) or {}
                opt_cols = {}
                for col_def in sc.get("columns") or []:
                    if col_def.get("virtual"):
                        continue
                    opts = col_def.get("options")
                    if opts:
                        opt_cols[col_def["key"]] = {str(o).strip() for o in opts}
                if sname in ("电气设备材料表", "光缆设备材料表"):
                    opt_cols["单位"] = _accepted_units_norm
                s_rows_scan = (target_store.get_sheet(sname) or {}).get("rows") or []
                for r_i, row in enumerate(s_rows_scan):
                    ro = row.get("out") or {}
                    for ck, allowed_set in opt_cols.items():
                        val = ro.get(ck)
                        if val in (None, ""):
                            continue
                        sv = str(val).strip()
                        if sv and sv not in allowed_set:
                            invalid_enum_hits.append(f"{sname}[{r_i + 1}].{ck}={sv}")
                    if sname == "基础库":
                        active_grps = []
                        for g_name, g_cols in _FDN_DIM_GROUPS:
                            if any(
                                isinstance(ro.get(gc), (int, float)) and not isinstance(ro.get(gc), bool) and float(ro.get(gc)) != 0
                                for gc in g_cols
                            ):
                                active_grps.append(g_name)
                        if len(active_grps) >= 2:
                            m_lbl = str(ro.get("基础型号") or f"行{r_i + 1}")
                            mutex_hits.append(f"{m_lbl}({'+'.join(active_grps)}尺寸组冲突)")

            total_bad_17 = len(invalid_enum_hits) + len(mutex_hits)
            ok_17 = total_bad_17 == 0
            note_17_parts = []
            if invalid_enum_hits:
                note_17_parts.append(f"非法下拉枚举 {len(invalid_enum_hits)} 处（{', '.join(invalid_enum_hits[:4])}）")
            if mutex_hits:
                note_17_parts.append(f"基础库三选一尺寸组互斥违规 {len(mutex_hits)} 处（{', '.join(mutex_hits[:4])}）")
            checks.append({
                "code": "CHK-17",
                "name": "剩余六表母版下拉枚举与基础库三选一互斥校验",
                "actual": float(total_bad_17),
                "expect": 0.0,
                "diff": float(total_bad_17),
                "rate": round(total_bad_17 / max(aux6_total_rows, 1), 4),
                "tolerance": 0.0,
                "unit": "处",
                "ok": ok_17,
                "kind": "normal" if ok_17 else "blocking",
                "required_for_export": not ok_17,
                "n": aux6_total_rows,
                "invalid_enums": invalid_enum_hits,
                "dim_mutex_violations": mutex_hits,
                "note": "剩余六表全部枚举合法且基础库尺寸组严格互斥" if ok_17 else "；".join(note_17_parts),
            })

        if store is None:
            self.workbook_checks = checks
        return checks

    # ------------------------------------------------------------------
    def apply_edit(self, row, column, value, flag=None, evidence=None):
        if not (0 <= row < len(self.rows)):
            raise ValueError("行号超出范围")
        if column not in self.targets:
            raise ValueError(f"没有这个字段：{column}")

        if isinstance(value, str):
            v = value.strip()
            if v == "":
                value = None
            else:
                try:
                    f = float(v)
                    value = int(f) if f == int(f) else f
                except ValueError:
                    value = v

        r = self.rows[row]
        old = r["out"].get(column)
        is_flag = flag == "pending"
        if old == value and not is_flag and not evidence:
            return {"changed": False, "old": old, "value": value}

        # 若该格之前已被修订过，保留最初的机器原值与机器溯源，确保撤销与机器原值版准确
        existing = self.overrides.get((row, column))
        orig_old = existing["old"] if existing else old
        orig_prov = copy.deepcopy(existing["old_prov"]) if existing else copy.deepcopy(
            (r.get("prov") or {}).get(column))

        cur_prov = copy.deepcopy((r.get("prov") or {}).get(column))
        if is_flag:
            value = old
            new_prov = copy.deepcopy(cur_prov) if cur_prov else {}
            new_prov.update({"status": "pending", "flag": "pending",
                             "note": "人工标记待复核，值未改动"})
        elif evidence:
            raw_text = (evidence.get("text") or "").strip()
            short_text = raw_text.splitlines()[0][:40] if raw_text else ""
            looks_value = bool(short_text) and short_text[0].isascii() \
                          and short_text[0].isalnum() and len(short_text) <= 24
            if not short_text:
                note = "图纸框选取值 · 该区域无文字层，数值由人工照图录入"
            elif looks_value:
                note = "图纸框选取值 · 框内读到：" + short_text
            else:
                note = "图纸框选取值 · 框内是栏目名/说明文字，数值由人工照图录入"
            new_prov = {
                "method": "drawing_select",
                "source": str(evidence["path"]).replace("\\", "/"),
                "page": int(evidence["page"]) + 1,
                "bbox": [round(float(v), 1) for v in evidence["bbox"]],
                "conf": 0.99, "status": "confirmed", "flag": None,
                "note": note,
            }
        else:
            new_prov = {
                "method": "manual", "source": "人工修订", "page": None, "bbox": None,
                "conf": 1.0, "status": "confirmed", "flag": None,
                "note": f"原值：{orig_old if orig_old not in (None, '') else '空'}",
            }

        r["out"][column] = value
        r.setdefault("prov", {})[column] = new_prov
        self.overrides[(row, column)] = {
            "value": value,
            "old": orig_old,
            "old_prov": orig_prov,
            "flag": "pending" if is_flag else None,
            "kind": ("drawing_select" if evidence and not is_flag else None),
            "time": datetime.now().strftime("%H:%M:%S"),
        }
        return {"changed": True, "old": orig_old, "value": value,
                "flagged": is_flag,
                "drawing": bool(evidence and not is_flag)}

    def revert_edits(self, row=None, column=None):
        keys = [(row, column)] if row is not None else list(self.overrides.keys())
        n = 0
        for k in keys:
            rec = self.overrides.get(k)
            if not rec:
                continue
            r, c = k
            if 0 <= r < len(self.rows):
                r_obj = self.rows[r]
                r_obj["out"][c] = rec["old"]
                if rec.get("old_prov"):
                    r_obj.setdefault("prov", {})[c] = copy.deepcopy(rec["old_prov"])
                else:
                    r_obj.setdefault("prov", {}).pop(c, None)
            del self.overrides[k]
            n += 1
        return n

    # ------------------------------------------------------------------
    def apply_onboarding_overrides(self):
        """将冷启动向导中人工确认的文档角色绑定/忽略规则生效到 aux_sources 与主表来源。"""
        cfg = self.onboarding_cfg if isinstance(self.onboarding_cfg, dict) else {}
        overrides = cfg.get("doc_role_overrides")
        if not isinstance(overrides, dict) or not overrides or not self.data_root:
            return
        norm_ov = {
            str(k or "").replace("\\", "/").strip(): str(v or "").strip()
            for k, v in overrides.items()
            if str(k or "").strip() and str(v or "").strip()
        }
        if not norm_ov:
            return
        list_roles = {"foundation", "fdn_details", "root_tables", "steel_poles"}
        single_roles = {
            "elec_tower", "tower_overview", "outage", "rho",
            "grounding", "crossing", "materials", "survey", "struct_note", "manual",
        }
        if not isinstance(self.aux_sources, dict):
            self.aux_sources = {}
        # 1) 先把被重新绑定或标记 ignore/unassigned 的文件从旧槽位移除，避免同一份文档双占角色
        for role_k in list(self.aux_sources.keys()):
            if role_k == "native_sources":
                continue
            val = self.aux_sources.get(role_k)
            if isinstance(val, dict):
                r_rel = str(val.get("rel") or "").replace("\\", "/")
                if r_rel in norm_ov and norm_ov[r_rel] != role_k:
                    self.aux_sources.pop(role_k, None)
            elif isinstance(val, list):
                kept = [
                    it for it in val
                    if isinstance(it, dict)
                    and (
                        str(it.get("rel") or "").replace("\\", "/") not in norm_ov
                        or norm_ov[str(it.get("rel") or "").replace("\\", "/")] == role_k
                    )
                ]
                if kept:
                    self.aux_sources[role_k] = kept
                else:
                    self.aux_sources.pop(role_k, None)
        # 2) 按用户确认的新角色写入 aux_sources 或更新主数据源路径
        for rel, role in norm_ov.items():
            if role in ("ignore", "unassigned"):
                continue
            full_p = os.path.join(self.data_root, *rel.split("/"))
            if not os.path.isfile(full_p):
                continue
            item = {
                "name": os.path.basename(full_p),
                "rel": rel,
                "path": full_p,
                "pages": 0,
                "manual_override": True,
            }
            if role in single_roles:
                self.aux_sources[role] = item
            elif role in list_roles:
                bucket = list(self.aux_sources.get(role) or [])
                if not any(str(x.get("rel") or "").replace("\\", "/") == rel for x in bucket if isinstance(x, dict)):
                    bucket.append(item)
                self.aux_sources[role] = bucket
                if role in ("root_tables", "fdn_details"):
                    fdn_b = list(self.aux_sources.get("foundation") or [])
                    if not any(str(x.get("rel") or "").replace("\\", "/") == rel for x in fdn_b if isinstance(x, dict)):
                        fdn_b.append(item)
                    self.aux_sources["foundation"] = fdn_b
            elif role == "struct":
                if isinstance(self.sources_cfg, dict):
                    for s_it in (self.sources_cfg.get("sources") or []):
                        if isinstance(s_it, dict) and (s_it.get("id") == "struct" or s_it.get("role") == "主数据源"):
                            s_it["path"] = rel
                if isinstance(self.profile, dict):
                    self.profile["primary"] = rel

    def apply_onboarding_province(self) -> int:
        """将冷启动向导人工确认的省份写入《基本信息》各线路段（尊重已有人工修订，规范化模板枚举尾空格）。"""
        cfg = self.onboarding_cfg if isinstance(self.onboarding_cfg, dict) else {}
        raw_prov = str(cfg.get("province") or "")
        if not raw_prov.strip():
            return 0
        from .template_writer import normalize_enum_value
        ok_e, canon_val, _opts = normalize_enum_value("基本信息", "省份和地区", raw_prov)
        prov_val = canon_val if ok_e else raw_prov
        force_ov = bool(cfg.get("province_override", True))
        basic_sd = self.store.get_sheet("基本信息") or {}
        rows = basic_sd.get("rows") or []
        updated = 0
        for r in rows:
            out = r.setdefault("out", {})
            provs = r.setdefault("prov", {})
            cur_val = out.get("省份和地区")
            cur_pv = provs.get("省份和地区") or {}
            # 若已有非向导来源的人工精修，且用户未显式强制覆盖，则尊重人工精修
            if cur_val not in (None, "") and is_human_protected(cur_pv) and cur_pv.get("source") != "onboarding":
                continue
            if cur_val not in (None, "") and not force_ov:
                continue
            out["省份和地区"] = prov_val
            provs["省份和地区"] = make_prov(
                method="manual",
                status="confirmed",
                source="onboarding",
                conf=1.0,
                note="新工程冷启动向导人工确认省份和地区",
            )
            updated += 1
        return updated

    # 无损序列化 / 反序列化（供 job.json 跨会话与重启恢复）
    def to_snapshot(self, *, include_store: bool = True):
        ov_list = []
        for (r, c), rec in sorted(self.overrides.items()):
            ov_list.append({
                "row": int(r),
                "column": str(c),
                "value": rec.get("value"),
                "old": rec.get("old"),
                "old_prov": rec.get("old_prov"),
                "flag": rec.get("flag"),
                "kind": rec.get("kind"),
                "time": rec.get("time", ""),
            })
        snap = {
            "version": 1,
            "data_root": self.data_root or "",
            "cfg_mode": self.cfg_mode,
            "sources_cfg": self.sources_cfg,
            "layout": self.layout,
            "mapping": self.mapping,
            "mapping_base": self.mapping_base,
            "mapping_stale": list(self.mapping_stale or []),
            "rows": self.rows,
            "targets": self.targets,
            "src_info": self.src_info,
            "map_stats": self.map_stats,
            "rule_stats": self.rule_stats,
            "checks": self.checks,
            "artifacts": self.artifacts,
            "overrides": ov_list,
            "profile": self.profile,
            "aux_sources": self.aux_sources,
            "onboarding_cfg": self.onboarding_cfg,
            "workbook_checks": self.workbook_checks,
        }
        if include_store:
            snap["store"] = self.store.to_dict()
        return snap

    def load_snapshot(self, snap):
        if not isinstance(snap, dict):
            return
        if snap.get("data_root"):
            self.data_root = snap["data_root"]
        self.cfg_mode = snap.get("cfg_mode") or self.cfg_mode
        if snap.get("sources_cfg"):
            self.sources_cfg = snap["sources_cfg"]
        if snap.get("layout"):
            self.layout = snap["layout"]
        if snap.get("mapping"):
            self.mapping = snap["mapping"]
        if snap.get("mapping_base"):
            self.mapping_base = snap["mapping_base"]
        self.mapping_stale = list(snap.get("mapping_stale") or [])
        self.rows = list(snap.get("rows") or [])
        self.targets = list(snap.get("targets") or [])
        self.src_info = list(snap.get("src_info") or [])
        self.map_stats = list(snap.get("map_stats") or [])
        self.rule_stats = list(snap.get("rule_stats") or [])
        self.checks = list(snap.get("checks") or [])
        self.artifacts = dict(snap.get("artifacts") or {})
        self.profile = snap.get("profile")
        self.aux_sources = dict(snap.get("aux_sources") or {})
        self.onboarding_cfg = dict(snap.get("onboarding_cfg") or {})
        self.workbook_checks = list(snap.get("workbook_checks") or [])
        self._validated = bool(self.checks or self.workbook_checks or ("checks" in snap and self.rule_stats))
        if snap.get("store"):
            self.store.load_dict(snap["store"])
        else:
            self.store.reset()
        self.mapping_ov = mapping_ov.load(self.config_dir)
        self.overrides = {}
        for item in snap.get("overrides") or []:
            try:
                key = (int(item["row"]), str(item["column"]))
            except (KeyError, TypeError, ValueError):
                continue
            self.overrides[key] = {
                "value": item.get("value"),
                "old": item.get("old"),
                "old_prov": item.get("old_prov"),
                "flag": item.get("flag"),
                "kind": item.get("kind"),
                "time": item.get("time", ""),
            }

    def run_all(self):
        self.step0_discover()
        self.step1_carrier()
        self.step2_parse()
        self.step3_mapping()
        self.step4_rules()
        self.step5_validate()
        return self.step6_output()
