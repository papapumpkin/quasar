"""Exact-commit replay and the preregistered paired shadow-judge analysis."""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from quasar_core import audit
from quasar_core import core
from quasar_core import judge
from quasar_core import ledger
from quasar_core import nebula_store
from quasar_core import review_doc
from quasar_core import review_records
from quasar_core import spectext

KIND = "judge-replay"
CONFLICTS_FILE = "replay-conflicts.json"
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
VARIANTS = ("original", "paraphrase", "reverse-options", "flip-fact")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def content_hash(value):
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode())


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def verified_capture(proof, sha, capture):
    return (matches(DIGEST, capture)
            and judge.parse_proof(proof)[0] == sha
            and digest(proof.encode()) == capture)


def check_case(data):
    required = {"phase", "sha", "phase_file", "proof", "diff", "facts", "notes",
                "provenance", "criterion_labels", "variants"}
    if set(data) != required:
        raise ValueError("replay data must contain " + ", ".join(sorted(required)))
    if not matches(SHA, data["sha"]) or not isinstance(data["phase"], str):
        raise ValueError("phase and full commit SHA are required")
    phase = data["phase_file"]
    if (not isinstance(phase, dict) or set(phase) != {"body", "lands"}
            or not isinstance(phase["body"], str) or not isinstance(phase["lands"], bool)):
        raise ValueError("phase_file must have body text and a boolean lands")
    if not all(isinstance(data[k], str) for k in ("proof", "diff")):
        raise ValueError("proof and diff must be text")
    if not isinstance(data["facts"], dict) or (data["notes"] is not None
                                                and not isinstance(data["notes"], str)):
        raise ValueError("facts must be an object and notes must be text or null")
    p = data["provenance"]
    if not isinstance(p, dict) or p.get("kind") not in ("ledger", "archive", "fixture"):
        raise ValueError("provenance must be ledger, archive or fixture")
    stamp = ledger.parse_time(p.get("reviewed_at"))
    if type(p.get("review_sequence", 0)) is not int or p.get("review_sequence", 0) < 0:
        raise ValueError("review sequence must be a nonnegative integer")
    if (not matches(SHA, p.get("base")) or not stamp
            or not verified_capture(data["proof"], data["sha"], p.get("proof_hash"))):
        raise ValueError("comparison base, review time and exact-SHA capture digest are required")
    if p["kind"] != "fixture":
        if (p.get("checked_sha") != data["sha"] or p.get("reviewed_sha") != data["sha"]
                or p.get("verdict") not in ("pass", "fail")
                or not all(matches(DIGEST, p.get(k)) for k in ("spec_hash", "nebula_hash"))
                or not isinstance(p.get("review_receipt"), str) or not p["review_receipt"]):
            raise ValueError("historical spec hashes and matched check and review receipts are required")
    if p["kind"] == "archive":
        verify_archive_spec(data, p)
    if p["kind"] == "ledger" and not all(matches(DIGEST, p.get(k))
                                         for k in ("round_hash", "ledger_prefix_hash")):
        raise ValueError("ledger replay requires frozen round and ledger-prefix hashes")
    labels = data["criterion_labels"]
    expected = {f"done_{i}" for i, _ in enumerate(judge.done_when_items(
        spectext.sections(phase["body"]).get("done when", ""), include_prose=True), 1)}
    if (not isinstance(labels, dict) or not set(labels) <= expected
            or any(v not in judge.TYPED_OPTIONS for v in labels.values())):
        raise ValueError("criterion labels must map Done when IDs to typed outcomes")
    variants = data["variants"]
    if not isinstance(variants, dict) or not set(variants) <= {"paraphrase", "flip-fact"}:
        raise ValueError("variants may provide a paraphrase or fact flip")
    if "paraphrase" in variants and not isinstance(variants["paraphrase"], str):
        raise ValueError("paraphrase must provide replacement Done when text")
    if "flip-fact" in variants:
        f = variants["flip-fact"]
        if (not isinstance(f, dict) or set(f) != {"proof", "diff"}
                or not all(isinstance(v, str) for v in f.values())
                or judge.parse_proof(f["proof"])[0] != data["sha"]):
            raise ValueError("fact flip must provide matching proof and diff text")


def verify_archive_spec(data, p):
    phase_text, nebula_text = p.get("phase_spec"), p.get("nebula_spec")
    if (not isinstance(phase_text, str) or not isinstance(nebula_text, str)
            or not isinstance(p.get("capture_source"), str) or not p["capture_source"]):
        raise ValueError("archive requires historical spec files and a capture receipt reference")
    try:
        phase, body = spectext.parse_frontmatter(phase_text)
        nebula, overview = spectext.parse_frontmatter(nebula_text)
    except core.QuasarError as exc:
        raise ValueError("archive spec frontmatter is invalid") from exc
    fixed = {k: v for k, v in spectext.sections(overview).items() if k != "decisions"}
    meta = {k: v for k, v in nebula.items() if k != "pr"}
    hashes_match = (digest(phase_text.encode()) == p["spec_hash"]
                    and digest(json.dumps([meta, fixed], sort_keys=True).encode()) == p["nebula_hash"])
    phase_match = (phase.get("id") == data["phase"] and body == data["phase_file"]["body"]
                   and data["phase_file"]["lands"] == (str(phase.get("lands", True)).lower() != "false"))
    if not hashes_match or not phase_match:
        raise ValueError("historical phase and nebula files must match the archived spec receipts")


