"""What a phase's records tell: its history from the ledger, with the report or proof behind each
entry, and what a review said of each criterion. Damage is named and nothing is filled in.

The ledger decides a review's verdict and a check's result. A report or proof only adds to it."""

from __future__ import annotations

import hashlib
import re

from quasar_core import core
from quasar_core import judge
from quasar_core import nebula_store
from quasar_core import review_records
from quasar_core import spectext
from quasar_core.studio import StudioError
from quasar_core.studio import capture
from quasar_core.studio import files
from quasar_core.studio import records
from quasar_core.studio import store
from quasar_core.studio import times

LANDED = ("landed", "passed-no-land")
OUTCOMES = {"landed": "Landed", "passed-no-land": "Passed without landing",
            "behind": "Not landed: other work landed first, so it needs a rebase",
            "needs-review": "Not landed: this commit needs a review"}
VERDICT = re.compile(r"Verdict: (pass|fail) at (\S+)")
CRITERION = re.compile(r"\[(PASS|FAIL)\]\s*D(\d+)\b[\s:.]*(.*)", re.I | re.S)
NO_LEDGER = "The history doesn't mention it"


def timeline(neb: nebula_store.Nebula, phase: str) -> dict:
    """The phase's history, oldest first, and how many of the ledger's lines can't be read."""
    events, bad = _ledger(neb.dir)
    own = [e for e in events or [] if e.get("phase") == phase]
    entries = _entries(neb, phase, own)
    for kind in ("review", "defect"):
        _add_unmentioned(neb, phase, kind, entries)
    if events is None:
        entries = _unmentioned_proof(neb, phase) + entries
    _carry_approvals(entries)
    return {"entries": entries, "unreadable_lines": bad}


def criteria(neb: nebula_store.Nebula, phase: str, round: int | None = None) -> dict:
    """What one review, by default the latest, said of each of today's Done when items."""
    return criteria_of(neb, phase, timeline(neb, phase)["entries"], round)


def criteria_of(neb: nebula_store.Nebula, phase: str, entries: list[dict], round: int | None) -> dict:
    """The same from the entries of the phase's `timeline`."""
    spec_hash, items = _spec(neb, phase)
    reviews = [e for e in entries if e["kind"] == "review" and round in (None, e["round"])]
    if round is not None and not reviews:
        raise StudioError("not-found", f"this phase has no review {round}")
    review = reviews[-1] if reviews else None
    said, unlinked = {}, []
    if review and review["findings"] is not None:
        for text in _report(neb, phase, review["round"])["criteria"]:
            found = CRITERION.match(text)
            if found and 1 <= int(found[2]) <= len(items):
                said.setdefault(int(found[2]), []).append((found[1].lower(), found[3].strip()))
            else:
                unlinked.append(text)
    shown = []
    for n, text in enumerate(items, 1):
        results = [result for result, _ in said.get(n, [])]
        shown.append({"n": n, "text": text, "words": "\n".join(words for _, words in said.get(n, [])),
                      "result": "fail" if "fail" in results else "pass" if results else "not-reviewed"})
    return {"round": review and review["round"], "sha": review and review["sha"],
            "older": review and _older(neb, phase, entries, review, spec_hash), "criteria": shown, "unlinked": unlinked}


def _older(neb, phase: str, entries: list[dict], review: dict, spec_hash: str | None) -> str | None:
    if review["spec_hash"] is None or review["spec_hash"] != spec_hash:
        return "earlier-spec"
    commit = _commit(neb, phase, entries)
    return None if commit in (None, review["sha"], review["landed_as"]) else "earlier-commit"


def latest(neb_dir, phase_ids: list[str]) -> dict[str, dict]:
    """The latest check and review of each phase that has one, by the ledger alone."""
    found = {}
    for event in _ledger(neb_dir)[0] or []:
        kind, pid = event.get("event"), event.get("phase")
        if kind in ("check", "review") and pid in phase_ids:
            ok = event.get("ok") is True if kind == "check" else event.get("verdict") == "pass"
            found.setdefault(pid, {"check": None, "review": None})[kind] = {
                "ok": ok, "sha": event.get("sha"), "at": _at(event)}
    return found


