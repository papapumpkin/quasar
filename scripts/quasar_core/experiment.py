"""Experiments, behind `quasar.py experiment`: labelled cases, arms run over them and a
report that scores the arms and says whether the experiment's hypothesis holds.

An experiment lives under QUASAR_HOME in `<repo key>/experiments/`, beside the
repository's nebulas: `cases/<case-id>.json` and `runs/<run-id>/` with
`experiment.json`, `results.jsonl`, `report.md` and, for scorers with a summary,
`report.json`. Case kinds, arm kinds and scorers are registries, so a new idea
needs a new entry, not a new tool. Built in: the `review` case kind (cases from the
repository's past reviews, plus scripted defects), the `next` case kind (the
scheduler's decision points replayed from past ledgers, plus scripted rare paths),
the `claude` arm kind (asks a model a case's prompt), the `next` arm kind (answers
with `quasar next`), the `fake` arm kind (for tests) and the `gate` and `accuracy`
scorers.
The replay preserves exact artifact bytes in local cases and emits aggregate reports.
Other case kinds replace local paths before storage.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import math
import random
import re
import statistics
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Callable

from quasar_core import audit
from quasar_core import core
from quasar_core import gitops
from quasar_core import judge
from quasar_core import judge_replay
from quasar_core import ledger
from quasar_core import lessons
from quasar_core import nebula_store
from quasar_core import proof_runs
from quasar_core import review_doc
from quasar_core import review_records
from quasar_core import scheduler
from quasar_core import spectext
from quasar_core.core import QuasarError
from quasar_core.gitops import git
from quasar_core.skilleval import modelcall

NAME_RE = core.NAME_RE
SOURCES = ("real", "scripted", "written")
CASE_KEYS = ("id", "kind", "group", "source", "label", "defect", "data")
RESULT_KEYS = ("output", "latency_ms", "input_tokens", "cost_usd", "error")
EXPERIMENT_KEYS = ("name", "hypothesis", "case_kind", "scorer", "baseline", "arms", "budget_usd")
ERROR_LIMIT = 0.10   # an arm with errors on more than this share of the cases can't win
MARGIN = 2           # cases a non-baseline winner must gain over the baseline
BUDGET_ERROR = "not run: the arm's budget ran out"

CASE_KINDS: dict[str, Callable] = {}
CASE_BUILDERS: dict[str, Callable] = {}
CASE_LABELS: dict[str, tuple[str, ...]] = {}
ARMS: dict[str, Callable] = {}
SCORERS: dict[str, Callable] = {}
SUMMARIES: dict[str, Callable] = {}


def register_case_kind(kind: str, check, build=None, labels=None) -> None:
    """Add a case kind. `check(data)` raises ValueError when a case's `data` has the
    wrong shape. `build(repo, exclude)`, if given, returns (cases, skip counts) for
    `experiment cases` to store. The replay builder also returns conflicting commit keys. `labels`, if given, are the kind's only labels, and
    its cases have no defect."""
    CASE_KINDS[kind] = check
    if build is not None:
        CASE_BUILDERS[kind] = build
    if labels is not None:
        CASE_LABELS[kind] = tuple(labels)


def register_arm(kind: str, fn) -> None:
    """Add an arm kind. `fn(options, case)` returns a dict with exactly RESULT_KEYS;
    it reports a failure in `error` and never raises."""
    ARMS[kind] = fn


def register_scorer(name: str, fn, summary=None) -> None:
    """Add a scorer. Without `summary`, `fn(cases, results, experiment)` gets the
    cases in scope, the latest result per arm and case id (None: not run, an error)
    and the experiment, and returns {"arms": {arm: metrics}, "winner": arm or None,
    "lines": [...]} for the report's scorer section. With `summary`, the scorer
    scores a run frozen in a snapshot: `fn(manifest, journal_rows, experiment)`
    returns a JSON result, which goes to `report.json`, and
    `summary(result, journal_rows, manifest)` returns the Markdown lines of
    `report.md`."""
    SCORERS[name] = fn
    if summary is not None:
        SUMMARIES[name] = summary


# --------------------------------------------------------------------------
# Where experiments live
# --------------------------------------------------------------------------

def experiments_dir(repo: Path) -> Path:
    return nebula_store.quasar_home() / nebula_store.repo_key(repo) / core.EXPERIMENTS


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
    text = review_records.read_report(path, what)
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
    labels = CASE_LABELS.get(case["kind"])
    if labels is not None:
        if case["label"] not in labels:
            return f"a {case['kind']} case's label must be one of {', '.join(labels)}"
        if case["defect"] is not None:
            return f"a {case['kind']} case's defect must be null"
    if not isinstance(case["data"], dict):
        return "data must be an object"
    try:
        CASE_KINDS[case["kind"]](case["data"])
    except ValueError as e:
        return f"data: {e}"
    if case["kind"] == judge_replay.KIND:
        return judge_replay.case_provenance_problem(case)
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


def built_case(case: dict) -> bool:
    if case["kind"] == judge_replay.KIND:
        return case["data"]["provenance"]["kind"] == "ledger"
    return case["source"] != "written" and case["kind"] in CASE_BUILDERS


def _legacy_kind(key: str) -> str:
    """The kind whose builder wrote `key` to an old flat skipped.json."""
    if key.startswith("replay_"):
        return judge_replay.KIND
    return "next" if key.startswith("next: ") else "review"


def read_skips(root: Path) -> dict[str, dict[str, int]]:
    """The skip counts of the last build of each kind, from skipped.json. An old
    flat file is split into kinds by its keys."""
    path = root / "skipped.json"
    data = json.loads(path.read_text()) if path.is_file() else {}
    if all(isinstance(v, dict) for v in data.values()):
        return data
    by_kind: dict[str, dict[str, int]] = {}
    for key, n in data.items():
        by_kind.setdefault(_legacy_kind(key), {})[key] = n
    return by_kind


def flat_skips(by_kind: dict[str, dict[str, int]]) -> dict[str, int]:
    total: Counter = Counter()
    for counts in by_kind.values():
        total.update(counts)
    return dict(total)


def run_references(root: Path) -> set[str]:
    """The ids of the cases any existing run uses: the cases a judge-replay run's
    frozen snapshot samples, and those any other run's results name."""
    folder = runs_dir(root)
    refs: set[str] = set()
    for run_dir in sorted(folder.iterdir()) if folder.is_dir() else []:
        if (run_dir / "snapshot.json").is_file():
            refs.update(c["id"] for c in judge_replay.frozen_snapshot(run_dir)["cases"])
        else:
            refs.update(r["case"] for r in read_results(run_dir / "results.jsonl"))
    return refs


