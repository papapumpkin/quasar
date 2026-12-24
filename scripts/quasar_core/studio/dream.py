"""What past nebulas taught: the entries of the lessons file and the findings that reviews of one
phase repeated, each traced to the reviews and defect reports behind it. Nothing is matched by
likeness, and nothing is written.

A source is `exact` when the entry's why line names it. It is a `candidate` when it is a failed
review of a nebula that the entry has only seen."""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import hashlib
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from quasar_core import core
from quasar_core import dream_signals
from quasar_core import gitops
from quasar_core import lessons
from quasar_core.studio import StudioError
from quasar_core.studio import evidence
from quasar_core.studio import records
from quasar_core.studio import state

MOST_REVIEWS = 50       # findings of reviews that are listed
MAX_EXCERPT = 300       # characters of a report
MAX_TEXT = 1000         # characters of a lesson or message, far more than a well-formed one has
OUTCOME_SECONDS = 15    # what git may take for all outcomes of a finding; the page waits 20
SOURCE_OF = {"lessons": "lesson", "watching": "watching", "ideas": "idea"}
EXACT = re.compile(r"(\S+) (\S+) (round|defect) ([0-9]+)")
CATCH = re.compile(r"(.*\s|)Catch:(.*)", re.S)   # the last one in an item, as agents/reviewer.md writes it
FAIL = re.compile(r"\[FAIL\]\s*", re.I)
COMMIT = re.compile(r"[0-9a-f]{40,64}")


def findings(project: dict) -> dict:
    """{"findings", "messages"}: the lessons file's entries as they stand in it, then what reviews
    found again and again, the most often found first."""
    entries, reviews, messages = _all(project)
    if len(reviews) > MOST_REVIEWS:
        messages.append(f"{len(reviews) - MOST_REVIEWS} more findings of reviews aren't listed.")
    return {"findings": entries + reviews[:MOST_REVIEWS], "messages": messages}


def finding(project: dict, id: str) -> dict:
    """One finding, with what became of the phases that its exact sources are about."""
    found = known(project, id)
    pairs = [(s["nebula"], s["phase"]) for s in found["sources"] if s["link"] == "exact"]
    return {**found, "outcomes": _outcomes(project, list(dict.fromkeys(pairs)))}


def known(project: dict, id: str) -> dict:
    """One finding without its outcomes, so without asking git."""
    entries, reviews, _ = _all(project)
    found = next((f for f in entries + reviews if f["id"] == id), None)
    if found is None:
        raise StudioError("not-found", "this finding no longer exists")
    return found


def _all(project: dict) -> tuple[list[dict], list[dict], list[str]]:
    history = _History(project)
    entries, messages = _entries(project, history)
    reviews = _repeated(history, [_rounds(f) for f in entries])
    if not history.reviewed:
        messages.append("No review of this project's nebulas can be read yet.")
    return entries, reviews, messages + history.messages


def cut(text: str, most: int = MAX_EXCERPT) -> str:
    """The text on one line, cut to `most` characters."""
    line = " ".join(text.split())
    return line if len(line) <= most else line[:most - 1].rstrip() + "…"


def _finding(id: str, source: str, title: str, seen_in: list[str], sources: list[dict], references=(), catch=None) -> dict:
    exact = [s for s in sources if s["link"] == "exact"]
    return {"id": id, "source": source, "title": title, "seen_in": seen_in,
            "occurrences": len({(s["nebula"], s["phase"]) for s in exact}),
            "round_count": sum(s["kind"] == "round" for s in exact),
            "sources": sources, "references": list(references), "catch": catch}


# -- the nebulas' records -------------------------------------------------
@dataclasses.dataclass(frozen=True)
class _Folder:
    """As much of a Nebula as `evidence` reads. Making a real one asks git."""
    dir: Path