def latest_defect(neb: nebula_store.Nebula, phase: str) -> int | None:
    """The number of the report behind the phase's latest spec defect, when it can be read."""
    defects = [e for e in timeline(neb, phase)["entries"] if e["kind"] == "defect"]
    return defects[-1]["round"] if defects and defects[-1]["problem"] is None else None


# -- the ledger -----------------------------------------------------------
def _parse_ledger(data: bytes) -> tuple[list[dict], int]:
    events, _, bad = capture.json_lines(data, capture.event_readable)
    return events, bad


def _ledger(neb_dir) -> tuple[list[dict] | None, int]:
    """(the ledger's events, None without a ledger; how many lines couldn't be read)"""
    try:
        return records.parsed(neb_dir, ("ledger.jsonl",), _parse_ledger)
    except FileNotFoundError:
        return None, 0
    except OSError as e:
        raise StudioError("unavailable", f"the nebula's history, ledger.jsonl, {records.why(e)}") from None


def _at(event: dict) -> str | None:
    return event["ts"] if times.is_utc(event.get("ts")) else None


def _entry(kind: str, event: dict, summary: str, **fields) -> dict:
    return {"kind": kind, "at": _at(event), "sha": event.get("sha"), "ok": None, "round": None, "summary": summary,
            "failed_commands": [], "findings": None, "record": None, "problem": None, "landed_as": None,
            "outcome": None, **fields}


def _entries(neb, phase: str, events: list[dict]) -> list[dict]:
    entries, started, spec_hash = [], False, None
    proofs = _proofs(neb, phase)
    for event in events:
        kind = event.get("event")
        if kind == "start":
            cleaned = event.get("restart_after_cleanup") is True
            entries.append(_entry("restart" if started or cleaned else "start", event,
                                  "Started again after its work was cleaned up" if cleaned
                                  else "Started again" if started else "Started"))
            given = event.get("spec_hash")
            started, spec_hash = True, given if isinstance(given, str) else None
        elif kind == "check":
            entries.append(_check(event, proofs))
        elif kind == "review":
            entries.append(_review(neb, phase, event, spec_hash))
        elif kind == "land":
            outcome = str(event.get("outcome"))
            entries.append(_entry("land", event, OUTCOMES.get(outcome, "Not landed"), ok=outcome in LANDED, outcome=outcome))
        elif kind == "set" and event.get("status") == "spec-defect":
            entries.append(_defect(neb, phase, event))
    return entries


# -- checks and proofs ----------------------------------------------------
def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _proofs(neb, phase: str) -> tuple[dict[str, dict], bool]:
    """(the phase's kept proofs by their hash, whether a proof of every check is kept)"""
    if not core.NAME_RE.fullmatch(phase):
        return {}, False
    checks = records.numbers(neb.dir, ("proofs", phase, core.CHECK_PROOFS))
    archived = records.numbers(neb.dir, ("proofs", phase))
    found = {}
    for kind, number in ([("proof", n) for n in checks or []] + [("archived-proof", n) for n in archived or []]
                         + [("latest-proof", 0)]):
        try:
            digest = records.parsed(neb.dir, records.place(kind, phase, number), _digest)
        except OSError:   # then no check finds it, which is said there
            continue
        found.setdefault(digest, {"kind": kind, "number": number})
    return found, checks is not None


def _check(event: dict, proofs: tuple[dict[str, dict], bool]) -> dict:
    kept, every = proofs
    if event.get("ok") is not True:
        failed = event["failed"] if isinstance(event.get("failed"), list) else []
        commands = [str(f["command"]) for f in failed if isinstance(f, dict) and "command" in f]
        return _entry("check", event, "Checks failed", ok=False, failed_commands=commands,
                      problem="The output of a failed check isn't kept.")
    given = event.get("proof_hash")
    record = kept.get(given) if isinstance(given, str) else None
    problem = None if record else ("The proof of this check is missing." if every
                                   else "The proof of this check was not kept by this version of quasar.")
    return _entry("check", event, "Checks passed", ok=True, record=record, problem=problem)


