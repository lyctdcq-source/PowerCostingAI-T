# -*- coding: utf-8 -*-
"""L4 跨工程企业长期记忆（EnterpriseMemory）：仅允许经 HITL 人工确认的条目沉淀复用。"""
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from ..schemas.layout import LayoutProfile

_LOG = logging.getLogger("tizi.harness.memory")


class EnterpriseMemory:
    """位于 DATA/tizi/enterprise_memory/ 的版本化长期知识库。"""

    def __init__(self, base_dir: str | Path):
        self.root = Path(base_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.foundation_file = self.root / "foundation_lib_custom.jsonl"
        self.tower_file = self.root / "tower_param_custom.jsonl"
        self.layout_file = self.root / "institute_layout_profiles.jsonl"
        self.extraction_rules_file = self.root / "extraction_rules_custom.jsonl"
        self.institute_templates_file = self.root / "institute_templates.json"

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        items: list[dict[str, Any]] = []
        for ln in path.read_text(encoding="utf-8").splitlines():
            s = ln.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    items.append(obj)
            except ValueError:
                continue
        return items

    _WRITE_LOCK = threading.RLock()

    @staticmethod
    def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
        with EnterpriseMemory._WRITE_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------
    # 1. 非标基础库（foundation_lib_custom.jsonl，支持院标/电压/标号复合命名空间隔离防跨院污染）
    @staticmethod
    def make_foundation_ns_key(
        model: str,
        *,
        institute_hint: str = "",
        voltage_kv: str = "",
        concrete_grade: str = "",
    ) -> str:
        m = str(model or "").strip().upper()
        parts = [
            str(institute_hint or "").strip().upper(),
            str(voltage_kv or "").strip().upper(),
            str(concrete_grade or "").strip().upper(),
        ]
        ns = "|".join(p for p in parts if p)
        return f"{ns}::{m}" if ns else m

    def load_foundation_lib(
        self,
        *,
        institute_hint: str = "",
        voltage_kv: str = "",
        concrete_grade: str = "",
    ) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        scoped_hits: dict[str, dict[str, Any]] = {}
        target_ns = "|".join(
            p for p in (
                str(institute_hint or "").strip().upper(),
                str(voltage_kv or "").strip().upper(),
                str(concrete_grade or "").strip().upper(),
            )
            if p
        )
        for rec in self._read_jsonl(self.foundation_file):
            model = str(rec.get("model") or "").strip().upper()
            if not model or rec.get("human_confirmed") is not True or rec.get("revoked") is True:
                continue
            rec_ns = str(rec.get("namespace") or "").strip().upper()
            if not target_ns:
                out[model] = rec
            elif rec_ns == target_ns:
                scoped_hits[model] = rec
            elif not rec_ns and model not in out:
                out[model] = rec
        out.update(scoped_hits)
        return out

    def promote_foundation(
        self,
        model: str,
        params: dict[str, Any],
        *,
        operator: str = "engineer",
        human_confirmed: bool = False,
        institute_hint: str = "",
        voltage_kv: str = "",
        concrete_grade: str = "",
    ) -> bool:
        if not human_confirmed:
            raise PermissionError("严禁将未经 HITL 人工确认的非标基础条目写入企业长期记忆")
        key = str(model or "").strip().upper()
        if not key:
            return False
        c_grade = str(concrete_grade or params.get("concrete_grade") or "").strip().upper()
        ns = "|".join(
            p for p in (
                str(institute_hint or params.get("institute_hint") or "").strip().upper(),
                str(voltage_kv or params.get("voltage_kv") or "").strip().upper(),
                c_grade,
            )
            if p
        )
        rec = dict(params)
        rec.update({
            "model": key,
            "namespace": ns,
            "composite_key": f"{ns}::{key}" if ns else key,
            "human_confirmed": True,
            "operator": operator,
            "promoted_at": datetime.now().isoformat(timespec="seconds"),
        })
        self._append_jsonl(self.foundation_file, rec)
        return True

    # ------------------------------------------------------------------
    # 2. 塔型补充库（tower_param_custom.jsonl）
    def load_tower_params(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for rec in self._read_jsonl(self.tower_file):
            tt = str(rec.get("tower_type") or "").strip().upper()
            if tt and rec.get("human_confirmed") is True:
                out[tt] = rec
        return out

    def promote_tower_param(self, tower_type: str, params: dict[str, Any], *, operator: str = "engineer", human_confirmed: bool = False) -> bool:
        if not human_confirmed:
            raise PermissionError("严禁将未经 HITL 人工确认的塔型参数写入企业长期记忆")
        key = str(tower_type or "").strip().upper()
        if not key:
            return False
        rec = dict(params)
        rec.update({
            "tower_type": key,
            "human_confirmed": True,
            "operator": operator,
            "promoted_at": datetime.now().isoformat(timespec="seconds"),
        })
        self._append_jsonl(self.tower_file, rec)
        return True

    # ------------------------------------------------------------------
    # 3. 跨设计院版式指纹库（institute_layout_profiles.jsonl）
    def lookup_layout_profile(self, header_fingerprint: str, target_sheet: str = "") -> Optional[LayoutProfile]:
        fp = str(header_fingerprint or "").strip()
        if not fp:
            return None
        matched = None
        for rec in self._read_jsonl(self.layout_file):
            if rec.get("human_confirmed") is not True:
                continue
            if rec.get("header_fingerprint") == fp and (not target_sheet or rec.get("target_sheet") == target_sheet):
                matched = rec
        if not matched:
            return None
        payload = {k: v for k, v in matched.items() if k not in ("human_confirmed", "operator", "promoted_at")}
        payload["source"] = "enterprise_cache"
        payload["sanity_passed"] = True
        try:
            return LayoutProfile.model_validate(payload)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("EnterpriseMemory layout profile parse failed: %s", exc)
            return None

    def promote_layout_profile(self, profile: LayoutProfile, *, operator: str = "engineer", human_confirmed: bool = False) -> bool:
        if not human_confirmed:
            raise PermissionError("严禁将未经 HITL 人工确认的跨设计院版式模板写入企业长期记忆")
        rec = profile.model_dump()
        rec.update({
            "human_confirmed": True,
            "operator": operator,
            "promoted_at": datetime.now().isoformat(timespec="seconds"),
        })
        self._append_jsonl(self.layout_file, rec)
        return True

    # ------------------------------------------------------------------
    # 4. 对话驱动可复用提取/修改规则库（extraction_rules_custom.jsonl）
    def load_extraction_rules(self, sheet: str = "") -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for rec in self._read_jsonl(self.extraction_rules_file):
            if rec.get("human_confirmed") is not True:
                continue
            if sheet and rec.get("sheet") != sheet:
                continue
            out.append(rec)
        return out

    def promote_extraction_rule(
        self,
        *,
        sheet: str,
        columns: list[str],
        op: str,
        rule_summary: str,
        plan: dict[str, Any],
        operator: str = "engineer",
        human_confirmed: bool = False,
    ) -> bool:
        if not human_confirmed:
            raise PermissionError("严禁将未经人工确认的对话提取规则写入企业长期记忆")
        if not sheet or not op:
            return False
        rec = {
            "sheet": str(sheet),
            "columns": [str(c) for c in (columns or []) if c],
            "op": str(op),
            "rule_summary": str(rule_summary or "")[:240],
            "plan": dict(plan or {}),
            "human_confirmed": True,
            "operator": operator,
            "promoted_at": datetime.now().isoformat(timespec="seconds"),
        }
        self._append_jsonl(self.extraction_rules_file, rec)
        return True

    # ------------------------------------------------------------------
    # 5. 设计院版式资产模板库（institute_templates.json，仅允许人工确认沉淀）
    def _load_templates_doc(self) -> dict[str, Any]:
        if not self.institute_templates_file.is_file():
            return {"version": 1, "templates": []}
        try:
            raw = json.loads(self.institute_templates_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("templates"), list):
                return raw
            if isinstance(raw, list):
                return {"version": 1, "templates": raw}
        except (OSError, ValueError) as exc:
            _LOG.warning("EnterpriseMemory read institute_templates.json failed: %s", exc)
        return {"version": 1, "templates": []}

    def _save_templates_doc(self, doc: dict[str, Any]) -> None:
        with EnterpriseMemory._WRITE_LOCK:
            self.institute_templates_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.institute_templates_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.institute_templates_file)

    def list_institute_templates(self) -> list[dict[str, Any]]:
        doc = self._load_templates_doc()
        out = [
            dict(item)
            for item in (doc.get("templates") or [])
            if isinstance(item, dict)
            and item.get("human_confirmed") is True
            and item.get("revoked") is not True
            and str(item.get("template_id") or "").strip()
        ]
        out.sort(key=lambda x: str(x.get("updated_at") or x.get("created_at") or ""), reverse=True)
        return out

    def get_institute_template(self, template_id: str) -> Optional[dict[str, Any]]:
        tid = str(template_id or "").strip()
        if not tid:
            return None
        for item in self.list_institute_templates():
            if item.get("template_id") == tid:
                return item
        return None

    def save_institute_template(
        self,
        *,
        name: str,
        template_id: str = "",
        institute: str = "",
        province: str = "",
        notes: str = "",
        doc_role_rules: list[dict[str, Any]] | None = None,
        column_mapping: dict[str, Any] | None = None,
        header_fingerprints: list[str] | None = None,
        operator: str = "engineer",
        human_confirmed: bool = False,
    ) -> dict[str, Any]:
        if not human_confirmed:
            raise PermissionError("严禁将未经人工确认的设计院版式模板写入企业长期记忆")
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("模板名称不能为空")
        now = datetime.now().isoformat(timespec="seconds")
        tid = str(template_id or "").strip() or f"tpl_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        clean_rules: list[dict[str, Any]] = []
        seen_rule: set[tuple[str, str]] = set()
        for r in (doc_role_rules or []):
            if not isinstance(r, dict):
                continue
            role = str(r.get("role") or "").strip()
            pattern = str(r.get("pattern") or "").strip()
            if not role or not pattern:
                continue
            rk = (role, pattern)
            if rk in seen_rule:
                continue
            seen_rule.add(rk)
            clean_rules.append({
                "role": role,
                "pattern": pattern[:120],
                "sample_name": str(r.get("sample_name") or "")[:120],
            })
        clean_fps: list[str] = []
        for fp in (header_fingerprints or []):
            s = str(fp or "").strip()
            if s and s not in clean_fps:
                clean_fps.append(s)
        clean_map = dict(column_mapping or {}) if isinstance(column_mapping, dict) else {}

        with EnterpriseMemory._WRITE_LOCK:
            doc = self._load_templates_doc()
            templates = [t for t in (doc.get("templates") or []) if isinstance(t, dict)]
            existing = next((t for t in templates if t.get("template_id") == tid), None)
            rec = {
                "template_id": tid,
                "name": clean_name[:80],
                "institute": str(institute or "").strip()[:80],
                "province": str(province or ""),
                "notes": str(notes or "").strip()[:240],
                "doc_role_rules": clean_rules,
                "column_mapping": clean_map,
                "header_fingerprints": clean_fps,
                "human_confirmed": True,
                "operator": str(operator or "engineer"),
                "created_at": (existing or {}).get("created_at") or now,
                "updated_at": now,
            }
            if existing is not None:
                templates = [rec if t.get("template_id") == tid else t for t in templates]
            else:
                templates.append(rec)
            doc["version"] = 1
            doc["templates"] = templates
            self._save_templates_doc(doc)
        return rec

    def delete_institute_template(self, template_id: str) -> bool:
        tid = str(template_id or "").strip()
        if not tid:
            return False
        with EnterpriseMemory._WRITE_LOCK:
            doc = self._load_templates_doc()
            templates = [t for t in (doc.get("templates") or []) if isinstance(t, dict)]
            kept = [t for t in templates if t.get("template_id") != tid]
            if len(kept) == len(templates):
                return False
            doc["version"] = 1
            doc["templates"] = kept
            self._save_templates_doc(doc)
        return True
