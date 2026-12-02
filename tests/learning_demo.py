#!/usr/bin/env python3
"""Show the learning loop working on a made-up repository.

Usage: python3 tests/learning_demo.py <mode>

Each mode builds a synthetic repository in a temporary folder, with its own
QUASAR_HOME and CLAUDE_CONFIG_DIR, drives quasar.main, prints what it shows, and
removes the folder. Output shows the folder as $DEMO. It never touches real nebulas, transcripts or repositories.

Modes:
  ledger   run one phase through start, check, review and land, record two agents,
           and print the ledger it produced
  signals  run two made-up nebulas (one smooth, one rough), merge them, revert and
           patch the rough one on main, plan a hardening nebula, and print signals
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import ledger  # noqa: E402
import quasar  # noqa: E402

NEBULA_MD = """\
---
title: Demo nebula
checks:
  - test -f README.md
---
## Goal
Show the learning loop on a made-up repository.
"""


def phase_md(pid: str, checks: list[str], proof: list[str]) -> str:
    lines = ["---", f"id: {pid}", f"title: Phase {pid}", "depends_on: []", "checks:"]
    lines += [f'  - "{c}"' for c in checks] + ["proof:"] + [f'  - "{c}"' for c in proof] + ["---"]
    return "\n".join(lines) + f"""
## Goal
Do {pid}.

## Context
None.

## Contracts
None.

## Done when
- {pid} is done.

## Out of scope
Everything else.
"""


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL).stdout.strip()


def build_repo(root: Path) -> Path:
    """A git repository under `root` with one commit, and QUASAR_HOME and
    CLAUDE_CONFIG_DIR pointing at fresh folders under `root`. Returns the repository."""
    repo = root / "repo"
    repo.mkdir(parents=True)
    os.environ["QUASAR_HOME"] = str(root / "quasar-home")
    os.environ["CLAUDE_CONFIG_DIR"] = str(root / "claude-config")
    git("init", "-q", "-b", "main", cwd=repo)
    git("config", "user.email", "demo@example.com", cwd=repo)
    git("config", "user.name", "Demo", cwd=repo)
    (repo / "README.md").write_text("demo\n")
    git("add", ".", cwd=repo)
    git("commit", "-qm", "init", cwd=repo)
    return repo


def quasar_cli(repo: Path, *argv: str, show: bool = True) -> tuple[int, str]:
    """Run quasar.py in `repo` and print the command, its exit code and (if `show`) its output."""
    out = io.StringIO()
    with contextlib.chdir(repo), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = quasar.main(list(argv))
    print(f"$ quasar.py {' '.join(argv)}   -> exit {code}")
    for line in out.getvalue().splitlines() if show else []:
        print(f"    {line}")
    return code, out.getvalue()


def commit(worktree: Path, name: str) -> str:
    (worktree / name).write_text(f"{name}\n")
    git("add", ".", cwd=worktree)
    git("commit", "-qm", f"add {name}", cwd=worktree)
    return git("rev-parse", "HEAD", cwd=worktree)


def demo_ledger(root: Path) -> None:
    repo = build_repo(root)
    code, out = quasar_cli(repo, "dir", "demo")
    neb_dir = Path(out.strip())
    (neb_dir / "nebula.md").write_text(NEBULA_MD)
    (neb_dir / "phases" / "01-feature.md").write_text(
        phase_md("feature", ["test -f feature.txt"], ["cat feature.txt"]))
    (neb_dir / "phases" / "02-other.md").write_text(phase_md("other", [], ["cat other.txt"]))
    report = root / "review.md"

    print("\n## A phase: start, a failing check, a passing check, two reviews")
    code, out = quasar_cli(repo, "start", "demo", "feature")
    wt = Path(json.loads(out)["worktree"])
    commit(wt, "draft.txt")
    quasar_cli(repo, "check", "demo", "feature", "--tail", "2")
    sha = commit(wt, "feature.txt")
    quasar_cli(repo, "check", "demo", "feature")
    report.write_text("FAIL\n- [FAIL] feature is done. Catch: judgment\n")
    quasar_cli(repo, "review", "demo", "feature", sha, "fail", "--report", str(report))
    report.write_text("PASS\n- [PASS] feature is done.\n")
    quasar_cli(repo, "review", "demo", "feature", sha, "pass", "--report", str(report))

    print("\n## Another phase lands first, so the first one is behind")
    code, out = quasar_cli(repo, "start", "demo", "other")
    other_wt = Path(json.loads(out)["worktree"])
    other = commit(other_wt, "other.txt")
    quasar_cli(repo, "check", "demo", "other")
    quasar_cli(repo, "review", "demo", "other", other, "pass")
    quasar_cli(repo, "land", "demo", "other", other)
    quasar_cli(repo, "land", "demo", "feature", sha)

    print("\n## Rebase, check again, land")
    git("rebase", "-q", "quasar/demo", cwd=wt)
    sha = git("rev-parse", "HEAD", cwd=wt)
    quasar_cli(repo, "check", "demo", "feature")
    quasar_cli(repo, "land", "demo", "feature", sha, "--note", "feature.txt exists")

    print("\n## Two agents: one transcript Claude Code has written, one it hasn't yet")
    transcript = (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-demo-repo" / "session-1"
                  / "subagents" / "agent-a1b2c3.jsonl")
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"type": "user"}\n')
    quasar_cli(repo, "agent", "demo", "feature", "coder", "a1b2c3")
    quasar_cli(repo, "agent", "demo", "-", "reviewer", "d4e5f6")

    print(f"\n## {neb_dir.name}/ledger.jsonl: {len(ledger.read_ledger(neb_dir))} events")
    for line in (neb_dir / "ledger.jsonl").read_text().splitlines():
        print(line)


SIGNALS_NEBULA = """\
---
title: {title}
checks:
  - test -f README.md