def _unmentioned_proof(neb, phase: str) -> list[dict]:
    """The latest proof of a nebula without a ledger. Quasar writes one only when all checks passed."""
    place = records.place("latest-proof", phase, 0)
    try:
        commit = records.parsed(neb.dir, place, _proof_commit)
    except OSError:
        return []
    return [_entry("check", {"sha": commit}, f"Checks passed. {NO_LEDGER}.", ok=True,
                   record={"kind": "latest-proof", "number": 0})]


def _proof_commit(data: bytes) -> str | None:
    found = re.search(r"^Commit: `([0-9a-f]{40,64})`$", data.decode(errors="replace"), re.M)
    return found[1] if found else None


# -- reviews --------------------------------------------------------------
def _parse_report(data: bytes) -> dict:
    """A stored report: its `verdict` and `sha`, None when it doesn't begin with them, its
    `findings` and its Criteria lines."""
    first, _, body = data.decode().partition("\n")
    given = VERDICT.match(first)
    return {"verdict": given and given[1], "sha": given and given[2],
            "findings": review_records.review_findings(body), "criteria": _criteria_lines(body)}


def _criteria_lines(report: str) -> list[str]:
    """Every item of a report's Criteria, passed ones too, with its wrapped lines, by the rules
    `review_records.review_findings` reads the failed ones with."""
    items: list[str] = []
    inside, column, open_item = False, None, False
    for raw in report.splitlines():
        line = raw.replace("**", "")
        text = line.strip()
        if header := review_records.REPORT_HEADER.match(text):
            inside, column, open_item = header[1].lower() == "criteria", None, False
            continue
        if not inside or not text:
            continue
        indent = len(line) - len(line.lstrip())
        if text.startswith("- ") and (not open_item or indent <= column):
            items.append(text[1:].strip())
            column, open_item = indent if column is None else min(column, indent), True
        elif open_item and indent > column:
            items[-1] += " " + text
        else:
            open_item = False
    return items


def _report(neb, phase: str, number: int) -> dict:
    return records.parsed(neb.dir, records.place("review", phase, number), _parse_report)


def _round(event: dict) -> int | None:
    number = event.get("round")
    return number if type(number) is int and 1 <= number <= 999 else None


def _review(neb, phase: str, event: dict, spec_hash: str | None) -> dict:
    passed, number = event.get("verdict") == "pass", _round(event)
    findings, problem = None, None
    if number is None:
        problem = "This review was recorded without a report."
    else:
        try:
            report = _report(neb, phase, number)
        except UnicodeDecodeError:
            problem = f"The report of review {number} isn't readable text."
        except OSError as e:
            problem = f"The report of review {number} {records.why(e)}."
        else:
            if report["verdict"] is None:
                problem = f"The report of review {number} doesn't begin with its verdict."
            elif (report["verdict"] == "pass") != passed or report["sha"] != event.get("sha"):
                problem = (f"The report of review {number} says {report['verdict']} at {report['sha'][:10]}, "
                           "which isn't what the history says.")
            else:
                findings = report["findings"]
    return _entry("review", event, "Review passed" if passed else "Review failed", ok=passed, round=number,
                  findings=findings, problem=problem, spec_hash=spec_hash,
                  record=number and {"kind": "review", "number": number})


def _carry_approvals(entries: list[dict]) -> None:
    """Note on each approval that landed on another commit, with identical changes, which one."""
    approved = None
    for entry in entries:
        if entry["kind"] == "review" and entry["ok"]:
            approved = entry
        elif entry["kind"] == "review" and approved and entry["sha"] == approved["sha"]:
            approved = None
        elif entry["kind"] == "land" and entry["ok"] and approved and approved["sha"] != entry["sha"]:
            approved["landed_as"] = entry["sha"]


