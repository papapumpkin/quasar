"""The inbox: what needs the person, what stopped, what runs and what finished, worked out from
the snapshots of every project's nebulas. Nothing of it is stored but which matters the person set
aside and when they last visited (`prefs`).

An item's key names its matter: `<project>/<nebula>/<kind>` and what makes the matter new."""

from __future__ import annotations

import time
import urllib.parse

from quasar_core import core
from quasar_core.studio import StudioError
from quasar_core.studio import prefs as preferences
from quasar_core.studio import server
from quasar_core.studio import times

GROUP = {"approve": "needs_you", "resolve": "needs_you", "reply": "needs_you", "stopped": "stopped",
         "running": "running", "approved": "running", "finished": "since"}
GROUPS = tuple(dict.fromkeys(GROUP.values()))
CAN_WAIT = ("needs_you", "stopped")     # the groups whose items can be set aside
FIRST_VISIT_SECONDS = 7 * 24 * 3600     # how far back "Since you left" goes before any visit
HALTED = ("review-cap", "check-state")  # the actions of a phase that waits for a person to look into it
MAX_DETAIL = 160                        # characters of a note or reply shown in an item
# What a matter can't be judged gone without: the part of a snapshot it is read from.
READ_FROM = {"reply": "comments", "stopped": "ledger"}


def items(snapshots: list[dict], prefs: dict, now: float) -> dict[str, list[dict]]:
    """The inbox's groups, newest first, without what is set aside."""
    since = prefs["last_visit"] or times.utc(now - FIRST_VISIT_SECONDS)
    aside = set(prefs["set_aside"])
    groups = {group: [] for group in GROUPS}
    for item in _shown(snapshots):
        group = GROUP[item["kind"]]
        if group == "since" and item["at"] <= since or group in CAN_WAIT and item["key"] in aside:
            continue
        groups[group].append(item)
    return {group: _newest_first(found) for group, found in groups.items()}


def set_aside_items(snapshots: list[dict], prefs: dict) -> list[dict]:
    aside = set(prefs["set_aside"])
    return _newest_first([item for item in _shown(snapshots)
                          if GROUP[item["kind"]] in CAN_WAIT and item["key"] in aside])


def gone(snapshots: list[dict], prefs: dict, project_ids: set[str]) -> set[str]:
    """The keys set aside whose matter no longer exists. One that couldn't be read, or only as a
    stale picture, may still exist."""
    read = {(s["project"], s["nebula"]): s for s in snapshots if s["stale"] is None}
    found = set()
    for key in prefs["set_aside"]:
        project, nebula, kind = (key.split("/") + ["", ""])[:3]
        snapshot = read.get((project, nebula))
        if project not in project_ids:
            found.add(key)
        elif (snapshot and READ_FROM.get(kind) not in {d["part"] for d in snapshot["degraded"]}
              and key not in {item["key"] for item in _matters(snapshot)}):
            found.add(key)
    return found


def _newest_first(found: list[dict]) -> list[dict]:
    return sorted(sorted(found, key=lambda i: i["key"]), key=lambda i: i["at"], reverse=True)


def _shown(snapshots: list[dict]) -> list[dict]:
    """The items of the nebulas the inbox shows. A draft that isn't valid yet is only in the list
    of nebulas, and gives none whatever else is known of it."""
    return [item for s in snapshots if not (s["stage"] == "draft" and s["errors"]) for item in _matters(s)]


