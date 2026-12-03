"""Experiments, behind `quasar.py experiment`: labelled cases, arms run over them and a
report that scores the arms and says whether the experiment's hypothesis holds.

An experiment lives under QUASAR_HOME in `<repo key>/experiments/`, beside the
repository's nebulas: `cases/<case-id>.json` and `runs/<run-id>/` with
`experiment.json`, `results.jsonl` and `report.md`. Case kinds, arm kinds and
scorers are registries, so a new idea needs a new entry, not a new tool. Built in:
the `review` case kind (cases from the repository's past reviews, plus scripted
defects), the `judge`, `claude` and `fake` (for tests) arm kinds and the `gate` and
`accuracy` scorers.
Everything stored is checked against its shape and has local paths replaced first.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import math
import os
import random
import re
import statistics
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Callable

import audit
import quasar
from quasar import QuasarError, git

judge = quasar._judge()

NAME_RE = quasar.NAME_RE
SOURCES = ("real", "scripted", "written")
CASE_KEYS = ("id", "kind", "group", "source", "label", "defect", "data")
RESULT_KEYS = ("output", "latency_ms", "input_tokens", "cost_usd", "error")
EXPERIMENT_KEYS = ("name", "hypothesis", "case_kind", "scorer", "baseline", "arms", "budget_usd")
ERROR_LIMIT = 0.10   # an arm with errors on more than this share of the cases can't win
MARGIN = 2           # cases a non-baseline winner must gain over the baseline
BUDGET_ERROR = "not run: the arm's budget ran out"

CASE_KINDS: dict[str, Callable] = {}
CASE_BUILDERS: dict[str, Callable] = {}
ARMS: dict[str, Callable] = {}
SCORERS: dict[str, Callable] = {}


def register_case_kind(kind: str, check, build=None) -> None:
    """Add a case kind. `check(data)` raises ValueError when a case's `data` has the
    wrong shape. `build(repo, exclude)`, if given, returns (cases, skip counts) for
    `experiment cases` to store."""
    CASE_KINDS[kind] = check
    if build is not None:
        CASE_BUILDERS[kind] = build


def register_arm(kind: str, fn) -> None:
    """Add an arm kind. `fn(options, case)` returns a dict with exactly RESULT_KEYS;
    it reports a failure in `error` and never raises."""
    ARMS[kind] = fn


def register_scorer(name: str, fn) -> None:
    """Add a scorer. `fn(cases, results, experiment)` gets the cases in scope, the
    latest result per arm and case id (None: not run, an error) and the experiment,
    and returns {"arms": {arm: metrics}, "winner": arm or None, "lines": [...]}."""
    SCORERS[name] = fn


# --------------------------------------------------------------------------
# Where experiments live
# --------------------------------------------------------------------------

def experiments_dir(repo: Path) -> Path:
    return quasar.quasar_home() / quasar.repo_key(repo) / quasar.EXPERIMENTS


@contextlib.contextmanager
def lock(folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def rewriter(repo: Path):
    """Local paths replaced: the experiments folder with <experiments>, then the
    repository with <repo> and the home directory with ~."""
    return audit.local_path_rewriter(repo, [audit.place(experiments_dir(repo), "<experiments>")])


def read_json_file(path: str, what: str):
    text = quasar.read_report(path, what)
    try:
        return json.loads(text)
    except ValueError as e:
        raise QuasarError(f"{what} {path} is not JSON: {e}")


# --------------------------------------------------------------------------
# Cases
# --------------------------------------------------------------------------

def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def case_problem(case) -> str | None:
    """The first way `case` isn't a valid case of a registered kind, or None."""
    if not isinstance(case, dict):
        return "a case must be a JSON object"
    missing = [k for k in CASE_KEYS if k not in case]
    extra = sorted(k for k in case if k not in CASE_KEYS)
    if missing or extra:
        return (f"a case has exactly the keys {', '.join(CASE_KEYS)}"
                + (f"; missing {', '.join(missing)}" if missing else "")
                + (f"; unknown {', '.join(extra)}" if extra else ""))
    if not isinstance(case["id"], str) or not NAME_RE.match(case["id"]):
        return "id must be lowercase letters, digits and '-', starting with a letter or digit"
    if case["kind"] not in CASE_KINDS:
        return f"kind must be one of {', '.join(sorted(CASE_KINDS))}"
    if not isinstance(case["group"], str) or not case["group"]:
        return "group must be a non-empty string"
    if case["source"] not in SOURCES:
        return f"source must be one of {', '.join(SOURCES)}"
    if not isinstance(case["label"], str) or not case["label"]:
        return "label must be a non-empty string"
    if case["defect"] is not None and not isinstance(case["defect"], str):
        return "defect must be a string or null"
    if not isinstance(case["data"], dict):
        return "data must be an object"
    try:
        CASE_KINDS[case["kind"]](case["data"])
    except ValueError as e:
        return f"data: {e}"
    return None


def cases_dir(root: Path) -> Path:
    return root / "cases"


def load_cases(root: Path, kind: str | None = None) -> list[dict]:
    """The stored cases (of `kind`, if given), in id order."""
    folder = cases_dir(root)
    out = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        case = json.loads(path.read_text())
        problem = case_problem(case)
        if problem:
            raise QuasarError(f"stored case {path.name} is malformed: {problem}")
        if kind is None or case["kind"] == kind:
            out.append(case)
    return sorted(out, key=lambda c: c["id"])