def case_provenance_problem(case):
    p = case["data"]["provenance"]
    if case["source"] == "real":
        if p["kind"] == "fixture" or p["verdict"] != case["label"]:
            return "real case verdict must agree with its review receipt"
    elif p["kind"] != "fixture":
        return "synthetic case requires fixture provenance"
    return None


def real_case(neb, pid, sha, verdict, phase, proof, diff, changes, provenance):
    phase_file = {"body": phase["body"], "lands": phase["lands"]}
    return {"id": f"{neb}--{pid}--{sha}", "kind": KIND, "group": neb, "source": "real",
            "label": verdict, "defect": None,
            "data": {"phase": pid, "sha": sha, "phase_file": phase_file, "proof": proof,
                     "diff": diff, "facts": judge.phase_facts(changes, proof, sha, sha, phase_file),
                     "notes": None, "provenance": provenance, "criterion_labels": {}, "variants": {}}}


def strict_events(path):
    raw = path.read_bytes()
    events = [json.loads(line) for line in raw.splitlines()]
    if not raw.endswith(b"\n") or not all(isinstance(e, dict) and ledger.parse_time(e.get("ts"))
                                          and isinstance(e.get("event"), str) for e in events):
        raise ValueError("incomplete ledger")
    return events


def capture_proof(neb, pid, sha, current, check):
    files = [neb.proofs_dir / f"{pid}.md", *review_records.round_files(neb.proofs_dir / pid),
             *review_records.round_files(neb.proofs_dir / pid / core.CHECK_PROOFS)]
    captured = check.get("proof_hash")
    if captured is None and current.get("checked_sha") == sha:
        captured = current.get("proof_hash")
    if not matches(DIGEST, captured):
        return None, "missing_capture_digest"
    matched = []
    for path in files:
        if path.is_file():
            proof = path.read_bytes().decode()
            if judge.parse_proof(proof)[0] == sha:
                matched.append(proof)
    if not matched:
        return None, "missing_exact_proof"
    for proof in matched:
        if verified_capture(proof, sha, captured):
            return proof, None
    return None, "mismatched_capture_digest"


def complete_history(events, state):
    """Cross-check retained command counts and the integration sequence."""
    lands = [e for e in events if e["event"] == "land" and e.get("outcome") == "landed"]
    actual = [(e.get("phase"), e.get("sha")) for e in lands]
    expected = sorted((p["merge_index"], pid, p.get("commit"))
                      for pid, p in state["phases"].items() if p.get("merge_index"))
    if (actual != [(pid, sha) for _, pid, sha in expected]
            or [i for i, _, _ in expected] != list(range(1, len(expected) + 1))):
        return False
    for pid, phase in state["phases"].items():
        own = [e for e in events if e.get("phase") == pid]
        counts = phase.get("counts", {})
        if (sum(e["event"] == "check" for e in own) != counts.get("checks", 0)
                or sum(e["event"] == "review" and e.get("verdict") == "fail" for e in own)
                != counts.get("failed_reviews", 0)):
            return False
    return True


def joined_review(repo, neb, state, meta, phases, events, index, event, round_hash, diff_for):
    pid, sha = event.get("phase"), event.get("sha")
    before = events[:index]
    starts = [i for i, e in enumerate(before) if e["event"] == "start" and e.get("phase") == pid]
    checks = [i for i, e in enumerate(before) if e["event"] == "check"
              and e.get("phase") == pid and e.get("sha") == sha]
    if not starts or not checks or checks[-1] < starts[-1]:
        return None, "missing_check_join"
    check_at = checks[-1]
    check, start = events[check_at], events[starts[-1]]
    if check.get("ok") is not True or check.get("sha") != sha:
        return None, "missing_check_join"
    phase = phases.get(pid)
    if (phase is None or phase["hash"] != start.get("spec_hash")
            or neb.nebula_hash() != start.get("nebula_hash")):
        return None, "missing_historical_spec"
    later_capture = any(e["event"] == "check" and e.get("phase") == pid and e.get("ok") is True
                        for e in events[check_at + 1:])
    current = {} if later_capture else state["phases"][pid]
    proof, problem = capture_proof(neb, pid, sha, current, check)
    if problem:
        return None, problem
    landed = [e.get("sha") for e in events[:check_at]
              if e["event"] == "land" and e.get("outcome") == "landed"]
    base = landed[-1] if landed else state.get("base_sha")
    if not matches(SHA, base):
        return None, "missing_comparison_base"
    try:
        diff, changes = diff_for(repo, base, sha)
    except core.QuasarError:
        return None, "missing_git_objects"
    provenance = {"kind": "ledger", "base": base, "reviewed_at": event["ts"],
                  "checked_sha": sha, "reviewed_sha": sha, "verdict": event["verdict"],
                  "review_sequence": index + 1,
                  "proof_hash": digest(proof.encode()), "spec_hash": start["spec_hash"],
                  "nebula_hash": start["nebula_hash"], "round_hash": round_hash,
                  "ledger_prefix_hash": content_hash(events[:index + 1]),
                  "review_receipt": f"ledger:{index + 1}/round:{event['round']}/check:{check_at + 1}"}
    case = real_case(neb.dir.name, pid, sha, event["verdict"], phase, proof, diff, changes,
                     provenance)
    checks = spectext.as_list(meta.get("checks")) + phase["checks"]
    if checks:
        case["data"]["facts"]["check_results"] = {"sha": sha, "commands": dict.fromkeys(checks, "0")}
    return case, None


