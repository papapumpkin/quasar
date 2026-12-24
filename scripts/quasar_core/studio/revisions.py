"""Studio's record of every version of a plan, kept as markdown sections, so that it can say what
changed since the person last reviewed it, also when no page was open meanwhile.

A nebula's revisions are in `$QUASAR_HOME/studio/revisions/<project>/<nebula>/`: a file for each,
named by the spec's fingerprint, and `index.json` with their order and the reviewed one."""

from __future__ import annotations

import contextlib
import difflib
import re
import threading
from pathlib import Path

from quasar_core import core
from quasar_core import nebula_store
from quasar_core import spectext
from quasar_core import view
from quasar_core.studio import StudioError
from quasar_core.studio import capture
from quasar_core.studio import config
from quasar_core.studio import state
from quasar_core.studio import store
from quasar_core.studio import watching

EVERY = 2     # seconds between two looks for new revisions
KEPT = 50     # the newest revisions kept; the reviewed one and those comments name stay too
FACTS = "phase_facts"   # the generated section's id; no heading gives one with an underscore
FACTS_FORM = 3          # of what that section lists; revisions stored in another form can't be compared by it
# The frontmatter that a section shows, with the kind of value it can show. Anything else is a fact.
SHOWN = {"nebula": {"title": str, "base": str, "setup": list, "checks": list},
         "phase": {"id": str, "title": str, "depends_on": list, "checks": list, "proof": list}}
HEADING = re.compile(r"#{2,3} [^\n]*")


def content(page: dict) -> dict:
    """What a revision keeps of `Snapshots.spec`'s page: the sections that are the spec, with ids
    that a run's results can't shift."""
    cards = {f"phase-{phase['id']}" for phase in page["phases"]}
    taken: set[str] = set()
    paths: dict[str | None, str] = {}
    sections = []
    for s in page["sections"]:
        if not s.get("spec", True):
            continue
        card = s["id"] in cards
        unique, n = s["stem"], 2
        while unique in (taken if card else taken | cards):
            unique, n = f"{s['stem']}-{n}", n + 1
        taken.add(unique)
        paths[unique] = s["path"]
        parts = [p if isinstance(p, str) else f"{p['summary']}\n\n{p['body']}" for p in s["parts"]
                 if isinstance(p, str) or "summary" in p]
        if parts and HEADING.fullmatch(parts[0]):   # `title` says it, and a phase's has its number
            del parts[0]
        sections.append({"id": unique, "title": s["path"].removeprefix(f"{paths.get(s['parent'])} › "),
                         "path": s["path"], "parent": s["parent"], "card": card, "text": "\n\n".join(parts)})
    first = next((i for i, s in enumerate(sections) if s["card"]), len(sections))
    sections.insert(first, {"id": FACTS, "title": "Phase facts", "path": "Phase facts", "parent": None,
                            "card": False, "form": FACTS_FORM, "text": _facts(page)})
    return {"revision": page["fingerprint"], "sections": sections, "warnings": page["warnings"]}


def _facts(page: dict) -> str:
    base = f"`{page['base']}`" if page["base"] else "not set, so the branch checked out when the run starts"
    given = page["frontmatter"]
    lines = [f"- Base: {base}", *(f"- {fact}" for fact in _unshown(given["nebula"], "nebula"))]
    for p in page["phases"]:
        lines.append(f"- `{p['id']}`: {p['title']} · depends on {', '.join(f'`{d}`' for d in p['deps']) or 'none'} · "
                     + ("lands" if p["lands"] else "does not land"))
        lines += [f"  - {fact}" for fact in _unshown(given["phases"][p["id"]], "phase")]
    return "\n".join(lines)


def _unshown(meta: dict, kind: str) -> list[str]:
    """The frontmatter that no section shows as it is, an entry each."""
    return [f"`{key}`: " + (f"[{', '.join(f'`{v}`' for v in value)}]" if isinstance(value, list) else f"`{value}`" if value else "")
            for key, value in meta.items() if not (value and isinstance(value, SHOWN[kind].get(key, ())))]


def _lines(section: dict) -> list[str]:
    """A section's lines without what is only spacing."""
    return [line if code else line.rstrip() for line, code in spectext.code_marked(section["text"])
            if code or line.strip()]


def facts_comparable(old: list[dict], new: list[dict]) -> bool:
    """Whether both revisions list their facts in the same form."""
    return len({s.get("form") for s in [*old, *new] if s["id"] == FACTS}) <= 1


def changes(old: list[dict], new: list[dict]) -> list[dict]:
    """What differs between the sections of two revisions, in page order. A section taken out
    stands after the one it followed. A phase's heading alone is no entry: Phase facts names it.
    Facts are left out unless `facts_comparable`."""
    if not facts_comparable(old, new):
        old, new = ([s for s in sections if s["id"] != FACTS] for sections in (old, new))
    before, after = {s["id"]: s for s in old}, {s["id"]: s for s in new}
    order, previous = list(after), None
    for sid in before:
        if sid not in after:
            order.insert(order.index(previous) + 1 if previous else 0, sid)
        previous = sid
    found = []
    for sid in order:
        was, now = before.get(sid), after.get(sid)
        shown = now or was
        a, b = _lines(was) if was else [], _lines(now) if now else []
        if (a == b) if was and now else (shown["card"] and not a and not b):
            continue
        found.append({"section": sid, "path": shown["path"], "lines": _diff(a, b),
                      "kind": "changed" if was and now else "added" if now else "removed"})
    return found


