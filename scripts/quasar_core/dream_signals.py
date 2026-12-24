"""Signals: what a repository's past nebulas can teach, gathered from files and git.

`gather(repo, names)` reads each nebula's spec, state.json, comments.json, review
rounds, defect reports, ledger and judgements, and asks git what became of each landed
phase on the base branch. Each phase also points to the raw records behind its signals
(round files, reviewer and coder transcripts, defect reports, its diff range). Across
nebulas it reports review health per prompt version and how nebulas that applied each
lesson went against those that didn't.
`markdown(data)` writes the same facts for an agent to read. Nothing
here writes a file or moves a ref, and a broken nebula is reported as far as it can
be read, never as an error.
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from pathlib import Path

from quasar_core import gitops
from quasar_core import ledger
from quasar_core import lessons
from quasar_core import nebula_store
from quasar_core import review_records
from quasar_core import spectext
from quasar_core.core import COUNTS, QuasarError
from quasar_core.gitops import git
from quasar_core.nebula_store import Nebula

HARDENING_RE = re.compile(r"^.+-hardening(?:-\d+)?$")
REQUEST_RE = re.compile(r"> \(([^,()]+),([^()]*)\)")
QUOTE_RE = re.compile(r"(?<![\w-])([a-z0-9][a-z0-9-]*)\s+([a-z0-9][a-z0-9-]*)\s+round\s+(\d+)(?!\d)")
APPLIED_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}: )?Applied lesson ([LW]\d+):")
FOLLOW_UP_DAYS = 30
FOLLOW_UP_MAX = 5
SKEW_MIN_ROUNDS = 10
SKEW_SHARE = 0.8


# --------------------------------------------------------------------------
# Reading files without failing
# --------------------------------------------------------------------------

def _read_json(path: Path, default):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeDecodeError):
        return default
    return data if isinstance(data, type(default)) else default


def _text(value, default: str) -> str:
    return value if isinstance(value, str) and value else default


def _spec(neb: Nebula) -> tuple[dict, str]:
    """nebula.md's frontmatter and body; an unparsable frontmatter counts as none."""
    try:
        text = (neb.dir / "nebula.md").read_text(errors="replace")
    except OSError:
        return {}, ""
    try:
        return spectext.parse_frontmatter(text)
    except QuasarError:
        return {}, text


def _phase_files(neb: Nebula) -> list[dict]:
    """Each phase file with a parsable frontmatter and an id, in file order."""
    out: dict[str, dict] = {}
    for path in neb.phase_files():
        try:
            text = path.read_text(errors="replace")
            fm, _ = spectext.parse_frontmatter(text)
        except (OSError, QuasarError):
            continue
        pid = fm.get("id")
        if isinstance(pid, str) and pid and pid not in out:
            out[pid] = {"id": pid, "title": _text(fm.get("title"), pid),
                        "lands": str(fm.get("lands", "true")).lower() != "false", "text": text}
    return list(out.values())


def decisions(body: str) -> list[str]:
    """The top-level `- ` items of ## Decisions, continuation lines joined by a space."""
    items: list[str] = []
    for line in spectext.sections(body).get("decisions", "").splitlines():
        if line.startswith("- "):
            items.append(line[2:].strip())
        elif line.strip() and items:
            items[-1] += " " + line.strip()
    return items


def request_sources(body: str) -> list[str]:
    """The source of each ## Request blockquote, in order: what follows the first comma
    in the parentheses that open its first line, as in `> (2026-12-05, the user) text`."""
    sources: list[str] = []
    first = True
    for line in spectext.sections(body).get("request", "").splitlines():
        if not line.strip():
            first = True
            continue
        m = REQUEST_RE.match(line) if first else None
        first = False
        if m:
            sources.append(m.group(2).strip())
    return sources


def comments(neb: Nebula) -> list[dict]:
    data = _read_json(neb.dir / "comments.json", {})
    out = []
    for c in data.get("comments", []) if isinstance(data.get("comments"), list) else []:
        if not isinstance(c, dict):
            continue
        thread = [{"author": str(t.get("author", "")), "body": str(t.get("body", ""))}
                  for t in c.get("thread", []) if isinstance(t, dict)] \
            if isinstance(c.get("thread"), list) else []
        out.append({"id": str(c.get("id", "")), "section": str(c.get("section", "")),
                    "quote": str(c.get("quote", "")), "resolved": bool(c.get("resolved")),
                    "thread": thread})
    return out