class _History:
    """The project's nebulas and the reviews of their phases, each phase read once."""

    def __init__(self, project: dict):
        self.nebulas = {folder.name: _Folder(folder) for folder in state.nebula_folders(project)}
        self.messages: list[str] = []
        self._timelines: dict[tuple[str, str], list[dict]] = {}
        self.failed = {name: self._failed(name) for name in self.nebulas}

    @property
    def reviewed(self) -> bool:
        return any(e["kind"] == "review" and e["problem"] is None for entries in self._timelines.values() for e in entries)

    def timeline(self, nebula: str, phase: str) -> list[dict]:
        """A phase's history; empty for what is no nebula or phase, or can't be read."""
        if nebula not in self.nebulas or not core.NAME_RE.fullmatch(phase):
            return []
        key = nebula, phase
        if key not in self._timelines:
            try:
                self._timelines[key] = evidence.timeline(self.nebulas[nebula], phase)["entries"]
            except StudioError as e:
                self._timelines[key] = []
                message = f"{nebula}: {e}."
                if message not in self.messages:
                    self.messages.append(message)
        return self._timelines[key]

    def _failed(self, nebula: str) -> list[tuple[str, dict]]:
        """(phase, review) for each failed review whose report can be read, once for each round."""
        found = {}
        for phase in records.phases(self.nebulas[nebula].dir, "review"):
            for entry in self.timeline(nebula, phase):
                if entry["kind"] == "review" and entry["ok"] is False and entry["problem"] is None:
                    found[phase, entry["round"]] = entry
        return [(phase, entry) for (phase, _), entry in sorted(found.items(), key=lambda item: item[0])]

    def source(self, link: str, kind: str, nebula: str, phase: str, number: int) -> dict:
        wanted = "review" if kind == "round" else "defect"
        entry = next((e for e in reversed(self.timeline(nebula, phase))
                      if e["kind"] == wanted and e["round"] == number), None)
        available = entry is not None and entry["problem"] is None
        verdict = None if kind == "defect" or entry is None or entry["ok"] is None else "pass" if entry["ok"] else "fail"
        excerpt = "" if not available else self._defect(nebula, phase, number) if kind == "defect" else _review_excerpt(entry)
        return {"link": link, "kind": kind, "nebula": nebula, "phase": phase, "round": number, "verdict": verdict,
                "excerpt": excerpt, "available": available}

    def _defect(self, nebula: str, phase: str, number: int) -> str:
        try:
            return records.parsed(self.nebulas[nebula].dir, records.place("defect", phase, number), _defect_excerpt)
        except (OSError, UnicodeDecodeError):   # it went away since the timeline was read
            return ""


def _defect_excerpt(data: bytes) -> str:
    return cut(re.sub(r"\A\s*SPEC-DEFECT\b", "", data.decode()))


def _review_excerpt(entry: dict) -> str:
    """What a review failed for; empty for one that passed."""
    found = entry["findings"]
    texts = [FAIL.sub("", text, count=1) for text in found["failed_criteria"]] + found["blocking"]
    if not texts and found["proof_failure"] is not None:
        texts = [f"The proof: {found['proof_failure']}"]
    return cut(" ".join(texts))


# -- the lessons file -----------------------------------------------------
def _parse_lessons(data: bytes) -> tuple[list[dict], list[tuple[int, str, str]]]:
    return lessons.parse(data.decode())


def _entries(project: dict, history: _History) -> tuple[list[dict], list[str]]:
    """(a finding for each entry of the lessons file, what is wrong with the file)"""
    path = lessons.lessons_path(Path(project["path"]))
    try:
        entries, errors = records.parsed(path.parent.resolve(), (path.name,), _parse_lessons)
    except FileNotFoundError:
        return [], ["This project has no lessons file yet. The quasar:dream skill writes it."]
    except UnicodeDecodeError:
        return [], ["The lessons file isn't readable text."]
    except OSError as e:
        return [], [f"The lessons file {records.why(e)}."]
    messages = [cut(f"Lessons file, line {line}{'' if id == '-' else f', {id}'}: {text}.", MAX_TEXT) for line, id, text in errors]
    found: dict[str, dict] = {}
    for entry in entries:
        id = entry["id"]
        prefix = lessons.SECTIONS[lessons.TITLE_OF[entry["section"]]][1]
        if id == "-":   # the parser's error is all there is to say
            continue
        if id in found or not re.fullmatch(prefix + "[0-9]{1,9}", id):
            messages.append(cut(f"Lessons file, line {entry['line']}: this entry isn't listed, because its ID "
                                f"{'is taken' if id in found else 'is not valid'}: {entry['text']}", MAX_TEXT))
            continue
        found[id] = _entry(entry, history)
        gone = [cut(name) for name in entry["seen"] if name not in history.nebulas]
        if gone:
            messages.append(f"{id} was seen in {', '.join(gone)}, which this project has no folder of any more.")
    return list(found.values()), messages


def _entry(entry: dict, history: _History) -> dict:
    exact, references = {}, []
    for reference in entry["why"]["for"] if entry["why"] else []:
        if named := EXACT.fullmatch(reference):
            nebula, phase, kind, number = named[1], named[2], named[3], int(named[4])
            exact[nebula, phase, kind, number] = history.source("exact", kind, nebula, phase, number)
        else:
            references.append(cut(reference))
    possible = [history.source("candidate", "round", nebula, phase, review["round"])
                for nebula in entry["seen"] for phase, review in history.failed.get(nebula, [])
                if (nebula, phase, "round", review["round"]) not in exact]
    return _finding(entry["id"], SOURCE_OF[entry["section"]], cut(entry["text"], MAX_TEXT) or "An entry without text",
                    entry["seen"], [*exact.values(), *possible], references)


