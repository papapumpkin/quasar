"""One reading of a nebula folder: its spec once nobody is writing it, then everything the
snapshot shows beside it, with what couldn't be read named in `degraded`."""

from __future__ import annotations

import time
from pathlib import Path

from quasar_core import core
from quasar_core import review_records
from quasar_core.studio import StudioError
from quasar_core.studio import files
from quasar_core.studio import store

SETTLED = 0.2      # a spec file last modified this many seconds ago counts as written
MAX_SETTLING = 1.0   # the longest a reading waits for the spec to settle, in seconds


class Capture:
    """`trouble` says why the spec or state is half written, or is None. `busy` says that the
    spec was still changing when the wait ran out."""

    def __init__(self, root: Path, folder: Path):
        self.folder = folder
        self.degraded: list[dict] = []
        self.comments: list[dict] = []
        self.events: list[dict] | None = None   # None without a ledger that can be read
        self.state: dict | None = None          # None without a state.json
        self.files, self.busy, failure = _settled_spec(root, folder)
        self.trouble = failure or self._spec_trouble() or self._read_state()

    @property
    def empty(self) -> bool:
        """No nebula.md, phase file or state: a folder nobody has written a nebula in yet."""
        return not self.files.held and self.state is None

    def _spec_trouble(self) -> str | None:
        for path in [self.folder / "nebula.md", *self.files.phase_paths]:
            name = path.relative_to(self.folder)
            if path not in self.files.held:
                if path.name == "nebula.md":
                    continue   # judged with the state, in _read_state
                return f"{name} disappeared while it was read"
            try:
                text = self.files.held[path].decode()
            except UnicodeDecodeError:
                return f"{name} isn't valid UTF-8 text; it may be half written"
            lines = [line.strip() for line in text.splitlines()]
            if not any(lines):
                return f"{name} is empty"
            if lines[0] == "---" and "---" not in lines[1:]:
                return f"{name} is cut off: its frontmatter has no closing '---'"
        return None

    def _read_state(self) -> str | None:
        """Read state.json; what is wrong with it, or with a missing nebula.md."""
        try:
            data = self.files.read(self.folder / "state.json")
        except OSError as e:
            return f"state.json can't be read: {e.strerror}"
        if data is not None:
            try:
                state = store.parse_json(data)
            except ValueError:
                return "state.json isn't complete JSON; it may be half written"
            if not state_readable(state):
                return "state.json doesn't hold a nebula's state"
            self.state = state
        if self.folder / "nebula.md" not in self.files.held and not self.empty:
            return "nebula.md is missing"
        return None

    def read_rest(self, phase_ids: list[str]) -> None:
        """Read what the snapshot shows beside the spec and state. A damaged file costs only
        its own part."""
        self._read_comments()
        data = self._optional(self.folder / "ledger.jsonl", "ledger")
        if data is not None:
            self.events, _ = self._records(data, "ledger", event_readable)
        for pid in phase_ids:
            for kind in ("reviews", "proofs"):
                self._text(self.folder / kind / f"{pid}.md", f"{kind}/{pid}")
            path = self.folder / "judgements" / f"{pid}.jsonl"
            data = self._optional(path, f"judgements/{pid}")
            if data is not None:
                _, lines = self._records(data, f"judgements/{pid}", review_records._judgement_readable)
                self.files.held[path] = "\n".join(lines).encode()
            self._read_defect_report(pid)

    def _degrade(self, part: str, reason: str) -> None:
        self.degraded.append({"part": part, "reason": reason})

    def _optional(self, path: Path, part: str) -> bytes | None:
        try:
            return self.files.read(path)
        except StudioError as e:
            self._degrade(part, str(e))
        except OSError as e:
            self._degrade(part, f"{path.name} can't be read: {e.strerror}")
        return None

    def _text(self, path: Path, part: str) -> bool:
        """Hold a text file; whether it can be shown."""
        data = self._optional(path, part)
        if data is None:
            return False
        try:
            data.decode()
        except UnicodeDecodeError:
            del self.files.held[path]
            self._degrade(part, f"{path.name} isn't valid UTF-8 text")
            return False
        return True

    def _records(self, data: bytes, part: str, readable) -> tuple[list[dict], list[str]]:
        """The readable JSON lines of `data`, parsed and as text. The rest are counted."""
        records, lines, bad = json_lines(data, readable)
        if bad:
            self._degrade(part, f"{bad} line{'' if bad == 1 else 's'} couldn't be read")
        return records, lines

    def _read_comments(self) -> None:
        # Not view.load_comments: it takes the nebula's lock, which creates a file.
        data = self._optional(self.folder / "comments.json", "comments")
        if data is None:
            return
        try:
            stored = store.parse_json(data)
        except ValueError:
            stored = None
        if not isinstance(stored, dict) or not isinstance(stored.get("comments"), list):
            self._degrade("comments", "comments.json is damaged")
            return
        self.comments = [c for c in stored["comments"] if comment_readable(c)]
        bad = len(stored["comments"]) - len(self.comments)
        if bad:
            self._degrade("comments", f"{bad} comment{'' if bad == 1 else 's'} couldn't be read")

    def _read_defect_report(self, pid: str) -> None:
        """Hold the defect report state.json names for a phase, or take the name out of the
        state, so that no reader follows it."""
        phase = (self.state or {"phases": {}})["phases"].get(pid, {})
        report = phase.get("defect_report")
        if report is None:
            return
        part = f"defects/{pid}"
        if not isinstance(report, str) or "\0" in report:
            self._degrade(part, "the report's path in state.json isn't a path")
        elif self._text(self.folder / report, part):
            return
        elif not any(d["part"] == part for d in self.degraded):
            self._degrade(part, "the report state.json names is missing")
        del phase["defect_report"]