def review_rounds(neb: Nebula, pid: str) -> list[dict]:
    """The phase's review rounds, parsed as `findings` parses them, each with the
    absolute path of its `file`. A nebula that ran before round files existed has only
    reviews/<phase>.md: its single round."""
    files = review_records.round_files(neb.reviews_dir / pid)
    if files:
        return [{**review_records.review_round(neb.name, pid, f), "file": str(f)} for f in files]
    latest = neb.reviews_dir / f"{pid}.md"
    return [{**review_records.review_round(neb.name, pid, latest, 1), "file": str(latest)}] if latest.is_file() else []


def round_findings(r: dict) -> list[dict]:
    """A failed round's findings as `findings` prints them."""
    if r["verdict"] != "fail":
        return []
    texts = list(r["failed_criteria"])
    if r["proof_failure"] is not None:
        texts.append(f"proof: {r['proof_failure']}")
    texts += [f"blocking: {b}" for b in r["blocking"]]
    return [{"round": r["round"], "text": t, "file": r["file"]} for t in texts]


def failed_checks(events: list[dict]) -> list[dict]:
    """One entry per distinct (scope, command), with the number of check events it failed
    in and the distinct commits those events checked, in ledger order."""
    found: dict[tuple[str, str], dict] = {}
    for e in events:
        if e.get("event") != "check" or not isinstance(e.get("failed"), list):
            continue
        sha = e.get("sha")
        for key in dict.fromkeys((str(f.get("scope", "")), str(f.get("command", "")))
                                 for f in e["failed"] if isinstance(f, dict)):
            entry = found.setdefault(key, {"times": 0, "shas": []})
            entry["times"] += 1
            if isinstance(sha, str) and sha and sha not in entry["shas"]:
                entry["shas"].append(sha)
    return [{"scope": s, "command": c, **v} for (s, c), v in found.items()]


def agents(events: list[dict], phase: str) -> list[dict]:
    out = []
    for e in events:
        if e.get("event") != "agent" or e.get("phase") != phase:
            continue
        agent_id = str(e.get("agent_id", ""))
        transcript = e.get("transcript")
        if not transcript and agent_id:
            found = ledger.find_transcript(agent_id)
            transcript = str(found) if found else None
        out.append({"role": str(e.get("role", "")), "agent_id": agent_id, "transcript": transcript,
                    "usage": ledger.transcript_usage(transcript) if transcript else None,
                    "context": ledger.transcript_context(transcript) if transcript else None})
    return out


def _who(a: dict) -> dict:
    return {"agent_id": a["agent_id"], "transcript": a["transcript"]}


def round_reviewers(phase_events: list[dict], phase_agents: list[dict]) -> dict[int, dict]:
    """Each review round's reviewer: the last reviewer `agent` event after the phase's
    previous `review` event and before the `review` event of that round. `phase_agents`
    is `agents()` of the same events, in the same order."""
    found: dict[int, dict] = {}
    pending = iter(phase_agents)
    reviewer = None
    for e in phase_events:
        if e.get("event") == "agent":
            a = next(pending)
            if a["role"] == "reviewer":
                reviewer = a
        elif e.get("event") == "review":
            number = e.get("round")
            if reviewer is not None and isinstance(number, int) and not isinstance(number, bool):
                found.setdefault(number, _who(reviewer))
            reviewer = None
    return found


def evidence(neb: Nebula, pid: str, st: dict, rounds: list[dict], phase_events: list[dict],
             phase_agents: list[dict]) -> dict:
    """Where the raw records behind a phase's signals are, as absolute paths."""
    reviewers = round_reviewers(phase_events, phase_agents)
    start, commit = st.get("start_sha"), st.get("commit")
    return {
        "folder": str(neb.dir),
        "rounds": [{"round": r["round"], "verdict": r["verdict"], "sha": r["sha"], "file": r["file"],
                    "reviewer": reviewers.get(r["round"])} for r in rounds],
        "coders": [_who(a) for a in phase_agents if a["role"] == "coder"],
        "defects": [str(f) for f in review_records.round_files(neb.defects_dir / pid)],
        "diff": f"{start}..{commit}" if isinstance(start, str) and isinstance(commit, str) else None,
    }


TOKEN_FIELDS = {"input": "input_tokens", "cache_creation": "cache_creation_input_tokens",
                "cache_read": "cache_read_input_tokens", "output": "output_tokens"}


