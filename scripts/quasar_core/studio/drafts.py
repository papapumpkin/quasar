"""Drafts of experiments that a person writes from a finding. Each is a file of its own in
`$QUASAR_HOME/studio/drafts/`. A draft starts nothing and is sent nowhere."""

from __future__ import annotations

import re
import secrets
import time

from quasar_core.studio import StudioError
from quasar_core.studio import dream
from quasar_core.studio import store
from quasar_core.studio import times

MAX_CHARS = 10_000
ID = re.compile(r"d-[0-9a-f]{12}")
FIELDS = ("id", "request_id", "project", "finding", "finding_title", "text", "updated_at")


def _home():
    return store.studio_home() / "drafts"


def _read(draft_id: str) -> dict:
    missing = StudioError("not-found", "there is no such draft")
    if not ID.fullmatch(draft_id):
        raise missing
    kept = store.read_json(f"{draft_id}.json", None, _home())
    if kept is None:
        raise missing
    if not isinstance(kept, dict) or not all(isinstance(kept.get(key), str) for key in FIELDS) or kept["id"] != draft_id:
        raise StudioError("unavailable", f"Studio's draft {draft_id} is damaged; delete it")
    return kept


def _every() -> tuple[list[dict], list[str]]:
    """(the drafts, newest first; what is wrong with those that can't be read)"""
    found, messages = [], []
    for path in sorted(_home().glob("d-*.json")):
        if not ID.fullmatch(path.stem):
            continue
        try:
            found.append(_read(path.stem))
        except StudioError as e:
            if e.code != "not-found":   # else deleted meanwhile
                messages.append(f"{e}.")
    return sorted(found, key=lambda d: d["updated_at"], reverse=True), messages


def of_project(project_id: str) -> dict:
    found, messages = _every()
    return {"drafts": [d for d in found if d["project"] == project_id], "messages": messages}


def _text(text) -> str:
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_CHARS:
        raise StudioError("invalid", f"a draft is a text of 1 to {MAX_CHARS} characters")
    return text


def _save(draft: dict) -> dict:
    draft["updated_at"] = times.utc(time.time())
    store.write_json(f"{draft['id']}.json", draft, _home())
    return draft


def create(request_id, project: dict, finding_id, text) -> dict:
    """A new draft, or the one this request made before."""
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", request_id):
        raise StudioError("invalid", "a request ID is 1 to 64 letters, digits and hyphens")
    _text(text)
    with store.locked("drafts"):
        made = next((d for d in _every()[0] if d["request_id"] == request_id), None)
        if made:
            return made
        title = dream.known(project, finding_id)["title"]
        return _save({"id": f"d-{secrets.token_hex(6)}", "request_id": request_id, "project": project["id"],
                      "finding": finding_id, "finding_title": title, "text": text})


def edit(draft_id: str, text) -> dict:
    _text(text)
    with store.locked("drafts"):
        return _save({**_read(draft_id), "text": text})


def delete(draft_id: str) -> None:
    """Delete a draft, a damaged one too."""
    with store.locked("drafts"):
        path = _home() / f"{draft_id}.json"
        if not ID.fullmatch(draft_id) or not path.exists():
            raise StudioError("not-found", "there is no such draft")
        path.unlink()