def build_cases(repo, exclude, diff_for, verdict_line):
    cases, skipped, conflicts = [], Counter(), set()
    root = nebula_store.quasar_home() / nebula_store.repo_key(repo)
    for folder in nebula_store.nebula_dirs(root):
        neb = nebula_store.Nebula(folder.name, cwd=repo)
        try:
            with neb.lock():
                found, counts, blocked = read_nebula(repo, neb, diff_for, verdict_line)
        except (OSError, ValueError, KeyError, TypeError, core.QuasarError):
            skipped["replay_unreadable_history"] += 1
        else:
            conflicts.update(blocked)
            if folder.name not in exclude:
                cases.extend(found)
                skipped.update(counts)
    return cases, skipped, conflicts


def read_nebula(repo, neb, diff_for, verdict_line):
    events = strict_events(neb.dir / ledger.LEDGER_FILE)
    reviews = [(i, e) for i, e in enumerate(events) if e["event"] == "review"]
    verdicts = defaultdict(set)
    for _, event in reviews:
        phase, sha = event.get("phase"), event.get("sha")
        if matches(core.NAME_RE, phase) and matches(SHA, sha):
            verdict = event.get("verdict")
            if verdict in ("pass", "fail"):
                verdicts[phase, sha].add(verdict)
    conflicts = {key for key, labels in verdicts.items() if labels == {"pass", "fail"}}
    try:
        cases, skipped = join_nebula(repo, neb, events, reviews, conflicts, diff_for, verdict_line)
    except (OSError, ValueError, KeyError, TypeError, core.QuasarError):
        cases, skipped = [], Counter(replay_unreadable_history=1)
    return cases, skipped, {(neb.dir.name, pid, sha) for pid, sha in conflicts}


def join_nebula(repo, neb, events, reviews, conflicts, diff_for, verdict_line):
    cases, skipped = [], Counter()
    state = json.loads(neb.state_path.read_text())
    if not complete_history(events, state):
        return [], Counter(replay_incomplete_ledger=1)
    meta, phases, errors, _ = neb.load_spec()
    if errors:
        return [], Counter(replay_invalid_spec=1)
    rounds, hashes = {}, {}
    for pid in state["phases"]:
        for path in review_records.round_files(neb.reviews_dir / pid):
            raw = path.read_bytes()
            match = verdict_line.fullmatch(raw.decode().split("\n", 1)[0])
            key = pid, int(path.stem)
            rounds[key] = match.groups() if match else None
            hashes[key] = digest(raw)
    keys = Counter((e.get("phase"), e.get("round")) for _, e in reviews)
    if set(rounds) - set(keys) or any(
            e.get("round") is not None and (e.get("phase"), e["round"]) not in rounds for _, e in reviews):
        return [], Counter(replay_incomplete_ledger=1)
    eligible = {}
    for i, e in reviews:
        pid, sha, verdict = e.get("phase"), e.get("sha"), e.get("verdict")
        key = pid, e.get("round")
        if (pid, sha) in conflicts:
            continue
        if (rounds.get(key) != (verdict, sha) or keys[key] != 1 or not matches(SHA, sha)
                or pid not in state["phases"]):
            skipped["replay_ambiguous_review_join"] += 1
            continue
        case, problem = joined_review(repo, neb, state, meta, phases, events, i, e, hashes[key], diff_for)
        if problem:
            skipped[f"replay_{problem}"] += 1
        elif verdict == "pass" or (pid, sha) not in eligible:
            eligible[pid, sha] = case
    cases.extend(eligible.values())
    return cases, skipped


def validate_experiment(exp):
    settings = exp.get("replay")
    keys = {"endpoint", "model", "runtime", "max_cases", "max_requests", "wall_seconds",
            "timeout", "max_chars", "max_input_tokens", "variants"}
    if not isinstance(settings, dict) or set(settings) != keys:
        return "replay requires these settings: " + ", ".join(sorted(keys))
    if not all(type(settings[k]) is int and settings[k] > 0 for k in
               ("max_cases", "max_requests", "wall_seconds", "timeout", "max_chars", "max_input_tokens")):
        return "replay limits must be positive integers"
    if (not isinstance(settings["endpoint"], str) or not judge._valid_endpoint(settings["endpoint"])
            or not judge.is_loopback(settings["endpoint"])
            or not all(isinstance(settings[k], str) and settings[k].strip() for k in ("model", "runtime"))):
        return "replay requires an explicit loopback endpoint, model and runtime identifier"
    variants = settings["variants"]
    if (not isinstance(variants, list) or not all(v in VARIANTS[1:] for v in variants)
            or len(variants) != len(set(variants))):
        return "invalid replay variants"
    profiles = {"baseline": "baseline", "typed": "typed", "typed-compact": "typed_compact"}
    if (exp["baseline"] != "baseline" or set(exp.get("candidates", [])) != {"typed", "typed-compact"}
            or {a["name"]: a["options"].get("profile") for a in exp["arms"]} != profiles
            or any(a["kind"] != KIND or set(a["options"]) != {"profile"} for a in exp["arms"])):
        return "replay requires baseline, typed and typed-compact primary arms"
    if exp["case_kind"] != KIND or exp["scorer"] != KIND:
        return "replay requires the judge-replay case kind and scorer"
    return None


def time_key(case):
    p = case["data"]["provenance"]
    return ledger.parse_time(p["reviewed_at"]), p.get("review_sequence", 0), case["id"]