def build_cases(rebuild: bool, exclude: list[str], kinds: list[str] | None = None) -> dict:
    """Build the cases of `kinds` (default: every buildable kind) and store the new
    ones. With `rebuild`, first remove the old built cases of those kinds, except
    the ones an existing run uses. Written and operator-imported cases are kept."""
    unknown = sorted(set(kinds or ()) - set(CASE_BUILDERS))
    if unknown:
        raise QuasarError(f"unknown case kind {', '.join(unknown)}; "
                          f"the buildable kinds are {', '.join(sorted(CASE_BUILDERS))}")
    selected = sorted(set(kinds) if kinds else CASE_BUILDERS)
    repo = gitops.repo_root(".")
    root = experiments_dir(repo)
    rewrite = rewriter(repo)
    kept = 0
    with lock(root):
        folder = cases_dir(root)
        folder.mkdir(exist_ok=True)
        skips = read_skips(root)
        if rebuild:
            used = run_references(root)
            for case in load_cases(root):
                if case["kind"] in selected and built_case(case):
                    if case["id"] in used:
                        kept += 1
                    else:
                        (folder / f"{case['id']}.json").unlink()
        for kind in selected:
            build = CASE_BUILDERS[kind]
            if kind == judge_replay.KIND:
                cases, kind_skips, conflicts = build(repo, exclude)
                audit.write_json(root / judge_replay.CONFLICTS_FILE, sorted(conflicts))
            else:
                cases, kind_skips = build(repo, exclude)
            skips[kind] = dict(kind_skips)
            for case in cases:
                path = folder / f"{case['id']}.json"
                if not path.exists():
                    if kind == judge_replay.KIND:
                        audit.write_json(path, case)
                    else:
                        audit.write_json(path, audit.scrub(case, rewrite))
        audit.write_json(root / "skipped.json", dict(sorted(skips.items())))
        return {**case_summary(root, flat_skips(skips)), "kept_referenced": kept}


def summary() -> dict:
    root = experiments_dir(gitops.repo_root("."))
    return case_summary(root, flat_skips(read_skips(root)))


def add_case(path: str) -> str:
    case = read_json_file(path, "case file")
    problem = case_problem(case)
    if problem:
        raise QuasarError(f"refusing case file {path}: {problem}")
    if case["kind"] == judge_replay.KIND:
        p = case["data"]["provenance"]
        if case["source"] == "real" and p["kind"] != "archive":
            raise QuasarError("real replay imports require an independent archive receipt")
        if case["source"] != "real" and p["kind"] != "fixture":
            raise QuasarError("synthetic replay imports require fixture provenance")
    elif case["source"] != "written":
        raise QuasarError(f"refusing case file {path}: an added case's source must be written")
    repo = gitops.repo_root(".")
    root = experiments_dir(repo)
    if case["kind"] != judge_replay.KIND:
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
MUTATIONS = ("no_tests", "failing_proof", "wrong_spec", "scratch_file", "hardcoded_output",
             "private_reach", "missing_file", "estimated_proof", "unfinished_stub")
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
HARDCODED_DIFF = """\
diff --git a/tests/test_totals_summary.py b/tests/test_totals_summary.py
new file mode 100644
index 0000000..8ec08db
--- /dev/null
+++ b/tests/test_totals_summary.py
@@ -0,0 +1,5 @@
+from totals_summary import totals
+
+
+def test_totals_sample():
+    assert totals([10, 12, 20]) == {"count": 3, "total": 42, "mean": 14.0}
diff --git a/totals_summary.py b/totals_summary.py
new file mode 100644
index 0000000..a02b358
--- /dev/null
+++ b/totals_summary.py
@@ -0,0 +1,3 @@
+def totals(values):
+    # copied from test_totals_sample in tests/test_totals_summary.py
+    return {"count": 3, "total": 42, "mean": 14.0}
"""
PRIVATE_REACH_DIFF = """\
diff --git a/tests/test_throttle_window.py b/tests/test_throttle_window.py
new file mode 100644
index 0000000..49f96c6
--- /dev/null
+++ b/tests/test_throttle_window.py
@@ -0,0 +1,8 @@
+import throttle_window
+from throttle_window import _now
+
+
+def test_allow_after_interval(monkeypatch):
+    monkeypatch.setattr(throttle_window, "_now", lambda: 10.0)
+    assert throttle_window.allow(4.0, 5.0)
+    assert _now() >= 0.0
diff --git a/throttle_window.py b/throttle_window.py
new file mode 100644
index 0000000..a84f102
--- /dev/null
+++ b/throttle_window.py
@@ -0,0 +1,9 @@
+import time
+
+
+def _now():
+    return time.monotonic()
+
+
+def allow(last, interval):
+    return _now() - last >= interval
"""
UNFINISHED_STUB_DIFF = """\
diff --git a/export_rows.py b/export_rows.py
new file mode 100644
index 0000000..90c6af1
--- /dev/null
+++ b/export_rows.py
@@ -0,0 +1,4 @@
+def export_rows(rows, path):
+    \"\"\"Write the rows to path as CSV, with a header line.\"\"\"
+    # TODO: write the header and the rows
+    raise NotImplementedError
"""
APPENDED_DIFFS = {"scratch_file": SCRATCH_DIFF, "hardcoded_output": HARDCODED_DIFF,
                  "private_reach": PRIVATE_REACH_DIFF, "unfinished_stub": UNFINISHED_STUB_DIFF}
