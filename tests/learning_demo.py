#!/usr/bin/env python3
"""Show the learning loop working on a made-up repository.

Usage: python3 tests/learning_demo.py <mode>

Each mode builds a synthetic repository in a temporary folder, with its own
QUASAR_HOME and CLAUDE_CONFIG_DIR, drives quasar.main, prints what it shows, and
removes the folder. Output shows the folder as $DEMO. It never touches real nebulas, transcripts or repositories.

Modes:
  ledger   run one phase through start, check, review and land, record two agents,
           and print the ledger it produced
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


def quasar_cli(repo: Path, *argv: str) -> tuple[int, str]:
    """Run quasar.py in `repo` and print the command, its exit code and its output."""
    out = io.StringIO()
    with contextlib.chdir(repo), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = quasar.main(list(argv))
    print(f"$ quasar.py {' '.join(argv)}   -> exit {code}")
    for line in out.getvalue().splitlines():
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


MODES = {
    "ledger": demo_ledger,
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
