"""The routes about runs: starting one, and the evidence each phase leaves. None of them runs a
command: a run, its checks and its reviews belong to the person's agent."""

from __future__ import annotations

import re

from quasar_core import nebula_store
from quasar_core.studio import StudioError
from quasar_core.studio import evidence
from quasar_core.studio import inbox
from quasar_core.studio import records
from quasar_core.studio import rex
from quasar_core.studio import runs
from quasar_core.studio import server
from quasar_core.studio import state

MOST = 50   # results in the list of all projects
COMMANDS = {"claude-code": "/quasar:run", "codex": "$quasar:run"}


def _nebula(request: server.Request) -> tuple[dict, dict, nebula_store.Nebula]:
    """(the project, the nebula's snapshot, the nebula)"""
    services, name = request.services, request.params["name"]
    snapshot = services.snapshots.get(request.params["project"], name)   # refuses what is no nebula of the project
    project = services.config.project(request.params["project"])
    return project, snapshot, nebula_store.Nebula(name, repo=project["path"])


def _number(text: str, most: int = 10**15) -> int:
    if not re.fullmatch(r"[0-9]{1,15}", text) or int(text) > most:
        raise StudioError("invalid", "send a whole number")
    return int(text)


def _phase(request: server.Request, snapshot: dict, entries: list[dict]) -> None:
    """Refuse a phase that neither the plan nor any record knows."""
    if request.params["phase"] not in snapshot["run"] and not entries:
        raise StudioError("not-found", f"this nebula has no phase {request.params['phase']!r}")


def _evidence(request: server.Request) -> dict:
    _, snapshot, neb = _nebula(request)
    phase, asked = request.params["phase"], request.query.get("round")
    records.place("review", phase, 1)   # refuses what is no phase's name
    found = evidence.timeline(neb, phase)
    _phase(request, snapshot, found["entries"])
    return {"timeline": found, "criteria": evidence.criteria_of(
        neb, phase, found["entries"], None if asked is None else _number(asked, 999))}


def _record(request: server.Request) -> dict:
    _, _, neb = _nebula(request)
    params = request.params
    return records.part(neb.dir, params["kind"], params["phase"], _number(params["number"], 999),
                        _number(request.query.get("offset", "0")))


def _results(request: server.Request) -> dict:
    """The latest check and review of each phase, those that still disagree first."""
    services = request.services
    snapshots, unavailable = inbox.read_all(services)
    projects = {p["id"]: p for p in services.config.projects()}
    rows = []
    for snapshot in snapshots:
        project = projects.get(snapshot["project"])
        if project is None or not snapshot["doc"]:   # removed meanwhile, or without a plan
            continue
        titles = {p["id"]: str(p["title"]) for p in snapshot["doc"]["phases"]}
        try:
            found = evidence.latest(state.state_folder(project) / snapshot["nebula"], list(titles))
        except StudioError as e:
            unavailable.append({"project": project["id"], "reason": f"{snapshot['nebula']}: {e}"})
            continue
        for pid, last in found.items():
            newest = max((r for r in last.values() if r), key=lambda r: r["at"] or "")
            rows.append({"project": project["id"], "nebula": snapshot["nebula"], "phase": pid, "title": titles[pid],
                         "at": newest["at"], "sha": newest["sha"], **last, "disagrees": _disagree(**last)})
    rows.sort(key=lambda row: row["at"] or "", reverse=True)
    return {"results": sorted(rows[:MOST], key=lambda row: not row["disagrees"]), "unavailable": unavailable}


def _disagree(check: dict | None, review: dict | None) -> bool:
    """A passed check and a failed review of the same commit."""
    return bool(check and review and check["ok"] and not review["ok"] and check["sha"] == review["sha"])


def _commands(services, project: dict, nebula: str) -> list[dict]:
    """What starts the run in the linked session's agent, or in either when it isn't known."""
    binding = services.sessions.for_nebula(project, nebula)
    agent = binding and binding["agent"]
    return [{"agent": name, "label": rex.AGENTS[name]["label"], "command": f"{command} {nebula}"}
            for name, command in COMMANDS.items() if agent not in COMMANDS or name == agent]


def _run(request: server.Request) -> dict:
    """What the page needs to offer the start, or to say what became of it."""
    project, snapshot, neb = _nebula(request)
    given = runs.handover(project["id"], neb, snapshot["revision"]) if snapshot["revision"] else None
    waiting = given is not None and snapshot["stage"] == "approved"
    return {"handover": given, "overdue": waiting and runs.overdue(given),
            "commands": _commands(request.services, project, neb.name),
            "reports": {pid: evidence.latest_defect(neb, pid) for pid, phase in snapshot["run"].items()
                        if phase["status"] == "spec-defect"}}


def _start(request: server.Request) -> dict:
    revision, again = request.body.get("revision"), request.body.get("again", False)
    if not isinstance(revision, str) or not isinstance(again, bool):
        raise StudioError("invalid", "send the approved revision, and whether to hand it over again")
    project, snapshot, neb = _nebula(request)
    if snapshot["stale"]:
        raise StudioError("unavailable", "the plan can't be read now, so its run can't be started")
    if snapshot["revision"] != revision:
        raise StudioError("conflict", "the plan changed since you read it, so nothing was started")
    if snapshot["doc"]["approval"]["status"] != "current":
        raise StudioError("conflict", "this version of the plan isn't approved, so nothing was started")
    if snapshot["stage"] != "approved":
        raise StudioError("conflict", "this run has started already")
    commands = _commands(request.services, project, neb.name)
    given = runs.hand_over(project["id"], neb, {"at": snapshot["doc"]["approval"]["at"], "fingerprint": revision}, again)
    return {"route": "event" if given else "command", "commands": commands, "handover": given}


NEBULA = "/api/nebulas/<project>/<name>"
server.route("GET", f"{NEBULA}/phases/<phase>/evidence", _evidence)
server.route("GET", f"{NEBULA}/phases/<phase>/evidence/<kind>/<number>", _record)
server.route("GET", "/api/evidence", _results)
server.route("GET", f"{NEBULA}/run", _run)
server.route("POST", f"{NEBULA}/run", _start)