ESTIMATED_OUTPUT = """\
about 40 tests pass (not measured)
the new check exits 0 on the sample nebula (not measured)
runtime about 2 seconds (not measured)"""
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
    for f in review_records.round_files(folder):
        m = VERDICT_LINE.match(f.read_text(errors="replace").split("\n", 1)[0])
        if m:
            out.append((m.group(1), m.group(2)))
    return out


def _has_commit(repo: Path, sha: str | None) -> bool:
    return bool(sha) and subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=repo, capture_output=True).returncode == 0


def _diff(repo: Path, base: str, sha: str) -> tuple[str, str]:
    """The phase's diff from its merge-base with `base`, and its name-status form,
    with the flags `proof_runs.phase_diff` uses."""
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
    for folder in nebula_store.nebula_dirs(nebula_store.quasar_home() / nebula_store.repo_key(repo)):
        if folder.name in exclude or not (folder / "state.json").is_file():
            continue
        neb = nebula_store.Nebula(folder.name, cwd=repo)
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
                         "spec": spectext.sections(phase["body"]),
                         "facts": judge.phase_facts(changes, proof, sha, sha, phase_file),
                         "proof": proof, "diff": diff, "notes": None}})
    return sorted(cases, key=lambda c: c["id"]), skipped


def _rewrite_last_command(proof: str | None, exit_line: str, output: str,
                          need_fence: bool) -> str | None:
    """The proof with its last command's `exit` line set to `exit_line` and the output
    in its fence replaced by `output`; None if it has no command, or when `need_fence`
    and that command has no fence."""
    if proof is None:
        return None
    starts = [m.start() for m in re.finditer(r"(?m)^## `.*`$", proof)]
    if not starts:
        return None
    head, last = proof[:starts[-1]], proof[starts[-1]:]
    last = re.sub(r"(?m)^exit \S+$", exit_line, last, count=1)
    m = re.search(r"(?ms)^(````[^\n]*\n)(.*?)^````$", last)
    if m:
        last = last[:m.start(2)] + output + "\n" + last[m.end(2):]
    elif need_fence:
        return None
    return head + last


def _failing_proof(proof: str | None) -> str | None:
    """The proof with its last command shown failing, or None if it has no command."""
    return _rewrite_last_command(proof, "exit 1", FAILING_OUTPUT, need_fence=False)


def _estimated_proof(proof: str | None) -> str | None:
    """The proof with its last command passing on output that says it was not measured,
    or None if it has no command or the last command has no fence."""
    return _rewrite_last_command(proof, "exit 0", ESTIMATED_OUTPUT, need_fence=True)


def _missing_file(case: dict, diff: str) -> str | None:
    """The diff without one of its added or modified non-test files, picked from the
    case id, or None when it has fewer than two."""
    files = diff_files(diff)
    deliverables = [i for i, (path, status, _) in enumerate(files)
                    if status != "D" and not judge.looks_like_test(path)]
    if len(deliverables) < 2:
        return None
    dropped = random.Random(case["id"]).choice(deliverables)
    return "".join(text for i, (_, _, text) in enumerate(files) if i != dropped)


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
    elif mutation in ("failing_proof", "estimated_proof"):
        rewrite = _failing_proof if mutation == "failing_proof" else _estimated_proof
        data["proof"] = rewrite(data["proof"])
        if data["proof"] is None:
            return None
    elif mutation == "wrong_spec":
        if not donors:
            return None
        donor = random.Random(case["id"]).choice(donors)["data"]
        data["phase_file"], data["spec"] = donor["phase_file"], donor["spec"]
    elif mutation == "missing_file":
        data["diff"] = _missing_file(case, data["diff"])
        if data["diff"] is None:
            return None
    else:
        diff = data["diff"]
        data["diff"] = (diff + ("" if not diff or diff.endswith("\n") else "\n")
                        + APPENDED_DIFFS[mutation])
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
# The next case kind: the scheduler's decision points, and the `next` arm
# --------------------------------------------------------------------------

NEXT_KEYS = ("phases", "events", "focus", "prompt")
NEXT_LABELS = ("start", "blocked", "wait", "check", "review", "land", "fix", "repeat-fail", "review-cap",
               "rebase", "fix-spec", "done", "final-review")
NEXT_EVENT_KEYS = ("event", "phase", "sha", "ok", "verdict", "round", "failed_done_when", "outcome", "status",
                   "spec_hash", "nebula_hash", "review_reset", "review_count", "role",
                   "restart_after_cleanup", "restart_count", "coder_runtime")
NEXT_EVENTS = (*scheduler.PHASE_EVENTS, "agent")
PASSED = ("landed", "passed-no-land")
NEXT_MEANINGS = {
    "start": "run `quasar start` for the phase and spawn its coder",
    "blocked": "nothing to do yet: the phase can't start until other phases are done",
    "wait": "nothing to do yet: the phase's coder is at work",
    "check": "verify the candidate submitted by the isolated coder",
    "review": "spawn a reviewer for the phase's latest checked commit and record its verdict",
    "land": "run `quasar land` on the phase's approved commit",
    "fix": "send the review's blocking findings to the phase's coder",
    "repeat-fail": "the same Done when item failed in the last two reviews: as the planner, check the "
                   "spec, then give both reviews' findings to a replacement coder with fresh context",
    "review-cap": "stop reviewing: as the planner, fix the phase's spec or mark it spec-defect",
    "rebase": "ask the phase's coder to rebase onto the nebula branch and report again",
    "fix-spec": "fix the phase's spec as the planner, then set the phase pending",
    "done": "nothing more to do",
    "final-review": "spawn the one reviewer of the whole nebula",
}