def _settled_spec(root: Path, folder: Path) -> tuple[files.NebulaFiles, bool, str | None]:
    """(the spec's files, whether they were still changing, why one couldn't be read). A file
    modified a moment ago may be half written, so it is read again once it has settled."""
    deadline = time.monotonic() + MAX_SETTLING
    while True:
        found = files.NebulaFiles(root, folder)
        failure = None
        path = folder / "phases"
        try:
            found.phase_paths = found.list_phases()
            for path in [folder / "nebula.md", *found.phase_paths]:
                found.read(path)
        except OSError as e:
            failure = f"{path.relative_to(folder)} can't be read: {e.strerror}"
        now = time.time()
        ages = [abs(now - ns / 1e9) for ns in map(found.modified_ns, found.signs) if ns is not None]
        young = min(ages, default=SETTLED)
        if young >= SETTLED and (failure or found.current()):
            return found, False, failure
        wait = max(SETTLED - young, 0.01)
        if time.monotonic() + wait > deadline:
            return found, True, failure
        time.sleep(wait)


def json_lines(data: bytes, readable) -> tuple[list[dict], list[str], int]:
    """The JSON lines of `data` that `readable` accepts, parsed and as text, and how many others there are."""
    records, lines, bad = [], [], 0
    for line in data.decode(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            record = store.parse_json(line)
        except ValueError:
            record = None
        if readable(record):
            records.append(record)
            lines.append(line)
        else:
            bad += 1
    return records, lines, bad


def state_readable(state) -> bool:
    """Whether state.json has the shape quasar's readers rely on."""
    if not isinstance(state, dict) or not isinstance(state.get("phases"), dict):
        return False
    approval = state.get("approval")
    return (approval is None or isinstance(approval, dict)) and all(
        isinstance(ph, dict) and ph.get("status") in core.STATUSES
        and isinstance(ph.get("commit"), (str, type(None))) and isinstance(ph.get("note"), (str, type(None)))
        and _counts_readable(ph.get("counts")) for ph in state["phases"].values())


def _counts_readable(counts) -> bool:
    return counts is None or (isinstance(counts, dict) and all(type(n) is int for n in counts.values()))


def event_readable(event) -> bool:
    """Whether a ledger line is an event with the types the scheduler relies on."""
    if not isinstance(event, dict) or not all(
            isinstance(event.get(key), (str, type(None))) for key in ("event", "phase", "sha", "ts")):
        return False
    failed = event.get("failed_done_when")
    return not failed or (isinstance(failed, list) and all(type(n) is int for n in failed)
                          and type(event.get("round")) is int)


def comment_readable(comment) -> bool:
    return (isinstance(comment, dict) and isinstance(comment.get("id"), str)
            and isinstance(comment.get("resolved"), bool)
            and isinstance(comment.get("thread"), list) and bool(comment["thread"])
            and all(isinstance(entry, dict) and isinstance(entry.get("author"), str)
                    and isinstance(entry.get("body"), str) for entry in comment["thread"]))
