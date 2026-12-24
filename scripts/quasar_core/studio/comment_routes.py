"""The routes that comment on a plan. The comments are quasar's own, in the nebula's folder.

The page sends a new comment or reply with a request ID and repeats it when the answer was lost.
`requests.json` remembers which comment each request was about, so a repeated one adds nothing."""

from __future__ import annotations

import re

from quasar_core import nebula_store
from quasar_core import view
from quasar_core.studio import StudioError
from quasar_core.studio import linker
from quasar_core.studio import revisions
from quasar_core.studio import server
from quasar_core.studio import store

KEPT = 500   # request IDs remembered
REQUEST = {"id": str, "for": str, "comment": str}


def _nebula(request: server.Request) -> nebula_store.Nebula:
    project = request.services.config.project(request.params["project"])
    return nebula_store.Nebula(linker.nebula_folder(project, request.params["name"]).name, repo=project["path"])


def _find(neb: nebula_store.Nebula, comment_id: str) -> dict:
    found = next((c for c in revisions.comments_of(neb) if c["id"] == comment_id), None)
    if found is None:
        raise StudioError("not-found", "there is no such comment")
    return found


def _once(request: server.Request, neb: nebula_store.Nebula, action: str, write) -> dict:
    """The comment that `write()` changed, or that it changed when this request came before."""
    request_id = request.body.get("request_id")
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", request_id):
        raise StudioError("invalid", "a request ID is 1 to 64 letters, digits and hyphens")
    purpose = f"{request.params['project']}/{neb.name}/{action}"
    with store.locked("requests"):
        known = store.read_json("requests.json", [])
        if not isinstance(known, list) or not all(
                isinstance(k, dict) and all(isinstance(k.get(key), kind) for key, kind in REQUEST.items()) for k in known):
            raise StudioError("unavailable", "Studio's requests.json is damaged; remove it")
        before = next((k for k in known if (k["id"], k["for"]) == (request_id, purpose)), None)
        if before:
            return _find(neb, before["comment"])
        revisions.comments_of(neb)   # refuses damaged comments, so what `write` refuses is the text
        try:
            comment = write()
        except view.ViewError as e:
            raise StudioError("invalid", str(e)) from None
        store.write_json("requests.json", [*known, {"id": request_id, "for": purpose, "comment": comment["id"]}][-KEPT:])
    return comment


def _comment(request: server.Request) -> dict:
    neb, body = _nebula(request), request.body

    def write() -> dict:
        revision = body.get("revision")
        with request.services.revisions.open(request.params["project"], neb.name) as shelf:
            shelf.require_stored(revision)   # and it stays, now that a comment names it
            section = shelf.section(revision, body.get("section_id"))
            return view.add_comment(neb, body.get("body"), body.get("quote", ""), body.get("section") or section["path"],
                                    section_id=section["id"], revision=revision)
    return _once(request, neb, "comment", write)


def _reply(request: server.Request) -> dict:
    neb, comment_id = _nebula(request), request.params["id"]
    _find(neb, comment_id)
    return _once(request, neb, f"reply/{comment_id}", lambda: view.add_reply(neb, comment_id, request.body.get("body")))


def _resolve(request: server.Request) -> dict:
    neb, resolved = _nebula(request), request.body.get("resolved")
    if not isinstance(resolved, bool):
        raise StudioError("invalid", "say with true or false whether the comment is resolved")
    return view.set_resolved(neb, _find(neb, request.params["id"])["id"], resolved)


def _send(request: server.Request) -> dict:
    neb = _nebula(request)
    revisions.comments_of(neb)
    try:
        return view.send_comments(neb)
    except view.ViewError as e:
        raise StudioError("conflict", str(e)) from None


COMMENTS = "/api/nebulas/<project>/<name>/comments"
server.route("POST", COMMENTS, _comment)
server.route("POST", f"{COMMENTS}/<id>/reply", _reply)
server.route("POST", f"{COMMENTS}/<id>/resolve", _resolve)
server.route("POST", f"{COMMENTS}/send", _send)