def _diff(a: list[str], b: list[str]) -> list[dict]:
    lines = []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            lines += [{"op": " ", "text": text} for text in a[a1:a2]]
        else:
            lines += [{"op": "-", "text": text} for text in a[a1:a2]] + [{"op": "+", "text": text} for text in b[b1:b2]]
    return lines


class Shelf:
    """One nebula's revisions, while `Revisions.open` holds their lock. `current` is the content
    of the spec as it is now, None without one; `stale` says why it isn't the latest."""

    def __init__(self, project: dict, nebula: str, home: Path, spec: dict):
        self.home, self.project, self.nebula = home, project, nebula
        self.stale = spec["stale"]
        self.current = content(spec["page"]) if spec["page"] else None
        index = store.read_json("index.json", {"path": project["path"], "order": [], "first": None, "reviewed": None}, home)
        if (not isinstance(index, dict) or not isinstance(index.get("order"), list)
                or not all(isinstance(r, str) for r in [*index["order"], index.get("first") or "", index.get("reviewed") or ""])):
            raise StudioError("unavailable", f"Studio's record of {nebula}'s versions is damaged; "
                                             "remove its index.json to begin a new one")
        own = index.get("path") == project["path"]   # a removed project's id can be given again
        self.order = [r for r in index["order"] if own and self._file(r).exists()]
        self.first, self.reviewed = (index.get(k) if index.get(k) in self.order else None for k in ("first", "reviewed"))
        if self.current and not self.stale and not spec["busy"] and self.order[-1:] != [self.current["revision"]]:
            self._add(self.current)

    def _file(self, revision: str) -> Path:
        return self.home / f"{revision}.json"

    def _add(self, made: dict) -> None:
        """Make this the newest revision. One stored before isn't copied."""
        revision = made["revision"]
        if revision in self.order:
            self.order.remove(revision)
        else:
            store.write_json(self._file(revision).name, made, self.home)
        self.order.append(revision)
        self.first = self.first or revision
        named = self._named_by_comments() if len(self.order) > KEPT else None
        if named is not None:
            keep = {*self.order[-KEPT:], self.reviewed or self.first, *named}
            self.order = [r for r in self.order if r in keep]
        self._save()
        for path in self.home.glob("*.json"):
            if path.stem not in (*self.order, "index"):
                path.unlink()

    def _named_by_comments(self) -> set[str] | None:
        """None when the comments can't be read, so there is no telling."""
        try:
            neb = nebula_store.Nebula(self.nebula, repo=self.project["path"])
            return {c["revision"] for c in comments_of(neb) if isinstance(c.get("revision"), str)}
        except (core.QuasarError, OSError):
            return None

    def _save(self) -> None:
        store.write_json("index.json", {"path": self.project["path"], "order": self.order, "first": self.first,
                                        "reviewed": self.reviewed}, self.home)

    def read(self, revision) -> dict:
        if self.current and revision == self.current["revision"]:
            return self.current
        if revision not in self.order:
            raise StudioError("not-found", "Studio has no such version of this plan")
        return store.read_json(self._file(revision).name, None, self.home)

    def section(self, revision, section_id) -> dict:
        found = next((s for s in self.read(revision)["sections"] if s["id"] == section_id), None)
        if found is None:
            raise StudioError("not-found", "that version of the plan has no such section")
        return found

    def require_stored(self, revision) -> None:
        if revision not in self.order:
            raise StudioError("not-found", "Studio has no such version of this plan")

    def mark(self, revision: str) -> None:
        """The person has reviewed this revision."""
        self.require_stored(revision)
        if self.reviewed != revision:
            self.reviewed = revision
            self._save()


def comments_of(neb: nebula_store.Nebula) -> list[dict]:
    try:
        found = view.load_comments(neb)
    except (view.ViewError, OSError, ValueError, RecursionError):   # the last: nested too deeply
        found = [None]
    if not all(capture.comment_readable(c) for c in found):
        raise StudioError("unavailable", "comments.json in the nebula's folder is damaged; fix or remove it")
    return found


class Revisions:
    def __init__(self, snapshots: state.Snapshots):
        self.snapshots = snapshots
        self._seen: dict[tuple[str, str, str], str] = {}   # by project and nebula, what `look` stored last

    @contextlib.contextmanager
    def open(self, project_id: str, nebula: str):
        """The nebula's `Shelf`, with its current revision stored first when that can be."""
        spec = self.snapshots.spec(project_id, nebula)   # refuses what is no nebula's name
        project = config.project(project_id)
        home = store.studio_home()
        for part in ("revisions", project["id"], nebula):
            home = store.made_home(home) / part
        with store.locked("index", home):
            yield Shelf(project, nebula, home, spec)

    def watch(self, stopping: threading.Event, log=lambda line: None) -> None:
        watching.watch(self.look, stopping, EVERY, log)

    def look(self) -> None:
        """Store every revision that is new. What can't be read or stored now is left for the next
        time, and keeps no other nebula waiting."""
        unexpected = None
        for project in config.projects():
            try:
                folders = state.nebula_folders(project)
            except core.QuasarError:
                continue
            for folder in folders:
                try:
                    self._look_at(project, folder.name)
                except (core.QuasarError, OSError):
                    continue
                except Exception as e:
                    unexpected = e
        if unexpected:
            raise unexpected

    def _look_at(self, project: dict, nebula: str) -> None:
        key = project["id"], project["path"], nebula
        spec = self.snapshots.spec(project["id"], nebula)
        if spec["page"] and not spec["stale"] and spec["revision"] != self._seen.get(key):
            with self.open(project["id"], nebula) as shelf:
                if shelf.order:
                    self._seen[key] = shelf.order[-1]
