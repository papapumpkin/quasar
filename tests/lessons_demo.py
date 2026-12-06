"""Demo of the lessons file and `quasar.py lessons`, on made-up nebulas.

Builds a temporary QUASAR_HOME and git repository with three nebula folders, runs
the command against no file, a valid file with Lessons, Watching and Ideas, and invalid
ones, shows where one nebula's request came from in `quasar.py signals`, and removes it
all.

Run: python3 tests/lessons_demo.py
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

QUASAR = Path(__file__).resolve().parent.parent / "scripts" / "quasar.py"

VALID = """\
# Lessons

What the planner should know about this repository.

## Lessons
- [L1] Put each new command's tests in their own file. (seen: alpha, beta)
- [L2] Name the exact output lines in Contracts; reviewers fail
  vague output wording. (seen: alpha, beta, gamma)

## Watching
- [W1] A proof that prints nothing was hard to review. (seen: gamma)

## Ideas
- [I1] Naming the targeted test command in Context saves a check run
  | compare: Context with the command vs without it (seen: beta)
"""

BAD_IDEA = VALID + "- [I2] Shorter proofs are reviewed faster. (seen: gamma)\n"

GAMMA = """\
---
title: gamma
---
## Request
> (2026-12-01, the user) Make the proof easier to review,
> and keep it short.

> (2026-12-02, idea I1) Naming the targeted test command in Context saves a check run.

## Goal
Shorter proofs.
"""

LONG = " ".join(["word"] * 61)
INVALID = f"""\
## Lessons
- [L1] Only one nebula saw this. (seen: alpha)
- [W2] A Watching id under Lessons. (seen: alpha, beta)
- [L1] The same id twice. (seen: alpha, beta)
- L3 missing its brackets (seen: alpha, beta)
a line that belongs to no entry
- [L4] No seen list at the end.
- [L5] Seen in a nebula that does not exist. (seen: alpha, nowhere)
- [L6] {LONG} (seen: alpha, beta)

## Other

## Watching
- [W1] An empty seen list. (seen: )
""" + "".join(f"- [W{i}] Observation {i}. (seen: gamma)\n" for i in range(3, 18))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        repo, home, config = base / "repo", base / "home", base / "claude"
        env = {**os.environ, "QUASAR_HOME": str(home), "CLAUDE_CONFIG_DIR": str(config)}
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)

        def lessons(*argv) -> int:
            shown = " ".join(["quasar.py lessons", *argv])
            print(f"$ {shown}")
            proc = subprocess.run([sys.executable, str(QUASAR), "lessons", *argv], cwd=repo, env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True)
            print((proc.stdout + proc.stderr).replace(str(home), "$QUASAR_HOME").rstrip())
            print(f"[exit {proc.returncode}]\n")
            return proc.returncode

        path = Path(subprocess.run([sys.executable, str(QUASAR), "lessons", "--path"], cwd=repo, env=env,
                                   capture_output=True, text=True, check=True).stdout.strip())
        for name in ("alpha", "beta", "gamma"):
            (path.parent / name).mkdir(parents=True)
            (path.parent / name / "nebula.md").write_text(f"---\ntitle: {name}\n---\n")
        (path.parent / "gamma" / "nebula.md").write_text(GAMMA)

        print("== 1. No lessons file yet\n")
        lessons("--path")
        results = [lessons() == 0, lessons("--check") == 1]

        print("== 2. A valid file\n")
        path.write_text(VALID)
        results += [lessons("--check") == 0, lessons() == 0, lessons("--all") == 0]

        print("== 3. An idea without '| compare: ' is refused\n")
        path.write_text(BAD_IDEA)
        results.append(lessons("--check") == 1)

        print("== 4. An invalid file: one error per broken rule\n")
        path.write_text(INVALID)
        results.append(lessons("--check") == 1)

        print("== 5. lessons refuses to print an invalid file\n")
        results.append(lessons() == 1)

        print("== 6. Where nebula gamma's request came from, in quasar.py signals\n")
        signals = [sys.executable, str(QUASAR), "signals", "gamma"]
        data = json.loads(subprocess.run([*signals, "--json"], cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                         capture_output=True, text=True, check=True).stdout)
        sources = data["nebulas"][0]["request_sources"]
        print(f"$ quasar.py signals gamma --json  (request_sources)\n{json.dumps(sources)}\n")
        md = subprocess.run(signals, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, check=True).stdout.splitlines()
        heading = md.index("## gamma: gamma")
        print(f"$ quasar.py signals gamma  (heading and the line after it)\n{md[heading]}\n{md[heading + 1]}\n")
        results.append(sources == ["the user", "idea I1"])

    print("all as expected" if all(results) else "UNEXPECTED exit status above")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
