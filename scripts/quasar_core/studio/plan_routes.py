"""The routes about a nebula's plan: its sections, what changed in them, and its approval."""

from __future__ import annotations

import functools

from quasar_core import core
from quasar_core import nebula_store
from quasar_core import view
from quasar_core.studio import StudioError
from quasar_core.studio import revisions
from quasar_core.studio import server

_html = functools.lru_cache(maxsize=4000)(view.md_to_html)   # pages ask for the same text every 2 seconds


def _shown(section: dict) -> str:
    """A section's HTML without its title, which every page shows itself."""
    text = section["text"]
    return _html(text.partition("\n")[2] if section["id"] == "overview" else text)


def _open(request: server.Request):
    return request.services.revisions.open(request.params["project"], request.params["name"])


def _plan(request: server.Request) -> dict:
    with _open(request) as shelf:
        now = shelf.current
    if now is None:
        return {"revision": None, "sections": [], "warnings": []}
    return {"revision": now["revision"], "warnings": now["warnings"], "sections": [
        {**{key: s[key] for key in ("id", "title", "path", "parent", "card")}, "html": _shown(s)} for s in now["sections"]]}


def _changes(request: server.Request) -> dict:
    asked = request.query.get("from")
    with _open(request) as shelf:
        now = shelf.current
        if asked is not None:
            basis, start = "asked", asked
        else:
            basis, start = ("reviewed", shelf.reviewed) if shelf.reviewed else ("first-seen", shelf.first)
        if start is None:   # nothing is stored yet, so there is nothing to compare with
            start = now and now["revision"]
        old = None if start is None else shelf.read(start)
    pair = (old["sections"], now["sections"]) if old and now else ([], [])
    return {"from": start, "to": now and now["revision"], "basis": basis, "changes": revisions.changes(*pair),
            **({} if revisions.facts_comparable(*pair) else {"facts_left_out": True})}


def _section(request: server.Request) -> dict:
    with _open(request) as shelf:
        section = shelf.section(request.params["revision"], request.params["section"])
    return {"revision": request.params["revision"], "section": section["id"], "title": section["title"],
            "path": section["path"], "html": _shown(section)}


def _reviewed(request: server.Request) -> dict:
    with _open(request) as shelf:
        shelf.mark(request.body.get("revision"))
        return {"reviewed": shelf.reviewed}


def _approve(request: server.Request) -> dict:
    """Record the person's approval of the revision they read. It queues no event: that would tell
    a waiting agent to start the run, which is a separate act."""
    revision = request.body.get("revision")
    if not isinstance(revision, str):
        raise StudioError("invalid", "send the revision of the plan that was read")
    with _open(request) as shelf:   # its lock lets approvals of one nebula wait for each other
        if shelf.current is None or shelf.stale:
            raise StudioError("unavailable", "the plan can't be read now, so it can't be approved")
        if shelf.current["revision"] != revision:
            raise StudioError("conflict", "the plan changed since you read it, so nothing was approved")
        shelf.require_stored(revision)
        neb = nebula_store.Nebula(shelf.nebula, repo=shelf.project["path"])
        state = neb.load_state()
        repeated = (nebula_store.approval_status(neb, state) == "current"
                    and state["approval"]["fingerprint"] == revision)
        approval = state["approval"] if repeated else _approved(neb, revision)
        shelf.mark(revision)
    return {"approval": approval, "repeated": repeated}


def _approved(neb: nebula_store.Nebula, revision: str) -> dict:
    try:
        return nebula_store.approve_nebula(neb, revision)
    except nebula_store.SpecChanged:
        raise StudioError("conflict", "the plan changed since you read it, so nothing was approved") from None
    except core.QuasarError as e:
        raise StudioError("invalid", str(e)) from None


NEBULA = "/api/nebulas/<project>/<name>"
server.route("GET", f"{NEBULA}/plan", _plan)
server.route("GET", f"{NEBULA}/changes", _changes)
server.route("GET", f"{NEBULA}/revisions/<revision>/sections/<section>", _section)
server.route("POST", f"{NEBULA}/reviewed", _reviewed)
server.route("POST", f"{NEBULA}/approve", _approve)