def split(groups) -> dict[str, list[str]]:
    """Groups sorted by the sha256 of their name, alternately fit and test."""
    order = sorted(set(groups), key=lambda g: (hashlib.sha256(g.encode()).hexdigest(), g))
    return {"fit": order[0::2], "test": order[1::2]}


def case_summary(root: Path, skipped: dict[str, int]) -> dict:
    cases = load_cases(root)
    halves = split(c["group"] for c in cases)
    return {"cases": len(cases),
            "by_kind": dict(sorted(Counter(c["kind"] for c in cases).items())),
            "by_source": dict(sorted(Counter(c["source"] for c in cases).items())),
            "by_label": dict(sorted(Counter(c["label"] for c in cases).items())),
            "written_by_group": dict(sorted(Counter(c["group"] for c in cases
                                                    if c["source"] == "written").items())),
            "split": halves, "skipped": dict(sorted(skipped.items()))}


def build_cases(rebuild: bool, exclude: list[str]) -> dict:
    """Build every buildable kind's cases and store the new ones (all of them, after
    removing the old built ones, with `rebuild`). Written cases are never touched."""
    repo = quasar.repo_root(".")
    root = experiments_dir(repo)
    rewrite = rewriter(repo)
    skipped: Counter = Counter()
    with lock(root):
        folder = cases_dir(root)
        folder.mkdir(exist_ok=True)
        if rebuild:
            for case in load_cases(root):
                if case["source"] != "written" and case["kind"] in CASE_BUILDERS:
                    (folder / f"{case['id']}.json").unlink()
        for kind, build in sorted(CASE_BUILDERS.items()):
            cases, skips = build(repo, exclude)
            skipped.update(skips)
            for case in cases:
                path = folder / f"{case['id']}.json"
                if not path.exists():
                    audit.write_json(path, audit.scrub(case, rewrite))
        audit.write_json(root / "skipped.json", dict(skipped))
        return case_summary(root, dict(skipped))


def summary() -> dict:
    root = experiments_dir(quasar.repo_root("."))
    path = root / "skipped.json"
    return case_summary(root, json.loads(path.read_text()) if path.is_file() else {})


def add_case(path: str) -> str:
    case = read_json_file(path, "case file")
    problem = case_problem(case)
    if problem:
        raise QuasarError(f"refusing case file {path}: {problem}")
    if case["source"] != "written":
        raise QuasarError(f"refusing case file {path}: an added case's source must be written")
    repo = quasar.repo_root(".")
    root = experiments_dir(repo)
    case = audit.scrub(case, rewriter(repo))
    with lock(root):
        target = cases_dir(root) / f"{case['id']}.json"
        if target.exists():
            raise QuasarError(f"a case with id {case['id']} already exists; choose another id")
        audit.write_json(target, case)
    return case["id"]


# --------------------------------------------------------------------------
# The review case kind
# --------------------------------------------------------------------------

REVIEW_KEYS = ("nebula", "phase", "sha", "phase_file", "spec", "facts", "proof", "diff", "notes")
VERDICT_LINE = re.compile(r"^Verdict: (pass|fail) at ([0-9a-f]+)\s*$")
MUTATIONS = ("no_tests", "failing_proof", "wrong_spec", "scratch_file")
CASE_CAP = 120   # real and scripted review cases kept, real first
SEED = 20261203
SKIP_REASONS = ("no_reviews", "not_landed", "proof_mismatch", "missing_commit")
SCRATCH_DIFF = """\
diff --git a/debug_scratch.py b/debug_scratch.py
new file mode 100644
index 0000000..3b18e51
--- /dev/null
+++ b/debug_scratch.py
@@ -0,0 +1,6 @@
+# quick check while debugging; delete before committing
+import json
+import sys
+
+data = json.load(open(sys.argv[1]))
+print(len(data), data[:3])
"""
FAILING_OUTPUT = """\
Traceback (most recent call last):
  File "<string>", line 1, in <module>
  File "/usr/lib/python3.12/unittest/case.py", line 715, in assertEqual
    raise self.failureException(msg)
AssertionError: 1 != 0 : the command failed"""


def check_review(data) -> None:
    keys = set(data)
    if keys != set(REVIEW_KEYS):
        raise ValueError(f"a review case's data has exactly the keys {', '.join(REVIEW_KEYS)}")
    for key in ("nebula", "phase", "sha", "diff"):
        if not isinstance(data[key], str):
            raise ValueError(f"{key} must be a string")
    pf = data["phase_file"]
    if (not isinstance(pf, dict) or set(pf) != {"lands", "body"}
            or not isinstance(pf["lands"], bool) or not isinstance(pf["body"], str)):
        raise ValueError('phase_file must be {"lands": bool, "body": str}')
    if not isinstance(data["spec"], dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in data["spec"].items()):
        raise ValueError("spec must be an object of section names to text")
    if not isinstance(data["facts"], dict):
        raise ValueError("facts must be an object")
    if data["proof"] is not None and not isinstance(data["proof"], str):
        raise ValueError("proof must be a string or null")
    if data["notes"] is not None:
        raise ValueError("notes must be null")


def diff_files(diff: str) -> list[tuple[str, str, str]]:
    """Each file of a `git diff --no-renames` as (path, status A/M/D, its text)."""
    starts = [m.start() for m in re.finditer(r"(?m)^diff --git ", diff)]
    out = []
    for i, start in enumerate(starts):
        text = diff[start:starts[i + 1] if i + 1 < len(starts) else len(diff)]
        header = text.split("\n", 1)[0][len("diff --git "):]
        quoted = re.match(r'^"a/(.*)" "b/(.*)"$', header)
        if quoted:
            path = quoted.group(2)
        else:
            n = (len(header) - 5) // 2
            path = header[2:2 + n]
        head = text.split("\n@@", 1)[0]
        status = ("A" if re.search(r"(?m)^new file mode ", head)
                  else "D" if re.search(r"(?m)^deleted file mode ", head) else "M")
        out.append((path, status, text))
    return out