---
## Goal
{goal}

## Decisions
- 2026-12-01: {decision}
  Ruled out: doing nothing.
"""

FAILED_REVIEW = """\
VERDICT: FAIL
Criteria:
- [FAIL] The parser reads an empty file: it raises on "".
  Catch: a unit test that parses an empty file
- [PASS] The parser is documented.
Proof: pass
Blocking issues:
- {blocking} Catch: {catch}
"""

PASSED_REVIEW = "VERDICT: PASS\nCriteria:\n- [PASS] {pid} works.\nProof: pass\nBlocking issues:\n- none\n"


def signals_nebula(repo: Path, name: str, title: str, goal: str, decision: str,
                   phases: list[str]) -> Path:
    code, out = quasar_cli(repo, "dir", name, show=False)
    neb_dir = Path(out.strip())
    (neb_dir / "nebula.md").write_text(SIGNALS_NEBULA.format(title=title, goal=goal, decision=decision))
    for i, pid in enumerate(phases, 1):
        (neb_dir / "phases" / f"{i:02d}-{pid}.md").write_text(
            phase_md(pid, [f"test -f {pid}.txt"], [f"cat {pid}.txt"]))
    return neb_dir


def passing_phase(repo: Path, report: Path, name: str, pid: str) -> str:
    """Start, build, check, pass its first review and land one phase."""
    code, out = quasar_cli(repo, "start", name, pid, show=False)
    sha = commit(Path(json.loads(out)["worktree"]), f"{pid}.txt")
    quasar_cli(repo, "check", name, pid, show=False)
    report.write_text(PASSED_REVIEW.format(pid=pid))
    quasar_cli(repo, "review", name, pid, sha, "pass", "--report", str(report))
    quasar_cli(repo, "land", name, pid, sha)
    return sha


def demo_signals(root: Path) -> None:
    repo = build_repo(root)
    report = root / "review.md"

    print("## smooth-sailing: two phases, each passes its first review; merged into main")
    signals_nebula(repo, "smooth-sailing", "Smooth sailing", "Add a logo and a footer.",
                   "Keep the footer plain text.", ["logo", "footer"])
    for pid in ("logo", "footer"):
        passing_phase(repo, report, "smooth-sailing", pid)
    git("merge", "-q", "--no-ff", "-m", "Merge smooth-sailing", "quasar/smooth-sailing", cwd=repo)

    print("\n## rough-seas: a failing check, two failed reviews, a spec defect, two comments")
    neb_dir = signals_nebula(repo, "rough-seas", "Rough seas", "Add a parser and a command line.",
                             "Parse with the standard library.", ["parser", "cli", "docs", "export"])
    code, out = quasar_cli(repo, "start", "rough-seas", "parser", show=False)
    wt = Path(json.loads(out)["worktree"])
    commit(wt, "draft.txt")
    quasar_cli(repo, "check", "rough-seas", "parser", "--tail", "1")
    parser = commit(wt, "parser.txt")
    quasar_cli(repo, "check", "rough-seas", "parser")
    for blocking, catch in (("The error names no file.", "a lint rule that errors name their file"),
                            ("The error still names no file.", "judgment")):
        report.write_text(FAILED_REVIEW.format(blocking=blocking, catch=catch))
        quasar_cli(repo, "review", "rough-seas", "parser", parser, "fail", "--report", str(report))
    report.write_text(PASSED_REVIEW.format(pid="parser"))
    quasar_cli(repo, "review", "rough-seas", "parser", parser, "pass", "--report", str(report))
    quasar_cli(repo, "land", "rough-seas", "parser", parser)
    quasar_cli(repo, "agent", "rough-seas", "parser", "coder", "c0ffee")
    passing_phase(repo, report, "rough-seas", "cli")
    quasar_cli(repo, "start", "rough-seas", "docs", show=False)
    quasar_cli(repo, "set", "rough-seas", "docs", "spec-defect", "--note", "docs.txt has no owner")
    quasar_cli(repo, "agent", "rough-seas", "-", "reviewer", "fe11ed")
    (neb_dir / "comments.json").write_text(json.dumps({"next": 3, "comments": [
        {"id": "c1", "quote": "Add a parser", "section": "Goal", "resolved": False,
         "thread": [{"author": "you", "at": "2026-12-01T10:00:00Z", "body": "Which formats?"}]},
        {"id": "c2", "quote": "standard library", "section": "Decisions", "resolved": True,
         "thread": [{"author": "you", "at": "2026-12-01T10:05:00Z", "body": "Why not a package?"},
                    {"author": "agent", "at": "2026-12-01T10:09:00Z", "body": "No install step."}]},
    ]}))

    print("\n## main: merge rough-seas, then revert the parser and patch the command line")
    git("merge", "-q", "--no-ff", "-m", "Merge rough-seas", "quasar/rough-seas", cwd=repo)
    git("revert", "--no-edit", parser, cwd=repo)
    (repo / "cli.txt").write_text("cli\n--help works\n")
    git("commit", "-qam", "Fix the cli help", cwd=repo)
    print("$ git log --oneline --topo-order main")
    for line in git("log", "--oneline", "--topo-order", "main", cwd=repo).splitlines():
        print(f"    {line}")

    print("\n## rough-seas-hardening: planned from one rough-seas finding, not run")
    code, out = quasar_cli(repo, "dir", "rough-seas-hardening", show=False)
    hard = Path(out.strip())
    (hard / "nebula.md").write_text(SIGNALS_NEBULA.format(
        title="Hardening for rough-seas", goal="Stop errors that name no file.",
        decision="Plan a lint rule, not a lesson."))
    (hard / "phases" / "01-error-lint.md").write_text(phase_md("error-lint", [], ["true"]).replace(
        "## Context\nNone.", "## Context\nAddresses rough-seas parser round 1: \"The error names no file.\""))

    print("\n## Signals")
    quasar_cli(repo, "signals")
    out = io.StringIO()
    with contextlib.chdir(repo), contextlib.redirect_stdout(out):
        code = quasar.main(["signals", "--json"])
    print(f"\n$ quasar.py signals --json   -> exit {code}   (shown as one line)")
    print(json.dumps(json.loads(out.getvalue()), separators=(",", ":")))


MODES = {
    "ledger": demo_ledger,
    "signals": demo_signals,
}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in MODES:
        print(f"usage: learning_demo.py <{'|'.join(MODES)}>", file=sys.stderr)
        return 2
    out = io.StringIO()
    with tempfile.TemporaryDirectory(prefix="quasar-demo-") as tmp:
        root = Path(tmp).resolve()
        with contextlib.redirect_stdout(out):
            MODES[argv[0]](root)
    # The temporary folder's path says nothing about the demo; show it as $DEMO.
    sys.stdout.write(out.getvalue().replace(str(root), "$DEMO"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