def select_cases(cases, ledger_conflicts=()):
    exact = defaultdict(list)
    selected, excluded = [], Counter()
    blocked = set(ledger_conflicts)
    if blocked:
        excluded["replay_conflicting_sha"] = len(blocked)
    for case in cases:
        if case["source"] == "real":
            exact[case["group"], case["data"]["phase"], case["data"]["sha"]].append(case)
        else:
            selected.append(case)
    units = defaultdict(list)
    for (group, phase, sha), copies in exact.items():
        if (group, phase, sha) in blocked:
            continue
        labels = {c["label"] for c in copies}
        if len(labels) > 1:
            excluded["conflicting_exact_sha"] += 1
            continue
        # An explicitly imported archive can add independently labelled criteria or notes.
        preferred = [c for c in copies if c["data"]["provenance"]["kind"] == "archive"] or copies
        if len(preferred) != 1:
            excluded["ambiguous_exact_sha"] += 1
            continue
        excluded["duplicate_exact_sha"] += len(copies) - 1
        case = preferred[0]
        units[group, phase, case["label"]].append(case)
    for (_, _, label), revisions in units.items():
        selected.append((min if label == "fail" else max)(revisions, key=time_key))
        excluded["other_eligible_revisions"] += len(revisions) - 1
    return sorted(selected, key=lambda c: c["id"]), excluded


def split_cases(cases):
    # Real cohorts are chronological by their latest observed review. Fixtures
    # follow a separate split so their presence cannot move real groups.
    groups = {}
    for case in cases:
        group = case["group"]
        stamp = time_key(case)[0]
        is_real, latest = groups.get(group, (False, stamp))
        groups[group] = (is_real or case["source"] == "real", max(latest, stamp))
    halves = {"fit": [], "test": []}
    for real in (True, False):
        ordered = sorted((stamp, group) for group, (is_real, stamp) in groups.items() if real == is_real)
        mid = (len(ordered) + 1) // 2
        halves["fit"].extend(g for _, g in ordered[:mid])
        halves["test"].extend(g for _, g in ordered[mid:])
    return {key: [c["id"] for c in cases if c["group"] in names] for key, names in halves.items()}


def snapshot(exp, cases, exclusions, limit, ledger_conflicts=()):
    selected, skipped = select_cases(cases, ledger_conflicts)
    cap = min(limit, exp["replay"]["max_cases"]) if limit else exp["replay"]["max_cases"]
    groups = defaultdict(list)
    for case in selected:
        groups[case["group"]].append(case)
    sample = []
    # Sample entire groups deterministically before making the temporal split.
    for name in sorted(groups, key=lambda name: digest(name.encode())):
        if len(sample) + len(groups[name]) <= cap:
            sample.extend(groups[name])
        else:
            skipped["case_limit"] += len(groups[name])
    sample.sort(key=lambda c: c["id"])
    implementation = {name: digest(Path(__file__).with_name(name).read_bytes())
                      for name in ("experiment.py", "judge.py", "judge_replay.py")}
    return {"experiment": exp, "implementation": implementation,
            "limit": limit, "split": split_cases(sample),
            "ledger_conflicts": sorted(list(key) for key in ledger_conflicts),
            "input_hashes": {c["id"]: content_hash(c) for c in cases},
            "exclusions": dict(Counter(exclusions) + skipped), "cases": sample}


def current_snapshot(root, exp, cases, limit, skipped):
    """The snapshot a run would freeze now; `skipped` is every kind's skip counts."""
    path = root / CONFLICTS_FILE
    blocked = [tuple(key) for key in json.loads(path.read_text())] if path.is_file() else []
    return snapshot(exp, cases, {k: v for k, v in skipped.items() if k.startswith("replay_")},
                    limit, blocked)


def frozen_snapshot(run_dir):
    path = run_dir / "snapshot.json"
    stored = json.loads(path.read_text())
    manifest = stored["manifest"]
    if content_hash(manifest) != stored["sha256"]:
        raise core.QuasarError("replay snapshot integrity check failed")
    return manifest


def jobs(manifest):
    exp = manifest["experiment"]
    cases = {c["id"]: c for c in manifest["cases"]}
    for variant in ("original", *exp["replay"]["variants"]):
        for half in ("fit", "test"):
            for cid in manifest["split"][half]:
                case = cases[cid]
                if (variant not in ("original", "reverse-options")
                        and variant not in case["data"]["variants"]):
                    continue
                for arm in exp["arms"]:
                    yield case, arm, variant


def run_arm(options, case):
    settings, profile, variant = options["settings"], options["profile"], options["variant"]
    data = case["data"]
    phase = data["phase_file"]
    spec = spectext.sections(phase["body"])
    proof, diff, facts = data["proof"], data["diff"], data["facts"]
    if variant == "paraphrase":
        spec["done when"] = data["variants"][variant]
        phase = {**phase, "body": "## Done when\n" + spec["done when"]}
    elif variant == "flip-fact":
        flipped = data["variants"][variant]
        proof, diff = flipped["proof"], flipped["diff"]
        receipt = {k: v for k, v in facts.items() if k == "check_results" and proof == data["proof"]}
        facts = {**judge.phase_facts(facts_to_changes(facts), proof, data["sha"], data["sha"], phase),
                 **receipt}
    config = judge.JudgeConfig(settings["endpoint"], settings["model"], None, settings["timeout"],
                               judge.DEFAULT_ACCEPT, judge.DEFAULT_REJECT, settings["max_chars"],
                               "replay", max_input_tokens=settings["max_input_tokens"],
                               reverse_choice_options=variant == "reverse-options")
    if profile == "baseline":
        facts = {k: v for k, v in facts.items() if k != "check_results"}
    result = judge.score_review(config, phase, spec, facts, proof, diff, data["notes"], data["sha"],
                                profile=profile)
    error = result["error"]
    if result["model"] != settings["model"]:
        error = "model mismatch"
    output = {k: result[k] for k in ("criteria", "risk_score", "vetoed_by", "defer_reason",
                                      "budget", "profile", "template_version")}
    return {"output": output, "latency_ms": result["latency_ms"],
            "input_tokens": result["input_tokens"], "cost_usd": None, "error": error}