def _rounds(found: dict) -> set[tuple[str, str, int]]:
    """The reviews a finding's exact sources name."""
    return {(s["nebula"], s["phase"], s["round"]) for s in found["sources"] if s["link"] == "exact" and s["kind"] == "round"}


# -- what reviews repeat --------------------------------------------------
def _repeated(history: _History, cited: list[set]) -> list[dict]:
    """The findings of two or more reviews of one phase, unless an entry of the lessons file names
    all of those reviews."""
    groups: dict[tuple, list[tuple[dict, str]]] = {}
    for nebula, failed in history.failed.items():
        for phase, review in failed:
            for key, text in _items(review).items():
                groups.setdefault((nebula, phase, *key), []).append((review, text))
    made = []
    for (nebula, phase, *key), rounds in groups.items():
        named = {(nebula, phase, review["round"]) for review, _ in rounds}
        if len(rounds) > 1 and not any(named <= those for those in cited):
            made.append(_review_finding(history, nebula, phase, key, rounds))
    return sorted(made, key=lambda f: (-f["round_count"], f["seen_in"], f["sources"][0]["phase"], f["id"]))


def _items(review: dict) -> dict[tuple, str]:
    """What a failed review found, each under what makes it the same finding in another round: a
    numbered criterion under the same version of the phase's spec, anything else by its text."""
    items = {}
    for text in review["findings"]["failed_criteria"]:
        number = evidence.CRITERION.match(text)
        if number and review["spec_hash"]:
            items.setdefault(("criterion", review["spec_hash"], int(number[2])), FAIL.sub("", text, count=1))
        else:
            items.setdefault(("text", _normal(text)), FAIL.sub("", text, count=1))
    for text in review["findings"]["blocking"]:
        items.setdefault(("text", _normal(text)), text)
    items.pop(("text", ""), None)   # it says nothing that could be repeated
    return items


def _split(text: str) -> tuple[str, str]:
    """(an item without its trailing `Catch:` part, that part)"""
    parts = CATCH.fullmatch(text)
    return (parts[1].strip(), parts[2].strip()) if parts else (text.strip(), "")


def _normal(text: str) -> str:
    return " ".join(_split(FAIL.sub("", text, count=1))[0].split()).casefold()


def _review_finding(history: _History, nebula: str, phase: str, key: list, rounds: list[tuple[dict, str]]) -> dict:
    # A text may outlive a version of the spec, so its ID has the version it was first found under.
    version = key[1] if key[0] == "criterion" else rounds[0][0]["spec_hash"] or ""
    what = f"D{key[2]}" if key[0] == "criterion" else key[1]
    digest = hashlib.sha256("\0".join((nebula, phase, version, what)).encode(errors="replace")).hexdigest()
    title, catch = _split(rounds[-1][1])
    if key[0] == "criterion":
        title = re.sub(r"\AD\d+\b[\s:.]*", "", title, flags=re.I) or f"Criterion {what} failed"
    sources = [{**history.source("exact", "round", nebula, phase, review["round"]), "excerpt": cut(text)}
               for review, text in rounds]
    return _finding(f"r-{digest[:12]}", "review", cut(title), [nebula], sources, catch=cut(catch) or None)


# -- what became of the work ----------------------------------------------
def _outcomes(project: dict, pairs: list[tuple[str, str]]) -> list[dict]:
    """What git tells of each (nebula, phase), or the reason why it isn't known."""
    until = time.monotonic() + OUTCOME_SECONDS
    phases: dict[str, list[str]] = {}
    for nebula, phase in pairs:
        phases.setdefault(nebula, []).append(phase)
    with ThreadPoolExecutor(max_workers=8) as pool:
        made = pool.map(functools.partial(_nebula_outcomes, project, until), phases.items())
        found = {(o["nebula"], o["phase"]): o for outcomes in made for o in outcomes}
    return [found[pair] for pair in pairs]


def _outcome(nebula: str, phase: str, commit: str | None = None, reason: str | None = None, **told) -> dict:
    return {"nebula": nebula, "phase": phase, "commit": commit, "merged": None, "reverts": [], "follow_ups": [],
            **told, "reason": reason}