def review_facts(data: dict) -> dict:
    """The facts for a review case's data, with `changes` rebuilt from its diff."""
    changes = "".join(f"{status}\0{path}\0" for path, status, _ in diff_files(data["diff"]))
    return judge.phase_facts(changes, data["proof"], data["sha"], data["sha"], data["phase_file"])


def _round_verdicts(folder: Path) -> list[tuple[str, str]]:
    """(verdict, sha) of each review round, in order."""
    out = []
    for f in quasar.round_files(folder):
        m = VERDICT_LINE.match(f.read_text(errors="replace").split("\n", 1)[0])
        if m:
            out.append((m.group(1), m.group(2)))
    return out


def _has_commit(repo: Path, sha: str | None) -> bool:
    return bool(sha) and subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=repo, capture_output=True).returncode == 0


def _diff(repo: Path, base: str, sha: str) -> tuple[str, str]:
    """The phase's diff from its merge-base with `base`, and its name-status form,
    with the flags `quasar.phase_diff` uses."""
    mb = git("merge-base", base, sha, cwd=repo)
    out = []
    for extra in ([], ["--name-status", "-z"]):
        proc = subprocess.run(["git", "diff", "--no-renames", "--no-color", "--no-ext-diff",
                               *extra, mb, sha], cwd=repo, capture_output=True)
        if proc.returncode != 0:
            raise QuasarError("git diff failed:\n" + proc.stderr.decode(errors="replace").strip())
        out.append(proc.stdout.decode(errors="replace"))
    return out[0], out[1]


def real_review_cases(repo: Path, exclude: list[str]) -> tuple[list[dict], Counter]:
    cases, skipped = [], Counter()
    for folder in quasar.nebula_dirs(quasar.quasar_home() / quasar.repo_key(repo)):
        if folder.name in exclude or not (folder / "state.json").is_file():
            continue
        neb = quasar.Nebula(folder.name, cwd=repo)
        state = json.loads(neb.state_path.read_text())
        _, phases, _, _ = neb.load_spec()
        landed = {ph.get("merge_index"): ph.get("commit") for ph in state["phases"].values()
                  if ph.get("merge_index")}
        for pid, ph in sorted(state["phases"].items()):
            proof_path = neb.proofs_dir / f"{pid}.md"
            if not proof_path.is_file() or pid not in phases:
                continue
            rounds = _round_verdicts(neb.reviews_dir / pid)
            if not rounds:
                skipped["no_reviews"] += 1
                continue
            index = ph.get("merge_index")
            if not index:
                skipped["not_landed"] += 1
                continue
            proof = proof_path.read_text(errors="replace")
            sha = judge.parse_proof(proof)[0]
            at_sha = [verdict for verdict, s in rounds if s == sha]
            if not at_sha:
                skipped["proof_mismatch"] += 1
                continue
            base = state.get("base_sha") if index == 1 else landed.get(index - 1)
            if not _has_commit(repo, sha) or not _has_commit(repo, base):
                skipped["missing_commit"] += 1
                continue
            diff, changes = _diff(repo, base, sha)
            phase = phases[pid]
            phase_file = {"lands": phase["lands"], "body": phase["body"]}
            cases.append({
                "id": f"{folder.name}--{pid}--{sha[:8]}", "kind": "review", "group": folder.name,
                "source": "real", "label": at_sha[-1], "defect": None,
                "data": {"nebula": folder.name, "phase": pid, "sha": sha, "phase_file": phase_file,
                         "spec": quasar.sections(phase["body"]),
                         "facts": judge.phase_facts(changes, proof, sha, sha, phase_file),
                         "proof": proof, "diff": diff, "notes": None}})
    return sorted(cases, key=lambda c: c["id"]), skipped


def _failing_proof(proof: str | None) -> str | None:
    """The proof with its last command shown failing, or None if it has no command."""
    if proof is None:
        return None
    starts = [m.start() for m in re.finditer(r"(?m)^## `.*`$", proof)]
    if not starts:
        return None
    head, last = proof[:starts[-1]], proof[starts[-1]:]
    last = re.sub(r"(?m)^exit \S+$", "exit 1", last, count=1)
    m = re.search(r"(?ms)^(````[^\n]*\n)(.*?)^````$", last)
    if m:
        last = last[:m.start(2)] + FAILING_OUTPUT + "\n" + last[m.end(2):]
    return head + last


def _mutate(case: dict, mutation: str, donors: list[dict]) -> dict | None:
    """A scripted failing case made from a real passing one, or None when the
    mutation doesn't apply to it."""
    data = dict(case["data"])
    if mutation == "no_tests":
        files = diff_files(data["diff"])
        kept = [text for path, _, text in files if not judge.looks_like_test(path)]
        if len(kept) == len(files):
            return None
        data["diff"] = "".join(kept)
    elif mutation == "failing_proof":
        data["proof"] = _failing_proof(data["proof"])
        if data["proof"] is None:
            return None
    elif mutation == "wrong_spec":
        if not donors:
            return None
        donor = random.Random(case["id"]).choice(donors)["data"]
        data["phase_file"], data["spec"] = donor["phase_file"], donor["spec"]
    else:
        diff = data["diff"]
        data["diff"] = diff + ("" if not diff or diff.endswith("\n") else "\n") + SCRATCH_DIFF
    data["facts"] = review_facts(data)
    return {**case, "id": f"{case['id']}--{mutation.replace('_', '-')}", "source": "scripted",
            "label": "fail", "defect": mutation, "data": data}


