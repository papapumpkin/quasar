"""Live, read-only pictures of the projects' nebulas, kept current by looking at the files.

A half-written spec or state never replaces a good picture: that one is served again, with
`stale` saying since when and why. Reading creates and changes nothing."""

from __future__ import annotations

import contextlib
import copy
import itertools
import os
import re
import secrets
import threading
import time
from pathlib import Path

from quasar_core import core
from quasar_core import nebula_store
from quasar_core import review_doc
from quasar_core import scheduler
from quasar_core import spectext
from quasar_core import view
from quasar_core.studio import StudioError
from quasar_core.studio import capture
from quasar_core.studio import config
from quasar_core.studio import files
from quasar_core.studio import times

BOOT = secrets.token_hex(8)   # tells a restarted Studio, whose `seq` starts again, from this one
RECHECK = 0.2                 # seconds before a disagreement of state and ledger is looked at again
MAX_LOOKS = 5
_sequence = itertools.count(1)


class HeldNebula(nebula_store.Nebula):
    """A nebula read only from a capture's held files, so every reader sees the same bytes and
    none sees a file that was refused or can't be decoded."""

    def __init__(self, name: str, repo: str, captured: capture.Capture):
        super().__init__(name, repo)
        self._captured = captured
        self.dir = files.HeldPath(captured.folder, captured.files.held)
        self.phases_dir = self.dir / "phases"
        self.state_path = self.dir / "state.json"
        self.proofs_dir = self.dir / "proofs"
        self.reviews_dir = self.dir / "reviews"
        self.defects_dir = self.dir / "defects"
        self.judgements_dir = self.dir / "judgements"

    def phase_files(self) -> list[files.HeldPath]:
        return [self.phases_dir / path.name for path in self._captured.files.phase_paths]

    def load_state(self) -> dict:
        if self._captured.state is None:
            return super().load_state()
        return copy.deepcopy(self._captured.state)


class _Entry:
    """What is remembered of one nebula. Hold `lock` to look at or change it."""

    def __init__(self):
        self.lock = threading.Lock()
        self.files: files.NebulaFiles | None = None   # what `snapshot` was made from; None: look again
        self.snapshot: dict | None = None             # the last one served
        self.counts: dict[str, int] = {}              # its phase_counts
        self.page: dict | None = None                 # the page it was made from, without one: None
        self.busy = False                             # whether the spec was still changing then
        self.good: tuple[dict, dict, dict] | None = None   # the last whole snapshot, its phase_counts and page
        self.trouble_since: str | None = None