def tokens(agent_list: list[dict]) -> dict:
    """The agents' tokens summed, with how many had a usage record; a token field is
    null when none had one."""
    usages = [a["usage"] for a in agent_list if a["usage"] is not None]
    out = {k: sum(u[kind] for u in usages) if usages else None for k, kind in TOKEN_FIELDS.items()}
    out["total"] = sum(out[k] for k in TOKEN_FIELDS) if usages else None
    out["agents_with_usage"] = len(usages)
    out["agents_without_usage"] = len(agent_list) - len(usages)
    return out


def sum_tokens(parts: list[dict]) -> dict | None:
    """Token records added together; None when none of them has usage."""
    if not any(t["agents_with_usage"] for t in parts):
        return None
    out = {k: sum(t[k] for t in parts if t[k] is not None) for k in [*TOKEN_FIELDS, "total"]}
    out["agents_with_usage"] = sum(t["agents_with_usage"] for t in parts)
    out["agents_without_usage"] = sum(t["agents_without_usage"] for t in parts)
    return out


def _span(started: str | None, passed: str | None) -> dict:
    a, b = ledger.parse_time(started), ledger.parse_time(passed)
    return {"started": started, "passed": passed,
            "wall_seconds": (b - a).total_seconds() if a is not None and b is not None else None}


def phase_time(events: list[dict]) -> dict:
    """From the phase's first `start` event to the `land` event that passed it."""
    starts = [e["ts"] for e in events if e.get("event") == "start" and ledger.parse_time(e.get("ts"))]
    passes = [e["ts"] for e in events if e.get("event") == "land" and ledger.parse_time(e.get("ts"))
              and e.get("outcome") in ("landed", "passed-no-land")]
    return _span(starts[0] if starts else None, passes[-1] if passes else None)


def nebula_time(phase_times: list[dict]) -> dict:
    """From the earliest phase start to the latest phase pass, once every phase passed."""
    starts = [t["started"] for t in phase_times if t["started"]]
    started = min(starts, key=ledger.parse_time) if starts else None
    done = bool(phase_times) and all(t["passed"] for t in phase_times)
    return _span(started, max((t["passed"] for t in phase_times), key=ledger.parse_time) if done else None)


def friction(st: dict) -> str | None:
    """The coder's Friction line kept by `land --friction`; None when none was kept or it says none."""
    text = st.get("friction")
    if not isinstance(text, str) or text.strip().rstrip(".").lower() in ("", "none"):
        return None
    return " ".join(text.split())


def judgement_lines(neb: Nebula) -> int:
    if not neb.judgements_dir.is_dir():
        return 0
    total = 0
    for path in neb.judgements_dir.glob("*.jsonl"):
        try:
            total += len(path.read_text(errors="replace").splitlines())
        except OSError:
            continue
    return total


def hardening_quotes(phase_files: list[dict], nebulas: set[str]) -> list[str]:
    """Every distinct `<nebula> <phase> round <N>` a hardening nebula's phases quote."""
    found = {f"{m.group(1)} {m.group(2)} round {int(m.group(3))}"
             for p in phase_files for m in QUOTE_RE.finditer(p["text"]) if m.group(1) in nebulas}
    return sorted(found)


# --------------------------------------------------------------------------
# Outcomes from git (a failing git command counts as one that found nothing, or
# raises QuasarError with check=True)
# --------------------------------------------------------------------------

def _lines(repo: Path, *args: str, check: bool = False) -> list[str]:
    return git(*args, cwd=repo, check=check).splitlines()


def phase_range(repo: Path, prev: str | None, commit: str, check: bool = False) -> list[str]:
    """The commits of `<prev>..<commit>`, or `commit` alone when `prev` is unknown."""
    if prev:
        shas = _lines(repo, "rev-list", f"{prev}..{commit}", check=check)
        if shas:
            return shas
    return [commit]


def landed_ranges(repo: Path, base_sha, states: dict[str, dict], check: bool = False) -> dict[str, list[str]]:
    """Each landed phase's commits, from the commit of the phase landed before it, or from
    `base_sha` for the first. `states` are the phases of state.json."""
    by_index = {st.get("merge_index"): st.get("commit") for st in states.values()
                if st.get("merge_index") is not None}
    ranges: dict[str, list[str]] = {}
    for pid, st in states.items():
        index, commit = st.get("merge_index"), st.get("commit")
        if index is None or st.get("landed", True) is False or not isinstance(commit, str):
            continue
        prev = base_sha if index == 1 else by_index.get(index - 1)
        ranges[pid] = phase_range(repo, prev if isinstance(prev, str) else None, commit, check)
    return ranges