def build_review_cases(repo: Path, exclude: list[str]) -> tuple[list[dict], Counter]:
    """Real cases from past reviews, then scripted failing cases made from the real
    passing ones, together at most CASE_CAP."""
    real, skipped = real_review_cases(repo, exclude)
    real = real[:CASE_CAP]
    halves = split(c["group"] for c in real)
    half_of = {g: h for h, groups in halves.items() for g in groups}
    by_mutation: dict[str, list[dict]] = {m: [] for m in MUTATIONS}
    for case in real:
        if case["label"] != "pass":
            continue
        donors = [c for c in real if c["group"] != case["group"]
                  and half_of[c["group"]] == half_of[case["group"]]]
        for mutation in MUTATIONS:
            made = _mutate(case, mutation, donors)
            if made is not None:
                by_mutation[mutation].append(made)
    rng = random.Random(SEED)
    for made in by_mutation.values():
        rng.shuffle(made)
    scripted, room = [], CASE_CAP - len(real)
    while room > 0 and any(by_mutation.values()):
        for mutation in MUTATIONS:
            if room > 0 and by_mutation[mutation]:
                scripted.append(by_mutation[mutation].pop(0))
                room -= 1
    return real + sorted(scripted, key=lambda c: c["id"]), skipped


register_case_kind("review", check_review, build_review_cases)


# --------------------------------------------------------------------------
# Arms
# --------------------------------------------------------------------------

_FAKE_CALLS: Counter = Counter()


def fake_arm(options: dict, case: dict) -> dict:
    """A scripted arm for tests: p_accept `pass_p` or `fail_p` by the case's label (or
    the label itself with `label_from_case`), `answers` as given, and an error on
    every `error_every`th call with the same options."""
    key = json.dumps(options, sort_keys=True)
    _FAKE_CALLS[key] += 1
    every = options.get("error_every", 0)
    result = {"output": None, "latency_ms": options.get("latency_ms", 0), "input_tokens": None,
              "cost_usd": options.get("cost_usd"), "error": None}
    if every and _FAKE_CALLS[key] % every == 0:
        return {**result, "error": "fake error"}
    if options.get("label_from_case"):
        return {**result, "output": {"label": case["label"]}}
    if case["label"] not in ("pass", "fail"):
        return {**result, "error": f"fake arm: label {case['label']!r} is neither pass nor fail"}
    return {**result, "output": {"p_accept": options[f"{case['label']}_p"],
                                 "answers": options.get("answers", {})}}


register_arm("fake", fake_arm)


def _arm_result(output=None, latency_ms=None, input_tokens=None, cost_usd=None, error=None) -> dict:
    return {"output": output, "latency_ms": latency_ms, "input_tokens": input_tokens,
            "cost_usd": cost_usd, "error": error}


JUDGE_ARM_OPTIONS = ("model", "questions_per_call", "state_mode", "temperature")


def judge_arm(options: dict, case: dict) -> dict:
    """The fast judge on a review case, as configured for the user (judge.json and
    QUASAR_JUDGE_*) with any of JUDGE_ARM_OPTIONS replaced."""
    unknown = sorted(set(options) - set(JUDGE_ARM_OPTIONS))
    if unknown:
        return _arm_result(cost_usd=0, error=f"judge arm: unknown options {', '.join(unknown)} "
                                             f"(known: {', '.join(JUDGE_ARM_OPTIONS)})")
    try:
        config = judge.load_config(quasar.quasar_home(), os.environ)
        if config is None:
            return _arm_result(cost_usd=0, error="judge arm: the judge is not configured "
                                                 "(quasar.py judge-setup, or set QUASAR_JUDGE_URL)")
        config = judge.with_options(config, options, "judge arm options")
    except ValueError as e:
        return _arm_result(cost_usd=0, error=f"judge arm: invalid judge config: {e}")
    record = judge.judge_case(config, case["data"])
    if record["error"] is not None:
        return _arm_result(latency_ms=record["latency_ms"], cost_usd=0, error=record["error"])
    return _arm_result(output={"p_accept": record["verdict"]["accept"], "answers": record["answers"]},
                       latency_ms=record["latency_ms"], input_tokens=record["input_tokens"], cost_usd=0)


register_arm("judge", judge_arm)


CLAUDE_MODEL = "haiku"
CLAUDE_SYSTEM = """You judge whether a phase of software work meets its spec, from the document you are
given and nothing else. Answer every question with a probability from 0 to 1:
for a yes/no question, the probability that the answer is yes (the "true"
criterion holds); for the verdict, a probability for each option. Reply only with
the requested JSON."""


def claude_request(data: dict) -> tuple[str, list]:
    """The state and questions the default judge would send for a review case's data:
    one shared state at the default size."""
    questions = judge.questions_for(data["phase_file"], data["facts"])
    state, _ = judge.build_state(data["spec"], data["facts"], data["proof"], data["diff"], data["notes"],
                                 data["sha"], judge.DEFAULT_MAX_CHARS - judge.question_chars(questions))
    return state, questions


