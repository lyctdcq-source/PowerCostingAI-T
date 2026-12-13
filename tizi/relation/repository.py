"""会话内可修订草稿，以及可重放的发布快照。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .catalog import PILOT_FIELDS, TEMPLATE_SHA256
from .meeting_20261203 import DESIGN, ELECTRICAL, MATERIAL, seed_runtime_relations


class RevisionConflict(ValueError):
    pass


def _seed():
    return list(seed_runtime_relations(PILOT_FIELDS))


def _text(data, key, limit):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{key} 需填写 1–{limit} 个字符。")
    return value.strip()


def validate_relations(relations):
    if not isinstance(relations, list) or not 1 <= len(relations) <= 20:
        raise ValueError("每个草稿须包含 1–20 条关系。")
    result = []
    slot_priorities, slot_roles = set(), set()
    for item in relations:
        if not isinstance(item, dict):
            raise ValueError("关系须包含字段、资料角色、优先级、取数说明和依据。")
        attribute = _text(item, "attribute", 100)
        role = _text(item, "role", 80)
        priority = item.get("priority")
        if attribute not in PILOT_FIELDS or type(priority) is not int or not 1 <= priority <= 999:
            raise ValueError("请选择支持的试点属性，并填写 1–999 的优先级。")
        if (attribute, priority) in slot_priorities or (attribute, role) in slot_roles:
            raise ValueError("同一属性的资料角色和优先级须各自唯一。")
        slot_priorities.add((attribute, priority))
        slot_roles.add((attribute, role))
        record = {"attribute": attribute, "role": role, "priority": priority,
                  "intent": _text(item, "intent", 1200), "basis": _text(item, "basis", 300)}
        labels = item.get("evidence_labels", [])
        if not isinstance(labels, list) or len(labels) > 15 or any(
            not isinstance(label, str) or not 3 <= len(label.strip()) <= 60 for label in labels
        ):
            raise ValueError("证据词每项 3–60 个字符，每条关系最多 15 项。")
        if labels:
            record["evidence_labels"] = list(dict.fromkeys(label.strip() for label in labels))
        result.append(record)
    return sorted(result, key=lambda relation: (relation["attribute"], relation["priority"]))


class RelationRepository:
    def __init__(self, workspace):
        self.path = workspace.resolve_safe("08_store/attribute_relations.sqlite")
        with self._connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS draft (
                id INTEGER PRIMARY KEY CHECK (id = 1), revision INTEGER NOT NULL,
                relations TEXT NOT NULL, edited_by TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS release (
                revision INTEGER PRIMARY KEY, template_sha256 TEXT NOT NULL, relations TEXT NOT NULL,
                published_by TEXT NOT NULL, published_at TEXT NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO draft VALUES (1, 1, ?, '')",
                       (json.dumps(validate_relations(_seed()), ensure_ascii=False),))

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _record(row):
        if row is None:
            return None
        data = dict(row)
        data["relations"] = json.loads(data["relations"])
        return data

    def state(self):
        with self._connection() as db:
            return {"draft": self._record(db.execute(
                "SELECT revision, relations, edited_by FROM draft WHERE id=1").fetchone()),
                "release": self._record(db.execute(
                    "SELECT * FROM release ORDER BY revision DESC LIMIT 1").fetchone()),
                "releases": [dict(row) for row in db.execute(
                    "SELECT revision, published_by, published_at FROM release ORDER BY revision DESC")]}

    def load_release(self, revision):
        with self._connection() as db:
            return self._record(db.execute("SELECT * FROM release WHERE revision=?", (revision,)).fetchone())

    def latest_release(self):
        with self._connection() as db:
            return self._record(db.execute("SELECT * FROM release ORDER BY revision DESC LIMIT 1").fetchone())

    def save(self, relations, revision, actor):
        clean = validate_relations(relations)
        with self._connection() as db:
            changed = db.execute(
                "UPDATE draft SET revision=revision+1, relations=?, edited_by=? WHERE id=1 AND revision=?",
                (json.dumps(clean, ensure_ascii=False), actor, revision),
            ).rowcount
            if changed != 1:
                raise RevisionConflict("关系草稿已更新，请重新加载后修改。")
        return self.state()

    def publish(self, revision, actor):
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            draft = db.execute("SELECT * FROM draft WHERE id=1").fetchone()
            if draft["revision"] != revision:
                raise RevisionConflict("关系草稿已更新，请重新加载后发布。")
            db.execute("INSERT OR IGNORE INTO release VALUES (?, ?, ?, ?, ?)", (
                revision, TEMPLATE_SHA256, draft["relations"], actor, datetime.now(timezone.utc).isoformat(),
            ))
        return self.state()
