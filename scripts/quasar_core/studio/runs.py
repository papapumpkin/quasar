"""Starting a run: a separate act of the person, which Studio hands to an agent that waits in
`quasar view <name> --wait` and never carries out itself.

`runs.json` remembers what was handed over, one entry for each nebula and approved revision. An
entry is saved before the event is queued, so a crash in between can't queue a second one."""

from __future__ import annotations

import time

from quasar_core import nebula_store
from quasar_core import view
from quasar_core.studio import StudioError
from quasar_core.studio import records
from quasar_core.studio import store
from quasar_core.studio import times

FILE = "runs.json"
PATIENCE = 180   # seconds a handover may take to become a started run
FIELDS = {"project": (str,), "nebula": (str,), "revision": (str,), "at": (str,), "event": (int, type(None)),
          "seen_at": (str, type(None))}


def hand_over(project_id: str, neb: nebula_store.Nebula, approval: dict, again: bool) -> dict | None:
    """Tell a waiting agent to start the run of the approved spec, once unless `again`. Returns the
    handover, or None when there is none, so the person starts the run in the terminal."""
    with store.locked("runs"):
        kept = _load()
        mine = _find(kept, project_id, neb.name, approval["fingerprint"])
        waiting = view.listening(neb)
        if again and mine:
            if not overdue(mine):
                raise StudioError("conflict", "the run was handed over less than 3 minutes ago, so wait for it to start")
            return _queue(kept, mine, neb) if waiting else None
        if mine and mine["event"] is not None:
            return mine
        event = _queued(neb, mine["at"] if mine else approval["at"])
        if mine is None and (event or waiting):
            mine = {"project": project_id, "nebula": neb.name, "revision": approval["fingerprint"],
                    "at": event["at"] if event else _now(), "event": None, "seen_at": None}
            kept.append(mine)
        elif not waiting:
            return None
        if event is None:
            return _queue(kept, mine, neb)
        mine |= {"event": event["n"], "seen_at": _delivered(event)}
        _save(kept)
        return mine


def handover(project_id: str, neb: nebula_store.Nebula, revision: str) -> dict | None:
    """What was handed over of this revision, with `seen_at` brought up to date."""
    mine = _find(_load(), project_id, neb.name, revision)
    if mine is None or mine["event"] is None or mine["seen_at"]:
        return mine
    if not any(e["n"] == mine["event"] and _delivered(e) for e in _events(neb)):
        return mine
    with store.locked("runs"):
        kept = _load()
        mine = _find(kept, project_id, neb.name, revision)
        event = next((e for e in _events(neb) if mine and e["n"] == mine["event"]), None)
        if event:
            mine["seen_at"] = _delivered(event)
            _save(kept)
        return mine


def overdue(mine: dict) -> bool:
    return mine["at"] <= times.utc(time.time() - PATIENCE)


def _now() -> str:
    return times.utc(time.time())


def _queue(kept: list[dict], mine: dict, neb: nebula_store.Nebula) -> dict:
    mine |= {"at": _now(), "event": None, "seen_at": None}
    _save(kept)
    mine["event"] = view.record_approval(neb)["n"]
    _save(kept)
    return mine


def _load() -> list[dict]:
    kept = store.read_json(FILE, [])
    if not isinstance(kept, list) or not all(
            isinstance(k, dict) and all(type(k.get(key)) in kinds for key, kinds in FIELDS.items()) for k in kept):
        raise StudioError("unavailable", f"Studio's {FILE} is damaged; remove it")
    return kept


def _save(kept: list[dict]) -> None:
    store.write_json(FILE, kept)


def _find(kept: list[dict], project_id: str, nebula: str, revision: str) -> dict | None:
    return next((k for k in kept if (k["project"], k["nebula"], k["revision"]) == (project_id, nebula, revision)), None)


def _events(neb: nebula_store.Nebula) -> list[dict]:
    """The `approved` events quasar still has. Not view.load_events: it takes the nebula's lock,
    which writes a file."""
    try:
        data = records.parsed(neb.dir, ("events.json",), store.parse_json)
    except (OSError, ValueError):   # `view` begins a new file in place of a damaged one
        return []
    events = data.get("events") if isinstance(data, dict) else None
    return [e for e in events if isinstance(e, dict) and e.get("kind") == "approved" and type(e.get("n")) is int
            and times.is_utc(e.get("at"))] if isinstance(events, list) else []


def _queued(neb: nebula_store.Nebula, since: str) -> dict | None:
    """The latest `approved` event that is no older than `since`."""
    return next((e for e in reversed(_events(neb)) if times.is_utc(since) and e["at"] >= since), None)


def _delivered(event: dict) -> str | None:
    return event.get("delivered") if times.is_utc(event.get("delivered")) else None