class Snapshots:
    """The snapshots of every configured project's nebulas. Safe to use from several threads."""

    def __init__(self):
        self._entries: dict[tuple[str, Path], _Entry] = {}
        self._guard = threading.Lock()

    def list_nebulas(self, project_id: str) -> list[dict]:
        project = config.project(project_id)
        root = state_folder(project)
        rows = [row for folder in nebula_folders(project) if (row := self._row(project, root, folder))]
        rows.sort(key=lambda row: row["nebula"])
        return sorted(rows, key=lambda row: row["updated_at"], reverse=True)

    def _row(self, project: dict, root: Path, folder: Path) -> dict | None:
        """One nebula's line in the list; None when its folder is gone by now."""
        entry = self._entry(project, folder)
        with entry.lock:
            try:
                self._refresh(entry, project, root, folder)
                snapshot, counts = entry.snapshot, entry.counts
            except StudioError as e:
                if e.code == "not-found":
                    return None
                if e.code != "refused":
                    raise
                try:
                    updated = _utc(folder.stat().st_mtime_ns)
                except FileNotFoundError:
                    return None
                entry.trouble_since = entry.trouble_since or _now()
                snapshot = {**_blank(project, folder.name, updated), "stage": "unreadable",
                            "stale": {"since": entry.trouble_since, "reason": str(e)}}
                counts = _count([])
        approval = snapshot["doc"]["approval"] if snapshot["doc"] else {"status": "none", "at": None}
        return copy.deepcopy({**{key: snapshot[key] for key in (
            "project", "nebula", "title", "stage", "updated_at", "stale")},
            "phase_counts": counts, "approval": approval})

    def get(self, project_id: str, nebula: str) -> dict:
        with self._current(project_id, nebula) as entry:
            return copy.deepcopy(entry.snapshot)

    def spec(self, project_id: str, nebula: str) -> dict:
        """The spec behind the snapshot `get` gives: its `revision`, `stale`, whether it was still
        `busy` changing, and its `page`, None when there is none to show. Being made from files held in
        memory, the page shows exactly what its fingerprint covers. It is that of
        `review_doc.nebula_page` with the spec's `base`, `warnings` and `frontmatter`; don't change it."""
        with self._current(project_id, nebula) as entry:
            return {"revision": entry.snapshot["revision"], "stale": copy.copy(entry.snapshot["stale"]),
                    "busy": entry.busy, "page": entry.page}

    @contextlib.contextmanager
    def _current(self, project_id: str, nebula: str):
        """The nebula's entry, brought up to date and with its lock held."""
        if (not isinstance(nebula, str) or not core.NAME_RE.fullmatch(nebula)
                or nebula in core.RESERVED):
            raise StudioError("invalid", f"{nebula!r} is not a nebula name")
        project = config.project(project_id)
        root = state_folder(project)
        folder = root / nebula
        if folder.is_symlink():
            raise StudioError("refused", f"the folder of {nebula} is a symlink, so it isn't read")
        entry = self._entry(project, folder)
        with entry.lock:
            self._refresh(entry, project, root, folder)
            yield entry

    def _entry(self, project: dict, folder: Path) -> _Entry:
        """The folder is part of the key because a removed project's id can be given again."""
        key = (project["id"], folder)
        with self._guard:
            if folder.is_dir():
                return self._entries.setdefault(key, _Entry())
        self._gone(key)

    def _gone(self, key: tuple[str, Path]) -> None:
        """Forget a nebula whose folder is gone, and say so."""
        with self._guard:
            self._entries.pop(key, None)
        raise StudioError("not-found", f"there is no nebula {key[1].name!r} in this project")

    def _refresh(self, entry: _Entry, project: dict, root: Path, folder: Path) -> None:
        """Bring the entry's snapshot up to date with the files. Hold its lock."""
        if entry.files and entry.files.current() and folder.is_dir():
            if entry.snapshot["stale"] is None:
                entry.snapshot["captured_at"] = _now()
            return
        entry.files = None
        try:
            self._build(entry, project, root, folder)
        except FileNotFoundError:   # the folder itself went away while it was read
            self._gone((project["id"], folder))

    def _build(self, entry: _Entry, project: dict, root: Path, folder: Path) -> None:
        # Commands save state.json and then append to the ledger, so the two can disagree for
        # a moment. Only a disagreement a second look finds again is reported.
        seen: set[str] = set()
        for look in range(MAX_LOOKS):
            if look:
                time.sleep(RECHECK)
            captured = capture.Capture(root, folder)
            if not folder.is_dir():
                self._gone((project["id"], folder))
            reason = captured.trouble
            if entry.good and captured.busy:
                reason = reason or "the spec is still being written"
            elif entry.good and captured.empty:
                reason = reason or "nebula.md is missing"
            if reason:
                self._serve_trouble(entry, project, captured, reason)
                return
            if captured.empty:
                snapshot = {**_blank(project, folder.name, _utc(captured.files.newest_ns())), "stage": "empty"}
                entry.trouble_since = None
                entry.page, entry.busy = None, captured.busy
                # Its time is the folder's, which no file's signature covers: look again.
                self._publish(entry, snapshot, _count([]), None)
                return
            picture = _Picture(project, folder.name, captured)
            settled = not captured.busy
            disputed = picture.disputed()
            if disputed <= seen:
                break
            unconfirmed, seen = disputed - seen, disputed
        else:
            picture.settle_by_status(unconfirmed)
            settled = False
        snapshot, counts = picture.snapshot(), picture.phase_counts()
        entry.trouble_since = None
        entry.page, entry.busy = picture.page, captured.busy
        self._publish(entry, snapshot, counts, captured.files if settled else None)
        entry.good = entry.snapshot, counts, picture.page

    def _serve_trouble(self, entry: _Entry, project: dict, captured: capture.Capture, reason: str) -> None:
        entry.trouble_since = entry.trouble_since or _now()
        stale = {"since": entry.trouble_since, "reason": reason}
        if entry.good:
            snapshot, counts, entry.page = entry.good
        else:
            snapshot = {**_blank(project, captured.folder.name, _utc(captured.files.newest_ns())),
                        "stage": "unreadable"}
            counts, entry.page = _count([]), None
        entry.busy = captured.busy
        self._publish(entry, {**snapshot, "stale": stale}, counts, None if captured.busy else captured.files)

    def _publish(self, entry: _Entry, snapshot: dict, counts: dict, made_from) -> None:
        """Serve `snapshot`, with a new `seq` when it says anything new."""
        def content(s: dict | None) -> dict | None:
            return s and {k: v for k, v in s.items() if k not in ("seq", "captured_at")}
        same = content(entry.snapshot) == content(snapshot)
        snapshot["seq"] = entry.snapshot["seq"] if same else next(_sequence)
        entry.snapshot, entry.counts, entry.files = snapshot, counts, made_from


