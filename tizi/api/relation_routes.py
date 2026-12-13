"""关系提资试点入口，沿用会话和图纸工作台的登录态。"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import quote

from ..relation.catalog import PILOT_FIELDS, TEMPLATE_NAME, inspect_template, open_template
from ..relation.engine import run_preview
from ..relation.meeting_20261203 import BUILTIN_MAPPINGS
from ..relation.repository import RelationRepository, RevisionConflict
from ..relation.workflow import active_scope, relation_gateway, save_scope

PREFIX = "/api/tizi/relations/"


def get_relation(handler, job, route, query):
    action = route.removeprefix(PREFIX)
    if action == "config":
        catalog = inspect_template()
        handler.respond({**RelationRepository(job.workspace).state(), "catalog": catalog,
                         "fields": PILOT_FIELDS, "template": TEMPLATE_NAME,
                         "files": job.list_drawings()["files"], "j4_scope": active_scope(job),
                         "builtin_mappings": BUILTIN_MAPPINGS})
        return
    if action in ("download", "trace", "evidence"):
        run_id = (query.get("run_id") or [""])[0]
        if not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise ValueError("试点运行编号无效。")
        base = f"11_exports/relations/{run_id}"
        result = job.workspace.read_json(base + ".json")
        if result is None:
            handler.respond({"error": "当前会话找不到此试点运行。"}, 404)
            return
        if action == "trace":
            handler.respond(result)
        elif action == "evidence":
            evidence_id = (query.get("evidence_id") or [""])[0]
            evidence = next((proof["evidence"] for field in result["fields"].values()
                             for hit in field["candidates"] for proof in
                             (hit, hit.get("unit_evidence", {}), hit.get("line_evidence", {}))
                             if proof and proof["evidence"]["id"] == evidence_id), None)
            if evidence is None:
                handler.respond({"error": "本次试点运行没有对应证据。"}, 404)
                return
            path = job.safe_drawing_path(evidence["file"])
            with path.open("rb") as stream:
                content = stream.read(100_000_001)
            if hashlib.sha256(content).hexdigest() != evidence["sha256"]:
                handler.respond({"error": "源 PDF 已变更，请查看本次运行保存的原文或重新提资。"}, 409)
                return
            data, _ = job.render_drawing_page(evidence["file"], page=evidence["page"] - 1,
                                              highlight=evidence["bbox"], source_bytes=content)
            handler.respond(data, content_type="image/png")
        else:
            handler.respond(job.workspace.resolve_safe(base + ".xlsx").read_bytes(),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": "attachment; filename*=UTF-8''"
                                     + quote("提资关系试点_工作草稿.xlsx")})
        return
    handler.respond({"error": "未知关系提资接口。"}, 404)


def post_relation(handler, job, route, body):
    action = route.removeprefix(PREFIX)
    if action not in ("draft", "publish", "preview", "scope"):
        handler.respond({"error": "未知关系提资接口。"}, 404)
        return
    try:
        if not isinstance(body, dict):
            raise ValueError("请求参数必须为 JSON 对象。")
        actor = handler.user()["username"]
        if action == "scope":
            handler.respond({"j4_scope": save_scope(job, body, actor)})
            return
        revision = body.get("revision")
        if type(revision) is not int or revision < 1:
            raise ValueError("请指定有效的关系修订号。")
        open_template().close()
        repository = RelationRepository(job.workspace)
        if action == "draft":
            handler.respond(repository.save(body.get("relations"), revision, actor))
        elif action == "publish":
            handler.respond(repository.publish(revision, actor))
        else:
            origin = body.get("origin", "draft")
            if origin not in ("draft", "release"):
                raise ValueError("预览来源须为草稿或已发布关系。")
            config = repository.load_release(revision) if origin == "release" else repository.state()["draft"]
            if not config or config["revision"] != revision:
                raise RevisionConflict("关系版本已更新，请刷新后重新预览。")
            gateway = relation_gateway(job, body.get("line", ""))
            result = run_preview(job.workspace, job.folder, {**config, "origin": origin}, body, gateway)
            handler.respond(result)
    except RevisionConflict as exc:
        handler.respond({"error": str(exc)}, 409)
    except (OSError, ValueError) as exc:
        handler.respond({"error": str(exc)}, 400)