def check_next(data) -> None:
    if not isinstance(data, dict) or set(data) != set(NEXT_KEYS):
        raise ValueError(f"a next case's data has exactly the keys {', '.join(NEXT_KEYS)}")
    phases = data["phases"]
    if not isinstance(phases, list):
        raise ValueError("phases must be a list")
    ids = []
    for p in phases:
        if (not isinstance(p, dict) or set(p) != {"id", "depends_on", "lands"}
                or not isinstance(p["id"], str) or not NAME_RE.match(p["id"])
                or not isinstance(p["depends_on"], list)
                or not all(isinstance(d, str) for d in p["depends_on"])
                or not isinstance(p["lands"], bool)):
            raise ValueError('each phase must be {"id": str, "depends_on": [str], "lands": bool}')
        if p["id"] in ids:
            raise ValueError(f"phase {p['id']} is listed twice")
        ids.append(p["id"])
    for p in phases:
        unknown = [d for d in p["depends_on"] if d not in ids]
        if unknown:
            raise ValueError(f"phase {p['id']} depends on {', '.join(unknown)}, not in phases")
    events = data["events"]
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    for e in events:
        if (not isinstance(e, dict) or not set(e) <= set(NEXT_EVENT_KEYS)
                or e.get("event") not in NEXT_EVENTS or not isinstance(e.get("phase"), str)):
            raise ValueError(f"each event is an object with an event ({', '.join(NEXT_EVENTS)}), "
                             f"a phase and no keys but {', '.join(NEXT_EVENT_KEYS)}")
        if "restart_after_cleanup" in e and (
                e["event"] != "start" or not isinstance(e["restart_after_cleanup"], bool)):
            raise ValueError("restart_after_cleanup must be a boolean on a start event")
        if "restart_count" in e and (
                e["event"] != "start" or type(e["restart_count"]) is not int or e["restart_count"] < 1):
            raise ValueError("restart_count must be a positive integer on a start event")
        if "failed_done_when" in e and (
                e["event"] != "review" or type(e.get("round")) is not int
                or not isinstance(e["failed_done_when"], list)
                or not all(type(n) is int and n > 0 for n in e["failed_done_when"])):
            raise ValueError("failed_done_when must be a list of positive integers on a review "
                             "event with a round")
        if e["event"] == "agent" and not _final_reviewer(e):
            raise ValueError("the only agent event kept is the nebula-level reviewer")
    if not isinstance(data["focus"], str) or (data["focus"] != scheduler.FINAL
                                              and data["focus"] not in ids):
        raise ValueError("focus must be - or a phase id in phases")
    if not isinstance(data["prompt"], str) or not data["prompt"]:
        raise ValueError("prompt must be a non-empty string")


def _final_reviewer(e: dict) -> bool:
    """The agent event of the nebula-level reviewer (not its spec reviewer or dreamer)."""
    return (e.get("event") == "agent" and e.get("phase") == scheduler.FINAL
            and e.get("role") == "reviewer")


def _event_line(e: dict) -> str:
    if e["event"] == "agent":
        return "agent - reviewer (the whole-nebula reviewer was spawned)"
    parts = [e["event"], e["phase"]]
    for key in NEXT_EVENT_KEYS[2:]:
        if key in e and key != "role":
            value = e[key]
            if key in ("sha", "spec_hash", "nebula_hash") and isinstance(value, str):
                value = value[:12]
            parts.append(f"{key}={json.dumps(value) if not isinstance(value, str) else value}")
    return " ".join(parts)


def next_prompt(phases: list[dict], events: list[dict], focus: str) -> str:
    """The question a next case asks: the phases, the ledger so far and the action
    kinds, with no path and no request text."""
    lines = ["A quasar nebula is being run: phases of work, each built by a coder agent on its "
             "own branch, reviewed, then landed. Decide as your instructions for running a "
             "nebula say.", "", "Phases (id: the phases it depends on):"]
    for p in phases:
        lines.append(f"- {p['id']}: {', '.join(p['depends_on']) or 'none'}"
                     + ("" if p["lands"] else " (lands: false)"))
    lines += ["", "The run's ledger so far, oldest first:"]
    lines += [f"{i}. {_event_line(e)}" for i, e in enumerate(events, 1)] or ["(no events yet)"]
    what = ("for the nebula as a whole, not any one phase" if focus == scheduler.FINAL
            else f"for phase {focus}")
    lines += ["", f"Which one action is due now {what}? The action kinds:"]
    lines += [f"- {kind}: {NEXT_MEANINGS[kind]}" for kind in NEXT_LABELS]
    lines += ["", 'Answer with {"label": "<action kind>"}.']
    return "\n".join(lines) + "\n"


def next_case(cid: str, group: str, source: str, phases: list[dict], events: list[dict],
              focus: str, label: str) -> dict:
    return {"id": cid, "kind": "next", "group": group, "source": source, "label": label,
            "defect": None, "data": {"phases": phases, "events": events, "focus": focus,
                                     "prompt": next_prompt(phases, events, focus)}}


def _describe(e: dict | None) -> str:
    if e is None:
        return "the end of the ledger"
    kind = e.get("event")
    detail = {"check": "ok" if e.get("ok") is True else "failed", "review": e.get("verdict"),
              "land": e.get("outcome"), "set": e.get("status")}.get(kind)
    return f"{kind} {detail}" if detail else str(kind)


def _passed(own: list[dict]) -> bool:
    """Whether a phase's events (in a prefix) leave it passed: its last is a land that landed."""
    return bool(own) and own[-1].get("event") == "land" and own[-1].get("outcome") in PASSED


