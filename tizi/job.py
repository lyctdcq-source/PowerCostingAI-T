# -*- coding: utf-8 -*-
"""造价平台侧的提资作业对象（TiziJob）。

职责：
  - 为每个会话维护独立作业目录 DATA/tizi/<session_id>/（config/、data/、out/、job.json）
  - 提供线程安全的后台步骤调度，与物资评审 STATE['running'] 彻底隔离
  - 强路径校验：所有图纸相对路径必须落在绑定工程目录内，所有导出下载必须落在 out/ 内
  - 原子落盘与跨会话/重启无损恢复 job.json
"""
import copy
from contextlib import contextmanager
import json
import logging
import os
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

from . import discover, drawing, mapping as mapping_ov, validate
from .harness.gateway import VlmGateway
from .harness.graph import TiziGraphRunner
from .harness.memory import EnterpriseMemory
from .harness import stage_progress
from .harness.store import evaluate_export_gate, is_human_protected, save_store_to_workspace
from .harness.workspace import TiziWorkspace
from .pipeline import Pipeline
from .provenance import make_prov, normalize_evidences
from .store import (
    CORE_SHEETS,
    PROJECT_LINKED_SHEETS,
    SHEET_SCHEMAS,
    TOWER_MONITOR_COLS,
    cell_display_status,
    serialize_crossing_items,
)
from .template_writer import (
    _infer_project_group_key,
    compute_unassigned_struct_suggestions,
    normalize_enum_value,
)

_LOG = logging.getLogger("tizi")

STEP_ORDER = ("discover", "carrier", "parse", "mapping", "rules", "validate", "export")
EXTRACT_STEPS = ("discover", "carrier", "parse", "mapping", "rules", "validate")
DEFAULTS_DIR = Path(__file__).resolve().parent / "defaults"

from .tools.excel_export import (
    DRAFT_FILE,
    FORMAL_FILES,
    is_workspace_export_name,
    published_path,
    tizi_excel_export,
)

EXPORT_DESCRIPTIONS = {
    DRAFT_FILE: "工作草稿（待复核）",
    "tizi_standard.xlsx": "正式提资单 · 标准导入版（设计院统一 Excel 模板，保留公式与下拉校验，可直接给下游导入）",
    "tizi_audit.xlsx": "正式提资单 · 复核溯源版（含状态底色、逐格出处批注与溯源/校验/修订 3 张审计页）",
    "result.xlsx": "杆塔单表人工复核版（含底色、溯源清单与修订清单）",
    "result.csv": "杆塔单表人工复核版纯数据 CSV",
    "result_machine.xlsx": "杆塔单表机器原值版（人工改动全部回放为机器原值）",
    "result_machine.csv": "杆塔单表机器原值版纯数据 CSV",
    "revision_log.csv": "逐格修订清单（行号 / 塔号 / 字段 / 原值 / 现值 / 类型 / 时间）",
    "run_report.md": "本次运行报告（载体判定、双源校验与覆盖率）",
}


EXPORT_CN_NAMES = {
    "tizi_standard.xlsx": "提资单_标准导入版",
    "tizi_audit.xlsx": "提资单_复核溯源版",
    "result.xlsx": "杆塔明细表_人工复核版",
    "result.csv": "杆塔明细表_人工复核版",
    "result_machine.xlsx": "杆塔明细表_机器原值版",
    "result_machine.csv": "杆塔明细表_机器原值版",
    "revision_log.csv": "逐格修订清单",
    "run_report.md": "提资运行报告",
}

ONBOARDING_PROVINCES = [
    {"value": "广东(广州) ", "label": "广东(广州)"},
    {"value": "广东(深圳) ", "label": "广东(深圳)"},
    {"value": "广东(粤港澳大湾区城市) ", "label": "广东(粤港澳大湾区城市)"},
    {"value": "广东(其他地区) ", "label": "广东(其他地区)"},
    {"value": "广西 ", "label": "广西"},
    {"value": "云南 ", "label": "云南"},
    {"value": "贵州 ", "label": "贵州"},
    {"value": "海南", "label": "海南"},
]

ONBOARDING_ROLE_OPTIONS = [
    {"role": "struct", "label": "结构杆塔配置明细表（主表）", "multi": False},
    {"role": "elec_tower", "label": "电气杆塔明细表（主资料）", "multi": False},
    {"role": "manual", "label": "施工图设计说明书", "multi": False},
    {"role": "materials", "label": "线路设备材料清册", "multi": False},
    {"role": "grounding", "label": "防雷接地一览表", "multi": False},
    {"role": "rho", "label": "土壤电阻率表", "multi": False},
    {"role": "crossing", "label": "敏感因素/重要交叉跨越", "multi": False},
    {"role": "tower_overview", "label": "全线杆塔型式一览图", "multi": False},
    {"role": "steel_poles", "label": "钢管杆结构图", "multi": True},
    {"role": "root_tables", "label": "基础跟开/根开表", "multi": True},
    {"role": "fdn_details", "label": "基础结构图/详图", "multi": True},
    {"role": "struct_note", "label": "配置明细表说明", "multi": False},
    {"role": "survey", "label": "岩土工程勘察报告", "multi": False},
    {"role": "outage", "label": "停电及转供电报告", "multi": False},
    {"role": "unassigned", "label": "未绑定角色（自动参考）", "multi": True},
    {"role": "ignore", "label": "忽略（不参与提资）", "multi": True},
]

_ONBOARDING_ROLE_ALIASES = {
    "foundation_detail": "fdn_details",
    "tower_profile": "tower_overview",
    "other": "ignore",
}
_ONBOARDING_VALID_ROLES = {item["role"] for item in ONBOARDING_ROLE_OPTIONS} | set(_ONBOARDING_ROLE_ALIASES.keys())
_ONBOARDING_KEY_ROLES = ("struct", "manual", "materials", "elec_tower", "grounding", "rho", "survey")
_ONBOARDING_CFG_PATH = "01_catalog/onboarding.json"


def export_display_name(path_or_name) -> str:
    """下载展示名：中文名称_日期（yyyymmdd，取文件修改日期，无文件则取当天）。磁盘文件名保持不变。"""
    import datetime as _dt
    p = Path(path_or_name)
    base = EXPORT_CN_NAMES.get(p.name)
    if not base and p.name.startswith("tizi_standard_") and p.suffix.lower() == ".xlsx":
        base = f"提资单_分卷_{p.stem[len('tizi_standard_'):]}"
    if not base:
        return p.name
    try:
        day = _dt.datetime.fromtimestamp(p.stat().st_mtime) if p.is_file() else _dt.datetime.now()
    except OSError:
        day = _dt.datetime.now()
    return f"{base}_{day.strftime('%Y%m%d')}{p.suffix}"


class TiziError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


MAX_PERSISTED_LOGS = 300