class _Picture:
    """One whole capture of a nebula, worked out into a snapshot."""

    def __init__(self, project: dict, name: str, captured: capture.Capture):
        self.project, self.captured = project, captured
        try:
            self.neb = HeldNebula(name, project["path"], captured)
        except (core.QuasarError, OSError) as e:
            raise StudioError("unavailable", f"the repository of {project['label']} can't be read") from e
        self.meta, self.phases, self.errors, self.warnings = self.neb.load_spec()
        self.page: dict | None = None   # what `snapshot` was made from
        self.order = sorted(self.phases, key=lambda pid: self.phases[pid]["file"])
        captured.read_rest(self.order)
        self.state = self.neb.synced_state(self.phases)
        self.statuses = {pid: self.state["phases"][pid]["status"] for pid in self.order}
        self.actions, self.blocked_by = self._decide()

    def _decide(self) -> tuple[dict[str, str | None], dict[str, list[str]]]:
        """Each phase's action, and the dependencies a blocked one waits for."""
        if self.errors:
            return dict.fromkeys(self.order), {}
        events = self.captured.events
        if events is None:
            actions = {pid: self._status_action(pid) for pid in self.order}
            done = {pid for pid in self.order if actions[pid] == "done"}
        else:
            recorded = self.state["phases"]
            decided = scheduler.next_actions(
                scheduler.specs_of(self.phases), events, self.neb.name,
                retry_phases={pid for pid, ph in recorded.items()
                              if ph["status"] == "pending" and ph.get("restart_pending")},
                isolated=self.state.get("coder_runtime") == "sbx")
            done = {a["phase"] for a in decided if a["action"] == "done"}
            actions = {a["phase"]: a["action"]
                       for a in scheduler.with_state(decided, self.statuses, self.neb.name)
                       if a["phase"] != scheduler.FINAL}
        return actions, {pid: [d for d in self.phases[pid]["depends_on"] if d not in done]
                         for pid in self.order if actions[pid] == "blocked"}

    def _status_action(self, pid: str) -> str:
        """A phase's action by state.json alone."""
        ready = nebula_store.ready_phases(self.phases, self.state)
        return {"passed": "done", "spec-defect": "fix-spec", "running": "wait"}.get(
            self.statuses[pid], "start" if pid in ready else "blocked")

    def disputed(self) -> set[str]:
        return {pid for pid, action in self.actions.items() if action == "check-state"}

    def settle_by_status(self, phase_ids: set[str]) -> None:
        """Take these phases' actions from state.json, their disagreement being unconfirmed."""
        for pid in phase_ids:
            self.actions[pid] = self._status_action(pid)
            if self.actions[pid] == "blocked":
                self.blocked_by[pid] = [d for d in self.phases[pid]["depends_on"]
                                        if self.statuses[d] != "passed"]

    def _all_statuses(self) -> list[str]:
        """The status of every phase file's phase. One that doesn't parse has the status
        recorded for its id, so an error in a file doesn't make its phase disappear."""
        parsed = {phase["file"] for phase in self.phases.values()}
        recorded = (self.captured.state or {"phases": {}})["phases"]
        statuses = list(self.statuses.values())
        for path in self.captured.files.phase_paths:
            if path.name not in parsed:
                named = re.search(r"^id:\s*[\"']?([a-z0-9-]+)", self.captured.files.held[path].decode(), re.M)
                pid = named.group(1) if named else re.sub(r"^\d+-", "", path.stem)
                known = recorded.get(pid) if pid not in self.phases else None
                statuses.append(known["status"] if known else "pending")
        return statuses

    def phase_counts(self) -> dict[str, int]:
        return _count(self._all_statuses())

    def _stage(self, approval: str) -> str:
        statuses, events = self._all_statuses(), self.captured.events
        if statuses and set(statuses) == {"passed"}:
            return "finished"
        if "spec-defect" in statuses or {"review-cap", "check-state"} & set(self.actions.values()):
            return "needs-planner"
        if (set(statuses) - {"pending"} if events is None
                else any(e.get("event") == "start" for e in events)):
            return "running"
        return "approved" if approval == "current" else "draft"

    def _next(self) -> str | None:
        if self.errors or set(self.statuses.values()) != {"passed"}:
            return None
        reviewed = any(e.get("event") == "review" and e.get("phase") == scheduler.FINAL
                       and e.get("verdict") == "pass" for e in self.captured.events or ())
        return None if reviewed else "final-review"

    def _run(self) -> dict[str, dict]:
        run = {}
        for pid in self.order:
            recorded = self.state["phases"][pid]
            counts = recorded.get("counts") or {}
            run[pid] = {"status": self.statuses[pid], "action": self.actions[pid],
                        "blocked_by": self.blocked_by.get(pid, []), "commit": recorded.get("commit"),
                        "counts": {key: counts.get(key, 0) for key in core.COUNTS},
                        "note": recorded.get("note")}
        return run

    def _build_page(self, open_comments: int) -> dict:
        own = {pid: spectext.parse_frontmatter((self.neb.phases_dir / self.phases[pid]["file"]).read_text())[0]
               for pid in self.order}
        self.page = {**review_doc.nebula_page(self.neb, open_comments), "base": self.meta.get("base"),
                     "warnings": self.warnings, "frontmatter": {"nebula": self.meta, "phases": own}}
        return self.page

    def snapshot(self) -> dict:
        captured = self.captured
        doc = view.build_doc(self._build_page, captured.comments)
        stage, finished_at = self._stage(doc["approval"]["status"]), _finished_at(captured.events)
        degraded = list(captured.degraded)
        if stage == "finished" and captured.events is not None and finished_at is None:
            degraded.append({"part": "ledger", "reason": "it doesn't say when the last phase landed"})
        return {**_blank(self.project, self.neb.name, _utc(captured.files.newest_ns())),
                "title": doc["title"] if doc["title"] and isinstance(doc["title"], str) else self.neb.name,
                "revision": doc["fingerprint"], "stage": stage, "finished_at": finished_at,
                "errors": self.errors, "degraded": degraded, "doc": doc, "run": self._run(),
                "next": self._next(), "comments": captured.comments}