def changed_files(repo: Path, shas: list[str], check: bool = False) -> set[str]:
    files: set[str] = set()
    for sha in shas:
        files.update(_lines(repo, "log", "-1", "--no-renames", "--format=", "--name-only", sha, check=check))
    return {f for f in files if f}


def merged_by(repo: Path, commit: str, base_ref: str, later: list[dict],
              check: bool = False) -> str | None:
    """The merge commit that brought `commit` into the base: the earliest commit on the
    base's first-parent history that descends from it, when that is a merge whose first
    parent isn't `commit` itself (a fast-forward has no such merge)."""
    descendants = set(_lines(repo, "rev-list", "--ancestry-path", f"{commit}..{base_ref}", check=check))
    chain = set(_lines(repo, "rev-list", "--first-parent", f"{commit}..{base_ref}", check=check))
    first = next((c for c in later if c["sha"] in chain and c["sha"] in descendants), None)
    if first is None or not first["merge"] or first["parents"][0] == commit:
        return None
    return first["sha"]


def outcome(repo: Path, neb_name: str, base: str, commit: str | None,
            own_range: list[str], all_ranges: set[str], check: bool = False) -> dict:
    out = {"merged": None, "reverts": [], "follow_ups": []}
    if not commit or not gitops.branch_exists(repo, base):
        return out
    base_ref = f"refs/heads/{base}"
    merge_base = git("merge-base", commit, base_ref, cwd=repo, check=check)
    if not merge_base:
        return out
    out["merged"] = merge_base == commit
    if not out["merged"]:
        return out
    # Every commit added to the base since the phase landed: sha, author time and
    # date, parent count and subject, then the full message.
    log = git("log", "--reverse", "--date-order", "--format=%H%x01%at%x01%as%x01%P%x01%s%x01%B%x02",
              f"{commit}..{base_ref}", cwd=repo, check=check)
    later = []
    for record in log.split("\x02")[:-1]:
        sha, at, date, parents, subject, message = record.lstrip("\n").split("\x01", 5)
        later.append({"sha": sha, "at": int(at), "date": date, "parents": parents.split(),
                      "merge": len(parents.split()) > 1, "subject": subject, "message": message})
    targets = own_range + [m for m in [merged_by(repo, commit, base_ref, later, check)] if m]
    reverted = set()
    for c in later:
        for m in re.finditer(r"This reverts commit ([0-9a-f]{7,40})", c["message"]):
            if any(s.startswith(m.group(1)) for s in targets):
                reverted.add(c["sha"])
    out["reverts"] = [{"sha": c["sha"][:10], "subject": c["subject"]} for c in later if c["sha"] in reverted]
    nebula_branch = f"quasar/{neb_name}"
    on_branch = set(_lines(repo, "rev-list", f"{commit}..{base_ref}", f"^refs/heads/{nebula_branch}", check=check)) \
        if gitops.branch_exists(repo, nebula_branch) else None
    landed_at = git("log", "-1", "--format=%ct", commit, cwd=repo, check=check)
    deadline = int(landed_at) + FOLLOW_UP_DAYS * 86400 if landed_at.isdigit() else None
    files = changed_files(repo, own_range, check)
    for c in later:
        if len(out["follow_ups"]) == FOLLOW_UP_MAX:
            break
        if (c["merge"] or c["sha"] in reverted or c["sha"] in all_ranges
                or (on_branch is not None and c["sha"] not in on_branch)
                or (deadline is not None and c["at"] > deadline)
                or not files & changed_files(repo, [c["sha"]], check)):
            continue
        out["follow_ups"].append({"sha": c["sha"][:10], "date": c["date"], "subject": c["subject"]})
    return out


# --------------------------------------------------------------------------
# Gathering
# --------------------------------------------------------------------------

def _skipped(neb_name: str, pid: str, field: str, value) -> None:
    print(f"warning: signals: {neb_name} {pid}: state.json's {field} {json.dumps(value)[:80]} "
          "is not valid; skipped", file=sys.stderr)


