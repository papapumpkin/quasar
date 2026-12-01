#!/usr/bin/env python3
"""PreToolUse hook for Bash: the quasar safety perimeter.

Quasars work in worktrees under QUASAR_HOME (default ~/.quasar). Inside that
area they may commit, rebase and run anything else, but they may not:

  * push (only the scheduler opens the pull request, from the main repo)
  * delete, rename or force-move branches, or rewrite refs directly
  * remove or prune worktrees
  * skip git hooks with --no-verify
  * rewrite history wholesale (filter-branch, filter-repo, reflog expire)

Commands outside QUASAR_HOME are never touched, so the plugin does not change
how git behaves in your normal sessions.

Exit code 2 blocks the command and shows the reason to Claude.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

BLOCKED = [
    (r"\bgit\b[^;&|\n]*\bpush\b", "pushing is reserved for the scheduler; quasars never push"),
    (r"\bgit\b[^;&|\n]*\bbranch\b[^;&|\n]*(\s-[a-zA-Z]*[dDmMfF]\b|--delete\b|--move\b|--force\b)",
     "deleting, renaming or force-moving branches is not allowed in a quasar worktree"),
    (r"\bgit\b[^;&|\n]*\bupdate-ref\b", "moving refs directly is not allowed; the scheduler merges phases"),
    (r"\bgit\b[^;&|\n]*\bworktree\s+(remove|prune|move)\b", "the scheduler manages worktrees"),
    (r"\bgit\b[^;&|\n]*--no-verify\b", "git hooks may not be skipped"),
    (r"\bgit\b[^;&|\n]*\b(filter-branch|filter-repo)\b", "history rewriting is not allowed"),
    (r"\bgit\b[^;&|\n]*\breflog\s+(expire|delete)\b", "reflog rewriting is not allowed"),
]


def quasar_home() -> str:
    return str(Path(os.environ.get("QUASAR_HOME") or Path.home() / ".quasar").expanduser())


def in_scope(command: str, cwd: str) -> bool:
    home = quasar_home()
    home_real = os.path.realpath(home)
    if cwd and (os.path.realpath(cwd) + os.sep).startswith(home_real + os.sep):
        return True
    short = "~/" + os.path.relpath(home, str(Path.home())) if home.startswith(str(Path.home())) else None
    needles = [home, home_real, "$QUASAR_HOME", "${QUASAR_HOME}"] + ([short] if short else [])
    return any(n and n in command for n in needles)


MESSAGE_ARG = re.compile(r"""(-m|--message)(=|\s+)("(\\.|[^"\\])*"|'[^']*')""")


def violation(command: str, cwd: str) -> str | None:
    if not in_scope(command, cwd):
        return None
    # Commit messages may mention "push" or "--no-verify"; don't match inside them.
    scanned = MESSAGE_ARG.sub(r"\1\2''", command)
    for pattern, reason in BLOCKED:
        if re.search(pattern, scanned):
            return reason
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    reason = violation(command, payload.get("cwd") or "")
    if reason:
        print(f"quasar guard: blocked `{command.strip()[:200]}`: {reason}.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