def _atomic_write_json(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _cell_display_status(val, prov):
    method = (prov or {}).get("method", "extract")
    st = (prov or {}).get("status", "confirmed")
    flag = (prov or {}).get("flag")
    if flag == "pending" or st == "pending":
        return "pending"
    if method == "manual":
        return "manual"
    if method == "drawing_select":
        return "drawing"
    if val in (None, ""):
        return "empty"
    if method in ("derive", "lookup", "interval", "constant"):
        return "rule"
    return "extract"


class TiziJob:
    def __init__(self, job_dir, on_update=None, vision_config_fn=None):
        self.job_dir = Path(job_dir).resolve()
        self.config_dir = self.job_dir / "config"
        self.data_dir = self.job_dir / "data"
        self.out_dir = self.job_dir / "out"
        self.job_file = self.job_dir / "job.json"
        self.workspace = TiziWorkspace(self.job_dir, session_id=self.job_dir.name)
        self.on_update = on_update
        self.vision_config_fn = vision_config_fn
        drawing.set_render_cache_dir(self.job_dir.parent / "page-cache")

        self._lock = threading.RLock()
        self._event_cond = threading.Condition()
        self.status = "idle"  # idle | running | ready | error
        self.step = ""
        self.steps_done = []
        self.folder = ""
        self.project_name = ""
        self.error = ""
        self.signoff_note = ""
        self.exports = []
        self.logs = []
        self.stream_events = []
        self._event_seq = 0
        self._run_id = ""
        self._run_started_at = 0.0
        self._run_finished_at = 0.0
        self._run_elapsed_ms = 0
        self._run_frozen = False
        self._steps_plan = []
        self._running = False
        self.pipe = None

        if self.job_file.is_file():
            self._load()

    @property
    def running(self):
        return self._running

    # ------------------------------------------------------------------
    # 目录初始化与落盘恢复
    def _ensure_defaults(self, force=False):
        self.job_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("config", "data"):
            src = DEFAULTS_DIR / sub
            dst = self.job_dir / sub
            if force and dst.exists():
                shutil.rmtree(dst, ignore_errors=True)
            if not dst.exists():
                shutil.copytree(src, dst)
            else:
                for item in src.iterdir():
                    target = dst / item.name
                    if item.is_file() and not target.exists():
                        shutil.copy2(item, target)
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def _new_pipeline(self):
        pipe = Pipeline(
            config_dir=str(self.config_dir),
            data_root=self.folder or None,
            out_dir=str(self.out_dir),
            emit=self._on_emit,
            project_root=str(self.job_dir),
        )
        saved_ob = self.workspace.read_json(_ONBOARDING_CFG_PATH, default=None)
        if isinstance(saved_ob, dict) and saved_ob:
            pipe.onboarding_cfg = dict(saved_ob)
        return pipe

    def _build_stream_plan(self, step_list):
        """将执行的 step_list 映射为前端流式时间轴阶段清单（兼容全量解析与单步重跑）。"""
        plan = []
        seen = set()
        def add(sid, title):
            if sid not in seen:
                seen.add(sid)
                plan.append({"id": sid, "title": title})
        for st in step_list:
            if st == "discover":
                add("discover", "目录探查与去重")
            elif st == "carrier":
                add("carrier", "载体分级判定")
            elif st in ("parse", "mapping"):
                add("parse", "主表坐标还原与字段映射")
            elif st == "rules":
                add("workbook_basic", "基本信息与线路段注册")
                add("workbook_tower_mat", "杆塔明细与一源三表材料清册")
                add("workbook_str_fdn", "串型汇总、勘测土质与基础库联动")
            elif st == "validate":
                add("validate", "全工程双源交叉校验")
            elif st == "export":
                add("export", "生成正式提资单（标准版 + 复核版）")
        return plan

    def _freeze_run_elapsed(self) -> int:
        """在提取完成/挂起/异常瞬间冻结运行计时，避免暂停等待人工审核期间继续按墙钟累加。"""
        with self._event_cond:
            if self._run_started_at and not self._run_frozen:
                self._run_finished_at = time.time()
                self._run_elapsed_ms = max(0, int((self._run_finished_at - self._run_started_at) * 1000))
            self._run_frozen = True
            return self._run_elapsed_ms

    def _push_stream_event(self, kind, data=None):
        """追加带单调序号 seq 的结构化流式事件，并立即唤醒所有 SSE 监听线程。"""
        now = time.time()
        with self._event_cond:
            if self._run_frozen or not self._run_started_at:
                wall_elapsed = self._run_elapsed_ms
            else:
                wall_elapsed = max(0, int((now - self._run_started_at) * 1000))
            ev = {
                "kind": kind,
                "run_id": self._run_id,
                "ts": time.strftime("%H:%M:%S"),
                "elapsed_ms": wall_elapsed,
            }
            if isinstance(data, dict):
                for k, v in data.items():
                    if k not in ("event", "kind", "run_id", "seq", "ts"):
                        ev[k] = v
            if kind == "node_done":
                ev["duration_ms"] = ev.get("duration_ms", (data or {}).get("elapsed_ms", 0))
                ev["elapsed_ms"] = wall_elapsed
            if kind == "activity":
                ev = stage_progress.clean_activity(ev)
            self._event_seq += 1
            ev["seq"] = self._event_seq
            try:
                stage_progress.observe(self, ev)
            except Exception as exc:
                _LOG.warning("阶段摘要记录失败，继续发送事件: %s", exc)
            self.stream_events.append(ev)
            if len(self.stream_events) > 320:
                # 裁剪时优先保留非 ticker 持久事件（阶段/发现/表就绪/校验/起止）
                keep = [e for e in self.stream_events[:-120] if e.get("kind") != "ticker"]
                self.stream_events = (keep + self.stream_events[-120:])[-320:]
            if not self._run_frozen and self._run_started_at:
                self._run_elapsed_ms = max(self._run_elapsed_ms, wall_elapsed)
            self._event_cond.notify_all()
        return ev

    def wait_stream_events(self, since_seq=0, timeout=10.0):
        """阻塞等待序号 > since_seq 的流式事件；若任务已结束立即返回。"""
        since = int(since_seq or 0)
        with self._event_cond:
            pending = [e for e in self.stream_events if e.get("seq", 0) > since]
            if pending or not self._running:
                return list(pending), self._running, self.status
            self._event_cond.wait(timeout=timeout)
            pending = [e for e in self.stream_events if e.get("seq", 0) > since]
            return list(pending), self._running, self.status

    def stream_trace_payload(self):
        """返回供前端初始加载/刷新回放的流式轨迹快照。"""
        with self._event_cond:
            evs = list(self.stream_events)
            seq = self._event_seq
            progress = stage_progress.payload(self)
            run_id = self._run_id
            if self._running and not self._run_frozen and self._run_started_at:
                elapsed_ms = max(self._run_elapsed_ms, int((time.time() - self._run_started_at) * 1000))
            else:
                elapsed_ms = self._run_elapsed_ms
            frozen = self._run_frozen
        return {
            "run_id": run_id,
            "stage_progress": progress,
            "status": self.status,
            "running": self._running,
            "elapsed_ms": elapsed_ms,
            "frozen": frozen,
            "steps_plan": list(self._steps_plan),
            "last_seq": seq,
            "events": evs,
        }

    def _on_emit(self, kind, payload=None):
        payload = payload or {}
        if kind == "stream":
            ev_kind = str(payload.get("event") or "ticker")
            self._push_stream_event(ev_kind, payload)
            return
        if kind == "step_start":
            step = payload.get("step") or ""
            if step:
                self.step = step
                if step == "export":
                    self._push_stream_event("stage_start", {"stage": "export", "title": "生成正式提资单（标准版 + 复核版）"})
                self._notify()
        elif kind == "step_done":
            step = payload.get("step") or ""
            if step and step not in self.steps_done:
                self.steps_done.append(step)
            if step == "export":
                self._push_stream_event("stage_done", {"stage": "export", "summary": payload.get("summary") or "导出完成"})
            self.logs.append({
                "time": time.strftime("%H:%M:%S"),
                "step": step,
                "text": payload.get("summary") or "完成",
            })
            self.logs = self.logs[-80:]
            self._notify()
        elif kind == "line":
            txt = str(payload.get("text") or "").strip()
            if txt:
                self.logs.append({"time": time.strftime("%H:%M:%S"), "step": self.step, "text": txt})
                self.logs = self.logs[-80:]

    def _invalidate_signoff(self):
        opts_path = "07_hitl/export_options.json"
        opts = self.workspace.read_json(opts_path, default={}) or {}
        if "signoff_note" in opts:
            del opts["signoff_note"]
            self.workspace.write_json(opts_path, opts)
        self.signoff_note = ""
        if self.pipe and self.pipe.store:
            self.pipe.store.signoff_note = ""

    def _notify(self):
        if self.on_update:
            try:
                self.on_update(self.summary_state())
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("TiziJob on_update callback failed: %s", exc)

    def _save(self):
        with self._lock:
            # 落盘时仅保留高价值轨迹事件（剔除中间态 ticker）并限制 transient logs 长度，避免 job.json 膨胀
            with self._event_cond:
                saved_evs = [e for e in self.stream_events if e.get("kind") != "ticker"][-180:]
                last_seq = self._event_seq
                try:
                    stage_uri = stage_progress.persist(self, revision=True)
                except Exception as exc:
                    _LOG.warning("阶段摘要保存失败: %s", exc)
                    stage_uri = ""
            if len(self.logs) > MAX_PERSISTED_LOGS:
                self.logs = self.logs[-MAX_PERSISTED_LOGS:]
            saved_logs = []
            for entry in self.logs[-MAX_PERSISTED_LOGS:]:
                if isinstance(entry, dict):
                    item = dict(entry)
                    if isinstance(item.get("text"), str) and len(item["text"]) > 2000:
                        item["text"] = item["text"][:2000]
                    saved_logs.append(item)
                else:
                    saved_logs.append(entry)
            store_uri = ""
            pipe_snap = None
            if self.pipe:
                wb_exists = self.workspace.resolve_safe("08_store/workbook_v2.json").is_file()
                if wb_exists:
                    store_uri = "08_store/workbook_v2.json"
                    pipe_snap = self.pipe.to_snapshot(include_store=False)
                    pipe_snap["store_uri"] = store_uri
                else:
                    pipe_snap = self.pipe.to_snapshot(include_store=True)
            payload = {
                "version": 1,
                "status": "ready" if self.status == "running" else self.status,
                "step": self.step,
                "steps_done": list(self.steps_done),
                "folder": self.folder,
                "project_name": self.project_name,
                "error": self.error,
                "signoff_note": self.signoff_note,
                "exports": self._current_exports(),
                "logs": saved_logs,
                "stream_trace": {
                    "stage_progress_uri": stage_uri,
                    "run_id": self._run_id,
                    "elapsed_ms": self._run_elapsed_ms,
                    "steps_plan": list(self._steps_plan),
                    "last_seq": last_seq,
                    "events": saved_evs,
                },
                "pipeline": pipe_snap,
            }
            if store_uri:
                payload["store_uri"] = store_uri
            _atomic_write_json(self.job_file, payload)

    def _load(self):
        with self._lock:
            try:
                raw = json.loads(self.job_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            self.folder = str(raw.get("folder") or "")
            self.project_name = str(raw.get("project_name") or (Path(self.folder).name if self.folder else ""))
            self.status = str(raw.get("status") or "idle")
            store_uri = str(raw.get("store_uri") or (raw.get("pipeline") or {}).get("store_uri") or "").strip()
            if self.status == "running":
                self.status = "ready" if ((raw.get("pipeline") or {}).get("rows") or store_uri) else "idle"
            self.step = str(raw.get("step") or "")
            self.steps_done = list(raw.get("steps_done") or [])
            self.error = str(raw.get("error") or "")
            self.signoff_note = str(raw.get("signoff_note") or "").strip()
            self.exports = list(raw.get("exports") or [])
            self.logs = list(raw.get("logs") or [])
            st_trace = raw.get("stream_trace") or {}
            try:
                st_trace = stage_progress.restore(self, st_trace)
            except Exception as exc:
                _LOG.warning("阶段摘要不可用，回放事件环: %s", exc)
            self._run_id = str(st_trace.get("run_id") or "")
            self._run_elapsed_ms = int(st_trace.get("elapsed_ms") or 0)
            self._run_started_at = 0.0
            self._run_finished_at = 0.0
            self._run_frozen = self.status != "running"
            self._steps_plan = list(st_trace.get("steps_plan") or [])
            self.stream_events = list(st_trace.get("events") or [])
            done_elapsed = [
                int(e.get("elapsed_ms") or 0)
                for e in self.stream_events
                if e.get("kind") in ("run_done", "run_error") and int(e.get("elapsed_ms") or 0) > 0
            ]
            if done_elapsed and (self._run_elapsed_ms <= 0 or self._run_elapsed_ms > done_elapsed[-1]):
                self._run_elapsed_ms = done_elapsed[-1]
            max_seq = max((int(e.get("seq") or 0) for e in self.stream_events), default=0)
            self._event_seq = max(int(st_trace.get("last_seq") or 0), max_seq)
            self._ensure_defaults(force=False)
            self.pipe = self._new_pipeline()
            if raw.get("pipeline"):
                self.pipe.load_snapshot(raw["pipeline"])
            # 优先加载 workbook_v2.json（瘦身后的 job.json 仅存 store_uri；无文件时自动兼容旧含内联 store 的 job.json）
            wb_uri = store_uri or "08_store/workbook_v2.json"
            wb_data = self.workspace.read_json(wb_uri, default=None)
            if isinstance(wb_data, dict) and isinstance(wb_data.get("sheets"), dict):
                self.pipe.store.load_dict(wb_data)
            if not self.signoff_note and self.pipe and getattr(self.pipe.store, "signoff_note", ""):
                self.signoff_note = str(self.pipe.store.signoff_note or "").strip()
            saved_ob = self.workspace.read_json(_ONBOARDING_CFG_PATH, default=None)
            if isinstance(saved_ob, dict) and saved_ob and not self.pipe.onboarding_cfg:
                self.pipe.onboarding_cfg = dict(saved_ob)

    # ------------------------------------------------------------------
    # 安全路径校验
    def safe_drawing_path(self, rel_path: str) -> Path:
        if not self.folder:
            raise TiziError("请先绑定施工图目录", 400)
        if not rel_path or not isinstance(rel_path, str):
            raise TiziError("缺少图纸路径参数", 400)
        clean = rel_path.replace("\\", "/").strip()
        if clean.startswith("/") or clean.startswith("\\") or (len(clean) >= 2 and clean[1] == ":"):
            raise TiziError("路径越权：不允许绝对路径", 403)
        parts = [p for p in clean.split("/") if p]
        if any(p == ".." for p in parts):
            raise TiziError("路径越权：不允许上级目录跳转", 403)
        root = Path(self.folder).resolve()
        try:
            target = (root / Path(*parts)).resolve()
        except OSError as exc:
            raise TiziError(f"非法路径：{exc}", 400) from exc
        if root != target and root not in target.parents:
            raise TiziError("路径越权：目标超出当前施工图目录", 403)
        if not target.is_file():
            raise TiziError("图纸文件不存在", 404)
        return target

    def safe_export_path(self, filename: str) -> Path:
        if not filename or not isinstance(filename, str):
            raise TiziError("缺少文件名参数", 400)
        if "/" in filename or "\\" in filename or ".." in filename or Path(filename).name != filename:
            raise TiziError("路径越权：仅允许下载当前作业导出文件", 403)
        if is_workspace_export_name(filename):
            with self._lock:
                if self._running:
                    raise TiziError("提资作业正在执行，请完成后下载", 409)
                path = self._published_path(filename)
                if path is None:
                    raise TiziError("当前工作簿暂无此成果，请先生成相应版本", 404)
                return path
        root = self.out_dir.resolve()
        target = (root / filename).resolve()
        if root not in target.parents:
            raise TiziError("路径越权：目标超出导出目录", 403)
        if not target.is_file():
            raise TiziError("导出文件不存在", 404)
        return target

    # ------------------------------------------------------------------
    # 摘要与状态
    def _unmapped_fields(self):
        if not self.pipe or not self.pipe.rows:
            return []
        try:
            ms = self.pipe.mapping_state()
            return [f["target"] for f in ms.get("fields") or [] if f.get("state") == "unmapped"]
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("TiziJob _unmapped_fields failed: %s", exc)
            return []

    def summary_state(self, *, sheets_snap=None):
        with self._lock:
            rows = self.pipe.rows if self.pipe else []
            targets = self.pipe.targets if self.pipe else []
            checks = self.pipe.checks if self.pipe else []
            overrides = self.pipe.overrides if self.pipe else {}
            total_cells = len(rows) * len(targets)
            filled = 0
            pending = 0
            for r in rows:
                out = r.get("out") or {}
                prov = r.get("prov") or {}
                for t in targets:
                    v = out.get(t)
                    st = _cell_display_status(v, prov.get(t))
                    if v is not None:
                        filled += 1
                    if st == "pending":
                        pending += 1
            cov = round(filled / total_cells * 100, 1) if total_cells else 0.0
            checks_ok = sum(1 for c in checks if c.get("ok"))

            # V2.0 全工作簿权威摘要（供顶栏徽标、底部步骤条与对话通知统一口径，不破坏旧 summary 回归契约）
            wb_sheets = sheets_snap if sheets_snap is not None else (self.pipe.store.sheet_summaries() if self.pipe else [])
            wb_checks = list(self.pipe.workbook_checks or []) if self.pipe else []
            tower_sh = next((s for s in wb_sheets if s["name"] == "杆塔明细表"), None)
            wb_checks_ok = sum(1 for c in wb_checks if c.get("ok"))
            wb_pending = sum(int(s.get("pending") or 0) + int(s.get("conflict") or 0) for s in wb_sheets)
            wb_sheets_ready = sum(
                1 for s in wb_sheets if s.get("ready") or int(s.get("rows") or 0) > 0
            )
            wb_core_ready = sum(
                1 for s in wb_sheets
                if s.get("name") in CORE_SHEETS and (s.get("ready") or int(s.get("rows") or 0) > 0)
            )
            basic_rows = (self.pipe.store.get_sheet("基本信息") or {}).get("rows") or [] if self.pipe else []
            projects_list = self.pipe.store.get_projects_list() if self.pipe else []
            if projects_list:
                wb_segments = len(projects_list)
            elif basic_rows:
                proj_names = {
                    str(r.get("sub_project") or (r.get("out") or {}).get("单项工程名称") or "").strip()
                    for r in basic_rows
                    if str(r.get("sub_project") or (r.get("out") or {}).get("单项工程名称") or "").strip()
                }
                uniform_proj = len(proj_names) <= 1
                wb_segments = len({_infer_project_group_key(r, i, uniform_proj) for i, r in enumerate(basic_rows)})
            else:
                wb_segments = 0
            wb_summary = {
                "towers": int(tower_sh["rows"]) if tower_sh else len(rows),
                "segments": wb_segments,
                "tower_coverage": float(tower_sh["coverage"]) if tower_sh else cov,
                "core_sheets_ready": wb_core_ready,
                "sheets_ready": wb_sheets_ready,
                "sheets_total": len(wb_sheets) or 9,
                "pending": wb_pending,
                "checks_ok": wb_checks_ok if wb_checks else checks_ok,
                "checks_total": len(wb_checks) if wb_checks else len(checks),
                "revisions": len(self.pipe.store.revisions) if self.pipe else len(overrides),
                "exports": len(self._current_exports()),
            }
            return {
                "status": "running" if self._running else self.status,
                "step": self.step,
                "steps_done": list(self.steps_done),
                "folder": self.folder,
                "project_name": self.project_name,
                "cfg_mode": self.pipe.cfg_mode if self.pipe else "manual",
                "signoff_note": self.signoff_note,
                "summary": {
                    "rows": len(rows),
                    "targets": len(targets),
                    "filled": filled,
                    "total_cells": total_cells,
                    "coverage": cov,
                    "pending": pending,
                    "revisions": len(overrides),
                    "checks_ok": checks_ok,
                    "checks_total": len(checks),
                    "unmapped": len(self._unmapped_fields()),
                    "exports": len(self._current_exports()),
                },
                "workbook_summary": wb_summary,
                "error": self.error,
            }

    def open_folder(self, folder: str):
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请稍后再切换目录", 409)
            if not folder or not str(folder).strip():
                raise TiziError("请提供施工图目录路径", 400)
            p = Path(str(folder).strip())
            if not p.is_dir():
                raise TiziError(f"目录不存在：{folder}", 400)
            resolved = str(p.resolve())
            changed = resolved != self.folder
            self.folder = resolved
            self.project_name = p.resolve().name
            self.error = ""
            if changed or self.pipe is None:
                self._ensure_defaults(force=True)
                self.status = "idle"
                self.step = ""
                self.steps_done = []
                self.signoff_note = ""
                self.exports = []
                self.logs = []
                with self._event_cond:
                    self.stream_events = []
                    self._run_id = ""
                    self._run_started_at = 0.0
                    self._run_finished_at = 0.0
                    self._run_elapsed_ms = 0
                    self._run_frozen = False
                    self._steps_plan = []
                if changed:
                    for sub in ("02_semantic", "06_constraints"):
                        d = self.workspace.root / sub
                        if d.is_dir():
                            for fp in d.glob("*.json"):
                                try:
                                    fp.unlink()
                                except OSError:
                                    pass
                    pp = self.workspace.root / "07_hitl" / "pending_proposal.json"
                    if pp.is_file():
                        try:
                            pp.unlink()
                        except OSError:
                            pass
                    ob_f = self.workspace.root / _ONBOARDING_CFG_PATH
                    if ob_f.is_file():
                        try:
                            ob_f.unlink()
                        except OSError:
                            pass
                self.pipe = self._new_pipeline()
            self._save()
            self._notify()
            return self.summary_state()

    # ------------------------------------------------------------------
    # 运行步骤
    def _normalize_steps(self, steps):
        if steps in (None, "", "extract"):
            return list(EXTRACT_STEPS)
        if steps == "all":
            return list(STEP_ORDER)
        if isinstance(steps, str):
            steps = [steps]
        if not isinstance(steps, list) or not steps:
            raise TiziError("steps 参数不能为空", 400)
        invalid = [s for s in steps if s not in STEP_ORDER]
        if invalid:
            raise TiziError(f"未知步骤：{', '.join(map(str, invalid))}", 400)
        return list(steps)

    def run_steps(self, steps="extract", confirm=False, async_run=True, on_complete=None):
        step_list = self._normalize_steps(steps)
        with self._lock:
            if not self.folder or not Path(self.folder).is_dir():
                raise TiziError("请先绑定有效的施工图目录", 400)
            if self._running:
                raise TiziError("提资任务正在执行中，请勿重复启动", 409)
            if self.pipe is None:
                self._ensure_defaults(force=False)
                self.pipe = self._new_pipeline()
            if "parse" in step_list and self.pipe.overrides and not confirm:
                return {
                    "ok": True,
                    "need_confirm": True,
                    "revisions": len(self.pipe.overrides),
                    "message": f"当前已有 {len(self.pipe.overrides)} 处人工修订，重新解析会清空这些修订，确认继续？",
                }
            prev_status = self.status
            self._running = True
            self.status = "running"
            self.error = ""
            self.step = step_list[0]
            self._run_id = f"run-{int(time.time() * 1000)}"
            self._run_started_at = time.time()
            self._run_finished_at = 0.0
            self._run_elapsed_ms = 0
            self._run_frozen = False
            if "discover" in step_list or "parse" in step_list:
                self._invalidate_signoff()
            self._steps_plan = self._build_stream_plan(step_list)
            with self._event_cond:
                self.stream_events = []
            if "discover" in step_list:
                self.steps_done = []
                self.logs = []
            if "parse" in step_list and "export" not in step_list:
                self.exports = []
                self.steps_done = [s for s in self.steps_done if s != "export"]
            sheets_order = [
                {"name": s.get("name"), "short_title": s.get("short_title") or s.get("name")}
                for s in (self.pipe.store.sheet_summaries() if self.pipe else [])
            ]
            self._push_stream_event("run_start", {
                "steps_plan": list(self._steps_plan),
                "sheets_order": sheets_order,
                "is_full": len(step_list) > 1,
            })
            self._notify()

        def worker():
            err_msg = ""
            try:
                method_map = {
                    "discover": lambda: self.pipe.step0_discover(self.folder),
                    "carrier": lambda: self.pipe.step1_carrier(self.folder),
                    "parse": self.pipe.step2_parse,
                    "mapping": self.pipe.step3_mapping,
                    "rules": self.pipe.step4_rules,
                    "validate": self.pipe.step5_validate,
                    "export": self.pipe.step6_output,
                }
                for st in step_list:
                    if st == "export":
                        gate_exp = evaluate_export_gate(
                            self.pipe.store,
                            checks=self.pipe.workbook_checks,
                            include_aux_sheets=True,
                        )
                        if not gate_exp.allowed:
                            raise TiziError(gate_exp.message, 409)
                    if st == "mapping" and "parse" not in step_list:
                        self._push_stream_event("stage_start", {"stage": "parse", "title": "模板字段映射"})
                    res = method_map[st]()
                    if st == "parse" and "mapping" not in step_list:
                        self._push_stream_event("stage_done", {"stage": "parse", "summary": f"{res.get('rows', 0)} 行还原完成"})
                    if st == "export" and isinstance(res, dict):
                        self._record_exports(res.get("names") or [])
                with self._lock:
                    has_core_rows = bool(
                        self.pipe
                        and self.pipe.store
                        and any(
                            (self.pipe.store.get_sheet(s) or {}).get("rows")
                            for s in ("基本信息", "杆塔明细表", "基础明细表", "基础库")
                        )
                    )
                    post_gate = (
                        evaluate_export_gate(
                            self.pipe.store,
                            checks=self.pipe.workbook_checks,
                            include_aux_sheets=True,
                        )
                        if has_core_rows
                        else None
                    )
                    if prev_status == "paused_hitl" or (post_gate is not None and not post_gate.allowed):
                        self.status = "paused_hitl"
                    else:
                        self.status = "ready"
                    self.step = ""
                    self.error = ""
                    if self.pipe and self.pipe.store:
                        save_store_to_workspace(self.pipe.store, self.workspace)
            except Exception as exc:  # noqa: BLE001
                err_msg = str(exc)
                with self._lock:
                    self.status = "error"
                    self.error = err_msg
            finally:
                with self._lock:
                    self._running = False
                    frozen_ms = self._freeze_run_elapsed()
                    summary = self.summary_state()
                    sheets_snap = self.pipe.store.sheet_summaries() if self.pipe else []
                    checks_snap = list(self.pipe.workbook_checks or []) if self.pipe else []
                if err_msg:
                    self._push_stream_event("run_error", {"error": err_msg, "elapsed_ms": frozen_ms})
                else:
                    self._push_stream_event("run_done", {
                        "elapsed_ms": frozen_ms,
                        "workbook_summary": summary.get("workbook_summary") or {},
                        "sheets": sheets_snap,
                        "workbook_checks": checks_snap,
                    })
                with self._lock:
                    self._save()
                self._notify()
                if on_complete:
                    try:
                        on_complete(summary, err_msg)
                    except Exception as exc:  # noqa: BLE001
                        _LOG.warning("TiziJob on_complete callback failed: %s", exc)

        if async_run:
            t = threading.Thread(target=worker, daemon=True)
            t.start()
            return {"ok": True, "started": True, "run_id": self._run_id, "steps": step_list, "state": self.summary_state()}
        worker()
        return {"ok": self.status != "error", "started": False, "steps": step_list,
                "state": self.summary_state(), "error": self.error}

    def _published_path(self, name):
        if self.pipe is None:
            return None
        return published_path(self.workspace, self.pipe.store, self.pipe.workbook_checks or [], name)

    def _current_exports(self):
        return [item for item in self.exports if not is_workspace_export_name(item["name"])
                or self._published_path(item["name"]) is not None]

    def _record_exports(self, names):
        items = {}
        for name in [*(item["name"] for item in self._current_exports()), *names]:
            p = self._published_path(name) if is_workspace_export_name(name) else self.out_dir / name
            if p is None or not p.is_file():
                continue
            desc = EXPORT_DESCRIPTIONS.get(name)
            if not desc and name.startswith("tizi_standard_"):
                desc = "正式提资单 · 单项工程分卷标准导入版（一线一表隔离导出）"
            items[name] = {
                "name": name,
                "display_name": "提资单_工作草稿.xlsx" if name == DRAFT_FILE else export_display_name(p),
                "size": p.stat().st_size,
                "desc": desc or "导出产物",
            }
        self.exports = list(items.values())

    def _commit_store_mutation(self, touched=()):
        """统一收口表格/元数据/行级编辑副作用：增量联动 -> 重算校验 -> 同步 workspace -> 持久化 -> 通知。"""
        if not self.pipe:
            return []
        derived_cells: list[dict] = []
        if hasattr(self.pipe, "on_sheet_cell_edited"):
            for item in touched or ():
                if len(item) >= 3:
                    sh, r_idx, col_k = item[0], item[1], item[2]
                    old_v = item[3] if len(item) >= 4 else None
                    res_d = self.pipe.on_sheet_cell_edited(sh, int(r_idx), str(col_k), old_val=old_v)
                    if isinstance(res_d, list):
                        derived_cells.extend(res_d)
        self._invalidate_signoff()
        self.pipe.recompute_workbook_checks()
        save_store_to_workspace(self.pipe.store, self.workspace)
        self._save()
        self._notify()
        return derived_cells

    # ------------------------------------------------------------------
    # 查询：状态 / 表格 / 单元格 / 修订 / 例外
    def _revisions_list(self):
        if not self.pipe:
            return []
        store_revs = list(getattr(self.pipe.store, "revisions", None) or [])
        if store_revs:
            out = []
            for rec in reversed(store_revs[-120:]):
                out.append({
                    "sheet": rec.get("sheet") or "杆塔明细表",
                    "row": int(rec.get("row") or 0),
                    "line_no": int(rec.get("line_no") or 0),
                    "tower": rec.get("anchor") or rec.get("tower") or "",
                    "column": rec.get("column") or "",
                    "old": rec.get("old"),
                    "value": rec.get("value"),
                    "kind": rec.get("kind") or "改值",
                    "batch_id": rec.get("batch_id") or "",
                    "time": rec.get("time") or "",
                })
            return out
        revs = []
        for (r, c), rec in sorted(self.pipe.overrides.items()):
            tower = ""
            if 0 <= r < len(self.pipe.rows):
                out_r = self.pipe.rows[r].get("out") or {}
                tower = out_r.get("杆塔号") or out_r.get("杆号") or ""
            kind = ("标待复核" if rec.get("flag") == "pending"
                    else "图纸框选" if rec.get("kind") == "drawing_select"
                    else "改值")
            revs.append({
                "sheet": "杆塔明细表",
                "row": r,
                "line_no": r + 1,
                "tower": tower,
                "column": c,
                "old": rec.get("old"),
                "value": rec.get("value"),
                "kind": kind,
                "batch_id": "",
                "time": rec.get("time", ""),
            })
        return revs

    def _exceptions(self):
        if not self.pipe:
            return {"pending": [], "checks": [], "unextractable": []}
        excluded_ids = {
            str(g.get("tower_id") or "")
            for g in (getattr(self.pipe.store, "excluded_gantries", None) or [])
            if g.get("tower_id")
        }
        pending = []
        v2_towers = (self.pipe.store.get_sheet("杆塔明细表") or {}).get("rows") or []
        if v2_towers:
            # 基于 V2 工作簿读取高优先级例外队列（冲突 + 缺失核心计算值），彻底排除已剥离构架（如 AN0/GJ-15）
            target_specs = [
                ("基本信息", None, True),
                ("结构设备材料表", None, True),
                ("电气设备材料表", None, True),
                ("光缆设备材料表", None, True),
                ("杆塔明细表", {"杆塔类型", "杆塔.全重(t)", "杆塔.呼高（m）", "接地装置.接地型式", "接地装置.常规接地镀锌接地材料重量（t）"}, False),
            ]
            for sname, only_cols, include_all_pending in target_specs:
                sh = self.pipe.store.get_sheet(sname) or {}
                for i, r in enumerate(sh.get("rows") or []):
                    out = r.get("out") or {}
                    anchor = out.get("杆塔号") or out.get("线路段名称") or out.get("名称及规格") or out.get("基础型号") or f"第 {i + 1} 行"
                    if sname == "杆塔明细表" and anchor in excluded_ids:
                        continue
                    provs = r.get("prov") or {}
                    cols = [c for c in out.keys() if (only_cols is None or c in only_cols)]
                    for col in cols:
                        v = out.get(col)
                        pv = provs.get(col) or {}
                        st = cell_display_status(v, pv)
                        if st == "conflict" or (st == "pending" and (include_all_pending or v in (None, "") or only_cols)):
                            pending.append({
                                "sheet": sname,
                                "row": i,
                                "tower": anchor,
                                "column": col,
                                "value": v,
                                "status": st,
                                "note": pv.get("note") or "待人工复核",
                                "method": pv.get("method") or "",
                            })
            # 冲突置顶，方便造价员先拍板冲突项
            pending.sort(key=lambda x: (0 if x.get("status") == "conflict" else 1))
        else:
            for i, r in enumerate(self.pipe.rows):
                out = r.get("out") or {}
                tower = out.get("杆塔号") or out.get("杆号") or f"第 {i + 1} 行"
                if tower in excluded_ids:
                    continue
                for t in self.pipe.targets:
                    v = out.get(t)
                    pv = (r.get("prov") or {}).get(t) or {}
                    if _cell_display_status(v, pv) == "pending":
                        pending.append({
                            "sheet": "杆塔明细表",
                            "row": i,
                            "tower": tower,
                            "column": t,
                            "value": v,
                            "status": "pending",
                            "note": pv.get("note") or "待人工复核",
                            "method": pv.get("method") or "",
                        })
        wb_chks = list(self.pipe.workbook_checks or [])
        checks = [c for c in (wb_chks or self.pipe.checks or []) if not c.get("ok")]
        unextractable = []
        prof = self.pipe.profile or {}
        for f in prof.get("files") or []:
            if f.get("kind") in ("drawing", "scan", "other"):
                unextractable.append({
                    "name": f.get("name") or f.get("rel"),
                    "rel": f.get("rel") or "",
                    "kind": f.get("kind") or "",
                    "pages": f.get("pages") or 0,
                    "reason": "；".join(f.get("evidence") or []) or "非 T2 坐标表格",
                })
        for s in self.pipe.src_info or []:
            if s.get("skipped") or s.get("error") or (s.get("carrier") and s.get("carrier") != "T2"):
                unextractable.append({
                    "name": s.get("name") or "",
                    "rel": s.get("path_rel") or "",
                    "kind": s.get("carrier") or "跳过",
                    "pages": s.get("pages") or 0,
                    "reason": s.get("reason") or s.get("error") or s.get("pipeline") or "",
                })
        return {"pending": pending, "checks": checks, "unextractable": unextractable}

    def status_payload(self):
        with self._lock:
            st = self.summary_state()
            prof = self.pipe.profile if self.pipe else None
            return {
                "ok": True,
                "tizi": st,
                "checks": list(self.pipe.checks or []) if self.pipe else [],
                "src_info": list(self.pipe.src_info or []) if self.pipe else [],
                "discover": {
                    "scanned": prof.get("scanned", 0) if prof else 0,
                    "duplicates": prof.get("duplicates", 0) if prof else 0,
                    "counts": prof.get("counts", {}) if prof else {},
                    "primary": prof.get("primary") if prof else None,
                    "files": prof.get("files", []) if prof else [],
                },
                "artifacts": dict(self.pipe.artifacts or {}) if self.pipe else {},
                "exceptions": self._exceptions(),
                "revisions": self._revisions_list(),
                "exports": self._current_exports(),
                "signoff_note": self.signoff_note,
                "unmapped": self._unmapped_fields(),
                "logs": list(self.logs[-40:]),
                "stream_trace": self.stream_trace_payload(),
                "sheets": self.pipe.store.sheet_summaries() if self.pipe else [],
                "projects": self.pipe.store.get_projects_list() if self.pipe else [],
                "sheet_meta": self._build_sheet_meta_payload(),
                "unassigned_struct_suggestions": (
                    compute_unassigned_struct_suggestions(self.pipe.store) if self.pipe else []
                ),
                "baseline_info": {
                    "has_yaml_hardcoded": bool((self.pipe.rule_cfg or {}).get("crosschecks")),
                    "has_independent_baselines": any(c.get("expect") is not None for c in (self.pipe.workbook_checks or [])),
                } if self.pipe else {},
                "workbook_checks": list(self.pipe.workbook_checks or []) if self.pipe else [],
                "excluded_gantries": list(self.pipe.store.excluded_gantries or []) if self.pipe else [],
                "hitl_review": self._hitl_review_summary(),
                "semantic_map": self._semantic_map_payload(),
                "diagnosis": self._latest_diagnosis_payload(),
                "pending_proposal": self._pending_proposal_payload(),
                "ai_batches": self._batch_history_summary(),
                "aux_sources": {
                    k: ({"name": v.get("name"), "rel": v.get("rel"), "pages": v.get("pages")}
                        if isinstance(v, dict) else [{"name": x.get("name"), "rel": x.get("rel")} for x in v])
                    for k, v in (self.pipe.aux_sources or {}).items()
                } if self.pipe else {},
            }

    def list_sheets(self):
        with self._lock:
            if not self.pipe:
                return {"ok": True, "sheets": [], "excluded_gantries": [], "workbook_checks": []}
            return {
                "ok": True,
                "sheets": self.pipe.store.sheet_summaries(),
                "excluded_gantries": list(self.pipe.store.excluded_gantries or []),
                "workbook_checks": list(self.pipe.workbook_checks or []),
            }

    def _build_sheet_meta_payload(self):
        if not self.pipe:
            return {}
        out_meta = {
            s: copy.deepcopy((self.pipe.store.get_sheet(s) or {}).get("meta") or {})
            for s in ("基本信息", "杆塔明细表", "结构设备材料表", "基础库", "串型汇总表", "勘测信息一览表")
        }
        sugs = compute_unassigned_struct_suggestions(self.pipe.store)
        out_meta.setdefault("结构设备材料表", {})["unassigned_struct_suggestions"] = sugs
        return out_meta

    _LOCATABLE_SOURCE_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".dxf", ".dwg")

    def _is_locatable_evidence(self, ev: dict) -> bool:
        if not isinstance(ev, dict):
            return False
        f_low = str(ev.get("file") or "").lower()
        if not f_low.endswith(self._LOCATABLE_SOURCE_EXTS):
            return False
        if f_low.endswith(".pdf"):
            return bool(ev.get("page"))
        return bool(ev.get("page") or ev.get("bbox") or ev.get("cell_ref") or ev.get("file"))

    def _serialize_sheet_cell(self, val, pv):
        pv = pv or {}
        evs = normalize_evidences(pv, resolve_rel=self.pipe.source_rel if self.pipe else None)
        locatable_evs = [e for e in evs if self._is_locatable_evidence(e)]
        # 优先保留首条 PDF 定位证据供旧版快捷字段无缝兼容；若无 PDF 则取首条图像/CAD 定位证据
        first_loc = next(
            (e for e in locatable_evs if str(e.get("file") or "").lower().endswith(".pdf") and e.get("page")),
            locatable_evs[0] if locatable_evs else None,
        )
        cell_out = {
            "value": val,
            "machine_value": pv.get("machine_value", val),
            "status": cell_display_status(val, pv),
            "method": pv.get("method", ""),
            "source": pv.get("source", ""),
            "unit": pv.get("unit", ""),
            "formula_trace": pv.get("formula_trace", ""),
            "evidences": evs,
            "locate_evidences": locatable_evs,
            "multi_source_count": len(locatable_evs),
            "revisions": list(pv.get("revisions") or []),
            "conflict_candidates": list(pv.get("conflict_candidates") or []),
            "require_explicit_choice": bool(pv.get("require_explicit_choice")),
            "rel": first_loc["file"] if first_loc else "",
            "page": first_loc["page"] if first_loc else pv.get("page"),
            "bbox": first_loc["bbox"] if first_loc else pv.get("bbox"),
            "locate_rel": first_loc["file"] if first_loc else "",
            "locate_page": first_loc["page"] if first_loc else None,
            "locate_bbox": first_loc["bbox"] if first_loc else None,
            "conf": pv.get("conf"),
            "note": pv.get("note", ""),
            "revised": bool(pv.get("revisions")),
        }
        for ext_k in ("engine", "confidence_tier", "cell_ref", "relation_tag", "logic_bubble",
                      "dual_source_evidence", "diff_reason", "requires_high_dpi_recrop",
                      "recrop_attempted", "consensus", "missing_source_count", "arithmetic_verified",
                      "independent_verified", "bbox_kind", "cad_source", "raw_value", "unit", "normalized_value"):
            if pv.get(ext_k) not in (None, ""):
                cell_out[ext_k] = copy.deepcopy(pv[ext_k])
        if pv.get("dual_source") is not None:
            cell_out["dual_source"] = copy.deepcopy(pv.get("dual_source"))
        return cell_out

    def table_page(self, offset=0, limit=100, flt="all", q="", sheet=None, show_defaults=False,
                   project_id=None, project_name=None, category=None, unit_wt_anomaly=False):
        if sheet:
            return self._sheet_table_page(
                sheet=sheet, offset=offset, limit=limit, flt=flt, q=q,
                show_defaults=show_defaults, project_id=project_id, project_name=project_name,
                category=category, unit_wt_anomaly=unit_wt_anomaly,
            )
        with self._lock:
            if not self.pipe or not self.pipe.rows:
                return {
                    "ok": True, "offset": 0, "limit": limit, "total": 0,
                    "filtered_total": 0, "targets": [], "rows": [],
                    "unmapped": [], "summary": self.summary_state()["summary"],
                }
            targets = list(self.pipe.targets)
            q_low = (q or "").strip().lower()
            matched_indices = []
            for idx, r in enumerate(self.pipe.rows):
                out = r.get("out") or {}
                if q_low:
                    hay = " ".join(str(out.get(t) or "") for t in targets).lower()
                    if q_low not in hay:
                        continue
                if flt == "pending":
                    if not any(_cell_display_status(out.get(t), (r.get("prov") or {}).get(t)) == "pending"
                               for t in targets):
                        continue
                elif flt == "revised":
                    if not any((idx, t) in self.pipe.overrides for t in targets):
                        continue
                elif flt == "drawing":
                    if not any(((r.get("prov") or {}).get(t) or {}).get("method") == "drawing_select"
                               for t in targets):
                        continue
                matched_indices.append(idx)

            offset = max(0, int(offset))
            limit = max(1, min(500, int(limit)))
            page_indices = matched_indices[offset:offset + limit]
            out_rows = []
            for idx in page_indices:
                r = self.pipe.rows[idx]
                out = r.get("out") or {}
                cells = {}
                for t in targets:
                    val = out.get(t)
                    pv = (r.get("prov") or {}).get(t) or {}
                    ov = self.pipe.overrides.get((idx, t))
                    rel = self.pipe.source_rel(pv.get("source"))
                    evs = normalize_evidences(pv, resolve_rel=self.pipe.source_rel)
                    locatable_evs = [e for e in evs if self._is_locatable_evidence(e)]
                    is_direct_loc = rel.lower().endswith(self._LOCATABLE_SOURCE_EXTS) and (pv.get("page") or not rel.lower().endswith(".pdf")) and pv.get("bbox")
                    loc_pv = pv if is_direct_loc else ((ov or {}).get("old_prov") or {})
                    loc_rel = rel if is_direct_loc else self.pipe.source_rel(loc_pv.get("source"))
                    first_ev = locatable_evs[0] if locatable_evs else None
                    eff_loc_rel = loc_rel if loc_rel.lower().endswith(self._LOCATABLE_SOURCE_EXTS) else (first_ev["file"] if first_ev else "")
                    eff_loc_page = loc_pv.get("page") if loc_rel.lower().endswith(self._LOCATABLE_SOURCE_EXTS) else (first_ev["page"] if first_ev else None)
                    eff_loc_bbox = loc_pv.get("bbox") if loc_rel.lower().endswith(self._LOCATABLE_SOURCE_EXTS) else (first_ev["bbox"] if first_ev else None)
                    cells[t] = {
                        "value": val,
                        "status": _cell_display_status(val, pv),
                        "method": pv.get("method", ""),
                        "source": pv.get("source", ""),
                        "rel": rel,
                        "page": pv.get("page"),
                        "bbox": pv.get("bbox"),
                        "locate_rel": eff_loc_rel,
                        "locate_page": eff_loc_page,
                        "locate_bbox": eff_loc_bbox,
                        "evidences": evs,
                        "locate_evidences": locatable_evs,
                        "multi_source_count": len(locatable_evs),
                        "conf": pv.get("conf"),
                        "note": pv.get("note", ""),
                        "revised": bool(ov),
                        "old": ov.get("old") if ov else None,
                        "time": ov.get("time", "") if ov else "",
                    }
                    for ext_k in ("engine", "confidence_tier"):
                        if pv.get(ext_k) not in (None, ""):
                            cells[t][ext_k] = pv[ext_k]
                out_rows.append({"row": idx, "line_no": idx + 1, "cells": cells})

            return {
                "ok": True,
                "offset": offset,
                "limit": limit,
                "total": len(self.pipe.rows),
                "filtered_total": len(matched_indices),
                "targets": targets,
                "rows": out_rows,
                "unmapped": self._unmapped_fields(),
                "summary": self.summary_state()["summary"],
            }

    def _sheet_table_page(self, sheet, offset=0, limit=100, flt="all", q="", show_defaults=False,
                          project_id=None, project_name=None, category=None, unit_wt_anomaly=False):
        with self._lock:
            if sheet not in SHEET_SCHEMAS:
                raise TiziError(f"未知工作表：{sheet}", 404)
            sc = SHEET_SCHEMAS[sheet]
            effective_show_defaults = True
            cols = [c for c in sc["columns"] if effective_show_defaults or not c["is_default"]]
            col_keys = [c["key"] for c in cols]
            is_template_only = bool(sc.get("manual_template_only"))
            header_rows = int(sc.get("header_rows") or 3)
            is_mat_sheet = sheet in ("电气设备材料表", "光缆设备材料表")
            if not self.pipe:
                empty_payload = {
                    "ok": True, "sheet": sheet, "view_mode": sc["view_mode"],
                    "tier": sc.get("tier", "core"),
                    "header_rows": header_rows,
                    "offset": 0, "limit": limit, "total": 0, "filtered_total": 0,
                    "columns": cols, "targets": col_keys, "default_col_start": sc["default_col_start"],
                    "has_defaults": any(c["is_default"] for c in sc["columns"]),
                    "show_defaults": effective_show_defaults, "missing_source": "", "source_files": [],
                    "foundation_lib_count": 0, "template_only": is_template_only, "manual_only": is_template_only,
                    "meta": {}, "projects": [], "project_id": "", "project_name": "",
                    "rows": [], "sheets": [], "summary": self.summary_state()["summary"],
                }
                if is_mat_sheet:
                    empty_payload["category_counts"] = {}
                    empty_payload["unit_wt_anomaly_count"] = 0
                if sheet in PROJECT_LINKED_SHEETS:
                    empty_payload["project_stats"] = {}
                return empty_payload
            projects = self.pipe.store.get_projects_list()
            sd = self.pipe.store.get_sheet(sheet)
            if sheet == "杆塔明细表":
                t_meta = sd.get("meta") or {}
                if projects and not isinstance(t_meta.get("online_monitors_by_project"), dict):
                    self.pipe.store.sync_project_metadata_and_links()
                    sd = self.pipe.store.get_sheet(sheet)
            all_rows = sd.get("rows") or []

            pf_id = str(project_id or "").strip()
            pf_name = str(project_name or "").strip()
            if pf_id.lower() == "all":
                pf_id = ""
            if pf_name.lower() == "all":
                pf_name = ""
            target_pid = pf_id
            target_pname = pf_name
            if target_pid and not target_pname:
                for p in projects:
                    if p.get("project_id") == target_pid:
                        target_pname = str(p.get("project_name") or "").strip()
                        break
            elif target_pname and not target_pid:
                for p in projects:
                    if str(p.get("project_name") or "").strip() == target_pname:
                        target_pid = str(p.get("project_id") or "").strip()
                        break
            filter_active = bool(pf_id or pf_name)

            cat_filter_raw = str(category or "").strip()
            cat_filter = "" if cat_filter_raw.lower() in ("", "all", "全部") else cat_filter_raw
            cat_filter_low = cat_filter.lower()
            wt_anom_only = (
                str(unit_wt_anomaly).strip().lower() in ("1", "true", "yes")
                if isinstance(unit_wt_anomaly, str)
                else bool(unit_wt_anomaly)
            )
            _cat_label_fn = None
            if is_mat_sheet:
                from .extractors import materials as _mat_ext
                _cat_label_fn = getattr(_mat_ext, "get_item_category_label", None)

            def _resolve_mat_cat(row_obj: dict) -> tuple[str, str]:
                raw_k = str(row_obj.get("item_category") or "").strip()
                raw_lbl = str(row_obj.get("item_category_label") or "").strip()
                if not raw_lbl and raw_k and callable(_cat_label_fn):
                    raw_lbl = str(_cat_label_fn(raw_k) or "").strip()
                return raw_k, (raw_lbl or raw_k or "其他")

            def _is_wt_anomaly(row_obj: dict) -> bool:
                uwc = row_obj.get("unit_wt_check")
                return isinstance(uwc, dict) and bool(uwc.get("checked")) and (uwc.get("ok") is False)

            category_counts: dict[str, int] = {}
            unit_wt_anomaly_count = 0

            q_low = (q or "").strip().lower()
            matched = []
            for idx, r in enumerate(all_rows):
                out = r.get("out") or {}
                prov = r.get("prov") or {}
                if filter_active:
                    hit_proj = False
                    if target_pid:
                        if r.get("project_id") == target_pid or target_pid in (r.get("project_ids") or []):
                            hit_proj = True
                    if not hit_proj and target_pname:
                        if (
                            str(out.get("单项工程名称") or "").strip() == target_pname
                            or str(out.get("所属单项工程") or "").strip() == target_pname
                            or target_pname in (r.get("project_names") or [])
                            or (sheet == "结构设备材料表" and str(out.get("所属单项工程") or "").strip() == "全工程汇总")
                        ):
                            hit_proj = True
                    if not hit_proj:
                        continue
                if is_mat_sheet:
                    r_cat_k, r_cat_lbl = _resolve_mat_cat(r)
                    category_counts[r_cat_lbl] = category_counts.get(r_cat_lbl, 0) + 1
                    r_wt_anom = _is_wt_anomaly(r)
                    if r_wt_anom:
                        unit_wt_anomaly_count += 1
                    if cat_filter and cat_filter_low not in (r_cat_k.lower(), r_cat_lbl.lower()):
                        continue
                    if wt_anom_only and not r_wt_anom:
                        continue
                if q_low:
                    hay = " ".join(str(out.get(k) or "") for k in col_keys).lower()
                    if q_low not in hay:
                        continue
                if flt == "pending":
                    if not any(cell_display_status(out.get(k), prov.get(k)) in ("pending", "ai_pending", "conflict") for k in col_keys):
                        continue
                elif flt == "ai_pending":
                    if not any(cell_display_status(out.get(k), prov.get(k)) == "ai_pending" for k in col_keys):
                        continue
                elif flt == "conflict":
                    if not any(cell_display_status(out.get(k), prov.get(k)) == "conflict" for k in col_keys):
                        continue
                elif flt == "revised":
                    if not any((prov.get(k) or {}).get("revisions") for k in col_keys):
                        continue
                elif flt == "drawing":
                    if not any((prov.get(k) or {}).get("method") == "drawing_select" for k in col_keys):
                        continue
                matched.append(idx)

            offset = max(0, int(offset))
            limit = max(1, min(500, int(limit)))
            page_indices = matched[offset:offset + limit]
            out_rows = []
            for idx in page_indices:
                r = all_rows[idx]
                out = r.get("out") or {}
                prov = r.get("prov") or {}
                cells = {k: self._serialize_sheet_cell(out.get(k), prov.get(k)) for k in col_keys}
                row_payload = {
                    "row": idx,
                    "line_no": idx + 1,
                    "row_id": r.get("row_id") or str(idx + 1),
                    "project_id": r.get("project_id") or "",
                    "sub_project_idx": r.get("sub_project_idx"),
                    "cells": cells,
                }
                if r.get("project_ids"):
                    row_payload["project_ids"] = list(r.get("project_ids") or [])
                if sheet == "杆塔明细表":
                    row_payload["crossing_items"] = serialize_crossing_items(r)
                elif sheet == "结构设备材料表":
                    if isinstance(r.get("by_project"), dict):
                        row_payload["by_project"] = copy.deepcopy(r.get("by_project"))
                    if r.get("unassigned_qty") is not None:
                        row_payload["unassigned_qty"] = r.get("unassigned_qty")
                    if r.get("template_row") is not None:
                        row_payload["template_row"] = r.get("template_row")
                elif sheet == "勘测信息一览表":
                    row_payload["tower_id"] = str(r.get("tower_id") or out.get("杆塔号") or "").strip()
                    if r.get("layer_idx") is not None:
                        row_payload["layer_idx"] = r.get("layer_idx")
                elif sheet in ("电气设备材料表", "光缆设备材料表"):
                    if r.get("item_category") is not None:
                        row_payload["item_category"] = str(r.get("item_category") or "")
                    if r.get("item_category_label") is not None:
                        row_payload["item_category_label"] = str(r.get("item_category_label") or "")
                    elif r.get("item_category"):
                        from .extractors import materials as _mat_ext
                        _cat_label_fn = getattr(_mat_ext, "get_item_category_label", None)
                        if callable(_cat_label_fn):
                            row_payload["item_category_label"] = _cat_label_fn(str(r.get("item_category")))
                    if isinstance(r.get("unit_wt_check"), dict):
                        row_payload["unit_wt_check"] = copy.deepcopy(r.get("unit_wt_check"))
                out_rows.append(row_payload)
            fdn_lib_count = len((self.pipe.store.get_sheet("基础库") or {}).get("rows") or [])
            sd_meta_copy = copy.deepcopy(sd.get("meta") or {})
            if sheet == "结构设备材料表":
                sd_meta_copy["unassigned_struct_suggestions"] = compute_unassigned_struct_suggestions(self.pipe.store)
            effective_tpl_only = (
                is_template_only
                and not (str(sd_meta_copy.get("mode") or "") == "auto_extracted" and len(all_rows) > 0)
            )
            sheets_snap = self.pipe.store.sheet_summaries()
            payload = {
                "ok": True,
                "sheet": sheet,
                "view_mode": sc["view_mode"],
                "tier": sc.get("tier", "core"),
                "header_rows": header_rows,
                "offset": offset,
                "limit": limit,
                "total": len(all_rows),
                "filtered_total": len(matched),
                "columns": cols,
                "targets": col_keys,
                "default_col_start": sc["default_col_start"],
                "has_defaults": any(c["is_default"] for c in sc["columns"]),
                "show_defaults": effective_show_defaults,
                "foundation_lib_count": fdn_lib_count,
                "template_only": effective_tpl_only,
                "manual_only": effective_tpl_only,
                "missing_source": sd.get("missing_source") or "",
                "source_files": list(sd.get("source_files") or []),
                "meta": sd_meta_copy,
                "projects": projects,
                "project_id": pf_id,
                "project_name": target_pname,
                "rows": out_rows,
                "sheets": sheets_snap,
                "summary": self.summary_state(sheets_snap=sheets_snap)["summary"],
            }
            if is_mat_sheet:
                payload["category_counts"] = category_counts
                payload["unit_wt_anomaly_count"] = unit_wt_anomaly_count
            p_stats = self.pipe.store.compute_sheet_project_stats(sheet)
            if p_stats is not None:
                payload["project_stats"] = p_stats
            return payload

    def get_cell(self, row: int, column: str, sheet=None):
        if sheet:
            with self._lock:
                if not self.pipe:
                    raise TiziError("尚未解析数据", 400)
                sd = self.pipe.store.get_sheet(sheet)
                rows = sd.get("rows") or []
                if not (0 <= row < len(rows)):
                    raise TiziError("行号超出范围", 404)
                r = rows[row]
                out = r.get("out") or {}
                pv = (r.get("prov") or {}).get(column) or {}
                cell_ser = self._serialize_sheet_cell(out.get(column), pv)
                return {
                    "ok": True,
                    "sheet": sheet,
                    "row": row,
                    "tower": out.get("杆塔号") or out.get("基础型号") or out.get("材料名称") or "",
                    "column": column,
                    "value": cell_ser["value"],
                    "status": cell_ser["status"],
                    "prov": dict(pv, **cell_ser),
                    "revised": cell_ser["revised"],
                    "old": cell_ser["machine_value"],
                }
        with self._lock:
            if not self.pipe or not (0 <= row < len(self.pipe.rows)):
                raise TiziError("行号超出范围", 404)
            if column not in self.pipe.targets:
                raise TiziError(f"字段不存在：{column}", 404)
            r = self.pipe.rows[row]
            out = r.get("out") or {}
            val = out.get(column)
            pv = (r.get("prov") or {}).get(column) or {}
            ov = self.pipe.overrides.get((row, column))
            rel = self.pipe.source_rel(pv.get("source"))
            evs = normalize_evidences(pv, resolve_rel=self.pipe.source_rel)
            locatable_evs = [e for e in evs if self._is_locatable_evidence(e)]
            is_direct_loc = rel.lower().endswith(self._LOCATABLE_SOURCE_EXTS) and (pv.get("page") or not rel.lower().endswith(".pdf")) and pv.get("bbox")
            loc_pv = pv if is_direct_loc else ((ov or {}).get("old_prov") or {})
            loc_rel = rel if is_direct_loc else self.pipe.source_rel(loc_pv.get("source"))
            first_ev = locatable_evs[0] if locatable_evs else None
            eff_loc_rel = loc_rel if loc_rel.lower().endswith(self._LOCATABLE_SOURCE_EXTS) else (first_ev["file"] if first_ev else "")
            eff_loc_page = loc_pv.get("page") if loc_rel.lower().endswith(self._LOCATABLE_SOURCE_EXTS) else (first_ev["page"] if first_ev else None)
            eff_loc_bbox = loc_pv.get("bbox") if loc_rel.lower().endswith(self._LOCATABLE_SOURCE_EXTS) else (first_ev["bbox"] if first_ev else None)
            return {
                "ok": True,
                "row": row,
                "tower": out.get("杆塔号") or out.get("杆号") or "",
                "column": column,
                "value": val,
                "status": _cell_display_status(val, pv),
                "evidences": evs,
                "locate_evidences": locatable_evs,
                "prov": dict(
                    pv,
                    rel=rel,
                    evidences=evs,
                    locate_evidences=locatable_evs,
                    multi_source_count=len(locatable_evs),
                    locate_rel=eff_loc_rel,
                    locate_page=eff_loc_page,
                    locate_bbox=eff_loc_bbox,
                ),
                "revised": bool(ov),
                "old": ov.get("old") if ov else val,
                "time": ov.get("time", "") if ov else "",
            }

    def edit_cell(self, row: int, column: str, value=None, flag=None, sheet=None, action="edit",
                  terrain_type=None, project_id=None, slot_idx=None):
        if sheet:
            with self._lock:
                if self._running:
                    raise TiziError("提资任务正在执行中，请完成后再修改", 409)
                if not self.pipe:
                    raise TiziError("尚未解析数据", 400)
                row_i = int(row) if row is not None else 0
                try:
                    res = self.pipe.store.edit_cell(
                        sheet, row_i, str(column), value=value, flag=flag, action=action,
                        terrain_type=terrain_type, project_id=project_id, slot_idx=slot_idx,
                    )
                except ValueError as exc:
                    raise TiziError(str(exc), 400) from exc
                cell_row_idx = res.pop("_cell_row_idx", None) if isinstance(res, dict) else None
                slot_prov = res.pop("_prov", None) if isinstance(res, dict) else None
                is_meta_col = str(column or "").startswith("__meta__:")
                is_tower_mon_col = (sheet == "杆塔明细表" and str(column or "") in TOWER_MONITOR_COLS)
                sd_rows = (self.pipe.store.get_sheet(sheet) or {}).get("rows") or []
                is_gen_slot = isinstance(res, dict) and res.get("slot_idx") is not None
                eff_row = cell_row_idx if (cell_row_idx is not None or is_gen_slot) else row_i
                valid_row = eff_row is not None and 0 <= int(eff_row) < len(sd_rows)
                derived_raw = self._commit_store_mutation([] if (is_meta_col or is_tower_mon_col or not valid_row) else [(sheet, int(eff_row), str(column), res.get("old"))]) or []
                if is_meta_col:
                    cell_obj = None
                elif is_tower_mon_col:
                    pv_eff = slot_prov if isinstance(slot_prov, dict) else {}
                    cell_ser = self._serialize_sheet_cell(res.get("value"), pv_eff)
                    cell_obj = {
                        "ok": True,
                        "sheet": sheet,
                        "row": int(eff_row) if valid_row else row_i,
                        "slot_idx": res.get("slot_idx", 0),
                        "project_id": res.get("project_id") or "",
                        "tower": "",
                        "column": str(column),
                        "value": cell_ser["value"],
                        "status": cell_ser["status"],
                        "prov": dict(pv_eff, **cell_ser),
                        "revised": cell_ser["revised"],
                        "old": cell_ser["machine_value"],
                    }
                elif valid_row:
                    cell_obj = self.get_cell(int(eff_row), str(column), sheet=sheet)
                elif is_gen_slot:
                    pv_eff = slot_prov if isinstance(slot_prov, dict) else {}
                    cell_ser = self._serialize_sheet_cell(res.get("value"), pv_eff)
                    cell_obj = {
                        "ok": True,
                        "sheet": sheet,
                        "row": row_i,
                        "slot_idx": res["slot_idx"],
                        "tower": "",
                        "column": str(column),
                        "value": cell_ser["value"],
                        "status": cell_ser["status"],
                        "prov": dict(pv_eff, **cell_ser),
                        "revised": cell_ser["revised"],
                        "old": cell_ser["machine_value"],
                    }
                else:
                    cell_obj = None
                derived_cells = []
                for d_item in derived_raw:
                    try:
                        d_cell = self.get_cell(int(d_item["row"]), str(d_item["column"]), sheet=str(d_item["sheet"]))
                        if d_item.get("formula_trace"):
                            d_cell["formula_trace"] = d_item["formula_trace"]
                        if d_item.get("tax_rate") is not None:
                            d_cell["tax_rate"] = d_item["tax_rate"]
                        derived_cells.append(d_cell)
                    except Exception:  # noqa: BLE001
                        derived_cells.append(dict(d_item))
                sheets_snap = self.pipe.store.sheet_summaries()
                out_payload = {
                    "ok": True, **res,
                    "cell": cell_obj,
                    "derived_cells": derived_cells,
                    "sheets": sheets_snap,
                    "projects": self.pipe.store.get_projects_list(),
                    "workbook_checks": self.pipe.workbook_checks,
                    "summary": self.summary_state(sheets_snap=sheets_snap)["summary"],
                    "checks": self.pipe.checks,
                }
                if sheet in ("基本信息", "杆塔明细表"):
                    out_payload["meta"] = copy.deepcopy((self.pipe.store.get_sheet(sheet) or {}).get("meta") or {})
                p_stats = self.pipe.store.compute_sheet_project_stats(sheet)
                if p_stats is not None:
                    out_payload["project_stats"] = p_stats
                if sheet in ("基础库", "基础明细表"):
                    out_payload["foundation_lib_count"] = len((self.pipe.store.get_sheet("基础库") or {}).get("rows") or [])
                return out_payload
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再修改", 409)
            if not self.pipe or not self.pipe.rows:
                raise TiziError("尚未解析数据", 400)
            res = self.pipe.apply_edit(int(row), str(column), value, flag=flag)
            if self.pipe.checks:
                self.pipe.checks = validate.run_checks(self.pipe.rows, self.pipe.rule_cfg)
            self._save()
            self._notify()
            return {"ok": True, **res, "cell": self.get_cell(int(row), str(column)),
                    "summary": self.summary_state()["summary"], "checks": self.pipe.checks}

    def revert_cell(self, row=None, column=None, sheet=None):
        if sheet:
            with self._lock:
                if self._running:
                    raise TiziError("提资任务正在执行中，请完成后再操作", 409)
                if not self.pipe:
                    raise TiziError("尚未解析数据", 400)
                res = self.pipe.store.revert_cell(
                    sheet,
                    int(row) if row is not None else None,
                    str(column) if column is not None else None,
                )
                touched = [(sheet, int(row), str(column), None)] if (row is not None and column is not None) else [(sheet, 0, "", None)]
                self._commit_store_mutation(touched)
                ret_rev = {
                    "ok": True,
                    "reverted": res.get("reverted", 0),
                    "sheets": self.pipe.store.sheet_summaries(),
                    "workbook_checks": self.pipe.workbook_checks,
                    "summary": self.summary_state()["summary"],
                    "checks": self.pipe.checks,
                }
                p_stats = self.pipe.store.compute_sheet_project_stats(sheet)
                if p_stats is not None:
                    ret_rev["project_stats"] = p_stats
                return ret_rev
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再操作", 409)
            if not self.pipe or not self.pipe.rows:
                raise TiziError("尚未解析数据", 400)
            n = self.pipe.revert_edits(
                int(row) if row is not None else None,
                str(column) if column is not None else None,
            )
            if self.pipe.checks:
                self.pipe.checks = validate.run_checks(self.pipe.rows, self.pipe.rule_cfg)
            self._save()
            self._notify()
            return {"ok": True, "reverted": n, "summary": self.summary_state()["summary"],
                    "checks": self.pipe.checks}

    def edit_meta(
        self,
        sheet: str,
        meta_key: str = "",
        meta_value=None,
        action: str = "edit",
        *,
        project_id=None,
        terrain_blocks=None,
        sync_terrain_from_stringing: bool = False,
        terrain_type=None,
        col_key=None,
    ):
        """PM-02：更新并人工确认独立区块元数据（含按单项工程地形块编辑与一键同步架线→运/杆）。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再修改", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            try:
                res = self.pipe.store.update_meta(
                    sheet,
                    meta_key,
                    meta_value,
                    action=action,
                    project_id=project_id,
                    terrain_blocks=terrain_blocks,
                    sync_terrain_from_stringing=bool(sync_terrain_from_stringing),
                    terrain_type=terrain_type,
                    col_key=col_key,
                )
            except ValueError as exc:
                raise TiziError(str(exc), 400) from exc
            self._commit_store_mutation()
            return {
                "ok": True,
                **res,
                "meta": copy.deepcopy((self.pipe.store.get_sheet(sheet) or {}).get("meta") or {}),
                "projects": self.pipe.store.get_projects_list(),
                "sheets": self.pipe.store.sheet_summaries(),
                "workbook_checks": self.pipe.workbook_checks,
                "hitl_review": self._hitl_review_summary(),
                "summary": self.summary_state()["summary"],
            }

    def insert_row(self, sheet: str, after_row=None, initial_out=None, *, mode=None, project_id=None, slot_label=None):
        """PM-08：在指定工作表插入新行（《基本信息》支持 mode='project' | 'segment' 及空槽位直接落格）。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再增行", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            target_idx = (int(after_row) + 1) if after_row is not None else None
            try:
                res = self.pipe.store.insert_row(
                    sheet,
                    row_idx=target_idx,
                    values=initial_out,
                    mode=mode,
                    project_id=project_id,
                    slot_label=slot_label,
                )
            except ValueError as exc:
                raise TiziError(str(exc), 400) from exc
            self._commit_store_mutation([(sheet, int(res.get("row_idx", 0)), "", None)])
            ret_payload = {
                "ok": True,
                **res,
                "row": int(res.get("row_idx", 0)),
                "projects": self.pipe.store.get_projects_list(),
                "sheets": self.pipe.store.sheet_summaries(),
                "workbook_checks": self.pipe.workbook_checks,
                "summary": self.summary_state()["summary"],
            }
            p_stats = self.pipe.store.compute_sheet_project_stats(sheet)
            if p_stats is not None:
                ret_payload["project_stats"] = p_stats
            if sheet in ("基础库", "基础明细表"):
                ret_payload["foundation_lib_count"] = len((self.pipe.store.get_sheet("基础库") or {}).get("rows") or [])
            return ret_payload

    def add_row(self, sheet: str, after_row=None, initial_out=None, *, mode=None, project_id=None, slot_label=None):
        """insert_row 的语义别名，便于路由与调用方统一处理新增单项工程/线路类型。"""
        return self.insert_row(
            sheet=sheet,
            after_row=after_row,
            initial_out=initial_out,
            mode=mode,
            project_id=project_id,
            slot_label=slot_label,
        )

    def delete_row(self, sheet: str, row: int):
        """PM-08：删除指定工作表行。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再删行", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            try:
                res = self.pipe.store.delete_row(sheet, int(row))
            except ValueError as exc:
                raise TiziError(str(exc), 400) from exc
            self._commit_store_mutation([(sheet, 0, "", None)])
            ret_payload = {
                "ok": True,
                **res,
                "projects": self.pipe.store.get_projects_list(),
                "sheets": self.pipe.store.sheet_summaries(),
                "workbook_checks": self.pipe.workbook_checks,
                "summary": self.summary_state()["summary"],
            }
            p_stats = self.pipe.store.compute_sheet_project_stats(sheet)
            if p_stats is not None:
                ret_payload["project_stats"] = p_stats
            if sheet in ("基础库", "基础明细表"):
                ret_payload["foundation_lib_count"] = len((self.pipe.store.get_sheet("基础库") or {}).get("rows") or [])
            return ret_payload

    def manage_crossing(self, row: int, op: str, crossing_idx=None, data=None):
        """同塔多跨越（crossing_items）CRUD：add / edit / delete，双向同步主行 O:S 并重算校验。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再修改跨越", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            try:
                res = self.pipe.store.manage_crossing(
                    int(row),
                    op=str(op or ""),
                    crossing_idx=crossing_idx,
                    data=data if isinstance(data, dict) else None,
                )
            except ValueError as exc:
                raise TiziError(str(exc), 400) from exc
            self._commit_store_mutation([("杆塔明细表", int(row), "交叉跨越.障碍物种类", None)])
            return {
                "ok": True,
                **res,
                "project_stats": self.pipe.store.compute_tower_project_stats(),
                "sheets": self.pipe.store.sheet_summaries(),
                "workbook_checks": self.pipe.workbook_checks,
                "summary": self.summary_state()["summary"],
                "checks": self.pipe.checks,
            }

    def seed_foundation_lib_models(self):
        """P1#5：从《基础明细表》扫描已引用基础型号，一键去重带入《基础库》骨架行并单次重算落盘。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再操作", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            try:
                res = self.pipe.store.seed_foundation_lib_models()
            except ValueError as exc:
                raise TiziError(str(exc), 400) from exc
            if res.get("changed"):
                self._commit_store_mutation([("基础库", 0, "基础型号", None)])
            return {
                "ok": True,
                "added": int(res.get("added") or 0),
                "total": int(res.get("total") or 0),
                "models": list(res.get("models") or []),
                "model_refs": list(res.get("model_refs") or []),
                "foundation_lib_count": int(res.get("total") or 0),
                "sheets": self.pipe.store.sheet_summaries(),
                "workbook_checks": self.pipe.workbook_checks,
                "summary": self.summary_state()["summary"],
            }

    def recalc_survey_land_area(self, *, project_id=None):
        """POST /api/tizi/survey/recalc-land：触发云南 2021 永久/临时占地 DAG 重算 + 落盘 + 刷新校验。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再操作", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            t0 = time.perf_counter()
            res = {"ok": True, "updated_rows": 0, "updated_towers": 0}
            try:
                from .relation import survey_relations as _sr
                if hasattr(_sr, "recalc_survey_land_area"):
                    import inspect as _insp
                    sig = _insp.signature(_sr.recalc_survey_land_area).parameters
                    kw = {"project_id": project_id} if ("project_id" in sig and project_id) else {}
                    out_r = _sr.recalc_survey_land_area(self.pipe.store, **kw)
                    if isinstance(out_r, dict):
                        res = out_r
            except Exception as exc:  # noqa: BLE001
                raise TiziError(f"重算勘测占地面积失败：{exc}", 500) from exc
            elapsed_ms = round(float(res.get("elapsed_ms") or ((time.perf_counter() - t0) * 1000.0)), 2)
            self.pipe.store.sync_project_metadata_and_links()
            self.pipe.workbook_checks = self.pipe.recompute_workbook_checks()
            save_store_to_workspace(self.pipe.store, self.workspace)
            self._save()
            self._notify()
            upd = int(res.get("updated_rows") or 0)
            return {
                "ok": True,
                "updated_rows": upd,
                "updated_towers": int(res.get("updated_towers") or 0),
                "elapsed_ms": elapsed_ms,
                "checks": list(self.pipe.workbook_checks or []),
                "workbook_checks": list(self.pipe.workbook_checks or []),
                "sheets": self.pipe.store.sheet_summaries(),
                "summary": self.summary_state()["summary"],
                "message": f"已完成勘测永久/临时占地重算：更新 {upd} 行（耗时 {elapsed_ms:.1f} ms）",
            }

    def sync_survey_forest_v(self, *, project_id=None, overwrite: bool = False):
        """POST /api/tizi/survey/sync-forest-v：人工显式触发，将同塔 J/N 林木临时占地合计同步至 V 临时占地林地面积。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再操作", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            updated_rows = 0
            used_rel = False
            try:
                from .relation import survey_relations as _sr
                if hasattr(_sr, "sync_forest_temp_to_v"):
                    import inspect as _insp
                    sig = _insp.signature(_sr.sync_forest_temp_to_v).parameters
                    kw = {}
                    if "project_id" in sig and project_id:
                        kw["project_id"] = project_id
                    if "overwrite" in sig:
                        kw["overwrite"] = bool(overwrite)
                    r_sync = _sr.sync_forest_temp_to_v(self.pipe.store, **kw)
                    if isinstance(r_sync, dict):
                        updated_rows = int(r_sync.get("updated_rows") or 0)
                        used_rel = True
            except Exception:  # noqa: BLE001
                used_rel = False

            if not used_rel:
                surv_rows = (self.pipe.store.get_sheet("勘测信息一览表") or {}).get("rows") or []
                groups: dict[str, list[dict]] = {}
                for r in surv_rows:
                    if project_id and str(r.get("project_id") or "").strip() != str(project_id).strip():
                        continue
                    tid = str((r.get("out") or {}).get("杆塔号") or r.get("tower_id") or "").strip()
                    if tid:
                        groups.setdefault(tid, []).append(r)
                for tid, grp in groups.items():
                    f_sum = 0.0
                    for r in grp:
                        ro = r.get("out") or {}
                        for ak, tk in (
                            ("挂果类林木.占地面积（亩）", "挂果类林木.占地类型"),
                            ("非挂果类林木.占地面积（亩）", "非挂果类林木.占地类型"),
                        ):
                            av = ro.get(ak)
                            if (
                                str(ro.get(tk) or "").strip() == "临时"
                                and isinstance(av, (int, float))
                                and not isinstance(av, bool)
                                and float(av) > 0
                            ):
                                f_sum += float(av)
                    if f_sum <= 0:
                        continue
                    head = grp[0]
                    ho = head.setdefault("out", {})
                    hp = head.setdefault("prov", {})
                    cur_v = ho.get("临时占地林地面积")
                    if cur_v not in (None, "") and not overwrite:
                        continue
                    if is_human_protected(hp.get("临时占地林地面积")) and not overwrite:
                        continue
                    val_r = round(f_sum, 4)
                    ho["临时占地林地面积"] = val_r
                    hp["临时占地林地面积"] = make_prov(
                        "manual", conf=1.0, status="confirmed", machine_value=val_r,
                        formula_trace=f"∑(J/N林木临时占地) = {val_r} 亩",
                        note="人工显式同步林木临时占地至 V 列（云南2021森林植被恢复费）",
                    )
                    updated_rows += 1

            if updated_rows > 0:
                self.pipe.workbook_checks = self.pipe.recompute_workbook_checks()
                save_store_to_workspace(self.pipe.store, self.workspace)
                self._save()
                self._notify()
            sheets_snap = self.pipe.store.sheet_summaries()
            return {
                "ok": True,
                "updated_rows": updated_rows,
                "short_circuited": updated_rows == 0,
                "checks": list(self.pipe.workbook_checks or []),
                "workbook_checks": list(self.pipe.workbook_checks or []),
                "sheets": sheets_snap,
                "summary": self.summary_state(sheets_snap=sheets_snap)["summary"],
                "message": (
                    f"已同步 {updated_rows} 基林木临时占地面积至 V 列"
                    if updated_rows
                    else "无新增可同步的林木临时占地记录（已有值或无林木临时占地）"
                ),
            }

    def parse_foundation_lib_details(self, *, models=None, project_id=None):
        """POST /api/tizi/foundation-lib/parse-details：按需触发基础施工图详图解析写入《基础库》。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再操作", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            gw = None
            try:
                cand_gw = self.model_gateway(project_names=[self.project_name] if self.project_name else ())
                if cand_gw is not None and getattr(cand_gw, "configured", False):
                    gw = cand_gw
            except Exception:  # noqa: BLE001
                gw = None
            res = self.pipe.parse_foundation_details_on_demand(
                models=models,
                project_id=project_id,
                vlm_gateway=gw,
            )
            if res.get("added_rows") or res.get("updated_rows"):
                self._invalidate_signoff()
            save_store_to_workspace(self.pipe.store, self.workspace)
            self._save()
            self._notify()
            total_r = int(res.get("total_rows") or 0)
            return {
                "ok": bool(res.get("ok", True)),
                "added_rows": int(res.get("added_rows") or 0),
                "updated_rows": int(res.get("updated_rows") or 0),
                "total_rows": total_r,
                "foundation_lib_count": total_r,
                "detail_parse": res.get("detail_parse", {}),
                "message": str(res.get("message") or ""),
                "checks": list(self.pipe.workbook_checks or []),
                "workbook_checks": list(self.pipe.workbook_checks or []),
                "sheets": self.pipe.store.sheet_summaries(),
                "summary": self.summary_state()["summary"],
            }

    def apply_unassigned_struct_split(self, *, template_rows=None):
        """POST /api/tizi/struct-material/apply-split：按建议权重一键拆分未分配结构材料至各单项工程并落盘。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再操作", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            res = self.pipe.apply_unassigned_struct_split(template_rows=template_rows)
            upd = int(res.get("updated_rows") or 0)
            if upd > 0:
                save_store_to_workspace(self.pipe.store, self.workspace)
                self._save()
                self._notify()
            sheets_snap = self.pipe.store.sheet_summaries()
            return {
                "ok": bool(res.get("ok", True)),
                "updated_rows": upd,
                "short_circuited": upd == 0,
                "split_items": list(res.get("split_items") or []),
                "skipped_protected": list(res.get("skipped_protected") or []),
                "unassigned_struct_suggestions": compute_unassigned_struct_suggestions(self.pipe.store),
                "message": str(res.get("message") or ""),
                "checks": list(self.pipe.workbook_checks or []),
                "workbook_checks": list(self.pipe.workbook_checks or []),
                "sheets": sheets_snap,
                "summary": self.summary_state(sheets_snap=sheets_snap)["summary"],
            }

    def batch_paste(
        self,
        sheet: str,
        start_row: int,
        start_col: str,
        matrix: list,
        *,
        project_id=None,
        columns=None,
    ):
        """P1#5：批量粘贴矩阵（自动补行 + 跳过冲突/只读列 + 单次联动重算落盘）。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再粘贴", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            try:
                res = self.pipe.store.batch_paste(
                    sheet,
                    int(start_row or 0),
                    str(start_col or ""),
                    matrix if isinstance(matrix, list) else [],
                    project_id=project_id,
                    columns=columns if isinstance(columns, list) else None,
                )
            except ValueError as exc:
                raise TiziError(str(exc), 400) from exc
            if res.get("changed"):
                self._commit_store_mutation([(sheet, max(0, int(start_row or 0)), str(start_col or ""), None)])
            out_payload = {
                "ok": True,
                "sheet": sheet,
                "updated": int(res.get("updated") or 0),
                "added_rows": int(res.get("added_rows") or 0),
                "skipped": int(res.get("skipped") or 0),
                "rows_affected": int(res.get("rows_affected") or 0),
                "cols_affected": int(res.get("cols_affected") or 0),
                "sheets": self.pipe.store.sheet_summaries(),
                "projects": self.pipe.store.get_projects_list(),
                "workbook_checks": self.pipe.workbook_checks,
                "summary": self.summary_state()["summary"],
            }
            p_stats = self.pipe.store.compute_sheet_project_stats(sheet)
            if p_stats is not None:
                out_payload["project_stats"] = p_stats
            if sheet in ("基础库", "基础明细表"):
                out_payload["foundation_lib_count"] = len((self.pipe.store.get_sheet("基础库") or {}).get("rows") or [])
            return out_payload

    def batch_confirm_column(self, sheet: str, column: str, *, project_id=None):
        """P1#6：按列批量签认非冲突待核项（支持 __meta__:* 独立区块自动路由，严格跳过冲突与显式裁决格）。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再签认", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            col_s = str(column or "").strip()
            is_meta_col = col_s.startswith("__meta__:")
            try:
                res = self.pipe.store.batch_confirm_column(
                    sheet,
                    col_s,
                    project_id=project_id,
                )
            except ValueError as exc:
                raise TiziError(str(exc), 400) from exc
            if res.get("changed"):
                self._commit_store_mutation([] if is_meta_col else [(sheet, 0, col_s, None)])
            sheets_snap = self.pipe.store.sheet_summaries()
            out_payload = {
                "ok": True,
                "sheet": sheet,
                "column": col_s,
                "confirmed": int(res.get("confirmed") or 0),
                "skipped_conflict": int(res.get("skipped_conflict") or 0),
                "sheets": sheets_snap,
                "projects": self.pipe.store.get_projects_list(),
                "workbook_checks": self.pipe.workbook_checks,
                "summary": self.summary_state(sheets_snap=sheets_snap)["summary"],
            }
            if is_meta_col:
                out_payload["meta"] = copy.deepcopy((self.pipe.store.get_sheet(sheet) or {}).get("meta") or {})
                out_payload["hitl_review"] = self._hitl_review_summary()
            p_stats = self.pipe.store.compute_sheet_project_stats(sheet)
            if p_stats is not None:
                out_payload["project_stats"] = p_stats
            return out_payload

    def batch_confirm_col(self, sheet: str, column: str, *, project_id=None):
        """batch_confirm_column 的语义别名。"""
        return self.batch_confirm_column(sheet=sheet, column=column, project_id=project_id)

    # ------------------------------------------------------------------
    # 字段配对
    def get_mapping(self):
        with self._lock:
            if not self.pipe or not self.pipe.rows:
                return {"ok": True, "cfg_mode": "manual", "layout_id": "",
                        "columns": [], "fields": [], "stale": [],
                        "summary": {"total": 0, "auto": 0, "manual": 0, "confirmed": 0,
                                    "derived": 0, "rule": 0, "excluded": 0, "unmapped": 0,
                                    "needs_review": 0}}
            return self.pipe.mapping_state()

    def apply_mapping(self, action, target="", key="", label=""):
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再改配对", 409)
            if not self.pipe:
                raise TiziError("尚未打开提资作业", 400)
            ok, msg, view = self.pipe.apply_mapping(action, target=target, key=key, label=label)
            if not ok:
                raise TiziError(msg, 400)
            self._save()
            self._notify()
            return {"ok": True, "message": msg, "mapping": view,
                    "summary": self.summary_state()["summary"], "checks": self.pipe.checks}

    # ------------------------------------------------------------------
    # 图纸列表、探测、渲染、框选文字层、框选落格
    def list_drawings(self):
        with self._lock:
            if not self.folder or not Path(self.folder).is_dir():
                return {"ok": True, "files": []}
            prof = self.pipe.profile if self.pipe else None
            if prof and prof.get("files"):
                files = []
                for f in prof["files"]:
                    rel = str(f.get("rel") or "").replace("\\", "/")
                    p = Path(self.folder) / rel
                    files.append({
                        "rel": rel,
                        "name": f.get("name") or Path(rel).name,
                        "size": p.stat().st_size if p.is_file() else 0,
                        "kind": f.get("kind") or "",
                        "pages": f.get("pages") or 0,
                    })
                return {"ok": True, "files": files}

            seen = {}
            out = []
            root = Path(self.folder).resolve()
            for dp, dns, fns in os.walk(root):
                dns[:] = [d for d in dns if not d.startswith(".")]
                for fn in sorted(fns):
                    if not fn.lower().endswith(".pdf"):
                        continue
                    fp = Path(dp) / fn
                    rel = fp.relative_to(root).as_posix()
                    sz = fp.stat().st_size
                    key = (fn.lower(), sz)
                    if key in seen and len(rel) >= len(seen[key]["rel"]):
                        continue
                    rec = {"rel": rel, "name": fn, "size": sz, "kind": "", "pages": 0}
                    if key in seen:
                        out.remove(seen[key])
                    seen[key] = rec
                    out.append(rec)
            return {"ok": True, "files": out}

    def probe_drawing(self, rel_path: str):
        target = self.safe_drawing_path(rel_path)
        info = drawing.probe(str(target))
        info["rel"] = rel_path.replace("\\", "/")
        info["ok"] = True
        return info

    def render_drawing_page(self, rel_path: str, page=0, dpi=170, highlight=None, clip=None, *, source_bytes=None):
        target = self.safe_drawing_path(rel_path)
        try:
            data, size = drawing.render_page(
                str(target), page=int(page), dpi=int(dpi), clip=clip, highlight=highlight, source_bytes=source_bytes,
            )
        except IndexError as exc:
            raise TiziError(str(exc), 400) from exc
        return data, size

    def read_drawing_region(self, rel_path: str, page: int, bbox):
        target = self.safe_drawing_path(rel_path)
        try:
            reg = drawing.region_words(str(target), int(page), bbox)
        except IndexError as exc:
            raise TiziError(str(exc), 400) from exc
        raw_text = (reg.get("text") or "").strip()
        first_line = raw_text.splitlines()[0].strip() if raw_text else ""
        looks_value = bool(first_line) and first_line[0].isascii() \
                      and first_line[0].isalnum() and len(first_line) <= 24
        return {
            "ok": True,
            "readable": bool(reg["has_text"]),
            "has_text": bool(reg["has_text"]),
            "looks_value": looks_value,
            "suggested_value": first_line if looks_value else "",
            "text": reg["text"],
            "lines": reg["lines"],
            "bbox": reg["bbox"],
            "reason": reg["reason"],
            "page": int(page),
        }

    def ocr_drawing_region(self, rel_path: str, page: int, bbox):
        """对框选区域执行本机离线 OCR（候选值强制由人工确认，严禁自动落格）。"""
        from . import ocr_local
        target = self.safe_drawing_path(rel_path)
        try:
            res = ocr_local.ocr_pdf_region(str(target), int(page), bbox)
        except (IndexError, ValueError) as exc:
            raise TiziError(str(exc), 400) from exc
        return {"ok": True, "status": "pending", **res}

    def apply_drawing_value(self, row: int, column: str, value, rel_path: str, page: int, bbox, text="", sheet=None):
        self.safe_drawing_path(rel_path)
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise TiziError("bbox 必须为 4 个数值 [x0, y0, x1, y1]", 400)
        if sheet:
            with self._lock:
                if self._running:
                    raise TiziError("提资任务正在执行中，请完成后再写入", 409)
                if not self.pipe:
                    raise TiziError("尚未解析数据", 400)
                ev = {
                    "path": rel_path.replace("\\", "/"),
                    "page": int(page),
                    "bbox": [float(v) for v in bbox],
                    "text": str(text or ""),
                }
                res = self.pipe.store.edit_cell(sheet, int(row), str(column), value=value, evidence=ev)
                self._commit_store_mutation([(sheet, int(row), str(column), res.get("old"))])
                return {
                    "ok": True, **res,
                    "cell": self.get_cell(int(row), str(column), sheet=sheet),
                    "sheets": self.pipe.store.sheet_summaries(),
                    "workbook_checks": self.pipe.workbook_checks,
                    "summary": self.summary_state()["summary"],
                    "checks": self.pipe.checks,
                }
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再写入", 409)
            if not self.pipe or not self.pipe.rows:
                raise TiziError("尚未解析数据", 400)
            ev = {
                "path": rel_path.replace("\\", "/"),
                "page": int(page),
                "bbox": [float(v) for v in bbox],
                "text": str(text or ""),
            }
            res = self.pipe.apply_edit(int(row), str(column), value, evidence=ev)
            if self.pipe.checks:
                self.pipe.checks = validate.run_checks(self.pipe.rows, self.pipe.rule_cfg)
            self._save()
            self._notify()
            return {"ok": True, **res, "cell": self.get_cell(int(row), str(column)),
                    "summary": self.summary_state()["summary"], "checks": self.pipe.checks}

    # ------------------------------------------------------------------
    # 价格库只读联动匹配（绝不写回平台价格库）
    def match_prices(self, sheet_name: str, prices_snapshot: list):
        from . import price_match
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再匹配参考单价", 409)
            if not self.pipe:
                raise TiziError("尚未解析数据", 400)
            try:
                res = price_match.match_sheet_prices(self.pipe.store, sheet_name, prices_snapshot)
            except ValueError as exc:
                raise TiziError(str(exc), 400) from exc
            save_store_to_workspace(self.pipe.store, self.workspace)
            self._save()
            self._notify()
            return {
                "ok": True,
                **res,
                "sheets": self.pipe.store.sheet_summaries(),
            }

    # ------------------------------------------------------------------
    # 双版本导出
    def export_files(
        self,
        mode="draft",
        *,
        approve: bool = False,
        split_by_project: bool = True,
        include_aux_sheets: bool = True,
        signoff_note: str = "",
    ):
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再导出", 409)
            has_validated = bool(
                self.pipe
                and (
                    self.pipe.checks
                    or self.pipe.workbook_checks
                    or getattr(self.pipe, "_validated", False)
                )
            )
            if not self.pipe or not has_validated:
                raise TiziError("请先完成扫描解析与双源校验，再导出", 400)
            clean_note = str(
                signoff_note or self.signoff_note or getattr(self.pipe.store, "signoff_note", "") or ""
            ).strip()
            if clean_note:
                self.signoff_note = clean_note
                self.pipe.store.signoff_note = clean_note
                save_store_to_workspace(self.pipe.store, self.workspace)
            bundle = {}
            if mode == "draft":
                result = tizi_excel_export(
                    workspace=self.workspace,
                    store=self.pipe.store,
                    checks=self.pipe.workbook_checks or [],
                    draft=True,
                    include_aux_sheets=include_aux_sheets,
                    signoff_note=clean_note,
                )
                if not result.ok:
                    raise TiziError(result.summary, 409)
                bundle = result.data or {}
            elif mode in ("formal", "standard", "audit"):
                if approve:
                    result = tizi_excel_export(
                        workspace=self.workspace,
                        store=self.pipe.store,
                        checks=self.pipe.workbook_checks or [],
                        approved=True,
                        split_by_project=split_by_project,
                        include_aux_sheets=include_aux_sheets,
                        signoff_note=clean_note,
                    )
                    if not result.ok:
                        raise TiziError(result.summary, 409)
                    if self.status == "paused_hitl":
                        self.status = "ready"
                    bundle = result.data or {"names": list(FORMAL_FILES)}
                elif not all(self._published_path(name) for name in FORMAL_FILES):
                    gate = evaluate_export_gate(
                        self.pipe.store,
                        checks=self.pipe.workbook_checks,
                        include_aux_sheets=include_aux_sheets,
                        signoff_note=clean_note,
                    )
                    raise TiziError(gate.message if not gate.allowed else "请先审核确认并签发当前修订工作簿", 409)
                else:
                    pub = self.workspace.read_json("11_exports/formal.json", default=None) or {}
                    pub_names = [f for f in (pub.get("files") or FORMAL_FILES) if self._published_path(f)]
                    bundle = {"names": pub_names or list(FORMAL_FILES)}
            elif mode == "legacy":
                gate = evaluate_export_gate(
                    self.pipe.store,
                    checks=self.pipe.workbook_checks,
                    include_aux_sheets=include_aux_sheets,
                    signoff_note=clean_note,
                )
                if not gate.allowed:
                    raise TiziError(gate.message, 409)
                bundle = self.pipe.export_bundle()
            else:
                raise TiziError("未知导出类型", 400)
            self._record_exports(bundle.get("names") or [])
            unassigned_sugs = compute_unassigned_struct_suggestions(self.pipe.store) if (split_by_project or mode in ("formal", "standard", "audit")) else []
            if unassigned_sugs:
                self.pipe.store.get_sheet("结构设备材料表").setdefault("meta", {})["unassigned_struct_suggestions"] = unassigned_sugs
                save_store_to_workspace(self.pipe.store, self.workspace)
            self._save()
            self._notify()
            return {
                "ok": True,
                "exports": self._current_exports(),
                "signoff_note": self.signoff_note,
                "n_revisions": bundle.get("n_revisions", 0),
                "warnings": bundle.get("warnings", []),
                "unassigned_struct_suggestions": unassigned_sugs,
                "split_meta": {"unassigned_struct_suggestions": unassigned_sugs},
                "summary": self.summary_state()["summary"],
            }

    # ------------------------------------------------------------------
    # Graph Harness 运行时集成（N1~N9 状态机 + SQLite Checkpoint + HITL 中断/恢复）
    def model_gateway(self, *, project_names=()):
        try:
            settings = self.vision_config_fn() if callable(self.vision_config_fn) else None
        except Exception:  # noqa: BLE001
            settings = {}
        return VlmGateway.from_settings(settings, project_names=project_names)

    def _build_graph_runner(self, gateway=None):
        if self.pipe is None:
            self._ensure_defaults(force=False)
            self.pipe = self._new_pipeline()
        if gateway is None:
            gateway = self.model_gateway(project_names=[self.project_name])
        return TiziGraphRunner(
            workspace_dir=self.job_dir,
            folder=self.folder,
            session_id=self.workspace.session_id,
            pipeline=self.pipe,
            store=self.pipe.store,
            gateway=gateway,
            cache_dir=str(self.job_dir.parent / "cache"),
            out_dir=str(self.out_dir),
            emit_cb=lambda kind, payload: self._push_stream_event(kind, payload),
        )

    def run_harness_graph(
        self,
        *,
        max_revisits: int = 2,
        max_vlm_crops: int = 24,
        max_vlm_schema_crops: int = 4,
        hitl_required: bool = True,
        gateway=None,
        async_run: bool = False,
        on_complete=None,
    ):
        """通过 LangGraph StateGraph 执行全流程（支持冲突视觉重访与 N7 HITL 持久化挂起）。"""
        with self._lock:
            if not self.folder or not Path(self.folder).is_dir():
                raise TiziError("请先绑定有效的施工图目录", 400)
            if self._running:
                raise TiziError("提资任务正在执行中，请勿重复启动", 409)
            self._ensure_defaults(force=False)
            if self.pipe is None:
                self.pipe = self._new_pipeline()
            prev_status = self.status
            self._running = True
            self.status = "running"
            self.error = ""
            self.signoff_note = ""
            self.exports = []
            self._run_id = f"graph-{int(time.time() * 1000)}"
            self._run_started_at = time.time()
            self._run_finished_at = 0.0
            self._run_elapsed_ms = 0
            self._run_frozen = False
            self._steps_plan = self._build_stream_plan(list(EXTRACT_STEPS))
            with self._event_cond:
                self.stream_events = []
            self._push_stream_event("run_start", {
                "steps_plan": list(self._steps_plan),
                "is_full": True,
                "harness": "langgraph",
            })

        def _exec():
            err_msg = ""
            snap = {}
            runner = None
            try:
                runner = self._build_graph_runner(gateway=gateway)
                snap = runner.start(
                    run_id=self._run_id,
                    max_revisits=max_revisits,
                    max_vlm_crops=max_vlm_crops,
                    max_vlm_schema_crops=max_vlm_schema_crops,
                    hitl_required=hitl_required,
                )
                with self._lock:
                    if snap.get("status") == "paused_hitl":
                        self.status = "paused_hitl"
                    else:
                        self.status = "ready"
                    if snap.get("export_files"):
                        self._record_exports(snap["export_files"])
                    self.steps_done = list(EXTRACT_STEPS) + (["export"] if snap.get("export_files") else [])
                    save_store_to_workspace(self.pipe.store, self.workspace)
            except Exception as exc:  # noqa: BLE001
                err_msg = str(exc)
                with self._lock:
                    self.status = "error"
                    self.error = err_msg
            finally:
                if runner is not None:
                    runner.close()
                with self._lock:
                    self._running = False
                    frozen_ms = self._freeze_run_elapsed()
                    summary = self.summary_state()
                if err_msg:
                    self._push_stream_event("run_error", {"error": err_msg, "elapsed_ms": frozen_ms})
                else:
                    self._push_stream_event("run_done", {
                        "elapsed_ms": frozen_ms,
                        "harness_status": snap.get("status", self.status),
                        "interrupt": snap.get("interrupt"),
                        "workbook_summary": summary.get("workbook_summary") or {},
                    })
                with self._lock:
                    self._save()
                self._notify()
                if on_complete:
                    try:
                        on_complete(summary, err_msg)
                    except Exception as exc:  # noqa: BLE001
                        _LOG.warning("TiziJob harness on_complete failed: %s", exc)
            return snap

        if async_run:
            t = threading.Thread(target=_exec, daemon=True)
            t.start()
            return {"ok": True, "started": True, "run_id": self._run_id, "state": self.summary_state()}
        snap = _exec()
        return {"ok": self.status != "error", "started": False, "graph": snap, "state": self.summary_state(), "error": self.error}

    def _apply_direct_hitl_decisions(self, decisions: list, *, signoff_note: str = "") -> None:
        """在图已脱离 paused_hitl（例如二次签发或编辑后重签）时直接将审核决策落库并重算校验。"""
        from .nodes.n8_post_hitl import _META_COL_ALIASES
        from .schemas.hitl import HumanDecision

        if not self.pipe or not self.pipe.store:
            return
        store = self.pipe.store
        for idx, raw_d in enumerate(decisions or []):
            if not isinstance(raw_d, dict):
                continue
            action = str(raw_d.get("action") or "confirm")
            if action == "approve_export":
                continue
            sheet_name = str(raw_d.get("sheet") or "")
            col_key = str(raw_d.get("col_key") or "")
            raw_row = raw_d.get("row_idx")
            if raw_row is None or col_key in _META_COL_ALIASES or col_key.startswith("__meta__:"):
                raw_mk = col_key.split(":", 1)[1] if col_key.startswith("__meta__:") else col_key
                meta_key = _META_COL_ALIASES.get(raw_mk, raw_mk)
                if sheet_name and meta_key:
                    store.update_meta(
                        sheet_name,
                        meta_key,
                        raw_d.get("new_val"),
                        action="confirm" if action == "confirm" else "edit",
                    )
                    dec_meta = HumanDecision(
                        decision_id=str(raw_d.get("decision_id") or f"dec-meta-{int(time.time() * 1000)}-{idx}"),
                        operator=str(raw_d.get("operator") or "engineer"),
                        ts=str(raw_d.get("ts") or datetime.now().isoformat(timespec="seconds")),
                        sheet=sheet_name,
                        row_idx=0,
                        col_key=col_key,
                        action=action if action in ("confirm", "edit", "revert") else "confirm",
                        old_val=raw_d.get("old_val"),
                        new_val=raw_d.get("new_val"),
                        note=str(raw_d.get("note") or f"独立区块 {meta_key} 人工确认"),
                        promote_to_memory=False,
                    )
                    self.workspace.append_jsonl("07_hitl/human_decisions.jsonl", dec_meta.model_dump())
                continue

            dec = HumanDecision(
                decision_id=str(raw_d.get("decision_id") or f"dec-{int(time.time() * 1000)}-{idx}"),
                operator=str(raw_d.get("operator") or "engineer"),
                ts=str(raw_d.get("ts") or datetime.now().isoformat(timespec="seconds")),
                sheet=sheet_name,
                row_idx=int(raw_row),
                col_key=col_key,
                action=action,
                old_val=raw_d.get("old_val"),
                new_val=raw_d.get("new_val"),
                note=str(raw_d.get("note") or ""),
                promote_to_memory=bool(raw_d.get("promote_to_memory", False)),
            )
            store.edit_cell(
                dec.sheet,
                dec.row_idx,
                dec.col_key,
                value=dec.new_val,
                flag="pending" if dec.action == "flag_pending" else None,
                action=dec.action if dec.action in ("confirm", "revert") else "edit",
            )
            self.workspace.append_jsonl("07_hitl/human_decisions.jsonl", dec.model_dump())
            if hasattr(self.pipe, "on_sheet_cell_edited"):
                self.pipe.on_sheet_cell_edited(dec.sheet, dec.row_idx, dec.col_key)
        self.pipe.recompute_workbook_checks()
        save_store_to_workspace(store, self.workspace)

    def resume_hitl(
        self,
        *,
        decisions=None,
        approve_export: bool = True,
        promote_memory: bool = False,
        allow_draft_skip: bool = False,
        split_by_project: bool = True,
        include_aux_sheets: bool = True,
        signoff_note: str = "",
        gateway=None,
    ):
        """从 N7 SQLite 检查点恢复执行（支持 server.py 跨重启无缝接续 N8 -> N9，以及已导出编辑后的二次签发）。"""
        from .api.chat_driver import format_signoff_milestone
        from .schemas.hitl import HumanDecision

        clean_note = str(signoff_note or "").strip()
        if allow_draft_skip:
            result = self.export_files(
                mode="draft",
                include_aux_sheets=include_aux_sheets,
                signoff_note=clean_note,
            )
            return {
                **result,
                "draft": True,
                "graph": {"status": self.status},
                "signoff_note": self.signoff_note,
                "chat_milestone": format_signoff_milestone(draft=True),
                "state": self.summary_state(),
            }
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请稍后恢复", 409)
            runner = self._build_graph_runner(gateway=gateway)
            self._running = True

        no_interrupt_snap = None
        try:
            snap_before = runner.snapshot_summary()
            if snap_before.get("interrupt") is None:
                no_interrupt_snap = snap_before
            else:
                snap = runner.resume(
                    decisions=decisions or [],
                    approve_export=approve_export,
                    promote_memory=promote_memory,
                    allow_draft_skip=allow_draft_skip,
                    split_by_project=split_by_project,
                    include_aux_sheets=include_aux_sheets,
                    signoff_note=clean_note,
                )
                with self._lock:
                    self.status = snap.get("status") or "ready"
                    eff_note = clean_note or str(snap.get("signoff_note") or "").strip()
                    if self.status != "paused_hitl" and eff_note:
                        self.signoff_note = eff_note
                        if self.pipe and self.pipe.store:
                            self.pipe.store.signoff_note = eff_note
                            save_store_to_workspace(self.pipe.store, self.workspace)
                    if snap.get("export_files"):
                        self._record_exports(snap["export_files"])
                        if "export" not in self.steps_done:
                            self.steps_done.append("export")
                    self._save()
                    self._notify()
                exports_now = self._current_exports()
                if snap.get("status") == "paused_hitl":
                    gate = (self.get_review_queue().get("export_gate") or {})
                    milestone = f"暂未签发：{gate.get('message') or '仍存在未处理项'}，请先在下方交付卡或右表核对处理。"
                else:
                    milestone = format_signoff_milestone(
                        exports=exports_now,
                        signoff_note=self.signoff_note,
                        draft=False,
                        promote_memory=promote_memory,
                    )
                return {
                    "ok": True,
                    "graph": snap,
                    "exports": exports_now,
                    "signoff_note": self.signoff_note,
                    "chat_milestone": milestone,
                    "state": self.summary_state(),
                }
        finally:
            with self._lock:
                self._running = False
            runner.close()

        # 图已脱离 N7 中断（如导出后又修改单元格触发重签）：直接应用 decisions、校验门禁并签发正式导出
        with self._lock:
            self._apply_direct_hitl_decisions(decisions or [], signoff_note=clean_note)
            all_decisions = self.workspace.read_jsonl("07_hitl/human_decisions.jsonl")
            gate = evaluate_export_gate(
                self.pipe.store,
                human_decisions=all_decisions,
                checks=self.pipe.workbook_checks if self.pipe else [],
                include_aux_sheets=include_aux_sheets,
                signoff_note=clean_note,
            ) if (self.pipe and self.pipe.store) else None

            if not approve_export:
                self._save()
                self._notify()
                return {
                    "ok": True,
                    "graph": {**(no_interrupt_snap or {}), "status": self.status},
                    "exports": self._current_exports(),
                    "signoff_note": self.signoff_note,
                    "chat_milestone": "",
                    "state": self.summary_state(),
                }

            if gate is not None and not gate.allowed:
                self.status = "paused_hitl"
                self._save()
                self._notify()
                return {
                    "ok": True,
                    "graph": {**(no_interrupt_snap or {}), "status": "paused_hitl"},
                    "exports": self._current_exports(),
                    "signoff_note": self.signoff_note,
                    "chat_milestone": f"暂未签发：{gate.message or '仍存在未处理项'}，请先在下方交付卡或右表核对处理。",
                    "state": self.summary_state(),
                }

            if clean_note:
                dec_signoff = HumanDecision(
                    decision_id=f"dec-signoff-{int(time.time() * 1000)}",
                    operator="engineer",
                    ts=datetime.now().isoformat(timespec="seconds"),
                    sheet="工作簿",
                    row_idx=0,
                    col_key="__signoff__",
                    action="approve_export",
                    note=clean_note,
                    promote_to_memory=False,
                )
                self.workspace.append_jsonl("07_hitl/human_decisions.jsonl", dec_signoff.model_dump())

        exp_res = self.export_files(
            mode="formal",
            approve=True,
            split_by_project=split_by_project,
            include_aux_sheets=include_aux_sheets,
            signoff_note=clean_note,
        )
        with self._lock:
            self.status = "ready"
            if "export" not in self.steps_done:
                self.steps_done.append("export")
            self._save()
            self._notify()
        exports_now = exp_res.get("exports") or self._current_exports()
        exp_names = [x.get("name", "") for x in exports_now if x.get("name")]
        return {
            "ok": True,
            "graph": {
                **(no_interrupt_snap or {}),
                "status": "ready",
                "export_files": exp_names,
                "signoff_note": self.signoff_note,
            },
            "exports": exports_now,
            "signoff_note": self.signoff_note,
            "chat_milestone": format_signoff_milestone(
                exports=exports_now,
                signoff_note=self.signoff_note,
                draft=False,
                promote_memory=promote_memory,
            ),
            "state": self.summary_state(),
        }

    def _semantic_map_payload(self):
        """读取 N1-L 工程全貌语义地图（02_semantic/project_semantic_map.json）及 Tier 1/2 语义抽取摘要。"""
        sm = self.workspace.read_json("02_semantic/project_semantic_map.json", default=None)
        if not isinstance(sm, dict) or not (sm.get("project_summary") or sm.get("doc_roles")):
            return None
        tier_stats = {}
        bi = self.workspace.read_json("02_semantic/basic_info_llm.json", default=None)
        if isinstance(bi, dict):
            tier_stats["basic_info"] = {
                "segments": len(bi.get("segments") or []),
                "ungrounded": int(bi.get("ungrounded_fields") or 0),
            }
        mat = self.workspace.read_json("02_semantic/material_classify_llm.json", default=None)
        if isinstance(mat, dict):
            tier_stats["materials"] = {
                "classified": int(mat.get("classified_count") or 0),
                "total": int(mat.get("input_count") or 0),
            }
        soil = self.workspace.read_json("02_semantic/survey_soil_llm.json", default=None)
        if isinstance(soil, dict):
            tier_stats["survey_soil"] = {
                "mapped": int(soil.get("mapped_count") or 0),
                "total": int(soil.get("input_count") or 0),
            }
        cr = self.workspace.read_json("02_semantic/crossing_llm.json", default=None)
        if isinstance(cr, dict):
            cr_items = cr.get("crossings") or []
            tier_stats["crossings"] = {
                "count": len(cr_items),
                "grounded": sum(1 for x in cr_items if isinstance(x, dict) and x.get("grounded")),
            }
        out = dict(sm)
        out["tier_stats"] = tier_stats
        return out

    def _latest_diagnosis_payload(self):
        """读取最新一轮 N4-D 大模型专家归因诊断（06_constraints/diagnosis_round_*.json）。"""
        cdir = self.workspace.root / "06_constraints"
        if not cdir.is_dir():
            return None
        candidates = []
        for fp in cdir.glob("diagnosis_round_*.json"):
            stem = fp.stem
            try:
                ridx = int(stem.rsplit("_", 1)[-1])
            except ValueError:
                ridx = -1
            candidates.append((ridx, fp))
        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0], reverse=True)
        for ridx, fp in candidates:
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict) and (data.get("overall_summary") or data.get("diagnoses")):
                data.setdefault("round_index", max(0, ridx))
                return data
        return None

    def _pending_proposal_payload(self):
        """读取当前待确认的 AI 对话修改/规则重提取提案（07_hitl/pending_proposal.json）。"""
        p = self.workspace.read_json("07_hitl/pending_proposal.json", default=None)
        if isinstance(p, dict) and p.get("status") == "pending":
            return p
        return None

    def _batch_history_summary(self):
        """返回最近 6 条 AI 对话批修改记录（供前端一键撤销与状态展示，不含完整条目快照）。"""
        if not self.pipe or not self.pipe.store:
            return []
        hist = getattr(self.pipe.store, "batch_history", None) or []
        out = []
        for rec in reversed(hist[-6:]):
            out.append({
                "batch_id": rec.get("batch_id") or "",
                "time": rec.get("time") or "",
                "method": rec.get("method") or "ai_chat_rule",
                "rule_summary": rec.get("rule_summary") or "",
                "applied_count": int(rec.get("applied_count") or 0),
                "sheets": list(rec.get("sheets") or []),
                "reverted": bool(rec.get("reverted")),
            })
        return out

    def plan_chat_table_edit(self, user_text: str, *, ui_context=None, gateway=None):
        """根据自然语言指令规划并试算 AI 对话修改/按规则重提取提案（绝不直接写库）。"""
        from .tools.chat_table_edit import plan_and_build_proposal

        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再通过对话修改数据", 409)
            if not self.pipe or not self.pipe.store:
                raise TiziError("尚未解析提资数据，请先发送「开始提资」", 400)
            gw = gateway if gateway is not None else self.model_gateway(project_names=[self.project_name])
            res = plan_and_build_proposal(
                store=self.pipe.store,
                user_text=user_text,
                ui_context=ui_context,
                folder=self.folder,
                aux_sources=getattr(self.pipe, "aux_sources", None) or {},
                semantic_map=self._semantic_map_payload(),
                gateway=gw,
                workspace=self.workspace,
                cache_dir=str(self.job_dir.parent / "cache"),
                pipeline=self.pipe,
            )
            return res

    @staticmethod
    def _compute_chk_delta(before_checks: list, after_checks: list) -> list[dict]:
        def _fmt_metric(c: dict) -> str:
            expect = c.get("expect")
            rate = c.get("rate")
            diff = c.get("diff")
            if expect not in (None, 0) and rate is not None:
                pct = float(rate) * 100.0
                sign = "-" if (diff is not None and float(diff) < -1e-9 and pct > 0) else (
                    "+" if (diff is not None and float(diff) > 1e-9 and pct > 0) else ""
                )
                return f"{sign}{pct:.2f}".rstrip("0").rstrip(".") + "%"
            if c.get("ok"):
                return "通过"
            if c.get("kind") == "incomplete" and c.get("coverage") is not None:
                return f"覆盖{round(float(c['coverage']) * 100)}%"
            if diff is not None:
                return f"{diff:+g}{c.get('unit') or ''}"
            return "待核"

        before_map = {str(c.get("code") or c.get("name")): c for c in (before_checks or []) if isinstance(c, dict)}
        deltas: list[dict] = []
        for ac in (after_checks or []):
            if not isinstance(ac, dict):
                continue
            code = str(ac.get("code") or ac.get("name"))
            bc = before_map.get(code)
            if not bc:
                continue
            b_ok, a_ok = bool(bc.get("ok")), bool(ac.get("ok"))
            b_diff, a_diff = float(bc.get("diff") or 0), float(ac.get("diff") or 0)
            b_rate, a_rate = float(bc.get("rate") or 0), float(ac.get("rate") or 0)
            if b_ok != a_ok or abs(b_diff - a_diff) > 1e-4 or abs(b_rate - a_rate) > 1e-5:
                deltas.append({
                    "code": code,
                    "name": ac.get("name") or "",
                    "before": _fmt_metric(bc),
                    "after": _fmt_metric(ac),
                    "improved": (not b_ok and a_ok) or (abs(a_diff) < abs(b_diff)),
                    "regressed": (b_ok and not a_ok) or (not a_ok and abs(a_diff) > abs(b_diff)),
                })
        return deltas

    @contextmanager
    def _batch_transaction(self):
        """调用方持有作业锁。派生计算或保存失败时，恢复同一个 Store 及校验结果。"""
        store = self.pipe.store
        before = copy.deepcopy(store.__dict__)
        checks = copy.deepcopy(self.pipe.workbook_checks)
        note = self.signoff_note
        opts_path = "07_hitl/export_options.json"
        opts = self.workspace.read_json(opts_path, default={}) or {}
        try:
            yield
        except Exception as exc:
            dirty = store.revision != before["revision"]
            store.__dict__.clear()
            store.__dict__.update(before)
            self.pipe.workbook_checks = checks
            self.signoff_note = note
            if dirty:
                save_store_to_workspace(store, self.workspace)
                if "signoff_note" in opts:
                    self.workspace.write_json(opts_path, opts)
            if isinstance(exc, ValueError):
                raise TiziError(str(exc), 409) from exc
            raise

    def _finish_batch(self, entries, *, undo=False):
        for ent in entries:
            self.pipe.on_sheet_cell_edited(
                ent["sheet"], ent["row_idx"], ent["col_key"],
                old_val=ent["new_val" if undo else "old_val"],
            )
        self.pipe.recompute_workbook_checks()
        if not undo:
            # 重算可能补充线路段和工程 ID。撤销对照提交后的业务键。
            for ent in entries:
                ent["row_identity"] = self.pipe.store.batch_identity(ent["sheet"], ent["row_idx"])
        self._invalidate_signoff()
        save_store_to_workspace(self.pipe.store, self.workspace)
        self._save()

    def apply_pending_proposal(self, *, proposal_id: str = "", item_ids=None, promote_rule: bool = False):
        """原子应用用户确认勾选的 AI 提案条目，可选沉淀为企业级可复用提取规则。"""
        from .api.chat_driver import format_proposal_apply_milestone
        from .harness.memory import EnterpriseMemory

        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再确认写入", 409)
            if not self.pipe or not self.pipe.store:
                raise TiziError("尚未解析数据", 400)
            prop = self.workspace.read_json("07_hitl/pending_proposal.json", default=None)
            if not isinstance(prop, dict) or prop.get("status") != "pending":
                raise TiziError("当前没有待确认的 AI 修改提案", 404)
            if proposal_id and prop.get("proposal_id") != proposal_id:
                raise TiziError("提案已过期或标识不匹配，请重新发起指令", 409)

            if prop.get("store_revision") != self.pipe.store.revision:
                raise TiziError("提案生成后工作簿已变更，请重新生成提案", 409)
            all_items = list(prop.get("items") or [])
            if item_ids is not None:
                allow = {str(x) for x in item_ids}
                chosen = [it for it in all_items if str(it.get("item_id")) in allow]
            else:
                chosen = [it for it in all_items if it.get("selected", True)]

            if not chosen:
                raise TiziError("未勾选任何可写入条目", 400)
            if item_ids is not None and {it["item_id"] for it in chosen} != set(item_ids):
                raise TiziError("部分勾选项已过期，请重新生成提案", 409)
            if any(it.get("guardrail_ok") is False for it in chosen):
                raise TiziError("所选条目未通过引文锚定或物理值域护栏，已阻断写入", 400)

            before_checks = copy.deepcopy(list(self.pipe.workbook_checks or []))
            batch_id = f"ai_{int(time.time() * 1000)}"
            method = str(prop.get("method") or "ai_chat_rule")
            rule_summary = str(prop.get("rule_summary") or "")
            with self._batch_transaction():
                res = self.pipe.store.apply_batch_edits(
                    chosen, batch_id=batch_id, method=method, rule_summary=rule_summary,
                )
                self._finish_batch(self.pipe.store.batch_history[-1]["entries"])
            chk_delta = self._compute_chk_delta(before_checks, list(self.pipe.workbook_checks or []))

            promoted = False
            if promote_rule:
                mem = EnterpriseMemory(self.workspace.root.parent / "enterprise_memory")
                promoted = mem.promote_extraction_rule(
                    sheet=str(prop.get("sheet") or ""),
                    columns=list(prop.get("columns") or []),
                    op=str(prop.get("op") or ""),
                    rule_summary=rule_summary,
                    plan=prop.get("plan") or {},
                    human_confirmed=True,
                )

            applied_cnt = int(res.get("applied") or 0)
            chat_milestone = format_proposal_apply_milestone(
                applied_cnt,
                rule_summary=rule_summary,
                chk_delta=chk_delta,
                promoted=promoted,
            )

            prop["status"] = "applied"
            prop["batch_id"] = batch_id
            prop["applied_count"] = applied_cnt
            prop["promoted_rule"] = promoted
            prop["chk_delta"] = chk_delta
            self.workspace.write_json("07_hitl/pending_proposal.json", prop)
            self._save()
            self._notify()
            return {
                "ok": True,
                "batch_id": batch_id,
                "applied": applied_cnt,
                "sheets_touched": res.get("sheets_touched") or [],
                "rule_summary": rule_summary,
                "promoted": promoted,
                "chk_delta": chk_delta,
                "chat_milestone": chat_milestone,
                "sheets": self.pipe.store.sheet_summaries(),
                "workbook_checks": self.pipe.workbook_checks,
                "state": self.summary_state(),
            }

    def discard_pending_proposal(self, *, proposal_id: str = ""):
        """放弃当前待确认的 AI 提案。"""
        with self._lock:
            prop = self.workspace.read_json("07_hitl/pending_proposal.json", default=None)
            if isinstance(prop, dict) and (not proposal_id or prop.get("proposal_id") == proposal_id):
                prop["status"] = "discarded"
                self.workspace.write_json("07_hitl/pending_proposal.json", prop)
            self._notify()
            return {"ok": True, "discarded": True}

    def revert_ai_batch(self, *, batch_id: str = ""):
        """一键整批无损回滚指定（或最近一次）AI 对话批修改。"""
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请完成后再撤销", 409)
            if not self.pipe or not self.pipe.store:
                raise TiziError("尚未解析数据", 400)
            with self._batch_transaction():
                res = self.pipe.store.revert_batch(batch_id=batch_id)
                if not res.get("changed"):
                    raise TiziError("当前没有可撤销的 AI 批量修改批次", 404)
                batch = next(b for b in self.pipe.store.batch_history if b["batch_id"] == res["batch_id"])
                self._finish_batch(batch["entries"], undo=True)
            self._notify()
            return {
                "ok": True,
                **res,
                "sheets": self.pipe.store.sheet_summaries(),
                "workbook_checks": self.pipe.workbook_checks,
                "state": self.summary_state(),
            }

    def _current_review(self, decisions):
        from .nodes.n7_hitl_gate import review_items
        opts = self.workspace.read_json("07_hitl/export_options.json", default={}) or {}
        inc_aux = bool(opts.get("include_aux_sheets", True))
        gate = evaluate_export_gate(self.pipe.store, human_decisions=decisions,
                                    checks=self.pipe.workbook_checks, include_aux_sheets=inc_aux,
                                    signoff_note=self.signoff_note)
        items = review_items(self.pipe.store, gate, include_aux_sheets=inc_aux)
        return gate.model_dump(), [it for it in items if it["priority"] == "P2"], inc_aux

    def _hitl_review_summary(self):
        saved = self.workspace.read_json("07_hitl/review_queue.json", default=None) or {}
        decisions = self.workspace.read_jsonl("07_hitl/human_decisions.jsonl")
        gate = None
        live_items = []
        if self.pipe and self.pipe.store:
            gate, p2, inc_aux = self._current_review(decisions)
            # 实时基于当前 store 门禁重建 P0/P1 条目，并附带 conflict_candidates 供中间栏审核卡片一键裁决
            for raw_it in list(gate.get("p0_blocking") or []) + list(gate.get("p1_unconfirmed") or []):
                it = dict(raw_it)
                sd = self.pipe.store.get_sheet(it.get("sheet") or "") or {}
                r_idx = it.get("row_idx")
                col_key = it.get("col_key") or ""
                if r_idx is not None and 0 <= int(r_idx) < len(sd.get("rows") or []):
                    pv = ((sd["rows"][int(r_idx)].get("prov") or {}).get(col_key)) or {}
                    cands = pv.get("conflict_candidates")
                    if isinstance(cands, list) and cands:
                        it["conflict_candidates"] = [
                            dict(c) if isinstance(c, dict) else {"label": str(c), "value": c}
                            for c in cands
                            if c is not None
                        ]
                    if not it.get("evidence_uri") and pv.get("rel"):
                        it["evidence_file"] = pv.get("rel")
                        it["evidence_page"] = pv.get("page")
                live_items.append(it)
            items = live_items
        else:
            items = [it for it in (saved.get("items") or []) if it.get("priority") in ("P0", "P1")]
        return {
            "p0_count": len((gate or {}).get("p0_blocking") or []) if gate else int(saved.get("p0_count") or 0),
            "p1_count": len((gate or {}).get("p1_unconfirmed") or []) if gate else int(saved.get("p1_count") or 0),
            "p2_count": len(p2) if gate else int(saved.get("p2_count") or 0),
            "include_aux_sheets": inc_aux if gate else None,
            "export_gate": gate,
            "items": items,
        }

    def safe_artifact_bytes(self, rel_uri: str) -> tuple[bytes, str]:
        try:
            target = self.workspace.resolve_safe(rel_uri)
        except Exception as exc:
            raise TiziError(f"非法工件路径：{exc}", 403) from exc
        if not target.is_file():
            raise TiziError("工件文件不存在", 404)
        suf = target.suffix.lower()
        if suf == ".xlsx":
            raise TiziError("请通过当前作业的成果下载入口读取提资工作簿", 403)
        ctype = "image/png" if suf == ".png" else ("application/json; charset=utf-8" if suf == ".json" else "application/octet-stream")
        return target.read_bytes(), ctype

    def get_review_queue(self):
        """读取 07_hitl/review_queue.json 与实时导出门禁状态。"""
        with self._lock:
            saved = self.workspace.read_json("07_hitl/review_queue.json", default=None)
            decisions = self.workspace.read_jsonl("07_hitl/human_decisions.jsonl")
            gate = None
            if self.pipe and self.pipe.store:
                gate, p2, inc_aux = self._current_review(decisions)
                saved = {
                    **(saved or {}),
                    "include_aux_sheets": inc_aux,
                    "items": gate["p0_blocking"] + gate["p1_unconfirmed"] + p2,
                    "p0_count": len(gate["p0_blocking"]),
                    "p1_count": len(gate["p1_unconfirmed"]),
                    "p2_count": len(p2),
                }
            return {
                "ok": True,
                "status": self.status,
                "review_queue": saved or {"items": [], "p0_count": 0, "p1_count": 0, "p2_count": 0},
                "decisions_count": len(decisions),
                "export_gate": gate,
            }

    def list_checkpoints(self, limit: int = 20):
        runner = self._build_graph_runner()
        try:
            return {"ok": True, "checkpoints": runner.list_checkpoints(limit=limit)}
        finally:
            runner.close()

    def replay_checkpoint(self, checkpoint_id: str, gateway=None):
        if not checkpoint_id:
            raise TiziError("checkpoint_id 不能为空", 400)
        runner = self._build_graph_runner(gateway=gateway)
        try:
            snap = runner.replay_from_checkpoint(checkpoint_id)
            with self._lock:
                self.status = snap.get("status") or "ready"
                self._save()
                self._notify()
            return {"ok": True, "graph": snap, "state": self.summary_state()}
        finally:
            runner.close()

    # ------------------------------------------------------------------
    # Phase 3：新工程冷启动向导与设计院版式资产模板
    def _enterprise_memory(self) -> EnterpriseMemory:
        return EnterpriseMemory(self.workspace.root.parent / "enterprise_memory")

    @staticmethod
    def _guess_doc_role_fast(name: str, rel: str = "") -> str:
        """零重解析耗时，仅凭文件名/路径特征快速初判施工图文档角色（供冷启动向导即时预览）。"""
        nm = str(name or "")
        low = nm.lower()
        if "杆塔明细表" in nm and ("电气" in nm or "塔位" in nm):
            return "elec_tower"
        if ("配置明细表" in nm and "说明" in nm):
            return "struct_note"
        if "杆塔配置明细表" in nm or ("杆塔明细表" in nm and "电气" not in nm):
            return "struct"
        if "杆塔型式一览图" in nm or "杆塔一览图" in nm:
            return "tower_overview"
        if "停电" in nm and "转供" in nm:
            return "outage"
        if "钢管杆结构图" in nm:
            return "steel_poles"
        if "电阻率" in nm:
            return "rho"
        if "接地" in nm or "防雷" in nm:
            return "grounding"
        if "敏感因素" in nm or "交叉跨越" in nm:
            return "crossing"
        if "设备材料清册" in nm or "材料清册" in nm or "材料汇总" in nm:
            return "materials"
        if ("勘察" in nm or "岩土" in nm or "地质" in nm) and "电阻率" not in nm:
            return "survey"
        if ("跟开表" in nm or "根开表" in nm) and "明细表" not in nm:
            return "root_tables"
        if ("基础" in nm or "础结构图" in nm) and ("结构图" in nm or "详图" in nm or "图" in nm) and "明细表" not in nm:
            return "fdn_details"
        if "说明书" in nm or "总说明" in nm or "pilot_text" in low:
            return "manual"
        if low.endswith((".xlsx", ".xlsm", ".xls")) and ("杆塔" in nm or "明细" in nm):
            return "struct"
        return "unassigned"

    @staticmethod
    def _derive_role_pattern(name: str, role: str) -> str:
        """从人工确认的文件名提炼可跨工程复用的设计院文件角色匹配关键词。"""
        stem = Path(str(name or "")).stem
        # 去掉常见纯数字图号前缀与括号版本号，保留核心业务词
        cleaned = re.sub(r"^[A-Za-z0-9_\-.]+[\s\-_]+", "", stem).strip()
        cleaned = re.sub(r"[（(][^()（）]{0,20}[)）]", "", cleaned).strip()
        return (cleaned or stem)[:60]

    def _scan_onboarding_documents(self, overrides: dict[str, str] | None = None) -> list[dict]:
        """快速扫描当前工程目录的 PDF/Excel/Word 文档并合并已有发现结果与用户角色覆盖。"""
        if not self.folder or not os.path.isdir(self.folder):
            return []
        norm_ov = {
            str(k or "").replace("\\", "/").strip(): str(v or "").strip()
            for k, v in (overrides or {}).items()
            if str(k or "").strip() and str(v or "").strip()
        }

        # 若管线已完成 discover，优先以真实 aux_sources + profile.primary 作为 auto_role 真相
        auto_role_map: dict[str, str] = {}
        pages_map: dict[str, int] = {}
        if self.pipe:
            prof = self.pipe.profile if isinstance(self.pipe.profile, dict) else {}
            prim_rel = str(prof.get("primary") or "").replace("\\", "/")
            if prim_rel:
                auto_role_map[prim_rel] = "struct"
            for f in (prof.get("files") or []):
                if isinstance(f, dict) and f.get("rel"):
                    r_k = str(f["rel"]).replace("\\", "/")
                    if f.get("pages"):
                        pages_map[r_k] = int(f["pages"])
            aux = self.pipe.aux_sources if isinstance(self.pipe.aux_sources, dict) else {}
            for rk, val in aux.items():
                if rk in ("native_sources", "foundation"):
                    continue
                if isinstance(val, dict) and val.get("rel"):
                    auto_role_map.setdefault(str(val["rel"]).replace("\\", "/"), rk)
                elif isinstance(val, list):
                    for it in val:
                        if isinstance(it, dict) and it.get("rel"):
                            auto_role_map.setdefault(str(it["rel"]).replace("\\", "/"), rk)

        docs: list[dict] = []
        ext_list = [
            ".pdf", ".xlsx", ".xlsm", ".xls", ".docx",
            ".png", ".jpg", ".jpeg", ".tif", ".tiff",
        ]
        try:
            from .aux_rules import load_aux_rules

            _rules = load_aux_rules() or {}
            _integ = _rules.get("integrations") if isinstance(_rules.get("integrations"), dict) else {}
        except Exception:  # noqa: BLE001
            _integ = {}
        _cad_cfg = _integ.get("cad") if isinstance(_integ.get("cad"), dict) else {}
        _cad_dxf_on = bool(_integ.get("enable_cad_dxf", True)) and bool(_cad_cfg.get("enabled", True))
        _cad_dwg_on = _cad_dxf_on and bool(_cad_cfg.get("allow_dwg_via_local_oda", True))
        if _cad_dxf_on:
            ext_list.append(".dxf")
        if _cad_dwg_on:
            ext_list.append(".dwg")
        supported_ext = tuple(ext_list)
        for dp, dns, fns in os.walk(self.folder):
            dns[:] = [d for d in dns if not d.startswith(".")]
            for fn in sorted(fns):
                if fn.startswith("~$") or "提资单" in fn:
                    continue
                low = fn.lower()
                if not low.endswith(supported_ext):
                    continue
                full_p = os.path.join(dp, fn)
                rel = os.path.relpath(full_p, self.folder).replace("\\", "/")
                try:
                    size_kb = round(os.path.getsize(full_p) / 1024.0, 1)
                except OSError:
                    size_kb = 0.0
                stage_label, stage_rank = discover._detect_design_stage(rel)
                auto_role = auto_role_map.get(rel) or self._guess_doc_role_fast(fn, rel)
                eff_role = norm_ov.get(rel, auto_role)
                if eff_role not in _ONBOARDING_VALID_ROLES:
                    eff_role = auto_role
                fmt = Path(fn).suffix.lstrip(".").lower()
                if fmt in ("xlsx", "xlsm", "xls", "docx"):
                    carrier_tag = "N0_NATIVE"
                elif fmt == "dxf":
                    carrier_tag = "N1_CAD_DXF"
                elif fmt == "dwg":
                    carrier_tag = "N1_CAD_DWG"
                elif fmt in ("png", "jpg", "jpeg", "tif", "tiff"):
                    carrier_tag = "T0_IMAGE"
                else:
                    carrier_tag = "PDF"
                docs.append({
                    "rel": rel,
                    "name": fn,
                    "format": fmt,
                    "carrier": carrier_tag,
                    "size_kb": size_kb,
                    "pages": pages_map.get(rel, 0),
                    "stage": stage_label,
                    "stage_rank": stage_rank,
                    "role": eff_role,
                    "auto_role": auto_role,
                    "effective_role": eff_role,
                    "overridden": rel in norm_ov and norm_ov[rel] != auto_role,
                })
        # 按设计阶段高优先、已绑定核心角色优先、路径排序
        role_order = {opt["role"]: idx for idx, opt in enumerate(ONBOARDING_ROLE_OPTIONS)}
        docs.sort(key=lambda d: (
            1 if d["effective_role"] in ("unassigned", "ignore") else 0,
            role_order.get(d["effective_role"], 99),
            -int(d.get("stage_rank") or 0),
            d["rel"],
        ))
        return docs

    def _detect_onboarding_projects(self, saved_cfg: dict) -> tuple[list[dict], str]:
        """自动侦测独立子工程清单与默认省份（零硬编码：优先取基本信息提取结果或已确认配置）。"""
        saved_projects = {
            str(p.get("id") or p.get("name") or ""): p
            for p in (saved_cfg.get("projects") or [])
            if isinstance(p, dict)
        }
        detected_prov = ""
        projects: list[dict] = []

        # 1) 若已解析出《基本信息》，按标准多子工程切分键聚合
        basic_rows = []
        if self.pipe and self.pipe.store:
            basic_rows = (self.pipe.store.get_sheet("基本信息") or {}).get("rows") or []
        if basic_rows:
            proj_names = {
                str(r.get("sub_project") or (r.get("out") or {}).get("单项工程名称") or "").strip()
                for r in basic_rows
                if str(r.get("sub_project") or (r.get("out") or {}).get("单项工程名称") or "").strip()
            }
            uniform_proj = len(proj_names) <= 1
            grouped: dict[str, list[dict]] = {}
            for idx, r in enumerate(basic_rows):
                gkey = _infer_project_group_key(r, idx, uniform_proj)
                grouped.setdefault(gkey, []).append(r)
            for idx, (gkey, grp) in enumerate(grouped.items(), 1):
                first_out = (grp[0].get("out") or {}) if grp else {}
                kv = str(first_out.get("电压等级") or "").strip()
                prov = str(first_out.get("省份和地区") or "")
                if prov.strip() and not detected_prov:
                    detected_prov = prov
                km = round(sum(
                    float((x.get("out") or {}).get("线路亘长（km）"))
                    for x in grp
                    if isinstance((x.get("out") or {}).get("线路亘长（km）"), (int, float))
                ), 3)
                pid = f"P{idx}"
                prev = saved_projects.get(pid) or saved_projects.get(gkey) or {}
                seg_names = [
                    str((x.get("out") or {}).get("线路段名称") or "").strip()
                    for x in grp
                    if str((x.get("out") or {}).get("线路段名称") or "").strip()
                ]
                is_sel = bool(prev.get("selected", prev.get("included", True)))
                projects.append({
                    "id": pid,
                    "name": gkey,
                    "voltage": kv,
                    "voltage_kv": kv,
                    "length_km": km if km > 0 else None,
                    "segments": seg_names,
                    "segment_count": len(grp),
                    "province": prov,
                    "selected": is_sel,
                    "included": is_sel,
                })
        elif self.folder and os.path.isdir(self.folder):
            # 2) 冷启动前：探测工程目录下是否存在明显子工程子目录或以目录名作为单工程默认项
            sub_dirs = [
                d for d in sorted(os.listdir(self.folder))
                if not d.startswith(".") and os.path.isdir(os.path.join(self.folder, d))
                and any(k in d for k in ("线路", "工程", "kV", "KV", "kv", "改接", "迁改", "新建", "双回", "单回"))
            ]
            if len(sub_dirs) >= 2:
                for idx, dn in enumerate(sub_dirs, 1):
                    pid = f"P{idx}"
                    prev = saved_projects.get(pid) or saved_projects.get(dn) or {}
                    is_sel = bool(prev.get("selected", prev.get("included", True)))
                    projects.append({
                        "id": pid,
                        "name": dn,
                        "voltage": "",
                        "voltage_kv": "",
                        "length_km": None,
                        "segments": [],
                        "segment_count": 0,
                        "province": "",
                        "selected": is_sel,
                        "included": is_sel,
                    })
            else:
                name = self.project_name or Path(self.folder).name or "当前线路工程"
                prev = saved_projects.get("P1") or saved_projects.get(name) or {}
                is_sel = bool(prev.get("selected", prev.get("included", True)))
                projects.append({
                    "id": "P1",
                    "name": name,
                    "voltage": "",
                    "voltage_kv": "",
                    "length_km": None,
                    "segments": [],
                    "segment_count": 0,
                    "province": "",
                    "selected": is_sel,
                    "included": is_sel,
                })

        # 尝试从工程目录名中温和提示省份（不强行覆盖用户未确认值，仅作 default_province 建议）
        if not detected_prov and self.project_name:
            hint_map = [
                ("广州", "广东(广州) "),
                ("深圳", "广东(深圳) "),
                ("粤港澳", "广东(粤港澳大湾区城市) "),
                ("大湾区", "广东(粤港澳大湾区城市) "),
                ("广东", "广东(其他地区) "),
                ("广西", "广西 "),
                ("云南", "云南 "),
                ("贵州", "贵州 "),
                ("海南", "海南"),
            ]
            for kw, canon in hint_map:
                if kw in self.project_name:
                    detected_prov = canon
                    break

        return projects, detected_prov

    def get_onboarding_state(self) -> dict:
        """GET /api/tizi/onboarding：返回冷启动三步向导所需的子工程、文档角色与设计院版式模板资产。"""
        with self._lock:
            saved_cfg = self.workspace.read_json(_ONBOARDING_CFG_PATH, default=None)
            if not isinstance(saved_cfg, dict):
                saved_cfg = {}
            overrides = saved_cfg.get("doc_role_overrides") if isinstance(saved_cfg.get("doc_role_overrides"), dict) else {}
            docs = self._scan_onboarding_documents(overrides=overrides)
            projects, detected_prov = self._detect_onboarding_projects(saved_cfg)
            selected_prov = str(saved_cfg.get("province") or "")
            default_prov = selected_prov or detected_prov

            bound_roles = {
                _ONBOARDING_ROLE_ALIASES.get(d["effective_role"], d["effective_role"])
                for d in docs
                if d.get("effective_role") not in ("unassigned", "ignore", "other")
            }
            missing_key_roles = [r for r in _ONBOARDING_KEY_ROLES if r not in bound_roles]
            raw_templates = self._enterprise_memory().list_institute_templates()
            templates = []
            for t in raw_templates:
                t_out = dict(t)
                t_out.setdefault("id", t.get("template_id") or "")
                t_out.setdefault("role_rules_count", len(t.get("doc_role_rules") or []))
                t_out.setdefault("header_mappings_count", len((t.get("column_mapping") or {}).get("columns") or t.get("column_mapping") or {}))
                templates.append(t_out)
            confirmed = bool(saved_cfg.get("confirmed"))
            has_folder = bool(self.folder and os.path.isdir(self.folder))

            return {
                "ok": True,
                "has_folder": has_folder,
                "folder": Path(self.folder).name if has_folder else "",
                "folder_name": Path(self.folder).name if has_folder else "",
                "project_name": self.project_name,
                "needs_onboarding": has_folder and not confirmed,
                "confirmed": confirmed,
                "provinces": list(ONBOARDING_PROVINCES),
                "role_options": list(ONBOARDING_ROLE_OPTIONS),
                "province": selected_prov,
                "default_province": default_prov,
                "selected_province": selected_prov,
                "projects": projects,
                "files": docs,
                "documents": docs,
                "doc_role_overrides": dict(overrides),
                "active_template_id": str(saved_cfg.get("applied_template_id") or ""),
                "role_coverage": {
                    "bound_count": sum(1 for d in docs if d.get("effective_role") not in ("unassigned", "ignore", "other")),
                    "total_docs": len(docs),
                    "missing_key_roles": missing_key_roles,
                },
                "templates": templates,
                "saved_config": saved_cfg,
            }

    get_onboarding = get_onboarding_state
    onboarding_summary = get_onboarding_state

    def apply_onboarding(self, body: dict) -> dict:
        """POST /api/tizi/onboarding/apply：保存向导确认配置，并支持应用/沉淀/删除设计院版式模板。"""
        if not isinstance(body, dict):
            raise TiziError("请求体格式错误", 400)
        with self._lock:
            if self._running:
                raise TiziError("提资任务正在执行中，请稍后再修改冷启动向导配置", 409)

            mem = self._enterprise_memory()
            deleted_tpl_id = ""
            del_id = str(body.get("delete_template_id") or "").strip()
            if del_id:
                if not mem.delete_institute_template(del_id):
                    raise TiziError(f"设计院模板不存在：{del_id}", 404)
                deleted_tpl_id = del_id
                # 仅删除模板时直接返回最新向导状态
                other_keys = set(body.keys()) - {"delete_template_id"}
                if not other_keys:
                    self._notify()
                    return {
                        **self.get_onboarding_state(),
                        "deleted_template_id": deleted_tpl_id,
                        "applied_template_id": "",
                        "saved_template": None,
                        "state": self.summary_state(),
                    }

            if not self.folder or not os.path.isdir(self.folder):
                raise TiziError("请先绑定施工图目录后再配置冷启动向导", 400)

            existing = self.workspace.read_json(_ONBOARDING_CFG_PATH, default=None)
            cfg = dict(existing) if isinstance(existing, dict) else {}

            applied_tpl_id = ""
            applied_tpl = None
            req_tpl_id = str(body.get("apply_template_id") or "").strip()
            if req_tpl_id:
                applied_tpl = mem.get_institute_template(req_tpl_id)
                if not applied_tpl:
                    raise TiziError(f"设计院版式模板不存在：{req_tpl_id}", 404)
                applied_tpl_id = req_tpl_id

            # 1) 文档角色覆盖：先融合模板规则，再以本次显式提交覆盖
            merged_overrides: dict[str, str] = {}
            if isinstance(cfg.get("doc_role_overrides"), dict):
                merged_overrides.update({
                    str(k).replace("\\", "/").strip(): str(v).strip()
                    for k, v in cfg["doc_role_overrides"].items()
                    if str(k).strip() and str(v).strip()
                })
            if applied_tpl and isinstance(applied_tpl.get("doc_role_rules"), list):
                cur_docs = self._scan_onboarding_documents(overrides={})
                for rule in applied_tpl["doc_role_rules"]:
                    r_role = str(rule.get("role") or "").strip()
                    r_pat = str(rule.get("pattern") or "").strip()
                    if r_role not in _ONBOARDING_VALID_ROLES or not r_pat:
                        continue
                    for d in cur_docs:
                        if r_pat in d["name"] or r_pat in d["rel"]:
                            merged_overrides[d["rel"]] = r_role
            if "doc_role_overrides" in body or "role_overrides" in body:
                raw_ov = body.get("doc_role_overrides") if "doc_role_overrides" in body else body.get("role_overrides")
                if not isinstance(raw_ov, dict):
                    raise TiziError("doc_role_overrides 必须为对象字典", 400)
                for k, v in raw_ov.items():
                    rk = str(k or "").replace("\\", "/").strip()
                    rv = str(v or "").strip()
                    if not rk:
                        continue
                    if not rv:
                        merged_overrides.pop(rk, None)
                        continue
                    if rv not in _ONBOARDING_VALID_ROLES:
                        raise TiziError(f"不支持的文档角色：{rv}", 400)
                    merged_overrides[rk] = _ONBOARDING_ROLE_ALIASES.get(rv, rv)

            # 2) 省份确认与模板枚举严格归一化
            raw_prov = body.get("province") if "province" in body else body.get("quota_province")
            if raw_prov is None and applied_tpl and applied_tpl.get("province"):
                raw_prov = applied_tpl.get("province")
            if raw_prov is None:
                raw_prov = cfg.get("province") or ""
            prov_str = str(raw_prov or "")
            if prov_str.strip():
                ok_e, canon_prov, allowed_opts = normalize_enum_value("基本信息", "省份和地区", prov_str)
                if not ok_e:
                    raise TiziError(
                        f"省份和地区“{prov_str.strip()}”不在提资模板允许枚举中（可选：{'/'.join(o.strip() for o in allowed_opts)}）",
                        400,
                    )
                prov_str = canon_prov
            else:
                prov_str = ""

            # 3) 子工程拆分选择
            projects_in = body.get("projects")
            if isinstance(projects_in, list):
                clean_projects = []
                for idx, p in enumerate(projects_in, 1):
                    if not isinstance(p, dict):
                        continue
                    is_sel = bool(p.get("selected", p.get("included", True)))
                    clean_projects.append({
                        "id": str(p.get("id") or f"P{idx}").strip(),
                        "name": str(p.get("name") or f"子工程{idx}").strip(),
                        "voltage": str(p.get("voltage") or p.get("voltage_kv") or "").strip(),
                        "segments": list(p.get("segments") or []) if isinstance(p.get("segments"), list) else [],
                        "selected": is_sel,
                        "included": is_sel,
                    })
                cfg["projects"] = clean_projects

            # 4) 应用模板中的列映射覆盖（若有）
            if applied_tpl and isinstance(applied_tpl.get("column_mapping"), dict) and applied_tpl["column_mapping"]:
                self._ensure_defaults(force=False)
                mapping_ov.save(self.config_dir, applied_tpl["column_mapping"])
                if self.pipe:
                    self.pipe.mapping_ov = mapping_ov.load(self.config_dir)
                    self.pipe._apply_mapping_ov()

            cfg.update({
                "confirmed": True,
                "province": prov_str,
                "province_override": bool(body.get("province_override", True)),
                "doc_role_overrides": merged_overrides,
                "applied_template_id": applied_tpl_id or str(cfg.get("applied_template_id") or ""),
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            })
            self.workspace.write_json(_ONBOARDING_CFG_PATH, cfg)

            store_updated = 0
            if self.pipe:
                self.pipe.onboarding_cfg = dict(cfg)
                self.pipe.apply_onboarding_overrides()
                if prov_str and self.pipe.store and (self.pipe.store.get_sheet("基本信息") or {}).get("rows"):
                    store_updated = self.pipe.apply_onboarding_province()

            # 5) 沉淀为可跨工程复用的设计院版式模板（强制 human_confirmed=True，兼容 save_template 与 save_as_template）
            saved_tpl = None
            save_tpl_req = body.get("save_template") or body.get("save_as_template")
            if isinstance(save_tpl_req, dict) and save_tpl_req.get("enabled", True) is not False and str(save_tpl_req.get("name") or "").strip():
                human_ok = bool(save_tpl_req.get("human_confirmed", True))
                cur_docs = self._scan_onboarding_documents(overrides=merged_overrides)
                rules = []
                for d in cur_docs:
                    role = d.get("effective_role") or ""
                    if role in ("unassigned", "ignore"):
                        continue
                    rules.append({
                        "role": role,
                        "pattern": self._derive_role_pattern(d["name"], role),
                        "sample_name": d["name"],
                    })
                col_map = dict(self.pipe.mapping_ov or {}) if self.pipe else {}
                fps: list[str] = []
                if self.pipe and isinstance(self.pipe.layout_profiles, dict):
                    for lp in self.pipe.layout_profiles.values():
                        fp = getattr(lp, "header_fingerprint", None) if not isinstance(lp, dict) else lp.get("header_fingerprint")
                        if fp:
                            fps.append(str(fp))
                try:
                    saved_tpl = mem.save_institute_template(
                        name=str(save_tpl_req.get("name") or "").strip(),
                        template_id=str(save_tpl_req.get("template_id") or "").strip(),
                        institute=str(save_tpl_req.get("institute") or "").strip(),
                        province=prov_str,
                        notes=str(save_tpl_req.get("notes") or "").strip(),
                        doc_role_rules=rules,
                        column_mapping=col_map,
                        header_fingerprints=fps,
                        operator=str(save_tpl_req.get("operator") or "engineer"),
                        human_confirmed=human_ok,
                    )
                except PermissionError as exc:
                    raise TiziError(str(exc), 403) from exc
                except ValueError as exc:
                    raise TiziError(str(exc), 400) from exc

            if store_updated > 0:
                self._commit_store_mutation(touched=[("基本信息", 0, "省份和地区")])
            else:
                self._save()
                self._notify()

            return {
                **self.get_onboarding_state(),
                "saved_template": saved_tpl,
                "applied_template_id": applied_tpl_id,
                "deleted_template_id": deleted_tpl_id,
                "province_rows_updated": store_updated,
                "state": self.summary_state(),
            }