def _checked_phase(neb_name: str, pid: str, st: dict) -> dict:
    """A phase's state without the fields whose values have the wrong type, warning for each."""
    st = dict(st)
    index = st.get("merge_index")
    if index is not None and (isinstance(index, bool) or not isinstance(index, int)):
        _skipped(neb_name, pid, "merge_index", index)
        del st["merge_index"]
    counts = st.get("counts")
    if counts is not None and not isinstance(counts, dict):
        _skipped(neb_name, pid, "counts", counts)
        del st["counts"]
    elif counts:
        good = dict(counts)
        for k in COUNTS:
            try:
                int(counts.get(k) or 0)
            except (TypeError, ValueError, OverflowError):
                _skipped(neb_name, pid, f"counts.{k}", counts[k])
                del good[k]
        st["counts"] = good
    return st


def started(events: list[dict]) -> str | None:
    """The earliest `ts` among the events that `ledger.parse_time` can parse, as written."""
    times = [e["ts"] for e in events if ledger.parse_time(e.get("ts")) is not None]
    return min(times, key=ledger.parse_time) if times else None


def nebula_signals(neb: Nebula, nebulas: set[str]) -> tuple[dict, list[dict]]:
    """A nebula's signals, and its ledger's `review` events for `review_health`."""
    meta, body = _spec(neb)
    state = _read_json(neb.state_path, {})
    states = state.get("phases") if isinstance(state.get("phases"), dict) else {}
    states = {k: _checked_phase(neb.name, k, v) for k, v in states.items() if isinstance(v, dict)}
    if "approval" in state and not isinstance(state["approval"], dict):
        _skipped(neb.name, "-", "approval", state["approval"])
        state = {k: v for k, v in state.items() if k != "approval"}
    base = _text(state.get("base"), "") or _text(meta.get("base"), "main")
    events = ledger.read_ledger(neb.dir)
    files = _phase_files(neb)
    listed = [(p["id"], p["title"], p["lands"]) for p in files]
    listed += [(pid, pid, True) for pid in states if pid not in {p["id"] for p in files}]

    ranges = landed_ranges(neb.repo, state.get("base_sha"), states)
    all_ranges = {sha for shas in ranges.values() for sha in shas}

    phases = []
    for pid, title, lands in listed:
        st = states.get(pid, {})
        counts = st.get("counts") if isinstance(st.get("counts"), dict) else {}
        counts = {k: int(counts.get(k, 0) or 0) for k in COUNTS}
        status = _text(st.get("status"), "pending")
        rounds = review_rounds(neb, pid)
        phase_events = [e for e in events if e.get("phase") == pid]
        phase_agents = agents(events, pid)
        phases.append({
            "id": pid, "title": title, "status": status, "lands": lands, "counts": counts,
            "clean": status == "passed" and counts["failed_reviews"] == 0 and counts["spec_defects"] == 0,
            "rounds": len(rounds),
            "first_review_pass": rounds[0]["verdict"] == "pass" if rounds else None,
            "findings": [f for r in rounds for f in round_findings(r)],
            "failed_checks": failed_checks(phase_events),
            "agents": phase_agents,
            "evidence": evidence(neb, pid, st, rounds, phase_events, phase_agents),
            "time": phase_time(phase_events),
            "tokens": tokens(phase_agents),
            "friction": friction(st),
            "outcome": outcome(neb.repo, neb.name, base, st.get("commit") if pid in ranges else None,
                               ranges.get(pid, []), all_ranges),
        })
    hardening = bool(HARDENING_RE.match(neb.name))
    nebula_agents = agents(events, "-")
    return {
        "name": neb.name, "title": _text(meta.get("title"), neb.name), "base": base,
        "started": started(events),
        "approval": nebula_store.approval_status(neb, state), "hardening": hardening,
        "quotes": hardening_quotes(files, nebulas) if hardening else [],
        "request_sources": request_sources(body),
        "phases": phases, "comments": comments(neb), "decisions": decisions(body),
        "agents": nebula_agents,
        "time": nebula_time([p["time"] for p in phases]),
        "tokens": tokens([a for p in phases for a in p["agents"]] + nebula_agents),
        "extras": {"ledger": (neb.dir / ledger.LEDGER_FILE).is_file(), "judgements": judgement_lines(neb)},
    }, [e for e in events if e.get("event") == "review"]


def _recorded(value) -> str | None:
    return value if isinstance(value, str) and value else None


