"""The routes about what past nebulas taught, and about drafts of experiments. None of them runs
Rex or starts anything; only a finding that is opened asks git."""

from __future__ import annotations

from quasar_core.studio import dream
from quasar_core.studio import drafts
from quasar_core.studio import server


def _project(request: server.Request, project_id) -> dict:
    return request.services.config.project(project_id)


def _findings(request: server.Request) -> dict:
    return dream.findings(_project(request, request.query.get("project")))


def _finding(request: server.Request) -> dict:
    return dream.finding(_project(request, request.params["project"]), request.params["finding"])


def _drafts(request: server.Request) -> dict:
    return drafts.of_project(_project(request, request.query.get("project"))["id"])


def _create(request: server.Request) -> dict:
    body = request.body
    return drafts.create(body.get("request_id"), _project(request, body.get("project")), body.get("finding"), body.get("text"))


def _edit(request: server.Request) -> dict:
    return drafts.edit(request.params["id"], request.body.get("text"))


def _delete(request: server.Request) -> dict:
    drafts.delete(request.params["id"])
    return {"deleted": request.params["id"]}


server.route("GET", "/api/dream", _findings)
server.route("GET", "/api/dream/<project>/<finding>", _finding)
server.route("GET", "/api/drafts", _drafts)
server.route("POST", "/api/drafts", _create)
server.route("POST", "/api/drafts/<id>", _edit)
server.route("POST", "/api/drafts/<id>/delete", _delete)