def claude_prompt(state: str, questions: list) -> str:
    lines = ["# Document", "", state.rstrip(), "", "# Questions", ""]
    for q in questions:
        lines.append(f"- `{q.id}` ({'yes/no' if q.type == 'noul' else 'choose one'}): {q.instructions}")
        lines += [f"  - {option}: {text}" for option, text in q.criteria.items()]
    return "\n".join(lines) + "\n"


def claude_schema(questions: list) -> dict:
    number = {"type": "number", "minimum": 0, "maximum": 1}
    props = {}
    for q in questions:
        props[q.id] = number if q.type == "noul" else {
            "type": "object", "properties": {o: number for o in q.criteria},
            "required": list(q.criteria), "additionalProperties": False}
    return {"type": "object", "properties": props, "required": [q.id for q in questions],
            "additionalProperties": False}


def claude_output(reply: dict, questions: list) -> dict:
    """{"p_accept", "answers"} from the structured reply: every value clamped to
    [0, 1], the verdict normalised to sum to 1. Raises ValueError on a malformed reply."""
    def p(value, what):
        if not _is_number(value):
            raise ValueError(f"{what} is {value!r}, not a number")
        return min(max(float(value), 0.0), 1.0)
    answers = {}
    for q in questions:
        if q.id not in reply:
            raise ValueError(f"no answer to {q.id!r}")
        if q.type == "noul":
            answers[q.id] = p(reply[q.id], f"the answer to {q.id!r}")
    raw = reply[judge.VERDICT_QUESTION.id]
    if not isinstance(raw, dict):
        raise ValueError("the verdict is not an object")
    verdict = {o: p(raw.get(o), f"p({o}) in the verdict") for o in judge.VERDICT_OPTIONS}
    total = sum(verdict.values())
    if total == 0:
        raise ValueError("every verdict probability is 0")
    return {"p_accept": verdict["accept"] / total, "answers": answers}


def claude_arm(options: dict, case: dict) -> dict:
    """A Claude model (option `model`, default haiku) answering the default judge's
    questions about the same state, with no tools and no repository."""
    unknown = sorted(set(options) - {"model"})
    if unknown:
        return _arm_result(error=f"claude arm: unknown options {', '.join(unknown)} (known: model)")
    model = options.get("model", CLAUDE_MODEL)
    skilleval = quasar._skilleval()
    state, questions = claude_request(case["data"])
    started = time.monotonic()
    try:
        reply = skilleval.run_claude(model, CLAUDE_SYSTEM, claude_prompt(state, questions),
                                     claude_schema(questions))
    except skilleval.ModelError as e:
        return _arm_result(latency_ms=round((time.monotonic() - started) * 1000), error=f"claude arm: {e}")
    latency_ms = round((time.monotonic() - started) * 1000)
    try:
        output = claude_output(reply["data"], questions)
    except ValueError as e:
        return _arm_result(latency_ms=latency_ms, cost_usd=reply["cost_usd"],
                           error=f"claude arm: malformed reply: {e}")
    return _arm_result(output=output, latency_ms=latency_ms, cost_usd=reply["cost_usd"])


register_arm("claude", claude_arm)


# --------------------------------------------------------------------------
# Experiments and runs
# --------------------------------------------------------------------------

def experiment_problem(exp) -> str | None:
    if not isinstance(exp, dict):
        return "an experiment must be a JSON object"
    missing = [k for k in EXPERIMENT_KEYS if k not in exp]
    extra = sorted(k for k in exp if k not in EXPERIMENT_KEYS + ("candidates",))
    if missing or extra:
        return (f"an experiment has the keys {', '.join(EXPERIMENT_KEYS)} and optionally candidates"
                + (f"; missing {', '.join(missing)}" if missing else "")
                + (f"; unknown {', '.join(extra)}" if extra else ""))
    if not isinstance(exp["name"], str) or not NAME_RE.match(exp["name"]):
        return "name must be lowercase letters, digits and '-', starting with a letter or digit"
    if not isinstance(exp["hypothesis"], str) or not exp["hypothesis"].strip():
        return "hypothesis must be a non-empty string"
    if exp["case_kind"] not in CASE_KINDS:
        return f"case_kind must be one of {', '.join(sorted(CASE_KINDS))}"
    if exp["scorer"] not in SCORERS:
        return f"scorer must be one of {', '.join(sorted(SCORERS))}"
    if not _is_number(exp["budget_usd"]) or exp["budget_usd"] < 0:
        return "budget_usd must be a number, 0 or more"
    arms = exp["arms"]
    if not isinstance(arms, list) or not arms:
        return "arms must be a non-empty list"
    names = []
    for i, arm in enumerate(arms):
        if not isinstance(arm, dict) or set(arm) != {"name", "kind", "options"}:
            return f"arms[{i}] must have exactly the keys name, kind, options"
        if not isinstance(arm["name"], str) or not NAME_RE.match(arm["name"]):
            return f"arms[{i}].name must be lowercase letters, digits and '-'"
        if arm["name"] in names:
            return f"arms[{i}].name {arm['name']!r} is used twice"
        if arm["kind"] not in ARMS:
            return f"arms[{i}].kind must be one of {', '.join(sorted(ARMS))}"
        if not isinstance(arm["options"], dict):
            return f"arms[{i}].options must be an object"
        names.append(arm["name"])
    if exp["baseline"] not in names:
        return "baseline must name an arm"
    if "candidates" in exp:
        cands = exp["candidates"]
        if not isinstance(cands, list) or not all(isinstance(c, str) for c in cands):
            return "candidates must be a list of arm names"
        for c in cands:
            if c not in names:
                return f"candidate {c!r} is not an arm"
            if c == exp["baseline"]:
                return "the baseline can't also be a candidate"
        if len(set(cands)) != len(cands):
            return "candidates lists an arm twice"
    return None