def _skew(rounds: int, passed: int) -> str | None:
    if rounds < SKEW_MIN_ROUNDS:
        return None
    for verdict, n in (("pass", passed), ("fail", rounds - passed)):
        if n > SKEW_SHARE * rounds:
            return verdict
    return None


def review_health(reviews: list[dict]) -> list[dict]:
    """Review rounds grouped by the (version, config_hash) they were recorded under, in
    the order of each group's earliest parsable `ts`; groups without one come last.
    `reviews` holds every nebula's `review` events, in nebula then ledger order."""
    groups: dict[tuple, dict] = {}
    for e in reviews:
        key = (_recorded(e.get("version")), _recorded(e.get("config_hash")))
        g = groups.setdefault(key, {"version": key[0], "config_hash": key[1], "rounds": 0, "passed": 0,
                                    "first_reviews": 0, "first_passed": 0, "earliest": None})
        passed = e.get("verdict") == "pass"
        first = type(e.get("round")) is int and e["round"] == 1
        g["rounds"] += 1
        g["passed"] += passed
        g["first_reviews"] += first
        g["first_passed"] += first and passed
        ts = ledger.parse_time(e.get("ts"))
        if ts is not None and (g["earliest"] is None or ts < g["earliest"]):
            g["earliest"] = ts
    ordered = sorted(groups.values(), key=lambda g: (1,) if g["earliest"] is None else (0, g["earliest"]))
    return [{**{k: v for k, v in g.items() if k != "earliest"}, "skew": _skew(g["rounds"], g["passed"])}
            for g in ordered]


def applied_lessons(decision_list: list[str]) -> set[str]:
    """The lesson ids a nebula's Decisions record applying (`Applied lesson L<n>: ...`)."""
    return {m.group(2) for d in decision_list for m in [APPLIED_RE.match(d)] if m}


def _group(nebs: list[dict]) -> dict:
    phases = [p for n in nebs for p in n["phases"]]
    return {"nebulas": len(nebs), "phases_reviewed": sum(p["rounds"] > 0 for p in phases),
            "first_review_passed": sum(p["first_review_pass"] is True for p in phases),
            "failed_reviews": sum(p["counts"]["failed_reviews"] for p in phases)}


def lesson_outcomes(nebs: list[dict]) -> list[dict]:
    """For each lesson some nebula applied, those nebulas against the ones that didn't
    and started at or after the earliest start among them."""
    applied = {n["name"]: applied_lessons(n["decisions"]) for n in nebs}
    ids = sorted({i for found in applied.values() for i in found}, key=lambda i: (i[0], int(i[1:]), i))
    out = []
    for lesson in ids:
        users = [n for n in nebs if lesson in applied[n["name"]]]
        starts = [ledger.parse_time(n["started"]) for n in users if n["started"] is not None]
        earliest = min(starts) if starts else None
        others = [n for n in nebs if lesson not in applied[n["name"]] and earliest is not None
                  and n["started"] is not None and ledger.parse_time(n["started"]) >= earliest]
        out.append({"id": lesson, "applied_in": sorted(n["name"] for n in users),
                    "applied": _group(users), "not_applied": _group(others)})
    return out


def gather(repo: Path, names: list[str]) -> dict:
    """Signals for the named nebulas of `repo`, or for all of them, as one object."""
    nebulas = lessons.nebula_names(repo)
    if names:
        for name in names:
            Nebula(name, cwd=repo)   # a malformed name raises its own error
            if name not in nebulas:
                raise QuasarError(f"no nebula named {name}")
    chosen = sorted(set(names) if names else nebulas)
    gathered = [nebula_signals(Nebula(name, cwd=repo), nebulas) for name in chosen]
    out = [n for n, _ in gathered]
    phases = [p for n in out for p in n["phases"]]
    totals = {
        "nebulas": len(out), "phases": len(phases),
        "clean": sum(p["clean"] for p in phases),
        "failed_reviews": sum(p["counts"]["failed_reviews"] for p in phases),
        "spec_defects": sum(p["counts"]["spec_defects"] for p in phases),
        "human_comments": sum(bool(c["thread"]) and c["thread"][0]["author"] == "you"
                              for n in out for c in n["comments"]),
        "merged": sum(p["outcome"]["merged"] is True for p in phases),
        "reverted": sum(bool(p["outcome"]["reverts"]) for p in phases),
        "phases_reviewed": sum(p["rounds"] > 0 for p in phases),
        "first_review_passed": sum(p["first_review_pass"] is True for p in phases),
        "tokens": sum_tokens([n["tokens"] for n in out]),
        "by_version": review_health([e for _, reviews in gathered for e in reviews]),
    }
    timed = [p["time"]["wall_seconds"] for p in phases if p["time"]["wall_seconds"] is not None]
    totals["phases_timed"] = len(timed)
    totals["median_phase_seconds"] = statistics.median(timed) if timed else None
    return {"repo": repo.name, "nebulas": out, "totals": totals, "lesson_outcomes": lesson_outcomes(out)}


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------