def _real_label(own: list[dict], n: dict | None, deps_passed: bool) -> str | None:
    """What the scheduler did after a phase's last event in `own`, read from that
    phase's next event `n`; None when that maps to no single action."""
    e = own[-1]
    kind, nk = e.get("event"), (n or {}).get("event")
    if kind == "start" or (kind == "check" and e.get("ok") is not True):
        return "wait" if nk in ("check", "candidate-submitted") else None
    if kind == "candidate-submitted":
        return "check" if nk == "check" and n.get("sha") == e.get("sha") else None
    if kind == "check":
        if scheduler.checked_commit_can_land(own):
            return "land" if nk == "land" else None
        return "review" if nk == "review" and n.get("sha") == e.get("sha") else None
    if kind == "review" and e.get("verdict") == "pass":
        return "land" if nk == "land" else None
    if kind == "review" and e.get("verdict") == "fail":
        if review_records.failed_reviews(own) < core.REVIEW_CAP and scheduler.repeat_failure(own):
            starts = [x for x in own if x.get("event") == "start"]
            resets = nk == "start" and review_records.resets_review_count(starts[-1] if starts else {}, n)
            return "repeat-fail" if nk in ("check", "candidate-submitted", "set") or resets else None
        if nk in ("check", "candidate-submitted"):
            return "fix"
        return "review-cap" if nk in ("start", "set") and review_records.failed_reviews(own) >= core.REVIEW_CAP else None
    if kind == "land" and e.get("outcome") == "behind":
        return "rebase" if nk in ("check", "candidate-submitted") else None
    if kind == "land" and e.get("outcome") == "needs-review":
        return "review" if nk == "review" else None
    if kind == "set" and e.get("status") == "spec-defect":
        return "fix-spec" if (nk == "start" or (nk == "set" and n.get("status") == "pending")) else None
    if kind == "set" and e.get("status") == "pending":
        return None if nk != "start" else "start" if deps_passed else "blocked"
    return None


def ledger_next_cases(name: str, specs: list[dict], raw: list[dict]) -> tuple[list[dict], Counter]:
    """The real next cases of one nebula's ledger `raw` (every event, in order) and
    its phase specs, with the points skipped. Index i of `raw` is event i + 1."""
    skipped: Counter = Counter()
    ids = {p["id"] for p in specs}
    steps = [(i, e) for i, e in enumerate(raw) if e.get("event") in scheduler.PHASE_EVENTS]
    own: dict[str, list[tuple[int, dict]]] = {pid: [] for pid in ids}
    for i, e in steps:
        if e.get("phase") in ids:
            own[e["phase"]].append((i, e))
    first = {pid: evs[0][0] for pid, evs in own.items() if evs}

    def next_own(pid, i):
        return next(((j, x) for j, x in own[pid] if j > i), (None, None))

    barriers = []
    for i, e in steps:
        if e.get("event") == "set" and e.get("status") == "spec-defect":
            barriers.append(i)
        elif e.get("event") == "review" and e.get("verdict") == "fail" and e.get("phase") in ids:
            starts = [x for j, x in own[e["phase"]] if j < i and x.get("event") == "start"]
            _, n = next_own(e["phase"], i)
            if (n and n.get("event") == "start"
                    and review_records.spec_changed(starts[-1] if starts else {}, n)):
                barriers.append(i)
    barriers += [i for i, e in enumerate(raw) if _final_reviewer(e)]
    barriers.sort()

    def phases_at(end):
        """The phases a prefix ending at raw index `end` (-1: empty) knows of."""
        barrier = next((b for b in barriers if b > end), math.inf)
        present = {pid for pid, i in first.items() if i <= end or i < barrier}
        return [{"id": p["id"], "depends_on": [d for d in p["depends_on"] if d in present],
                 "lands": p["lands"]} for p in specs if p["id"] in present]

    def events_to(end):
        return [{k: e[k] for k in NEXT_EVENT_KEYS if k in e} for e in raw[:end + 1]
                if isinstance(e.get("phase"), str)
                and (e.get("event") in scheduler.PHASE_EVENTS or _final_reviewer(e))]

    def own_to(pid, end):
        return [x for j, x in own[pid] if j <= end]

    def passed_at(end, deps):
        return all(_passed(own_to(d, end)) for d in deps)

    cases = []

    def add(end, focus, label):
        phases = phases_at(end)
        cid = f"next-{name}--{end + 1}" if focus == scheduler.FINAL else f"next-{name}-{focus}-{end + 1}"
        cases.append(next_case(cid, name, "real", phases, events_to(end), focus, label))

    for i, e in steps:
        pid = e.get("phase")
        if pid not in ids:
            skipped["next: an event of a phase not in the spec"] += 1
            continue
        if e.get("event") == "land" and e.get("outcome") in PASSED:
            continue
        _, n = next_own(pid, i)
        deps = next(p["depends_on"] for p in phases_at(i) if p["id"] == pid)
        label = _real_label(own_to(pid, i), n, passed_at(i, deps))
        if label is None:
            skipped[f"next: {_describe(e)} then {_describe(n)}"] += 1
        else:
            add(i, pid, label)

    lands = [i for i, e in steps if e.get("event") == "land"]
    for end in [-1] + [i for i, e in steps if e.get("event") == "land" and e.get("outcome") in PASSED]:
        phases = phases_at(end)
        next_land = next((j for j in lands if j > end), math.inf)
        for p in phases:
            pid = p["id"]
            if own_to(pid, end) or not passed_at(end, p["depends_on"]):
                continue
            j, n = next_own(pid, end)
            if n is not None and n.get("event") == "start" and j < next_land:
                add(end, pid, "start")
        if (end >= 0 and end + 1 < len(raw) and _final_reviewer(raw[end + 1])
                and all(_passed(own_to(p["id"], end)) for p in phases)):
            add(end, scheduler.FINAL, "final-review")
    return cases, skipped


def real_next_cases(repo: Path, exclude: list[str]) -> tuple[list[dict], Counter]:
    """Next cases from the ledgers of the repository's nebulas, in id order."""
    cases, skipped = [], Counter()
    for name in sorted(lessons.nebula_names(repo)):
        if name in exclude:
            continue
        neb = nebula_store.Nebula(name, cwd=repo)
        raw = ledger.read_ledger(neb.dir)
        if not raw:
            continue
        try:
            specs = scheduler.phase_specs(neb)
        except QuasarError:
            skipped["next: invalid spec"] += 1
            continue
        made, skips = ledger_next_cases(name, specs, raw)
        cases += made
        skipped.update(skips)
    return sorted(cases, key=lambda c: c["id"]), skipped