def candidates(exp: dict) -> list[str]:
    if "candidates" in exp:
        return list(exp["candidates"])
    return [a["name"] for a in exp["arms"] if a["name"] != exp["baseline"]]


def runs_dir(root: Path) -> Path:
    return root / "runs"


def read_results(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def run(path: str, limit: int | None) -> str:
    exp = read_json_file(path, "experiment file")
    problem = experiment_problem(exp)
    if problem:
        raise QuasarError(f"refusing experiment file {path}: {problem}")
    if limit is not None and limit < 1:
        raise QuasarError("--limit must be 1 or more")
    repo = quasar.repo_root(".")
    root = experiments_dir(repo)
    rewrite = rewriter(repo)
    exp = audit.scrub(exp, rewrite)
    cases = load_cases(root, exp["case_kind"])[:limit]
    if not cases:
        raise QuasarError(f"no stored cases of kind {exp['case_kind']}; build or add some first "
                          "(quasar.py experiment cases, quasar.py experiment add-case)")
    run_dir = runs_dir(root) / exp["name"]
    with lock(run_dir):
        stored = run_dir / "experiment.json"
        if stored.is_file():
            if json.loads(stored.read_text()) != exp:
                raise QuasarError(f"run {exp['name']} already exists with a different experiment; "
                                  "rename the experiment to start a new run")
        else:
            audit.write_json(stored, exp)
        results_path = run_dir / "results.jsonl"
        done = {(r["case"], r["arm"]) for r in read_results(results_path) if r["error"] is None}
        spent = Counter()
        for r in read_results(results_path):
            spent[r["arm"]] += r["cost_usd"] or 0
        with open(results_path, "a") as out:
            for case in cases:
                for arm in exp["arms"]:
                    if (case["id"], arm["name"]) in done:
                        continue
                    if spent[arm["name"]] > exp["budget_usd"]:
                        result = {"output": None, "latency_ms": None, "input_tokens": None,
                                  "cost_usd": None, "error": BUDGET_ERROR}
                    else:
                        result = ARMS[arm["kind"]](dict(arm["options"]), case)
                        if not isinstance(result, dict) or set(result) != set(RESULT_KEYS):
                            raise QuasarError(f"arm kind {arm['kind']} returned something other "
                                              f"than exactly {', '.join(RESULT_KEYS)}")
                        spent[arm["name"]] += result["cost_usd"] or 0
                    line = {"case": case["id"], "arm": arm["name"], **result}
                    out.write(json.dumps(audit.scrub(line, rewrite)) + "\n")
                    out.flush()
        write_report(root, run_dir)
    return exp["name"]


# --------------------------------------------------------------------------
# Scoring helpers shared by scorers
# --------------------------------------------------------------------------

def median_latency(lines) -> float | None:
    values = [r["latency_ms"] for r in lines
              if r is not None and r["error"] is None and _is_number(r["latency_ms"])]
    return statistics.median(values) if values else None


def errors_of(arm_results: dict) -> int:
    """Cases with no result, or whose result is an error."""
    return sum(r is None or r["error"] is not None for r in arm_results.values())


def pick_winner(arms: dict[str, dict], exp: dict, what: str) -> tuple[str | None, list[str]]:
    """The winner among the baseline and candidates. Each arm's metrics have
    `qualifies`, `score` (higher wins), `count` (the cases behind the score, for the
    margin) and `latency` (lower breaks a tie)."""
    baseline, order = exp["baseline"], [exp["baseline"]] + candidates(exp)
    eligible = [a for a in order if arms[a]["qualifies"]]
    if not eligible:
        return None, ["No competing arm qualifies."]

    def key(a):
        lat = arms[a]["latency"]
        return (-arms[a]["score"], math.inf if lat is None else lat, order.index(a))
    best = min(eligible, key=key)
    if best == baseline:
        return baseline, [f"The baseline {baseline} has the best {what} of the qualifying arms."]
    base_count = arms[baseline]["count"] if arms[baseline]["qualifies"] else 0
    gain = arms[best]["count"] - base_count
    line = (f"Best candidate: {best}, {gain:+d} cases over the baseline {baseline}"
            + ("" if arms[baseline]["qualifies"] else " (which doesn't qualify, so counts 0)")
            + f"; a candidate needs at least +{MARGIN}.")
    if gain >= MARGIN:
        return best, [line]
    return (baseline if arms[baseline]["qualifies"] else None), [line]


def _share(n: int, d: int) -> str:
    return "n/a" if not d else f"{n}/{d} ({100 * n / d:.0f}%)"


def _f(value, fmt: str = ".3f") -> str:
    return "n/a" if value is None else format(value, fmt)


# --------------------------------------------------------------------------
# The gate scorer
# --------------------------------------------------------------------------

VETO = 0.05
TEMPERATURES = [round(0.25 + 0.05 * i, 2) for i in range(96)]   # 0.25 to 5.00


def _gate_output(r) -> tuple[float, dict] | None:
    """(p_accept, answers) of a scored result, or None for an error."""
    if r is None or r["error"] is not None or not isinstance(r["output"], dict):
        return None
    p, answers = r["output"].get("p_accept"), r["output"].get("answers", {})
    if not _is_number(p) or not 0 <= p <= 1 or not isinstance(answers, dict) \
            or not all(_is_number(v) for v in answers.values()):
        return None
    return p, answers


def scaled(p: float, temperature: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return 1 / (1 + math.exp(-math.log(p / (1 - p)) / temperature))


def ece(points: list[tuple[float, bool]], bins: int = 10) -> float | None:
    """Expected calibration error of (p, passed) points over equal-width bins."""
    if not points:
        return None
    groups: dict[int, list] = {}
    for p, passed in points:
        groups.setdefault(min(int(p * bins), bins - 1), []).append((p, passed))
    return sum(len(g) / len(points) * abs(sum(p for p, _ in g) / len(g) - sum(y for _, y in g) / len(g))
               for g in groups.values())


def fit_temperature(points: list[tuple[float, bool]]) -> float | None:
    """The grid temperature with the lowest log loss on the points (first on a tie)."""
    if not points:
        return None

    def loss(t):
        total = 0.0
        for p, passed in points:
            q = scaled(p, t)
            total -= math.log(q if passed else 1 - q)
        return total
    return min(TEMPERATURES, key=loss)


def gate_metrics(cases: list[dict], arm_results: dict, halves: dict) -> dict:
    fit = set(halves["fit"])
    scored = {c["id"]: _gate_output(arm_results.get(c["id"])) for c in cases}
    errors = sum(v is None for v in scored.values())
    fit_cases = [c for c in cases if c["group"] in fit]
    test_cases = [c for c in cases if c["group"] not in fit]
    failing_fit = [scored[c["id"]][0] for c in fit_cases
                   if c["label"] == "fail" and scored[c["id"]] is not None]
    t = max(failing_fit) if failing_fit else None

    def covered(c):
        p, answers = scored[c["id"]]
        return t is not None and p > t and all(v > VETO for v in answers.values())
    pass_test = [c for c in test_cases if c["label"] == "pass" and scored[c["id"]] is not None]
    fail_test = [c for c in test_cases if c["label"] == "fail" and scored[c["id"]] is not None]
    n_covered = sum(map(covered, pass_test))
    misses = sum(map(covered, fail_test))
    test_points = [(scored[c["id"]][0], c["label"] == "pass") for c in pass_test + fail_test]
    fit_points = [(scored[c["id"]][0], c["label"] == "pass") for c in fit_cases
                  if scored[c["id"]] is not None]
    temperature = fit_temperature(fit_points)
    too_many_errors = errors > ERROR_LIMIT * len(cases)
    why = ("no failing fit case" if t is None else "no scored passing test case" if not pass_test
           else f"{misses} miss{'es' * (misses != 1)}" if misses
           else "errors over 10%" if too_many_errors else None)
    return {"threshold": t, "covered": n_covered, "passing_test": len(pass_test), "misses": misses,
            "coverage": n_covered / len(pass_test) if pass_test else None, "errors": errors,
            "ece": ece(test_points), "temperature": temperature,
            "ece_scaled": None if temperature is None else
            ece([(scaled(p, temperature), y) for p, y in test_points]),
            "latency": median_latency(arm_results.values()), "qualifies": why is None, "why": why}


def gate_scorer(cases: list[dict], results: dict, exp: dict) -> dict:
    bad = sorted({c["label"] for c in cases} - {"pass", "fail"})
    if bad:
        raise QuasarError(f"the gate scorer reads pass and fail labels, not {', '.join(bad)}")
    halves = split(c["group"] for c in cases)
    arms = {}
    for name, arm_results in results.items():
        m = gate_metrics(cases, arm_results, halves)
        arms[name] = {**m, "score": m["coverage"] or 0.0, "count": m["covered"]}
    winner, why = pick_winner(arms, exp, "coverage at zero misses")
    lines = ["Threshold t: the highest p(accept) among the arm's scored failing fit cases. A test "
             f"case is covered when p(accept) > t and no answer is <= {VETO}. Coverage at zero "
             "misses: covered passing test cases / scored passing test cases; misses: covered "
             "failing test cases. ECE: 10 equal-width bins of p(accept), test half. T: temperature "
             "fitted on the fit half by log loss (information only), with the test ECE at T.", "",
             "| arm | t | covered / passing test | misses | errors | ECE | T | ECE at T | qualifies |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for name, m in arms.items():
        lines.append(f"| {quasar._cell(name)} | {_f(m['threshold'])} | "
                     f"{_share(m['covered'], m['passing_test'])} | {m['misses']} | {m['errors']} | "
                     f"{_f(m['ece'])} | {_f(m['temperature'], '.2f')} | {_f(m['ece_scaled'])} | "
                     f"{'yes' if m['qualifies'] else 'no: ' + m['why']} |")
    return {"arms": arms, "winner": winner, "lines": lines + [""] + why}


register_scorer("gate", gate_scorer)


# --------------------------------------------------------------------------
# The accuracy scorer
# --------------------------------------------------------------------------

def accuracy_scorer(cases: list[dict], results: dict, exp: dict) -> dict:
    test = set(split(c["group"] for c in cases)["test"])
    arms = {}
    for name, arm_results in results.items():
        def label(c):
            r = arm_results.get(c["id"])
            if r is None or r["error"] is not None or not isinstance(r["output"], dict) \
                    or not isinstance(r["output"].get("label"), str):
                return None
            return r["output"]["label"]
        predicted = {c["id"]: label(c) for c in cases}
        errors = sum(v is None for v in predicted.values())
        scored = [c for c in cases if c["group"] in test and predicted[c["id"]] is not None]
        correct = sum(predicted[c["id"]] == c["label"] for c in scored)
        why = ("no scored test case" if not scored
               else "errors over 10%" if errors > ERROR_LIMIT * len(cases) else None)
        arms[name] = {"correct": correct, "scored_test": len(scored), "errors": errors,
                      "accuracy": correct / len(scored) if scored else None,
                      "score": correct / len(scored) if scored else 0.0, "count": correct,
                      "latency": median_latency(arm_results.values()),
                      "qualifies": why is None, "why": why}
    winner, why = pick_winner(arms, exp, "accuracy")
    lines = ["Accuracy: the share of scored test cases whose predicted label equals the case's label.",
             "", "| arm | correct / scored test | errors | qualifies |", "| --- | --- | --- | --- |"]
    lines += [f"| {quasar._cell(n)} | {_share(m['correct'], m['scored_test'])} | {m['errors']} | "
              f"{'yes' if m['qualifies'] else 'no: ' + m['why']} |" for n, m in arms.items()]
    return {"arms": arms, "winner": winner, "lines": lines + [""] + why}


register_scorer("accuracy", accuracy_scorer)


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------

def report_lines(exp: dict, cases: list[dict], lines: list[dict]) -> list[str]:
    """The report of a run: `cases` are the stored cases of its kind, `lines` every
    line of results.jsonl."""
    arm_names = [a["name"] for a in exp["arms"]]
    known = {c["id"] for c in cases}
    latest = {(r["case"], r["arm"]): r for r in lines if r["case"] in known and r["arm"] in arm_names}
    reached = {case for case, _ in latest}
    scope = [c for c in cases if c["id"] in reached]
    results = {a: {c["id"]: latest.get((c["id"], a)) for c in scope} for a in arm_names}
    scored = SCORERS[exp["scorer"]](scope, results, exp)
    winner = scored["winner"]
    cands = candidates(exp)
    refs = [a for a in arm_names if a != exp["baseline"] and a not in cands]
    out = [f"# Experiment {exp['name']}", "",
           f"- Hypothesis: {' '.join(exp['hypothesis'].split())}",
           f"- Case kind: {exp['case_kind']}", f"- Scorer: {exp['scorer']}",
           f"- Baseline: {exp['baseline']}; candidates: {', '.join(cands) or 'none'}; "
           f"references: {', '.join(refs) or 'none'}",
           f"- Winner: {winner}" if winner else "- No winner",
           "- " + ("Hypothesis supported" if winner in cands else "Hypothesis not supported"),
           "", "## Cases", ""]
    not_run = len(cases) - len(scope)
    out.append(f"{len(scope)} cases run" + (f"; {not_run} stored cases not run" if not_run else "") + ".")
    halves = split(c["group"] for c in scope)
    for half, groups in halves.items():
        labels = Counter(c["label"] for c in scope if c["group"] in groups)
        counts = ", ".join(f"{k} {v}" for k, v in sorted(labels.items())) or "no cases"
        out.append(f"- {half.capitalize()}: {', '.join(groups) or 'none'}: {counts}")
    out += ["", f"## Scorer: {exp['scorer']}", ""] + scored["lines"]
    out += ["", "## Arms", "",
            "Errors include cases an arm didn't run because its budget ran out.", "",
            "| arm | role | cases run | errors | median latency ms | mean input tokens | total cost |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    stopped = []
    for a in arm_names:
        rs = results[a]
        ran = [r for r in rs.values() if r is not None and r["error"] != BUDGET_ERROR]
        tokens = [r["input_tokens"] for r in ran if _is_number(r["input_tokens"])]
        cost = sum(r["cost_usd"] or 0 for r in lines if r["arm"] == a)
        role = "baseline" if a == exp["baseline"] else "candidate" if a in cands else "reference"
        out.append(f"| {quasar._cell(a)} | {role} | {len(ran)} | {errors_of(rs)} | "
                   f"{_f(median_latency(rs.values()), '.0f')} | "
                   f"{_f(statistics.mean(tokens) if tokens else None, '.0f')} | ${cost:.2f} |")
        if any(r is not None and r["error"] == BUDGET_ERROR for r in rs.values()):
            stopped.append(f"- {a} stopped at its budget: ${cost:.2f} spent of "
                           f"${exp['budget_usd']:.2f}.")
    if stopped:
        out += [""] + stopped
    return out


def write_report(root: Path, run_dir: Path) -> str:
    exp = json.loads((run_dir / "experiment.json").read_text())
    lines = report_lines(exp, load_cases(root, exp["case_kind"]),
                         read_results(run_dir / "results.jsonl"))
    text = "\n".join(lines) + "\n"
    (run_dir / "report.md").write_text(text)
    return text


def report(run_id: str | None) -> str:
    """(Re)write the run's report and return it; None means the latest run."""
    root = experiments_dir(quasar.repo_root("."))
    folder = runs_dir(root)
    runs = [p for p in folder.iterdir() if (p / "experiment.json").is_file()] if folder.is_dir() else []
    if run_id is None:
        if not runs:
            raise QuasarError("no experiment runs yet for this repository")
        run_dir = max(runs, key=lambda p: ((p / "experiment.json").stat().st_mtime_ns, p.name))
    else:
        if not NAME_RE.match(run_id) or not (folder / run_id / "experiment.json").is_file():
            raise QuasarError(f"no experiment run {run_id} for this repository")
        run_dir = folder / run_id
    with lock(run_dir):
        return write_report(root, run_dir)
