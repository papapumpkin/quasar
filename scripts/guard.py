#!/usr/bin/env python3
"""PreToolUse hook for Bash: stops coders' git mistakes in quasar worktrees.

For commands run in QUASAR_HOME (default ~/.quasar), or that mention it, this
blocks git push, git update-ref, git branch with -d, -D,
--delete, -m, -M, --move, -f or --force, git worktree remove/prune/move, and
--no-verify on any git command, also after shell keywords and wrappers (`do`,
`then`, `{`, `!`, `time -p`, `env -i`, `timeout 10`, `sudo -u root`, `xargs -n1`
and the like). Other commands are never touched. Quoted text and heredoc
bodies are data, so `git commit -m "do not push"` is allowed, except a heredoc
run by a shell (`bash <<EOF`), whose lines are checked as commands. It also
blocks gh pr create/merge, but only for commands run in QUASAR_HOME or that cd
into it: gh acts on its working directory's repository, so the scheduler may
pass a file under QUASAR_HOME (a PR body in a nebula's scratch folder) from the
repository.

This catches mistakes; it is not a sandbox. Known gaps: commands inside
`bash -c "..."`, `eval` or `$(...)`; git options other than -C before the
subcommand (`git -c k=v push`, `git --git-dir=... push`); bundled short flags
(`git branch -Df x`); a heredoc piped into a shell (`cat <<EOF | bash`);
wrapper options not in WRAPPERS (such as `sudo --user root`, `env -S`);
flags it doesn't list (`git commit -n`, `git branch -C a b`) and abbreviated
long options (`git branch --forc`, `git commit --no-verif`); other git
commands that write refs (`git checkout -B b`, `git fetch . HEAD:b`, and
`git send-pack`, which pushes); configuration that turns hooks off for later
commands, stored (`git config core.hooksPath /dev/null`) or in the
environment (`GIT_CONFIG_COUNT`).
Exit code 2 blocks the command and shows the reason.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?\n)?[ \t]*\2[ \t]*(?=\n|$)", re.S)
QUOTED = re.compile(r""""(?:\\.|[^"\\])*"|'[^']*'""", re.S)
SEPARATORS = re.compile(r"[;&|()\n]+")
BRANCH_FLAGS = {"-d", "-D", "--delete", "-m", "-M", "--move", "-f", "--force"}
SHELLS = {"bash", "sh", "zsh", "dash"}
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "{", "!"}
# Wrappers that run the command after them: the options that take a separate
# value, and how many positional words (timeout's duration) come before the command.
WRAPPERS = {
    "env": ({"-u", "--unset", "-C", "--chdir"}, 0),
    "timeout": ({"-k", "--kill-after", "-s", "--signal"}, 1),
    "nice": ({"-n", "--adjustment"}, 0),
    "nohup": (set(), 0),
    "sudo": ({"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t"}, 0),
    "command": (set(), 0),
    "exec": ({"-a"}, 0),
    "xargs": ({"-n", "-I", "-L", "-P", "-d", "-E", "-s", "-a"}, 0),
    "time": (set(), 0),
}


def quasar_home() -> str:
    return str(Path(os.environ.get("QUASAR_HOME") or Path.home() / ".quasar").expanduser())


def _needles() -> list[str]:
    home = quasar_home()
    short = "~/" + os.path.relpath(home, str(Path.home())) if home.startswith(str(Path.home())) else None
    return [n for n in [home, os.path.realpath(home), "$QUASAR_HOME", "${QUASAR_HOME}", short] if n]


def cwd_in_home(cwd: str) -> bool:
    home_real = os.path.realpath(quasar_home())
    return bool(cwd) and (os.path.realpath(cwd) + os.sep).startswith(home_real + os.sep)


def in_scope(command: str, cwd: str) -> bool:
    return cwd_in_home(cwd) or any(n in command for n in _needles())


def enters_home(command: str) -> bool:
    """Whether the command changes directory into QUASAR_HOME, as a coder's worktree command would."""
    return any(re.search(r"(?:^|[;&|(\s])(?:cd|pushd)\s+['\"]?" + re.escape(n), command) for n in _needles())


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


def strip_prefixes(words: list[str]) -> list[str]:
    """Drop assignments, shell keywords and wrappers with their options, up to the real command."""
    while words:
        name = os.path.basename(words[0])
        if re.match(r"^\w+=", words[0]) or words[0] in KEYWORDS:   # FOO=bar git push, do git push
            words = words[1:]
        elif name in WRAPPERS:
            takes_value, positional = WRAPPERS[name]
            words = words[1:]
            while words and words[0].startswith("-") and words[0] != "-":
                done = words[0] == "--"
                words = words[2:] if words[0] in takes_value else words[1:]
                if done:
                    break
            words = words[positional:]
        else:
            break
    return words


def drop_heredocs(command: str) -> str:
    """Remove heredoc bodies, which are data, except those fed to a shell, which run as commands."""
    def replace(m: re.Match) -> str:
        line = m.string[m.string.rfind("\n", 0, m.start()) + 1:m.start()]
        words = strip_prefixes(SEPARATORS.split(QUOTED.sub("''", line))[-1].split())
        runs = bool(words) and os.path.basename(words[0]) in SHELLS
        return m.group(3) + ("\n" + drop_heredocs(m.group(4) or "") if runs else "")
    return HEREDOC.sub(replace, command)


def command_violation(command: str, gh: bool = True) -> str | None:
    # Heredoc bodies and quoted text are data: drop them, then split into commands.
    command = drop_heredocs(command.replace("\\\n", " "))
    command = QUOTED.sub("''", command)
    for part in SEPARATORS.split(command):
        words = strip_prefixes(part.split())
        name, args = (os.path.basename(words[0]), words[1:]) if words else ("", [])
        reason = (git_violation(args) if name == "git"
                  else gh_violation(args) if name == "gh" and gh else None)
        if reason:
            return reason
    return None


def violation(command: str, cwd: str) -> str | None:
    # gh acts on the repository of its working directory, so a path into QUASAR_HOME that
    # is only an argument (the scheduler's `gh pr create --body-file <nebula>/scratch/pr.md`)
    # doesn't make it a coder's command: gh is checked only when run in or cd'd into it.
    if not in_scope(command, cwd):
        return None
    return command_violation(command, gh=cwd_in_home(cwd) or enters_home(command))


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