def facts_to_changes(facts):
    return "".join(f"{status}\0{path}\0" for status, key in
                   (("A", "added"), ("M", "modified"), ("D", "deleted")) for path in facts.get(key, []))


def worker_command() -> list[str]:
    """The argv of the worker that runs one arm on one case, read as JSON on stdin."""
    return core.program_command("judge_replay")


def bounded_arm(options, case, seconds):
    # The subprocess deadline bounds an HTTP peer that keeps sending partial responses.
    started = time.monotonic()
    try:
        proc = subprocess.run(worker_command(), input=json.dumps([options, case]),
                              capture_output=True, text=True, timeout=seconds)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        error = "worker failed"
    except subprocess.TimeoutExpired:
        error = "deadline exceeded"
    return {"output": None, "latency_ms": round(1000 * (time.monotonic() - started)),
            "input_tokens": None, "cost_usd": None, "error": error}


def freeze(run_dir, manifest):
    """Store the snapshot once, or confirm an earlier one matches it."""
    if (run_dir / "snapshot.json").is_file():
        if frozen_snapshot(run_dir) != manifest:
            raise core.QuasarError("replay inputs changed; use a new run ID")
    else:
        audit.write_json(run_dir / "snapshot.json", {"manifest": manifest, "sha256": content_hash(manifest)})


def read_journal(path):
    """The journal's records and the byte length they fill. Each record is written
    whole and newline-terminated, so only a final unterminated line can be torn."""
    if not path.is_file():
        return [], 0
    raw = path.read_bytes()
    end = raw.rfind(b"\n") + 1
    return [json.loads(line) for line in raw[:end].splitlines()], end


def run_frozen(run_dir, manifest, dispatch):
    settings = manifest["experiment"]["replay"]
    freeze(run_dir, manifest)
    results = run_dir / "results.jsonl"
    rows, end = read_journal(results)
    if results.is_file():
        with results.open("r+b") as torn:
            torn.truncate(end)
    attempts = {(row["case"], row["arm"], row["variant"]): row for row in rows}
    with results.open("a", encoding="utf-8") as out:
        deadline = min((r["started"] for r in attempts.values()), default=time.time()) + settings["wall_seconds"]
        for case, arm, variant in jobs(manifest):
            key = case["id"], arm["name"], variant
            remaining = deadline - time.time()
            if len(attempts) >= settings["max_requests"] or remaining <= 0:
                break
            if key in attempts:
                continue
            row = dict(zip(("case", "arm", "variant"), key),
                       started=time.time(), output=None, latency_ms=None, input_tokens=None,
                       cost_usd=None, error="interrupted")
            out.write(json.dumps(row) + "\n")
            out.flush()
            attempts[key] = row
            options = {**arm["options"], "settings": settings, "variant": variant}
            row.update(dispatch(arm["kind"], options, case, min(remaining, settings["timeout"])))
            out.write(json.dumps(row) + "\n")
            out.flush()


def risk(row):
    if not row or row["error"] or not row["output"]:
        return None
    value = row["output"].get("risk_score")
    if type(value) in (float, int) and 0 <= value <= 1:
        return value
    return None


def vetoed(row):
    """A scored row that the current judge fails by veto. Rows without `vetoed_by` have none."""
    return risk(row) is not None and bool(row["output"].get("vetoed_by"))


def percentile(values, p):
    values = sorted(values)
    return values[max(0, math.ceil(len(values) * p) - 1)] if values else None