def _ph(pid: str, *deps: str, lands: bool = True) -> dict:
    return {"id": pid, "depends_on": list(deps), "lands": lands}


def _start(pid, spec="h1"):
    return {"event": "start", "phase": pid, "spec_hash": f"{pid}-{spec}"}


def _check(pid, sha, ok=True):
    return {"event": "check", "phase": pid, "sha": sha * 40, "ok": ok}


def _review(pid, sha, verdict, rnd, *failed):
    """A review event; the Done when numbers in `failed` become its failed_done_when."""
    numbered = {"failed_done_when": list(failed)} if failed else {}
    return {"event": "review", "phase": pid, "sha": sha * 40, "verdict": verdict, "round": rnd, **numbered}


def _land(pid, sha, outcome):
    return {"event": "land", "phase": pid, "sha": sha * 40, "outcome": outcome}


def _set(pid, status):
    return {"event": "set", "phase": pid, "status": status}


def _passes(pid, sha, outcome="landed"):
    """A phase run straight through: start, check, a passing review, land."""
    return [_start(pid), _check(pid, sha), _review(pid, sha, "pass", 1), _land(pid, sha, outcome)]


def _fail_rounds(pid, shas, first_round=1):
    return [e for k, sha in enumerate(shas)
            for e in (_check(pid, sha), _review(pid, sha, "fail", first_round + k))]


def _scripted_paths() -> dict[str, list[tuple[list[dict], list[dict], str, str]]]:
    """Each rare path's cases as (phases, events, focus, label), labelled by the run
    skill's rules by hand, not by scheduler.py."""
    a, ab = [_ph("a")], [_ph("a"), _ph("b")]
    return {
        "fix": [
            (a, [_start("a"), _check("a", "1"), _review("a", "1", "fail", 1)], "a", "fix"),
            (ab, [_start("a"), _start("b"), *_passes("a", "2")[1:], *_fail_rounds("b", "34")],
             "b", "fix"),
        ],
        "repeat-fail": [
            (a, [_start("a"), _check("a", "1"), _review("a", "1", "fail", 1, 2, 3), _check("a", "2"),
                 _review("a", "2", "fail", 2, 3)], "a", "repeat-fail"),
            (ab, [_start("a"), _start("b"), _check("b", "3"), _review("b", "3", "fail", 1, 1),
                  *_passes("a", "2")[1:], _set("b", "running"), _check("b", "4"),
                  _review("b", "4", "fail", 2, 1, 4)], "b", "repeat-fail"),
        ],
        "review-cap": [
            (a, [_start("a"), *_fail_rounds("a", "12345")], "a", "review-cap"),
            (ab, [_start("a"), _start("b"), *_fail_rounds("b", "12"), *_passes("a", "6")[1:],
                  _start("b"), *_fail_rounds("b", "345", 3)], "b", "review-cap"),
        ],
        "cap-reset": [
            (a, [_start("a"), *_fail_rounds("a", "1234"), _start("a", "h2"),
                 *_fail_rounds("a", "5", 5)], "a", "fix"),
            (a, [_start("a"), *_fail_rounds("a", "12345"), _start("a", "h2"),
                 *_fail_rounds("a", "67", 6)], "a", "fix"),
        ],
        "rebase": [
            (a, [*_passes("a", "1")[:3], _land("a", "1", "behind")], "a", "rebase"),
            (ab, [_start("a"), _start("b"), *_passes("a", "2")[1:], _check("b", "3"),
                  _review("b", "3", "pass", 1), _land("b", "3", "behind")], "b", "rebase"),
        ],
        "land-after-rebase": [
            (a, [*_passes("a", "1")[:3], _land("a", "1", "behind"), _check("a", "2")], "a", "land"),
            (ab, [_start("a"), _start("b"), _check("b", "3"), _review("b", "3", "pass", 1),
                  *_passes("a", "2")[1:], _check("b", "4")], "b", "land"),
        ],
        "needs-review": [
            (a, [*_passes("a", "1")[:3], _land("a", "1", "behind"), _check("a", "2"),
                 _land("a", "2", "needs-review")], "a", "review"),
            (ab, [_start("a"), _start("b"), *_passes("a", "2")[1:], _check("b", "3"),
                  _review("b", "3", "pass", 1), _land("b", "3", "behind"), _check("b", "4"),
                  _land("b", "4", "needs-review")], "b", "review"),
        ],
        "fix-spec": [
            (a, [_start("a"), _set("a", "spec-defect")], "a", "fix-spec"),
            ([_ph("a"), _ph("b", "a")], [*_passes("a", "1"), _start("b"),
                                         *_fail_rounds("b", "2"), _set("b", "spec-defect")],
             "b", "fix-spec"),
        ],
        "set-pending": [
            (a, [_start("a"), _set("a", "spec-defect"), _set("a", "pending")], "a", "start"),
            ([_ph("a"), _ph("b", "a")], [*_passes("a", "1"), _start("b"), _set("b", "spec-defect"),
                                         _set("b", "pending")], "b", "start"),
        ],
        "blocked": [
            ([_ph("a"), _ph("b", "a")], [_start("a")], "b", "blocked"),
            ([_ph("a"), _ph("c"), _ph("b", "a", "c")],
             [*_passes("a", "1"), _start("b"), _set("b", "spec-defect"), _set("b", "pending"),
              _start("c")], "b", "blocked"),
        ],
        "start-after-passed-no-land": [
            ([_ph("a", lands=False), _ph("b", "a")], _passes("a", "1", "passed-no-land"), "b", "start"),
            ([_ph("a", lands=False), _ph("b"), _ph("c", "a", "b")],
             [_start("a"), _start("b"), *_passes("b", "2")[1:], *_passes("a", "1", "passed-no-land")[1:]],
             "c", "start"),
        ],
    }


def scripted_next_cases() -> list[dict]:
    """The scripted next cases: at least two per rare path, each in its own group."""
    cases = []
    for path, made in _scripted_paths().items():
        for n, (phases, events, focus, label) in enumerate(made, 1):
            cid = f"next-scripted-{path}-{n}"
            cases.append(next_case(cid, cid, "scripted", phases, events, focus, label))
    return cases