# -- spec defects, and records the history doesn't mention ----------------
def _defect(neb, phase: str, event: dict) -> dict:
    note, path = event.get("note"), event.get("report")
    named = re.fullmatch(rf"defects/{re.escape(phase)}/(\d{{3}})\.md", path) if isinstance(path, str) else None
    number = int(named[1]) if named else None
    return _entry("defect", event, note if isinstance(note, str) and note else "The plan needs a decision", round=number,
                  record=number and {"kind": "defect", "number": number},
                  problem=_defect_problem(neb, phase, number) if number else "No report was given with it.")


def _defect_problem(neb, phase: str, number: int) -> str | None:
    try:
        records.parsed(neb.dir, records.place("defect", phase, number), bytes.decode)
    except UnicodeDecodeError:
        return f"Report {number} isn't readable text."
    except OSError as e:
        return f"Report {number} {records.why(e)}."
    return None


def _add_unmentioned(neb, phase: str, kind: str, entries: list[dict]) -> None:
    """Put the reports that no ledger line mentions among the entries, by their numbers."""
    if not core.NAME_RE.fullmatch(phase):
        return
    known = {e["round"] for e in entries if e["kind"] == kind}
    for number in records.numbers(neb.dir, (records.PLACES[kind](phase, 0)[0], phase)) or []:
        if number in known:
            continue
        entry = _unmentioned_review(neb, phase, number) if kind == "review" else _entry(
            "defect", {}, f"The plan needed a decision. {NO_LEDGER}.", round=number,
            record={"kind": "defect", "number": number}, problem=_defect_problem(neb, phase, number))
        same = [(i, e["round"]) for i, e in enumerate(entries) if e["kind"] == kind and e["round"]]
        place = max((i + 1 for i, n in same if n < number), default=None)
        if place is None:
            place = min((i for i, _ in same), default=len(entries))
        entries.insert(place, entry)


def _unmentioned_review(neb, phase: str, number: int) -> dict:
    """A review known only by its report, which then says the verdict itself, if it can be read."""
    try:
        report = _report(neb, phase, number)
    except (OSError, UnicodeDecodeError):
        report = {"verdict": None, "sha": None}
    if report["verdict"]:
        entry = _review(neb, phase, {**report, "round": number}, None)
        return {**entry, "summary": f"{entry['summary']}. {NO_LEDGER}."}
    problem = _review(neb, phase, {"round": number}, None)["problem"]
    return _entry("review", {}, f"A review whose verdict isn't known. {NO_LEDGER}.", round=number, problem=problem,
                  spec_hash=None, record={"kind": "review", "number": number})


# -- the spec and state as they are now -----------------------------------
def _spec(neb, phase: str) -> tuple[str | None, list[str]]:
    """(the hash of the phase's file, its Done when items); (None, []) when the spec has no such phase."""
    held = files.NebulaFiles(neb.dir.parent, neb.dir)
    try:
        for path in held.list_phases():
            data = held.read(path)
            try:
                meta, body = spectext.parse_frontmatter((data or b"").decode())
            except (core.QuasarError, UnicodeDecodeError):   # the plan's own screens say so
                continue
            if meta.get("id") == phase:
                return _digest(data), judge.phase_done_when({"body": body})
    except OSError as e:
        raise StudioError("unavailable", f"the plan can't be read: {e.strerror}") from None
    return None, []


def _parse_state(data: bytes) -> dict:
    try:
        state = store.parse_json(data)
    except ValueError:
        state = None
    if not capture.state_readable(state):
        raise StudioError("unavailable", "the nebula's state.json can't be read")
    return state


def read_state(neb) -> dict:
    """The nebula's state.json; one without phases when there is none."""
    try:
        return records.parsed(neb.dir, ("state.json",), _parse_state)
    except FileNotFoundError:
        return {"phases": {}}
    except OSError as e:
        raise StudioError("unavailable", f"the nebula's state.json {records.why(e)}") from None


def _commit(neb, phase: str, entries: list[dict]) -> str | None:
    """The phase's current commit: the one it passed with, else that of its latest check."""
    known = read_state(neb)["phases"].get(phase, {})
    if known.get("status") == "passed" and known.get("commit"):
        return known["commit"]
    return next((e["sha"] for e in reversed(entries) if e["kind"] == "check"), None)