def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def duration(seconds: float | None) -> str:
    """`45s`, `4m` or `1h 12m`; `unknown` for None."""
    if seconds is None:
        return "unknown"
    s = max(0, round(seconds))
    if s < 60:
        return f"{s}s"
    h, m = divmod(s // 60, 60)
    return f"{h}h {m}m" if h else f"{m}m"


def count(n: int) -> str:
    """`950`, `1.2k`, `66k` or `4.1M`."""
    if n < 1000:
        return str(n)
    if n < 10_000:
        return f"{n / 1000:.1f}k"
    if n < 999_500:
        return f"{round(n / 1000)}k"
    return f"{n / 1_000_000:.1f}M"


def _tokens_text(t: dict | None, unrecorded: bool = True) -> str:
    if t is None or t["total"] is None:
        return "tokens unknown"
    text = f"tokens {count(t['total'])} (output {count(t['output'])})"
    if unrecorded and t["agents_without_usage"]:
        agents_n = t["agents_with_usage"] + t["agents_without_usage"]
        text += f", {t['agents_without_usage']} of {agents_n} agents unrecorded"
    return text


def _phase_line(p: dict) -> str:
    parts = [p["status"]]
    if p["clean"]:
        parts.append("clean")
    else:
        parts += [f"{k.replace('_', ' ')} {v}" for k, v in p["counts"].items() if v]
    parts.append(_plural(p["rounds"], "review round") if p["rounds"] else "no reviews")
    if p["first_review_pass"] is not None:
        parts.append("first review " + ("passed" if p["first_review_pass"] else "failed"))
    o = p["outcome"]
    parts.append({True: "merged", False: "not merged", None: "merge unknown"}[o["merged"]])
    parts += [f"reverted by {r['sha']} {r['subject']!r}" for r in o["reverts"]]
    if o["follow_ups"]:
        parts.append(_plural(len(o["follow_ups"]), "follow-up"))
    if not p["lands"]:
        parts.append("does not land")
    parts += [f"time {duration(p['time']['wall_seconds'])}", _tokens_text(p["tokens"])]
    return f"- {p['id']} ({p['title']}): " + ", ".join(parts)


def _evidence_line(p: dict) -> str | None:
    """Where the phase's round files, defect reports and diff are, relative to the nebula
    folder; None when it has none of them."""
    ev = p["evidence"]
    parts = []
    if ev["rounds"]:
        where = Path(ev["rounds"][0]["file"]).relative_to(ev["folder"])
        where = f"reviews/{p['id']}/" if where.parent == Path("reviews", p["id"]) else where.as_posix()
        parts.append(f"{_plural(len(ev['rounds']), 'review round')} in {where}")
    if ev["defects"]:
        parts.append(f"{_plural(len(ev['defects']), 'defect report')} in defects/{p['id']}/")
    if ev["diff"]:
        parts.append("diff " + "..".join(sha[:10] for sha in ev["diff"].split("..", 1)))
    return "  - evidence: " + ", ".join(parts) if parts else None


def _agent_line(a: dict) -> str:
    u = a["usage"]
    cost = (f"tokens {count(sum(u[k] for k in TOKEN_FIELDS.values()))} (output {count(u['output_tokens'])}), "
            f"time {duration(u['active_seconds'])}") if u else "tokens unknown, time unknown"
    c = a.get("context")
    if c is not None:
        cost += (f", context: {c['results']} results ({count(c['result_chars'])} chars), "
                 f"largest {count(c['largest_chars'])} chars ({c['largest_tool']}), "
                 f"{c['repeated']} repeated ({count(c['repeated_chars'])} chars), {c['images']} images")
    return f"{a['role']} {a['agent_id']}: {cost}, " + (a["transcript"] or "no transcript found")


def _version_line(v: dict) -> str:
    line = (f"- {v['version'] or 'unknown'} {v['config_hash'] or 'unknown'}: {v['passed']} of {v['rounds']} "
            f"rounds passed, first review passed {v['first_passed']} of {v['first_reviews']}")
    return line + (f", skew: {v['skew']}" if v["skew"] else "")


def _outcome_text(g: dict) -> str:
    return (f"first review passed {g['first_review_passed']} of {_plural(g['phases_reviewed'], 'phase')}, "
            f"{_plural(g['failed_reviews'], 'failed review')}")


def _lesson_line(o: dict) -> str:
    return (f"- {o['id']} applied in {', '.join(o['applied_in'])}: {_outcome_text(o['applied'])}; "
            f"not applied ({_plural(o['not_applied']['nebulas'], 'nebula')}): {_outcome_text(o['not_applied'])}")


def markdown(data: dict) -> str:
    lines = [f"# Signals for {data['repo']}"]
    for n in data["nebulas"]:
        lines += ["", f"## {n['name']}: {n['title']}" + (" (hardening)" if n["hardening"] else "")]
        if n["request_sources"]:
            lines.append("Request from: " + "; ".join(n["request_sources"]))
        lines += [f"Approval: {n['approval']}. Base: {n['base']}. Time {duration(n['time']['wall_seconds'])}, "
                  f"{_tokens_text(n['tokens'])}.", "", "Phases:"]
        for p in n["phases"]:
            lines.append(_phase_line(p))
            if p["friction"]:
                lines.append(f"  - friction: {p['friction']}")
            folder = p["evidence"]["folder"]
            lines += [f"  - {n['name']} {p['id']} round {f['round']}: {f['text']} "
                      f"({Path(f['file']).relative_to(folder).as_posix()})" for f in p["findings"]]
            evidence_line = _evidence_line(p)
            if evidence_line:
                lines.append(evidence_line)
            lines += [f"  - check failed {c['times']}x: {c['scope']}: {c['command']}"
                      for c in p["failed_checks"]]
            lines += [f"  - follow-up {f['sha']} {f['date']}: {f['subject']}"
                      for f in p["outcome"]["follow_ups"]]
            lines += [f"  - agent {_agent_line(a)}" for a in p["agents"]]
        if not n["phases"]:
            lines.append("- none")
        if n["comments"]:
            lines += ["", "Comments:"]
            for c in n["comments"]:
                where = f" in {c['section']}" if c["section"] else ""
                lines.append(f"- {c['id']} ({'resolved' if c['resolved'] else 'open'}){where} "
                             f"on {c['quote']!r}")
                lines += [f"  - {t['author']}: {t['body']}" for t in c["thread"]]
        if n["decisions"]:
            lines += ["", "Decisions:"] + [f"- {d}" for d in n["decisions"]]
        if n["agents"]:
            lines += ["", "Nebula agents:"] + [f"- {_agent_line(a)}" for a in n["agents"]]
        if n["quotes"]:
            lines += ["", "Quotes findings:"] + [f"- {q}" for q in n["quotes"]]
        extras = n["extras"]
        shown = (["ledger.jsonl"] if extras["ledger"] else []) + \
            ([f"{_plural(extras['judgements'], 'judgement')} in judgements/"] if extras["judgements"] else [])
        if shown:
            lines += ["", "Extras: " + ", ".join(shown)]
    t = data["totals"]
    if t["by_version"]:
        lines += ["", "Review health:"] + [_version_line(v) for v in t["by_version"]]
    if data["lesson_outcomes"]:
        lines += ["", "Lesson outcomes:"] + [_lesson_line(o) for o in data["lesson_outcomes"]]
    lines += ["", f"{t['nebulas']} nebulas, {t['phases']} phases, {t['clean']} clean, "
                  f"{t['failed_reviews']} failed reviews, {t['spec_defects']} spec defects, "
                  f"{t['human_comments']} human comments, {t['merged']} merged, {t['reverted']} reverted; "
                  f"first review passed for {t['first_review_passed']} of {t['phases_reviewed']} phases; "
                  f"{_tokens_text(t['tokens'], unrecorded=False)}, median phase time "
                  + (f"{duration(t['median_phase_seconds'])} over {_plural(t['phases_timed'], 'phase')}"
                     if t["phases_timed"] else "unknown")]
    return "\n".join(lines)
