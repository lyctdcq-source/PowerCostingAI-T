"""保存线路资料范围，并从已发布的关系运行基本信息运距（J4、K4）取数。"""
from __future__ import annotations

from pathlib import Path

from ..harness.gateway import VlmGateway
from .autoscope import discover_entries
from .catalog import HAUL_CELLS, HUMAN_HAUL, TOWER_FIELD
from .engine import _collect, _scope, run_preview
from .repository import RelationRepository

SCOPE_FIELDS = (*HAUL_CELLS, TOWER_FIELD)

SCOPE_URI = "08_store/relation_j4_scope.json"
LATEST_J4_URI = "08_store/relation_j4_latest.json"


def active_scope(job):
    if not job.folder:
        return None
    saved = job.workspace.read_json(SCOPE_URI)
    if saved and saved["folder"] == str(Path(job.folder).resolve()):
        return saved
    return None


def _published_rules(job):
    release = RelationRepository(job.workspace).latest_release()
    if release is None:
        raise ValueError("请先发布人力运距关系。")
    rules = [row for row in release["relations"] if row["attribute"] in SCOPE_FIELDS]
    if not any(row["attribute"] == HUMAN_HAUL for row in rules):
        raise ValueError("已发布版本中缺少人力运距关系，请补充并重新发布。")
    return release, rules


def _roles_by_field(rules):
    result = {}
    for row in rules:
        result.setdefault(row["attribute"], set()).add(row["role"])
    return result


def _missing_key(attribute, role):
    return f"{attribute}|{role}"


def _evidence_spec(rule):
    return {"intent": rule["intent"], "evidence_labels": rule.get("evidence_labels", [])}


def save_scope(job, body, actor):
    if body.get("enabled") is False:
        job.workspace.write_json(SCOPE_URI, None)
        return None
    _, rules = _published_rules(job)
    roles_by_field = _roles_by_field(rules)
    roles = {row["role"] for row in rules}
    line, segments = _scope(body)
    auto = body.get("auto_sources") is True
    notes = []
    if auto:
        discovered, notes = discover_entries(job.folder, rules)
        if not discovered:
            raise ValueError("未能在目录中自动找到相关资料：" + "；".join(notes))
        entries = body.get("sources", [])
    else:
        entries = body.get("sources", [])
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ValueError("资料范围须填写 PDF、资料角色和页码。")
    tower_roles = roles_by_field.get(TOWER_FIELD, set()) - {
        role for field, values in roles_by_field.items() if field != TOWER_FIELD for role in values}
    # 线路级资料不带线路段；杆塔资料必须带线路段，由人工标定。
    entries = [entry for entry in entries if entry.get("role") in roles
               and bool(entry.get("segment")) == (entry.get("role") in tower_roles)]
    if auto:
        entries = discovered + entries
    sources = _collect(job.workspace, job.folder, entries, segments, roles_by_field)
    checked_missing = body.get("confirmed_missing", [])
    if not isinstance(checked_missing, list) or any(
        not isinstance(item, list) or len(item) != 2 or any(not isinstance(part, str) for part in item)
        for item in checked_missing
    ):
        raise ValueError("已确认缺项须填写有效的属性与资料角色。")
    scope = {
        "folder": str(Path(job.folder).resolve()), "line": line, "segments": segments, "confirmed_by": actor,
        "sources": [{key: source[key] for key in ("file", "role", "segment", "first_page", "last_page", "sha256")}
                    | {"confirmed_scope": True} for source in sources],
        "confirmed_missing": [item for item in checked_missing if item[1] in roles_by_field.get(item[0], set())],
        "auto": auto, "auto_notes": notes,
        "missing_evidence_specs": {_missing_key(rule["attribute"], rule["role"]): _evidence_spec(rule)
                                   for rule in rules if [rule["attribute"], rule["role"]] in checked_missing},
    }
    job.workspace.write_json(SCOPE_URI, scope)
    return scope


def relation_gateway(job, line):
    settings = (job.vision_config_fn() or {}) if callable(job.vision_config_fn) else {}
    return VlmGateway.from_settings(settings, project_names=[line] if isinstance(line, str) else [])


def start_j4(job, scope):
    if getattr(job, "running", False):
        raise ValueError("当前工作台有提资任务运行中，请完成后再启动 J4。")
    release, rules = _published_rules(job)
    roles = {rule["role"] for rule in rules}
    scope_sources = scope["sources"]
    if scope.get("auto"):
        # 自动范围每次启动重新圈定，目录里换了资料也不会沿用旧页段。
        scope_sources = discover_entries(scope["folder"], rules)[0] + [
            source for source in scope["sources"] if source.get("segment")]
    sources = [source for source in scope_sources if source["role"] in roles]
    if not sources:
        raise ValueError("已发布关系的资料角色已变更，请重新确认 J4 资料范围。")
    saved_specs = scope.get("missing_evidence_specs", {})
    missing = [[rule["attribute"], rule["role"]] for rule in rules
               if saved_specs.get(_missing_key(rule["attribute"], rule["role"])) == _evidence_spec(rule)]
    result = run_preview(
        job.workspace, scope["folder"], {**release, "relations": rules, "origin": "release",
                                         "entrypoint": "start_j4", "scope_confirmed_by": scope["confirmed_by"]},
        {**scope, "sources": sources, "confirmed_missing": missing}, relation_gateway(job, scope["line"]),
    )
    job.workspace.write_json(LATEST_J4_URI, {"scope": scope, "run_id": result["run_id"],
                                             "relation_revision": result["relation_revision"]})
    return result


def latest_j4(job, scope):
    record = job.workspace.read_json(LATEST_J4_URI)
    if not record or record["scope"] != scope:
        return None
    release = RelationRepository(job.workspace).latest_release()
    if not release or record["relation_revision"] != release["revision"]:
        return None
    return job.workspace.read_json(f"11_exports/relations/{record['run_id']}.json")
