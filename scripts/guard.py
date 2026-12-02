#!/usr/bin/env python3
"""PreToolUse hook for Bash: stops coders' git mistakes in quasar worktrees.

For commands run in QUASAR_HOME (default ~/.quasar), or that mention it, this
blocks git push, gh pr create/merge, git update-ref, git branch with -d, -D,
--delete, -m, -M, --move, -f or --force, git worktree remove/prune/move, and
--no-verify on any git command. Other commands are never touched. Quoted text
and heredoc bodies are data, so `git commit -m "do not push"` is allowed.

This catches mistakes; it is not a sandbox. Known gaps: commands inside
`bash -c "..."`, `eval` or `$(...)`; git options other than -C before the
subcommand (`git -c k=v push`, `git --git-dir=... push`); bundled short flags
(`git branch -Df x`). Exit code 2 blocks the command and shows the reason.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(?:.*?\n)?[ \t]*\2[ \t]*(?=\n|$)", re.S)
QUOTED = re.compile(r""""(?:\\.|[^"\\])*"|'[^']*'""", re.S)
SEPARATORS = re.compile(r"[;&|()\n]+")
BRANCH_FLAGS = {"-d", "-D", "--delete", "-m", "-M", "--move", "-f", "--force"}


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


def git_violation(args: list[str]) -> str | None:
    if "--no-verify" in args:
        return "git hooks may not be skipped"
    while args[:1] == ["-C"]:
        args = args[2:]
    sub, rest = (args[0], args[1:]) if args else ("", [])
    if sub == "push":
        return "pushing is reserved for the scheduler; coders never push"
    if sub == "update-ref":
        return "moving refs directly is not allowed; the scheduler merges phases"
    if sub == "branch" and BRANCH_FLAGS & set(rest):
        return "deleting, renaming or force-moving branches is not allowed in a phase worktree"
    if sub == "worktree" and next((a for a in rest if not a.startswith("-")), None) in ("remove", "prune", "move"):
        return "the scheduler manages worktrees"
    return None


def gh_violation(args: list[str]) -> str | None:
    words, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg in ("-R", "--repo"):
            skip = True
        elif not arg.startswith("-"):
            words.append(arg)
    if words[:2] in (["pr", "create"], ["pr", "merge"]):
        return "only the scheduler opens pull requests, and coders never merge them"
    return None


def command_violation(command: str) -> str | None:
    # Heredoc bodies and quoted text are data: drop them, then split into commands.
    command = HEREDOC.sub(r"\3", command.replace("\\\n", " "))
    command = QUOTED.sub("''", command)
    for part in SEPARATORS.split(command):
        words = part.split()
        while words and re.match(r"^\w+=", words[0]):   # FOO=bar git push
            words = words[1:]
        name, args = (os.path.basename(words[0]), words[1:]) if words else ("", [])
        reason = git_violation(args) if name == "git" else gh_violation(args) if name == "gh" else None
        if reason:
            return reason
    return None


def violation(command: str, cwd: str) -> str | None:
    return command_violation(command) if in_scope(command, cwd) else None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    reason = violation(command, payload.get("cwd") or "")
    if reason:
        print(f"quasar guard: blocked `{command.strip()[:200]}`: {reason}.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