def _matters(snapshot: dict) -> list[dict]:
    """Every item one nebula gives, set aside or not."""
    run, stage = snapshot["run"], snapshot["stage"]
    titles = {p["id"]: str(p["title"]) for p in snapshot["doc"]["phases"]} if snapshot["doc"] else {}
    found = []

    def add(kind, detail, opens, *matter, phase=None, at=None):
        key = [snapshot["project"], snapshot["nebula"], kind, *matter]
        address = [snapshot["project"], snapshot["nebula"], *opens]
        found.append({
            "key": "/".join(_part(part) for part in key), "kind": kind, "project": snapshot["project"],
            "nebula": snapshot["nebula"], "title": snapshot["title"], "detail": detail, "phase": phase,
            "at": at if times.is_utc(at) else snapshot["updated_at"],
            "href": "#/n/" + "/".join(_part(part) for part in address), "stale": snapshot["stale"]})

    if stage == "draft" and run:
        add("approve", "Read and approve the plan", ["plan"], snapshot["revision"])
    for pid, phase in run.items():
        name, counts = titles.get(pid, pid), phase["counts"]
        if phase["status"] == "spec-defect":
            add("resolve", f"{name}: {_short(phase['note'] or 'the plan needs a decision')}", ["evidence", pid],
                pid, counts["spec_defects"], phase=pid)
        if phase["action"] in HALTED:
            add("stopped", f"{name}: {_why_stopped(phase)}", ["evidence", pid], pid, phase["action"],
                counts["failed_reviews"], phase["commit"] or "", phase=pid)
    for comment in snapshot["comments"]:
        last = comment["thread"][-1]
        if not comment["resolved"] and last["author"] == "agent":
            add("reply", _short(last["body"]), ["comments", comment["id"]], comment["id"],
                len(comment["thread"]), at=last.get("at"))
    statuses = [phase["status"] for phase in run.values()]
    if stage == "running" or any(p["status"] == "running" and p["action"] not in HALTED for p in run.values()):
        add("running", f"{statuses.count('passed')} of {len(statuses)} phases passed", ["run"])
    elif stage == "approved":
        add("approved", "Approved, not started", ["run"])
    elif stage == "finished" and (snapshot["finished_at"] or not any(
            d["part"] == "ledger" for d in snapshot["degraded"])):
        # Without a ledger the time of the last change stands in; a ledger that doesn't say is no reason to.
        add("finished", "Finished", ["run"], at=snapshot["finished_at"])
    return found


def _why_stopped(phase: dict) -> str:
    if phase["action"] == "check-state":
        return "its record and its history disagree"
    return f"it reached the limit of {core.REVIEW_CAP} failed reviews"


def _part(value) -> str:
    """One part of a key or an address, whatever it holds."""
    return urllib.parse.quote(str(value), safe="")


def _short(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= MAX_DETAIL else line[:MAX_DETAIL - 1].rstrip() + "…"


def _read_all(services) -> tuple[list[dict], list[dict]]:
    """(the snapshots of every project's nebulas, the projects that can't be read and why)"""
    snapshots, unavailable = [], []
    for project in services.config.projects():
        try:
            for row in services.snapshots.list_nebulas(project["id"]):
                try:
                    snapshots.append(services.snapshots.get(project["id"], row["nebula"]))
                except StudioError as e:
                    if e.code not in ("not-found", "refused"):   # gone by now, or shown only in the list
                        raise
        except StudioError as e:
            unavailable.append({"project": project["id"], "reason": str(e)})
    return snapshots, unavailable


def _inbox(request: server.Request) -> dict:
    now = time.time()
    prefs = preferences.load()   # before the snapshots: a key set aside meanwhile isn't judged by them
    projects = [{"id": p["id"], "label": p["label"]} for p in request.services.config.projects()]
    snapshots, unavailable = _read_all(request.services)
    preferences.forget(gone(snapshots, prefs, {p["id"] for p in projects}))
    return {"groups": items(snapshots, prefs, now), "set_aside": set_aside_items(snapshots, prefs),
            "projects": projects, "unavailable": unavailable, "at": times.utc(now)}


def _set_aside(request: server.Request) -> dict:
    key, aside = request.body.get("key"), request.body.get("aside")
    if not isinstance(key, str) or not isinstance(aside, bool):
        raise StudioError("invalid", "send an item's key and whether to set it aside")
    if aside:
        project, nebula = (key.split("/") + [""])[:2]
        snapshot = request.services.snapshots.get(project, nebula)
        if key not in {i["key"] for i in _matters(snapshot) if GROUP[i["kind"]] in CAN_WAIT}:
            raise StudioError("conflict", "this has changed meanwhile, so it wasn't set aside")
    preferences.set_aside(key, aside)
    return {"key": key, "aside": aside}


def _visited(request: server.Request) -> dict:
    """Record a visit, at the `at` of the last inbox the page showed when it sends one, so that
    what finished after that isn't taken as seen."""
    now = times.utc(time.time())
    at = request.body.get("at", now)
    if not times.is_utc(at):
        raise StudioError("invalid", "the time of a visit is written as 2026-12-01T10:00:00Z")
    preferences.visited(min(at, now))
    return {"last_visit": preferences.load()["last_visit"]}


server.route("GET", "/api/inbox", _inbox)
server.route("POST", "/api/inbox/set-aside", _set_aside)
server.route("POST", "/api/inbox/visited", _visited)
