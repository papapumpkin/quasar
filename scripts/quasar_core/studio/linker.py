"""Which nebulas belong to which session, found through the terminal each was planned in.

`quasar dir` records a new nebula's Rex terminal in its `origin.json`. A nebula that no binding
holds is linked to the binding of its project whose session has that terminal. A nebula without
such a record is only offered to the person."""

from __future__ import annotations

import calendar
import threading
import time
from pathlib import Path

from quasar_core import core
from quasar_core.studio import StudioError
from quasar_core.studio import config
from quasar_core.studio import files
from quasar_core.studio import rex
from quasar_core.studio import sessions
from quasar_core.studio import state
from quasar_core.studio import store
from quasar_core.studio import watching

EVERY = 2          # seconds between two looks for new nebulas
ASK_AGAIN = 30     # seconds before Rex is asked again about a terminal of no linked session


def nebula_folder(project: dict, nebula: str) -> Path:
    found = next((f for f in state.nebula_folders(project) if f.name == nebula), None)
    if found is None:
        raise StudioError("not-found", f"there is no nebula {nebula!r} in this project")
    return found


def origin_block(folder: Path) -> str | None:
    """The Rex terminal a nebula was planned in, or None without a usable record of it."""
    try:
        data = files.NebulaFiles(folder.parent, folder).read(folder / "origin.json")
        record = store.parse_json(data or b"null")
    except (StudioError, OSError, ValueError):
        return None
    block = record.get("rex_block") if isinstance(record, dict) else None
    return block if rex.is_block(block) else None


def _held(bindings: list[dict], project: dict) -> set[str]:
    return {name for b in bindings if sessions.same_project(b, project) for name in b["nebulas"]}


def offered(bindings: list[dict], binding: dict) -> list[str]:
    """The nebulas the person may want to link to a binding: those of its project that no binding
    holds, that don't say where they were planned, and that are newer than the binding."""
    project = next((p for p in config.projects() if sessions.same_project(binding, p)), None)
    if project is None or binding["session_id"] is None:
        return []
    held = _held(bindings, project)
    since = calendar.timegm(time.strptime(binding["created_at"], sessions.TIME))
    try:
        return [f.name for f in state.nebula_folders(project)
                if f.name not in held and origin_block(f) is None and _made(f) >= since]
    except (core.QuasarError, OSError):   # the lists of nebulas say what is wrong with the project
        return []


def _made(folder: Path) -> float:
    """When a folder was made. Where the system doesn't record that, the oldest change in it."""
    own = folder.stat()
    if hasattr(own, "st_birthtime"):
        return own.st_birthtime
    return min([own.st_mtime, *(path.stat().st_mtime for path in folder.iterdir())])


class Linker:
    def __init__(self, provider: rex.Rex, bindings: sessions.Sessions, clock=time.monotonic):
        self.rex, self.sessions, self.clock = provider, bindings, clock
        # By terminal: when Rex was asked about it, and its session, which no binding had.
        self._elsewhere: dict[str, tuple[float, str | None]] = {}

    def watch(self, stopping: threading.Event, log=lambda line: None) -> None:
        watching.watch(self.link_new, stopping, EVERY, log)

    def link_new(self) -> None:
        """Link every nebula that a bound session is found to have planned. What can't be read
        or asked is left for the next time: the screens say what is wrong with it."""
        try:
            bindings, projects = self.sessions.all(), config.projects()
        except StudioError:
            return
        for project in projects:
            # A record names a terminal of this machine.
            bound = {b["session_id"]: b for b in reversed(bindings) if sessions.same_project(b, project)
                     and b["session_id"] and b["endpoint"] is None}
            try:
                if bound:
                    self._link_project(project, bound, _held(bindings, project))
            except rex.SessionError:
                return   # Rex doesn't answer, so it won't for the other projects either
            except (core.QuasarError, OSError):
                continue

    def _link_project(self, project: dict, bound: dict[str, dict], held: set[str]) -> None:
        for folder in state.nebula_folders(project):
            block = None if folder.name in held else origin_block(folder)
            if block is None:
                continue
            asked, session_id = self._elsewhere.get(block, (None, None))
            if asked is not None and session_id not in bound and self.clock() - asked < ASK_AGAIN:
                continue
            session_id = self.rex.session_of_block(block)
            self._elsewhere[block] = self.clock(), session_id
            binding = bound.get(session_id)
            if binding and binding["host_id"] in (None, self.rex.status()["host_id"]):
                self.sessions.adopt_nebula(binding["id"], folder.name, session_id)