def _blank(project: dict, name: str, updated_at: str) -> dict:
    """The snapshot of a nebula nothing is known of but its name."""
    return {"project": project["id"], "nebula": name, "title": name, "revision": None, "seq": 0,
            "boot": BOOT, "captured_at": _now(), "updated_at": updated_at, "stale": None,
            "stage": "empty", "finished_at": None, "errors": [], "degraded": [], "doc": None,
            "run": {}, "next": None, "comments": []}


def state_folder(project: dict) -> Path:
    """Where quasar keeps the project's nebulas. Raises when its repository is gone."""
    repo = Path(project["path"])
    if not os.path.lexists(repo / ".git"):
        raise StudioError("unavailable", f"the repository of {project['label']} isn't where it was added from any more")
    return nebula_store.quasar_home() / nebula_store.repo_key(repo)


def nebula_folders(project: dict) -> list[Path]:
    try:
        return [f for f in nebula_store.nebula_dirs(state_folder(project))
                if core.NAME_RE.fullmatch(f.name) and not f.is_symlink()]
    except OSError as e:
        raise StudioError("unavailable", f"the nebulas of {project['label']} can't be listed: {e.strerror}")


def _count(statuses: list[str]) -> dict[str, int]:
    return {status: statuses.count(status) for status in ("passed", "running", "spec-defect", "pending")}


def _finished_at(events: list[dict] | None) -> str | None:
    """When the latest phase landed, or passed without landing."""
    landed = [e.get("ts") for e in events or () if e.get("event") == "land"
              and e.get("outcome") in ("landed", "passed-no-land")]
    return landed[-1] if landed and times.is_utc(landed[-1]) else None


def _utc(ns: int) -> str:
    return times.utc(ns // 1_000_000_000)


def _now() -> str:
    return times.utc(time.time())