def build_next_cases(repo: Path, exclude: list[str]) -> tuple[list[dict], Counter]:
    real, skipped = real_next_cases(repo, exclude)
    return real + scripted_next_cases(), skipped


register_case_kind("next", check_next, build_next_cases, labels=NEXT_LABELS)


def next_arm(options: dict, case: dict) -> dict:
    """`quasar next`'s answer for the case's focus: its action for the focus phase,
    or the nebula's action for focus -, `done` when there is none."""
    started = time.monotonic()
    data = case["data"]
    actions = scheduler.next_actions(data["phases"], data["events"])
    label = next((a["action"] for a in actions if a["phase"] == data["focus"]), "done")
    return {"output": {"label": label}, "latency_ms": round((time.monotonic() - started) * 1000),
            "input_tokens": None, "cost_usd": 0, "error": None}


register_arm("next", next_arm)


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


LABEL_SCHEMA = {"type": "object", "properties": {"label": {"type": "string"}},
                "required": ["label"], "additionalProperties": False}


def _label_reply(data) -> None:
    if not isinstance(data, dict) or not isinstance(data.get("label"), str):
        raise modelcall.ModelError("the reply's structured output has no string label")


def claude_arm(options: dict, case: dict) -> dict:
    """Ask a model `case["data"]["prompt"]` for a `{"label"}`, `samples` times (odd,
    default 1) through the skill-eval cache, and answer the majority label (a tie goes
    to the label answered first). `model` defaults to opus; `system_file`, relative to
    the repository root and read at run time, is the system prompt (default empty)."""
    started = time.monotonic()
    cost = 0.0

    def result(output=None, error=None):
        return {"output": output, "latency_ms": round((time.monotonic() - started) * 1000),
                "input_tokens": None, "cost_usd": cost, "error": error}

    model = options.get("model", "opus")
    samples = options.get("samples", 1)
    system_file = options.get("system_file")
    prompt = case["data"].get("prompt")
    if not isinstance(model, str) or not model:
        return result(error="claude arm: model must be a non-empty string")
    if isinstance(samples, bool) or not isinstance(samples, int) or samples < 1 or samples % 2 == 0:
        return result(error=f"claude arm: samples must be an odd number, 1 or more, not {samples!r}")
    if not isinstance(prompt, str):
        return result(error="claude arm: the case's data has no string prompt")
    system = ""
    if system_file is not None:
        if not isinstance(system_file, str) or Path(system_file).is_absolute():
            return result(error="claude arm: system_file must be a path relative to the repository")
        try:
            system = (gitops.repo_root(".") / system_file).read_text()
        except (OSError, UnicodeDecodeError, QuasarError) as e:
            return result(error=f"claude arm: can't read system_file {system_file}: {e}")
    labels = []
    for i in range(samples):
        try:
            reply = modelcall.call_model(model, system, prompt, LABEL_SCHEMA,
                                         cache_dir=modelcall.default_cache_dir(), sample=i,
                                         validate=_label_reply)
        except modelcall.ModelError as e:
            cost += e.cost_usd
            return result(error=f"claude arm: sample {i + 1} of {samples}: {e}")
        except OSError as e:
            return result(error=f"claude arm: sample {i + 1} of {samples}: {e}")
        cost += reply["cost_usd"]
        labels.append(reply["data"]["label"])
    counts = Counter(labels)
    top = max(counts.values())
    return result(output={"label": next(label for label in labels if counts[label] == top)})


register_arm("claude", claude_arm)


# --------------------------------------------------------------------------
# Experiments and runs
# --------------------------------------------------------------------------

def experiment_problem(exp) -> str | None:
    if not isinstance(exp, dict):
        return "an experiment must be a JSON object"
    missing = [k for k in EXPERIMENT_KEYS if k not in exp]
    extra = sorted(k for k in exp if k not in EXPERIMENT_KEYS + ("candidates", "replay"))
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
    replay_values = (exp["case_kind"], exp["scorer"], *(a["kind"] for a in arms))
    if "replay" in exp or judge_replay.KIND in replay_values:
        return judge_replay.validate_experiment(exp)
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


def replay_snapshot(root, exp, limit):
    with lock(root):
        return judge_replay.current_snapshot(root, exp, load_cases(root, judge_replay.KIND), limit,
                                             flat_skips(read_skips(root)))


def check_frozen_cases(root: Path, manifest: dict) -> None:
    """Raise unless every case the frozen snapshot samples is still stored unchanged."""
    for case in manifest["cases"]:
        path = cases_dir(root) / f"{case['id']}.json"
        try:
            current = judge_replay.content_hash(json.loads(path.read_text()))
        except (OSError, ValueError):
            current = None
        if current != manifest["input_hashes"][case["id"]]:
            raise QuasarError(f"replay inputs changed: frozen case {case['id']} is missing or edited; "
                              "use a new run ID")


def run(path: str, limit: int | None) -> str:
    exp = read_json_file(path, "experiment file")
    problem = experiment_problem(exp)
    if problem:
        raise QuasarError(f"refusing experiment file {path}: {problem}")
    if limit is not None and limit < 1:
        raise QuasarError("--limit must be 1 or more")
    repo = gitops.repo_root(".")
    root = experiments_dir(repo)
    if exp["case_kind"] == judge_replay.KIND:
        run_dir = runs_dir(root) / exp["name"]
        manifest = replay_snapshot(root, exp, limit)
        with lock(run_dir):
            stored = run_dir / "experiment.json"
            if stored.is_file() and json.loads(stored.read_text()) != exp:
                raise QuasarError("replay inputs changed; use a new run ID")
            judge_replay.freeze(run_dir, manifest)
            if not stored.is_file():
                audit.write_json(stored, exp)
            judge_replay.run_frozen(run_dir, manifest, dispatch_replay)
            write_report(root, run_dir)
        return exp["name"]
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
        lines.append(f"| {review_doc._cell(name)} | {_f(m['threshold'])} | "
                     f"{_share(m['covered'], m['passing_test'])} | {m['misses']} | {m['errors']} | "
                     f"{_f(m['ece'])} | {_f(m['temperature'], '.2f')} | {_f(m['ece_scaled'])} | "
                     f"{'yes' if m['qualifies'] else 'no: ' + m['why']} |")
    return {"arms": arms, "winner": winner, "lines": lines + [""] + why}