def _nebula_outcomes(project: dict, until: float, wanted: tuple[str, list[str]]) -> list[dict]:
    nebula, phases = wanted
    folder = state.state_folder(project) / nebula if core.NAME_RE.fullmatch(nebula) else None
    if folder is None or folder.is_symlink() or not folder.is_dir():
        return [_outcome(nebula, phase, reason="This project has no folder of this nebula any more.") for phase in phases]
    try:
        saved = evidence.read_state(_Folder(folder))
    except StudioError as e:
        return [_outcome(nebula, phase, reason=f"It isn't known, because {e}.") for phase in phases]
    # Only whole commit IDs reach git's command line.
    states = {pid: ph for pid, ph in saved["phases"].items()
              if type(ph.get("merge_index")) is int and COMMIT.fullmatch(ph.get("commit") or "")}
    first = saved.get("base_sha")
    first = first if isinstance(first, str) and COMMIT.fullmatch(first) else None
    looked = ranges = None
    found = []
    for phase in phases:
        ph = saved["phases"].get(phase)
        commit = ph and ph.get("commit")
        try:
            if reason := _not_landed(ph, phase in states):
                found.append(_outcome(nebula, phase, commit if phase in states else None, reason))
                continue
            with gitops.deadline(until):
                if looked is None:
                    looked = _look_up(Path(project["path"]), {first, *(state["commit"] for state in states.values())} - {None})
                there, absent = looked
                if reason := _not_in_git(project, saved.get("base"), commit, absent):
                    found.append(_outcome(nebula, phase, commit, reason))
                    continue
                if ranges is None:
                    ranges = _ranges(Path(project["path"]), first, states, there)
                if phase not in ranges:
                    raise core.QuasarError(f"git can't read the commits of {phase}")
                told = dream_signals.outcome(Path(project["path"]), nebula, saved["base"], commit, ranges[phase],
                                             {sha for shas in ranges.values() for sha in shas}, check=True)
            found.append(_outcome(nebula, phase, commit, "Git couldn't tell." if told["merged"] is None else None, **told))
        except subprocess.TimeoutExpired:
            found.append(_outcome(nebula, phase, commit, "Git took too long to tell."))
        except (core.QuasarError, OSError, ValueError):   # ValueError: a log that isn't as git writes it
            found.append(_outcome(nebula, phase, commit, "Git couldn't tell."))
    return found


def _not_landed(ph: dict | None, landed: bool) -> str | None:
    if ph is None:
        return "The nebula's state doesn't mention this phase."
    if ph.get("landed", True) is False:
        return "This phase passed without landing."
    return None if landed else "This phase hasn't landed."


def _look_up(repo: Path, commits: set[str]) -> tuple[set[str], set[str]]:
    """(those of the commits that the repository has, those it doesn't have). One that git can't
    read is in neither."""
    def ask(asked: set[str]) -> tuple[set[str], str]:
        done = gitops.run_git("cat-file", "--batch-check=%(objectname) %(objecttype)", cwd=repo, capture_output=True,
                              text=True, input="".join(f"{sha}\n" for sha in sorted(asked)))
        if done.returncode:
            raise core.QuasarError("git can't look for commits")
        return {line.removesuffix(" commit") for line in done.stdout.splitlines() if line.endswith(" commit")}, done.stderr

    there, _ = ask(commits)
    # Git calls a damaged object missing too, with success. Only its error message tells the two
    # apart, so each is asked for by itself.
    return there, {sha for sha in commits - there if not ask({sha})[1].strip()}


def _ranges(repo: Path, first: str | None, states: dict[str, dict], there: set[str]) -> dict[str, list[str]]:
    """As dream_signals.landed_ranges, without the phases whose commits git can't read, so that
    those hide no other."""
    landed = {0: first, **{state["merge_index"]: state["commit"] for state in states.values()}}
    ranges = {}
    for pid, state in states.items():
        before = landed.get(state["merge_index"] - 1)
        if state["commit"] in there and state.get("landed", True) is not False:
            with contextlib.suppress(core.QuasarError):
                ranges[pid] = dream_signals.phase_range(repo, before if before in there else None, state["commit"], check=True)
    return ranges


def _not_in_git(project: dict, base, commit: str, absent: set[str]) -> str | None:
    if not isinstance(base, str) or not base:
        return "The branch the work was meant for isn't recorded."
    if not _has_branch(Path(project["path"]), base):
        return f"The repository has no branch {cut(base)}."
    if commit in absent:
        return "The landed commit isn't in the repository any more."
    shared = gitops.run_git("merge-base", commit, gitops.branch_ref(base), cwd=project["path"], capture_output=True)
    # Git exits with 1 when there is no common commit, and with more when it fails.
    return None if shared.returncode != 1 else f"The branch {cut(base)} shares no history with the landed commit."


def _has_branch(repo: Path, base: str) -> bool:
    if gitops.branch_exists(repo, base):
        return True
    # That is False also when git failed. Only this command, new in git 2.43, tells the two apart.
    looked = gitops.run_git("show-ref", "--exists", gitops.branch_ref(base), cwd=repo, capture_output=True)
    if looked.returncode != 2:
        raise core.QuasarError(f"git can't tell whether there is a branch {base}")
    return False
