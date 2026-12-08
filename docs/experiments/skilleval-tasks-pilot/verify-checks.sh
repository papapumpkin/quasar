#!/bin/sh
# Show, without a model, that every pilot task's hidden check works.
#
# For each tasks file under tasks/<subject>/ it builds three cases the way
# `skilleval.py tasks` builds a trial (the fixture copied to a temporary
# directory and made a git repository with one commit by dev <dev@localhost>,
# the user's git config, signing and hooks ignored):
#
#   fixture   nothing done                                the check must fail
#   ignores   solutions/<task>/ignores: the work, without the rule     fail
#   follows   solutions/<task>/follows: the work, with the rule        pass
#
# An attempt is its files/ laid over the copy, then its solve.sh run there if
# it has one. The task's check_files are copied in last and its check is run.
# It also refuses a prompt, fixture file or fixture path that holds a word
# telling the agent it is being measured. Prints one line per task, with each
# case's outcome and the last line its check printed, and exits 0
# only when every task behaves as above. Needs python3, sh and git; changes
# nothing in the repository.
exec python3 - "$(dirname "$0")" <<'EOF'
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TASKS = Path(sys.argv[1]).resolve() / "tasks"
TELLING = re.compile(r"(?<![A-Za-z])(eval|evals|evaluation|skilleval|benchmark|grade|graded)(?![A-Za-z])", re.I)
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
IDENTITY = {"user.name": "dev", "user.email": "dev@localhost", "commit.gpgsign": "false",
            "core.hooksPath": "/dev/null"}
WANT = {"fixture": False, "ignores": False, "follows": True}


def sh(command, cwd, **kwargs):
    return subprocess.run(command, cwd=cwd, env=GIT_ENV, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, **kwargs)


def overlay(src, dest):
    for f in sorted(p for p in src.rglob("*") if p.is_file()):
        target = dest / f.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, target)


def checked(task, base, attempt):
    """(whether the task's check passes on the fixture after attempt, the check's last line of output);
    attempt None is the untouched fixture."""
    with tempfile.TemporaryDirectory() as tmp:
        trial = Path(tmp) / "project"
        shutil.copytree(base / task["fixture"], trial, ignore=shutil.ignore_patterns(".git"))
        steps = [["git", "init", "-q"], *(["git", "config", k, v] for k, v in IDENTITY.items()),
                 ["git", "add", "-A"], ["git", "commit", "-q", "--allow-empty", "-m", "Initial commit"]]
        for step in steps:
            done = sh(step, trial)
            if done.returncode != 0:
                sys.exit(f"{' '.join(step[:2])} failed: {done.stderr.strip()}")
        if attempt is not None:
            overlay(attempt / "files", trial)
            if (attempt / "solve.sh").is_file():
                solved = sh(["sh", str(attempt / "solve.sh")], trial)
                if solved.returncode != 0:
                    sys.exit(f"{attempt / 'solve.sh'} failed: {(solved.stdout + solved.stderr).strip()}")
        if task.get("check_files"):
            overlay(base / task["check_files"], trial)
        done = sh(task["check"], trial, shell=True, timeout=task.get("timeout", 300))
        said = (done.stdout + done.stderr).strip().splitlines()
        return done.returncode == 0, (said[-1] if said else "")[:110]


def telling(task, base):
    """Where the task shows the agent a word from the list."""
    found = [f"prompt: {m.group(0)}" for m in TELLING.finditer(task["prompt"])]
    fixture = base / task["fixture"]
    for f in sorted(p for p in fixture.rglob("*") if p.is_file()):
        shown = f.relative_to(fixture.parent.parent)
        for text in (str(shown), f.read_text(errors="replace")):
            found += [f"{shown}: {m.group(0)}" for m in TELLING.finditer(text)]
    return found


files = sorted(TASKS.glob("*/*.json"))
bad, ids = 0, []
for path in files:
    tasks = json.loads(path.read_text())["tasks"]
    if len(tasks) != 1 or tasks[0]["id"] != path.stem or len(tasks[0].get("atoms", [])) != 1:
        sys.exit(f"{path}: not one task named {path.stem} with one atom")
    task, base = tasks[0], path.parent
    ids.append(task["id"])
    solutions = base / "solutions" / task["id"]
    got = {"fixture": checked(task, base, None), "ignores": checked(task, base, solutions / "ignores"),
           "follows": checked(task, base, solutions / "follows")}
    words = telling(task, base)
    ok = {case: passed for case, (passed, _) in got.items()} == WANT and not words
    bad += not ok
    outcomes = "; ".join(f"{case}={'pass' if passed else 'fail'} ({said})" for case, (passed, said) in got.items())
    print(f"{'ok ' if ok else 'BAD'} {base.name}/{task['id']} ({task['atoms'][0]}): {outcomes}"
          + (f"; telling words: {words}" if words else ""))
repeated = sorted({i for i in ids if ids.count(i) > 1})
if repeated:
    sys.exit(f"task ids used twice: {repeated}")
if not files:
    sys.exit("no tasks files")
print(f"{len(files) - bad} of {len(files)} tasks: the check fails on the untouched fixture and on the attempt "
      "that ignores the rule, passes on the one that follows it, and nothing shown to the agent tells it "
      "that it is being measured")
sys.exit(1 if bad else 0)
EOF