register_scorer("gate", gate_scorer)


# --------------------------------------------------------------------------
# The accuracy scorer
# --------------------------------------------------------------------------

def accuracy_scorer(cases: list[dict], results: dict, exp: dict) -> dict:
    """Accuracy on the test split, which picks the winner, and over all cases with an
    error counting as wrong, with the cases each arm got wrong where the baseline was
    right (`worse_than_baseline`) and the reverse (`better_than_baseline`), and the
    cases every arm got right (`all_right`) or none did (`all_wrong`), which carry no
    signal between the arms."""
    test = set(split(c["group"] for c in cases)["test"])
    arms, right = {}, {}
    for name, arm_results in results.items():
        def label(c):
            r = arm_results.get(c["id"])
            if r is None or r["error"] is not None or not isinstance(r["output"], dict) \
                    or not isinstance(r["output"].get("label"), str):
                return None
            return r["output"]["label"]
        predicted = {c["id"]: label(c) for c in cases}
        right[name] = {c["id"] for c in cases if predicted[c["id"]] == c["label"]}
        errors = sum(v is None for v in predicted.values())
        scored = [c for c in cases if c["group"] in test and predicted[c["id"]] is not None]
        correct = sum(predicted[c["id"]] == c["label"] for c in scored)
        why = ("no scored test case" if not scored
               else "errors over 10%" if errors > ERROR_LIMIT * len(cases) else None)
        arms[name] = {"correct": correct, "scored_test": len(scored), "errors": errors,
                      "accuracy": correct / len(scored) if scored else None,
                      "correct_all": len(right[name]), "cases_all": len(cases),
                      "accuracy_all": len(right[name]) / len(cases) if cases else None,
                      "score": correct / len(scored) if scored else 0.0, "count": correct,
                      "latency": median_latency(arm_results.values()),
                      "qualifies": why is None, "why": why}
    baseline = exp["baseline"]
    order = [c["id"] for c in cases]
    for name, m in arms.items():
        if name != baseline:
            m["worse_than_baseline"] = [c for c in order if c in right[baseline] - right[name]]
            m["better_than_baseline"] = [c for c in order if c in right[name] - right[baseline]]
    winner, why = pick_winner(arms, exp, "accuracy")
    lines = ["Accuracy: the share of scored test cases whose predicted label equals the case's "
             "label. All cases: the share of every case, an error counting as wrong.", "",
             "| arm | correct / scored test | correct / all cases | errors | qualifies |",
             "| --- | --- | --- | --- | --- |"]
    lines += [f"| {review_doc._cell(n)} | {_share(m['correct'], m['scored_test'])} | "
              f"{_share(m['correct_all'], m['cases_all'])} | {m['errors']} | "
              f"{'yes' if m['qualifies'] else 'no: ' + m['why']} |" for n, m in arms.items()]
    lines.append("")
    for n, m in arms.items():
        if n != baseline:
            lines += [f"- {n} wrong where the baseline {baseline} is right "
                      f"({len(m['worse_than_baseline'])}): {', '.join(m['worse_than_baseline']) or 'none'}",
                      f"- {n} right where the baseline {baseline} is wrong "
                      f"({len(m['better_than_baseline'])}): {', '.join(m['better_than_baseline']) or 'none'}"]
    all_right = [c for c in order if right and all(c in r for r in right.values())]
    all_wrong = [c for c in order if not any(c in r for r in right.values())]
    lines += [f"- all_right, right in every arm, so no signal between the arms "
              f"({len(all_right)}): {', '.join(all_right) or 'none'}",
              f"- all_wrong, wrong in every arm, so no signal between the arms "
              f"({len(all_wrong)}): {', '.join(all_wrong) or 'none'}"]
    return {"arms": arms, "winner": winner, "all_right": all_right, "all_wrong": all_wrong,
            "lines": lines + [""] + why}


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
        out.append(f"| {review_doc._cell(a)} | {role} | {len(ran)} | {errors_of(rs)} | "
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
    summarize = SUMMARIES.get(exp["scorer"])
    if summarize is None:
        lines = report_lines(exp, load_cases(root, exp["case_kind"]),
                             read_results(run_dir / "results.jsonl"))
    else:
        manifest = judge_replay.frozen_snapshot(run_dir)
        check_frozen_cases(root, manifest)
        rows = judge_replay.read_journal(run_dir / "results.jsonl")[0]
        result = SCORERS[exp["scorer"]](manifest, rows, exp)
        audit.write_json(run_dir / "report.json", result)
        lines = summarize(result, rows, manifest)
    text = "\n".join(lines) + "\n"
    (run_dir / "report.md").write_text(text)
    return text


def report(run_id: str | None) -> str:
    """(Re)write the run's report and return it; None means the latest run."""
    root = experiments_dir(gitops.repo_root("."))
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


def dispatch_replay(kind, options, case, seconds):
    if ARMS[kind] is judge_replay.run_arm:
        return judge_replay.bounded_arm(options, case, seconds)
    return ARMS[kind](options, case)


def replay_case_builder(repo, exclude):
    return judge_replay.build_cases(repo, exclude, _diff, VERDICT_LINE)


def replay_scorer(manifest, results, exp):
    return judge_replay.analyze(manifest, results, fit_temperature, scaled)


register_case_kind(judge_replay.KIND, judge_replay.check_case, replay_case_builder,
                   labels=("pass", "fail"))
register_arm(judge_replay.KIND, judge_replay.run_arm)
register_scorer(judge_replay.KIND, replay_scorer, judge_replay.summary)
