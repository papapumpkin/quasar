#!/usr/bin/env python3
"""PreToolUse hook for Bash: the quasar safety perimeter.

Quasars work in worktrees under QUASAR_HOME (default ~/.quasar). Inside that
area they may commit, rebase and run anything else, but they may not:

  * push, or open or merge pull requests (only the scheduler opens them, from
    the main repo)
  * delete, rename or force-move branches, or rewrite refs directly
  * remove or prune worktrees
  * skip git hooks with --no-verify or its short form, -n
  * rewrite history wholesale (filter-branch, filter-repo, reflog expire)

Commands outside QUASAR_HOME are never touched, so the plugin does not change
how git behaves in your normal sessions.

This catches mistakes; it is not a sandbox. Scripts, git aliases and other
programs can still do these things.

Exit code 2 blocks the command and shows the reason to Claude.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

SHELLS = {"sh", "bash", "zsh", "dash"}
# Words that can come before the command that really runs.
PREFIXES = {"{", "!", "if", "then", "elif", "else", "while", "until", "do", "time", "env",
            "command", "builtin", "exec", "nohup", "nice", "sudo", "timeout", "xargs"}
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
# Options that take a value, so the value isn't read as another option.
SHORT_VALUES = {"commit": "mFCct", "am": "", "branch": "u", "checkout": "bB", "switch": "cC"}
LONG_VALUES = {"--message", "--file", "--author", "--date", "--template", "--reuse-message",
               "--reedit-message", "--fixup", "--squash", "--trailer", "--grep"}

PUSH = "pushing is reserved for the scheduler; quasars never push"
BRANCH = "deleting, renaming or force-moving branches is not allowed in a quasar worktree"
HISTORY = "history rewriting is not allowed"
BLOCKED_SUBCOMMANDS = {
    "push": PUSH,
    "update-ref": "moving refs directly is not allowed; the scheduler merges phases",
    "filter-branch": HISTORY,
    "filter-repo": HISTORY,
}
BLOCKED_FLAGS = {
    "branch": {"-d", "-D", "-m", "-M", "-f", "-C", "--delete", "--move", "--force"},
    "checkout": {"-B"},
    "switch": {"-C", "--force-create"},
}
BLOCKED_ACTIONS = {
    "worktree": ({"remove", "prune", "move"}, "the scheduler manages worktrees"),
    "reflog": ({"expire", "delete"}, "reflog rewriting is not allowed"),
}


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


HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n((?:.*?\n)?)[ \t]*\2(?=[ \t]*(?:\n|\)|$))",
                     re.S)
QUOTED = re.compile(r""""(?:\\.|[^"\\])*"|'[^']*'""", re.S)
SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|(?<!\\)`([^`]*)`")


def drop_heredocs(command: str) -> str:
    """Remove heredoc text, which is data, unless it is fed to a shell."""
    def replace(m: re.Match) -> str:
        line = m.string[m.string.rfind("\n", 0, m.start()) + 1:m.start()]
        is_script = any(os.path.basename(word) in SHELLS for word in line.split())
        return m.group(3) + ("\n" + m.group(4) if is_script else "")
    return HEREDOC.sub(replace, command)


def simple_commands(command: str) -> list[list[str]]:
    """Split a shell command line into simple commands, each a list of words."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:   # unbalanced quotes, such as an apostrophe in a comment
        tokens = re.findall(r"[;&|()\n]+|[^\s;&|()]+", command)
    commands: list[list[str]] = [[]]
    for token in tokens:
        chars = set(token)
        if chars and chars <= set("();<>|&\n") and (chars & set(";|()\n") or chars == {"&"}):
            commands.append([])
        else:
            commands[-1].append(token)
    return [c for c in commands if c]


def strip_prefixes(words: list[str]) -> list[str]:
    """Drop variable assignments, shell keywords and wrappers such as `env`."""
    i, wrapped = 0, False
    while i < len(words):
        word = words[i]
        if os.path.basename(word) in PREFIXES:
            wrapped = True
        elif not (re.match(r"^\w+=", word)
                  or wrapped and (word.startswith("-") or re.match(r"^\d+[smhd]?$", word))):
            break
        i += 1
    return words[i:]


def parse_flags(args: list[str], short_values: str) -> set[str]:
    """The options in `args`, with bundled short options split (-an is -a and -n)."""
    flags: set[str] = set()
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "--":
            break
        elif arg.startswith("--"):
            name, has_value, _ = arg.partition("=")
            flags.add(name)
            skip = name in LONG_VALUES and not has_value
        elif arg.startswith("-"):
            for i, letter in enumerate(arg[1:], 1):
                flags.add("-" + letter)
                if letter in short_values:
                    skip = i == len(arg) - 1   # otherwise the value is attached
                    break
    return flags


def git_violation(args: list[str]) -> str | None:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in GIT_VALUE_OPTIONS else 1
    if i >= len(args):
        return None
    sub, rest = args[i], args[i + 1:]
    if sub in BLOCKED_SUBCOMMANDS:
        return BLOCKED_SUBCOMMANDS[sub]
    flags = parse_flags(rest, SHORT_VALUES.get(sub, ""))
    # Git accepts shortened long options, such as --no-veri.
    if any(len(f) >= len("--no-v") and "--no-verify".startswith(f) for f in flags) \
            or (sub in ("commit", "am") and "-n" in flags):
        return "git hooks may not be skipped"
    if flags & BLOCKED_FLAGS.get(sub, set()):
        return BRANCH
    if sub in BLOCKED_ACTIONS:
        actions, reason = BLOCKED_ACTIONS[sub]
        if next((a for a in rest if not a.startswith("-")), None) in actions:
            return reason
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
    if words[:1] == ["pr"] and words[1:2] in (["create"], ["merge"]):
        return "only the scheduler opens pull requests, and quasars never merge them"
    return None


def command_violation(command: str) -> str | None:
    command = drop_heredocs(command.replace("\\\n", " "))
    nested = []
    for words in simple_commands(command):
        words = strip_prefixes(words)
        if not words:
            continue
        name, args = os.path.basename(words[0]), words[1:]
        reason = None
        if name == "git":
            reason = git_violation(args)
        elif name == "gh":
            reason = gh_violation(args)
        elif name == "eval":
            nested.append(" ".join(args))
        elif name in SHELLS:
            for i, arg in enumerate(args[:-1]):
                if re.match(r"^-[a-z]*c[a-z]*$", arg):
                    nested.append(args[i + 1])
                    break
        if reason:
            return reason
    # $(...) and `...` run even inside double quotes, but not inside single quotes.
    unquoted = QUOTED.sub(lambda m: m.group() if m.group()[0] == '"' else "''", command)
    nested += [m.group(1) or m.group(2) or "" for m in SUBSTITUTION.finditer(unquoted)]
    return next((r for r in map(command_violation, nested) if r), None)


def violation(command: str, cwd: str) -> str | None:
    return command_violation(command) if in_scope(command, cwd) else None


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