def rank_flags(cases, rows):
    def key(c):
        row = rows[c["id"]]
        return not vetoed(row), -risk(row), c["id"]

    ranked = sorted(cases, key=key)
    return {c["id"] for c in ranked[:len(cases) // 4]}


def fit_policy(cases, rows):
    scored = [rows.get(c["id"]) for c in cases]
    forced = sum(risk(row) is None for row in scored)
    vetoes = sum(map(vetoed, scored))
    scores = [risk(row) for row in scored if not vetoed(row)]
    budget = len(cases) // 4
    if len({c["label"] for c in cases}) < 2 or forced + vetoes > budget:
        return None
    # Whole score ties get one decision. Take the broadest feasible threshold.
    remaining = budget - forced - vetoes
    cutoff = math.inf
    for score, count in sorted(Counter(x for x in scores if x is not None).items(), reverse=True):
        if count > remaining:
            break
        remaining -= count
        cutoff = score
    return cutoff


def action(row, cutoff):
    score = risk(row)
    if score is None:
        return "defer"
    if cutoff is None:
        return "unfitted"
    return "flag" if vetoed(row) or score >= cutoff else "clear"


def failed(case):
    return case["label"] == "fail"


def support(cases):
    counts = Counter(c["label"] for c in cases)
    groups = {label: len({c["group"] for c in cases if c["label"] == label})
              for label in ("pass", "fail")}
    return {label: {"cases": counts[label], "groups": groups[label]} for label in groups}


def adequate(cases):
    return all(v["cases"] >= 10 and v["groups"] >= 3 for v in support(cases).values())


def outcomes(cases, rows, cutoff):
    counts = Counter()
    for c in cases:
        row = rows.get(c["id"])
        decision = action(row, cutoff)
        counts[decision] += 1
        counts[f"{decision}_{c['label']}"] += 1
        counts["caught"] += failed(c) and decision in ("flag", "defer")
        counts["errors"] += bool(row and row["error"])
        counts["unattempted"] += row is None
    shares = {d: {"n": counts[d], "failures": counts[f"{d}_fail"],
                  "failure_share": round(counts[f"{d}_fail"] / counts[d], 4) if counts[d] else None,
                  "coverage": round(counts[d] / len(cases), 4) if cases else None}
              for d in ("flag", "clear", "defer", "unfitted")}
    routed = cutoff is not None
    return {**dict.fromkeys(("flag", "clear", "defer", "unfitted", "errors", "unattempted"), 0),
            **counts, "n": len(cases), "failures": sum(map(failed, cases)),
            "caught": counts["caught"] if routed else None,
            "review_volume": counts["flag"] + counts["defer"] if routed else None,
            "actions": shares}


def points(cases, rows):
    return [(p, failed(c)) for c in cases if (p := risk(rows.get(c["id"]))) is not None]


def quality(samples):
    if not samples:
        return {"n": 0}
    bins = defaultdict(list)
    for p, y in samples:
        bins[min(int(5 * p), 4)].append((p, y))
    n = len(samples)
    return {"n": n, "brier": round(sum((p - y) ** 2 for p, y in samples) / n, 4),
            "log_loss": round(-sum(math.log(max(1e-6, p if y else 1 - p))
                                   for p, y in samples) / n, 4),
            "reliability": [{"bin": i, "n": len(group), "predicted": round(statistics.mean(
                p for p, _ in group), 4), "observed": round(statistics.mean(y for _, y in group), 4)}
                            for i, group in sorted(bins.items())]}


def fit_isotonic(samples):
    blocks = []
    for p in sorted({p for p, _ in samples}):
        ys = [y for x, y in samples if x == p]
        blocks.append((p, sum(ys), len(ys)))
        while len(blocks) > 1 and blocks[-2][1] / blocks[-2][2] > blocks[-1][1] / blocks[-1][2]:
            upper, right, rn = blocks.pop()
            _, left, ln = blocks.pop()
            blocks.append((upper, left + right, ln + rn))
    return blocks


ISOTONIC_MIN = {"per_label": 20, "distinct_risks": 5, "groups": 5}


def calibrate(fit, test, rows, fit_temperature, scaled):
    train, held_out = points(fit, rows), points(test, rows)
    answer = {"raw": quality(held_out), "fit_scored": len(train)}
    if len({y for _, y in train}) < 2:
        return answer
    temperature = fit_temperature(train)
    answer["temperature"] = {"fit": temperature,
                             **quality([(scaled(p, temperature), y) for p, y in held_out])}
    scored_groups = {c["group"] for c in fit if risk(rows.get(c["id"])) is not None}
    if (min(Counter(y for _, y in train).values()) >= ISOTONIC_MIN["per_label"]
            and len({p for p, _ in train}) >= ISOTONIC_MIN["distinct_risks"]
            and len(scored_groups) >= ISOTONIC_MIN["groups"]):
        blocks = fit_isotonic(train)
        mapped = [(next((total / n for upper, total, n in blocks if p <= upper),
                        blocks[-1][1] / blocks[-1][2]), y) for p, y in held_out]
        answer["isotonic"] = quality(mapped)
    return answer


def paired_uncertainty(cases, baseline, candidate):
    by_group = defaultdict(lambda: [0, 0])
    for c in cases:
        delta, failures = by_group[c["group"]]
        if failed(c):
            delta += int(c["id"] in candidate) - int(c["id"] in baseline)
            failures += 1
        by_group[c["group"]] = [delta, failures]
    groups = list(by_group.values())
    if not any(n for _, n in groups):
        return None
    rng = random.Random(173)
    draws = []
    for _ in range(2000):
        sample = rng.choices(groups, k=len(groups))
        n = sum(failures for _, failures in sample)
        if n:
            draws.append(sum(delta for delta, _ in sample) / n)
    return [percentile(draws, 0.025), percentile(draws, 0.975)]


def measurements(rows):
    result = {}
    for key in ("latency_ms", "input_tokens"):
        values = [row[key] for row in rows if row and type(row.get(key)) in (float, int)]
        result[key] = {"n": len(values), "p50": percentile(values, .5), "p95": percentile(values, .95)}
    omissions = Counter()
    units = Counter()
    for row in rows:
        if row and row["output"]:
            budget = row["output"]["budget"]
            omissions.update(budget.get("omissions", {}))
            units[budget.get("unit", "unknown")] += 1
    return {**result, "omissions": dict(omissions), "budget_units": dict(units)}


def criterion_metrics(cases, rows):
    totals, samples = Counter(), []
    for c in cases:
        data = c["data"]
        labels = data["criterion_labels"]
        totals["expected"] += len(judge.done_when_items(
            spectext.sections(data["phase_file"]["body"]).get("done when", ""), include_prose=True))
        totals.update(labels.values())
        row = rows.get(c["id"])
        available = (row["output"] or {}).get("criteria", {}) if row and not row["error"] else {}
        for qid, label in labels.items():
            if qid in available:
                samples.append((available[qid], label))
    totals["paired"] = len(samples)
    if len(samples) >= 20 and len({y for _, y in samples}) >= 2:
        totals["outcomes"] = {label: quality([(ps[label], y == label) for ps, y in samples])
                              for label in judge.TYPED_OPTIONS}
    return dict(totals)


def sensitivity(cases, rows, cutoff):
    selectors = {
        "notes_present": lambda c: c["data"]["notes"] is not None,
        "notes_missing": lambda c: c["data"]["notes"] is None,
        "archive": lambda c: c["data"]["provenance"]["kind"] == "archive",
        "ledger": lambda c: c["data"]["provenance"]["kind"] == "ledger",
        "long_diff": lambda c: len(c["data"]["diff"]) > 8192,
        "short_diff": lambda c: len(c["data"]["diff"]) <= 8192,
    }
    return {name: outcomes([c for c in cases if select(c)], rows, cutoff)
            for name, select in selectors.items()}


def variant_metrics(cases, rows, variants, cutoff):
    summary = {}
    for variant in VARIANTS[1:]:
        counts, deltas = Counter(), []
        for c in cases:
            cid = c["id"]
            other = variants.get((cid, variant))
            if not other:
                continue
            original = rows.get(cid)
            a, b = risk(original), risk(other)
            counts["pairs"] += 1
            counts["original_abstained"] += a is None
            counts["variant_abstained"] += b is None
            counts["action_flips"] += action(original, cutoff) != action(other, cutoff)
            if a is not None and b is not None:
                deltas.append(abs(a - b))
                counts["probability_flips"] += (a >= 0.5) != (b >= 0.5)
        if counts:
            summary[variant] = {**counts, "scored_pairs": len(deltas),
                                "mean_absolute_risk_change": round(statistics.mean(deltas), 4)
                                if deltas else None}
    return summary


def analyze(manifest, results, fit_temperature, scaled):
    exp = manifest["experiment"]
    cases = manifest["cases"]
    names = [a["name"] for a in exp["arms"]]
    rows = {name: {} for name in names}
    variants = {name: {} for name in names}
    for r in results:
        if r["variant"] == "original":
            rows[r["arm"]][r["case"]] = r
        else:
            variants[r["arm"]][r["case"], r["variant"]] = r
    real = {half: [c for c in cases if c["source"] == "real" and c["id"] in ids]
            for half, ids in manifest["split"].items()}
    fit, test = real["fit"], real["test"]
    common = [c for c in test if all(risk(rows[n].get(c["id"])) is not None for n in names)]
    cuts = {name: fit_policy(fit, rows[name]) for name in names}
    fits = {name: outcomes(fit, rows[name], cuts[name]) for name in names}
    deploy = {name: outcomes(test, rows[name], cuts[name]) for name in names}
    fit_times = {name: measurements([rows[name].get(c["id"]) for c in fit]) for name in names}
    test_times = {name: measurements([rows[name].get(c["id"]) for c in test]) for name in names}
    valid = [name for name in exp["candidates"]
             if cuts[name] is not None and fits[name]["failures"] and fits[name]["unattempted"] == 0]
    selected = min(valid, key=lambda name: (-fits[name]["caught"],
                   (fit_times[name]["latency_ms"]["p95"]
                    if fit_times[name]["latency_ms"]["p95"] is not None else math.inf), name), default=None)
    baseline = exp["baseline"]
    flags = {name: rank_flags(common, rows[name]) for name in names}
    catches = {name: sum(failed(c) and c["id"] in flags[name] for c in common) for name in names}
    uncertainty = {name: paired_uncertainty(common, flags[baseline], flags[name])
                   for name in exp["candidates"]}
    why = []
    if not adequate(test) or not adequate(common):
        why.append("inadequate real held-out or common-scored cases or groups")
    if selected is None or cuts[baseline] is None:
        why.append("no eligible fitted comparison")
    if not fit or not test or any(fits[n]["unattempted"] or deploy[n]["unattempted"] for n in names):
        why.append("incomplete real replay")
    if any(deploy[n]["n"] and not points(test, rows[n]) for n in names):
        why.append("missing scored evidence or endpoint")
    if selected:
        a, b = deploy[selected], deploy[baseline]
        a95, b95 = (test_times[n]["latency_ms"]["p95"] for n in (selected, baseline))
        ci = uncertainty[selected]
        if catches[selected] - catches[baseline] < 2 or ci is None or ci[0] <= 0:
            why.append("matched-volume paired ranking target unmet")
        if cuts[baseline] is not None and a["caught"] < b["caught"]:
            why.append("fitted policy missed more real failures")
        if a["defer"] > b["defer"] or a["errors"] > b["errors"]:
            why.append("candidate had more deferrals or errors")
        if a95 is None or b95 is None or a95 > 1.5 * b95:
            why.append("candidate p95 latency target unmet")
    status = "supported" if not why else "inconclusive" if any(
        reason.startswith(("inadequate", "no eligible", "incomplete", "missing")) for reason in why
    ) else "not supported"
    report = {"status": status, "reasons": why, "selected_on_fit": selected,
              "sample": {"fit": len(manifest["split"]["fit"]), "test": len(manifest["split"]["test"])},
              "ranking_exclusions_by_arm": {
                  name: sum(risk(rows[name].get(c["id"])) is None for c in test) for name in names},
              "eligibility_exclusions": manifest["exclusions"], "real_fit": support(fit),
              "real_test": support(test), "ranking_only": {"support": support(common),
                  "excluded": len(test) - len(common), "slots_per_arm": len(common) // 4,
                  "caught": catches, "paired_recall_difference_95": uncertainty}, "arms": {}}
    synthetic = [c for c in cases if c["source"] != "real"]
    for name in names:
        cutoff = cuts[name]
        report["arms"][name] = {
            "fit_cutoff": "deferrals and vetoes only" if cutoff == math.inf else cutoff,
            "real_fit": fits[name], "real_test": deploy[name],
            "real_fit_resources": fit_times[name], "real_test_resources": test_times[name],
            "real_test_calibration": calibrate(fit, test, rows[name], fit_temperature, scaled),
            "real_test_sensitivity": sensitivity(test, rows[name], cutoff),
            "real_test_criteria": criterion_metrics(test, rows[name]) if name != baseline else {},
            "real_test_variants": variant_metrics(test, rows[name], variants[name], cutoff),
            "synthetic": outcomes(synthetic, rows[name], cutoff),
            "synthetic_resources": measurements([rows[name].get(c["id"]) for c in synthetic]),
            "synthetic_variants": variant_metrics(synthetic, rows[name], variants[name], cutoff),
        }
    return report


COHORTS = (("real fit", "real_fit"), ("real test", "real_test"), ("synthetic", "synthetic"))


def _num(value):
    if value is None:
        return "n/a"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:.4g}"
    return str(int(value)) if isinstance(value, float) else str(value)


def _support(counts):
    return "; ".join(f"{label} {v['cases']} cases in {v['groups']} groups" for label, v in counts.items())


def cohorts(manifest):
    """Case IDs per summary cohort, formed as `analyze` forms them."""
    real = {c["id"] for c in manifest["cases"] if c["source"] == "real"}
    return {"real fit": {cid for cid in manifest["split"]["fit"] if cid in real},
            "real test": {cid for cid in manifest["split"]["test"] if cid in real},
            "synthetic": {c["id"] for c in manifest["cases"] if c["source"] != "real"}}


def latest_originals(rows):
    """The last original-variant row per arm and case: the row `analyze` scores."""
    return {(r["arm"], r["case"]): r for r in rows if r["variant"] == "original"}


def summary(result, rows, manifest):
    """The Markdown lines summarising an `analyze` result. They hold aggregate counts
    only: no case IDs, nebula names or outputs."""
    members = cohorts(manifest)
    originals = latest_originals(rows)
    ranking = result["ranking_only"]
    out = ["# Paired shadow-judge replay", "",
           f"- Status: {result['status']}",
           f"- Reasons: {'; '.join(result['reasons']) or 'none'}",
           f"- Selected on fit: {result['selected_on_fit'] or 'none'}",
           f"- Sample: {result['sample']['fit']} fit, {result['sample']['test']} test",
           f"- Real fit support: {_support(result['real_fit'])}",
           f"- Real test support: {_support(result['real_test'])}",
           f"- Ranking-only support: {_support(ranking['support'])}; {ranking['excluded']} excluded, "
           f"{ranking['slots_per_arm']} slots per arm",
           "", "## Arms", "",
           "| arm | cohort | cases | flag | clear | defer | unfitted | scored | errors "
           "| deferrals by reason | latency ms p50/p95 | input tokens p50/p95, summed over questions |",
           "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for name, arm in result["arms"].items():
        for cohort, key in COHORTS:
            done = [r for (a, cid), r in originals.items() if a == name and cid in members[cohort]]
            reasons = Counter((r["output"] or {}).get("defer_reason") for r in done if not r["error"])
            reasons.pop(None, None)
            by_reason = ", ".join(f"{review_doc._cell(k)} {v}" for k, v in sorted(reasons.items())) or "none"
            counts = arm[key]
            lat, tok = arm[f"{key}_resources"]["latency_ms"], arm[f"{key}_resources"]["input_tokens"]
            out.append(f"| {review_doc._cell(name)} | {cohort} | {counts['n']} | {counts['flag']} | "
                       f"{counts['clear']} | {counts['defer']} | {counts['unfitted']} | "
                       f"{sum(risk(r) is not None for r in done)} | {sum(bool(r['error']) for r in done)} | "
                       f"{by_reason} | {_num(lat['p50'])}/{_num(lat['p95'])} | "
                       f"{_num(tok['p50'])}/{_num(tok['p95'])} |")
    out += ["", "The defer count includes errors and unattempted cases. Input tokens are summed over "
            "the questions in one /v1/systemone request.",
            "", "## Real test calibration", "",
            "| arm | scored | Brier | log loss | temperature | scaled Brier | scaled log loss |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for name, arm in result["arms"].items():
        cal = arm["real_test_calibration"]
        raw, scaled = cal["raw"], cal.get("temperature", {})
        out.append(f"| {review_doc._cell(name)} | {raw['n']} | {_num(raw.get('brier'))} | "
                   f"{_num(raw.get('log_loss'))} | {_num(scaled.get('fit'))} | "
                   f"{_num(scaled.get('brier'))} | {_num(scaled.get('log_loss'))} |")
    flips = [(name, cohort, variant, m) for name, arm in result["arms"].items()
             for cohort, key in (("real test", "real_test_variants"), ("synthetic", "synthetic_variants"))
             for variant, m in arm[key].items()]
    out += ["", "## Variant flips", ""]
    if not flips:
        return out + ["No variant pairs were run."]
    out += ["| arm | cohort | variant | pairs | probability flips | action flips |",
            "| --- | --- | --- | --- | --- | --- |"]
    return out + [f"| {review_doc._cell(name)} | {cohort} | {variant} | {m['pairs']} | "
                  f"{m.get('probability_flips', 0)} | {m['action_flips']} |"
                  for name, cohort, variant, m in flips]


if __name__ == "__main__":
    options, case = json.load(sys.stdin)
    print(json.dumps(run_arm(options, case)))
