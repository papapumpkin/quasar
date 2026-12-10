#!/usr/bin/env python3
"""PreToolUse hook for Bash: stops coders' git mistakes in quasar worktrees.

For commands run in QUASAR_HOME (default ~/.quasar), or that mention it, this
blocks git push and the other commands that push (git send-pack, git http-push),
git update-ref, git branch with -d, -D, --delete, -m, -M, --move, -f, --force, -C
or --delete-merged (unless --dry-run), the commands that create or reset a named
branch (git checkout -B, git switch -C or --force-create, git worktree add -B),
git fetch and git pull into a local branch (a refspec such as `HEAD:spare` or
`+main:refs/heads/main`, a --refmap like it, or fetch's --update-head-ok or -u),
git worktree remove/prune/move, and --no-verify on any git command, as well as
`commit -n` and `am -n`, which mean it. It also blocks configuration that turns
hooks off: setting core.hooksPath with git config (any scope or file, legacy or
`set` form, --add, --replace-all), `git -c core.hooksPath=...` or
`git --config-env core.hooksPath=...`, or through GIT_CONFIG_KEY_<n> or
GIT_CONFIG_PARAMETERS in the environment, whether assigned before a command, on
its own, after env, or by export, declare -x or typeset -x; reading or unsetting
the key is fine. It reads git's arguments the way git does: after git's global
options (`git -c k=v push`, `git --git-dir=.git push`), in bundled short flags
(`git branch -Df x`, `git commit -anm x`) and in abbreviated long options
(`git branch --forc`, `git commit --no-verif`); words after `--` are operands.
It does so also after shell keywords and wrappers with their options (`do`,
`then`, `{`, `!`, `time -p`, `env -i`, `timeout 10`, `sudo -u root`,
`sudo --user root`, `xargs -n1`, `xargs --max-args 1` and the like), and in the
string that `env -S 'git push'` or `env --split-string=...` splits and runs.
Other commands are never touched. Quoted text and heredoc bodies are
data, so `git commit -m "do not push"` is allowed, except a heredoc run by a
shell (`bash <<EOF`), whose lines are checked as commands. It also blocks gh pr
create/merge, but only for commands run in QUASAR_HOME or that cd into it: gh
acts on its working directory's repository, so the scheduler may pass a file
under QUASAR_HOME (a PR body in a nebula's scratch folder) from the repository.

This catches mistakes; it is not a sandbox. Known gaps: commands inside
`bash -c "..."`, `eval` or `$(...)`; a heredoc piped into a shell
(`cat <<EOF | bash`); scripts and git aliases, whose commands aren't in the
command line; wrappers it doesn't know (such as `stdbuf` or `flock`); options
written in quotes, since an option whose name is quoted is read as data
(`git branch '-D' x`); commands that move another branch without naming it as a
ref to write, such as checking it out and committing on it, rebasing it
(`git rebase main spare`), or committing or resetting in another worktree
(`git -C ../b commit`); hooks turned off through configuration it can't read,
such as an edited config file, a GIT_CONFIG_GLOBAL file or an `[include]`.
Exit code 2 blocks the command and shows the reason.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?\n)?[ \t]*\2[ \t]*(?=\n|$)", re.S)
# A shell command line's tokens: a quoted string, a run of command separators, blanks, and
# any other text (an unmatched quote is text too).
TOKEN = re.compile(r"""(?P<quoted>"(?:\\.|[^"\\])*"|'[^']*')|(?P<separator>[;&|()\n]+)|(?P<blank>[^\S\n]+)"""
                   r"""|[^\s"';&|()]+|["']""", re.S)
BRANCH_FLAGS = {"-d", "-D", "--delete", "-m", "-M", "--move", "-f", "--force", "-C"}
SHELLS = {"bash", "sh", "zsh", "dash"}
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "{", "!"}
# Shell builtins whose NAME=value arguments set variables (export, declare -x and the like).
DECLARATIONS = {"export", "declare", "typeset", "local", "readonly"}
ASSIGNMENT = re.compile(r"^\w+=")


class Wrapper(NamedTuple):
    """A command that runs the command after its options (see WRAPPERS)."""
    values: str                 # short options that take the rest of their bundle or the next word
    long: frozenset[str]        # long options that take a value from `=` or the next word
    positional: int             # positional words (timeout's duration) before the command
    split: frozenset[str]       # options whose value is split into words that run (env -S)


def wrapper(values: str, long: str, positional: int = 0, split: str = "") -> Wrapper:
    return Wrapper(values, frozenset(long.split()), positional, frozenset(split.split()))


# Wrappers that run the command after them, with the union of the GNU and BSD options that take
# a value (from their man pages). Other options are flags.
WRAPPERS = {
    "env": wrapper("uCSPLUa", "--unset --chdir --split-string --argv0", split="-S --split-string"),
    "timeout": wrapper("ks", "--kill-after --signal", 1),
    "nice": wrapper("n", "--adjustment"),
    "nohup": wrapper("", ""),
    "sudo": wrapper("ughpCDRTUrt", """--user --group --host --prompt --close-from --chdir --chroot
                    --command-timeout --other-user --role --type"""),
    "command": wrapper("", ""),
    "exec": wrapper("a", ""),
    "xargs": wrapper("nILPdEsaJRS", """--max-args --max-lines --max-procs --delimiter --arg-file
                     --max-chars --process-slot-var"""),
    "time": wrapper("of", "--output --format"),
}
HOOKS_PATH = "core.hookspath"   # git config keys are case-insensitive
HOOKS_OFF = "git hooks may not be turned off; leave core.hooksPath as the repository sets it"
CONFIG_SUBCOMMANDS = {"list", "get", "set", "unset", "rename-section", "remove-section", "edit"}
# git config's legacy actions that only read, list, edit or remove, so their operands set no key.
CONFIG_READS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--unset", "--unset-all", "--list",
                "-l", "--edit", "-e", "--rename-section", "--remove-section", "--get-color", "--get-colorbool"}
# git's global options (`git -h`) that take a value: "next" from the next word only, "either"
# from `=` or the next word, "attached" from `=` only. The others are flags.
GIT_GLOBAL_VALUES = {"-C": "next", "-c": "next", "--git-dir": "either", "--work-tree": "either",
                     "--namespace": "either", "--config-env": "either", "--attr-source": "either",
                     "--exec-path": "attached"}
NO_VERIFY = "--no-verify"


class GitOptions(NamedTuple):
    """One git subcommand's options, as git 2.56 parses them (see GIT_OPTIONS)."""
    values: str               # short options that take the rest of their bundle or the next word
    optional: str             # short options whose value is only the rest of their bundle
    long: dict[str, bool]     # every long option name; True when it takes the next word as value
    guarded: tuple[str, ...]  # long names a check blocks, the first preferred by an ambiguous prefix
    means: dict[str, str]     # short options that are a long one a check reads


def git_spec(values: str, optional: str, long: str, guarded: str = NO_VERIFY,
             means: dict[str, str] | None = None) -> GitOptions:
    names = {name.rstrip("="): name.endswith("=") for name in long.split()}
    return GitOptions(values, optional, names, tuple(guarded.split()), means or {})


# The options of each git subcommand whose options a check reads, so the guard parses its
# arguments as git does: which short options take a value (from `git <sub> -h`: `-m <msg>`
# takes one, `-S[<keyid>]` an optional one) and every long name, from
# `git <sub> --git-completion-helper-all`, which lists hidden options too. A name ending in
# "=" takes a value from `=` or the next word; a bare name takes one only from `=` (an
# optional value, or one like branch's --merged that is never an option word). `guarded`
# lists the long options that checks block, so an abbreviation git would reject as ambiguous
# between one of them and another option counts as that guarded option. Keyed by the
# top-level subcommand: one with sub-subcommands (worktree) has the union of their options,
# and the sub-subcommand is the first operand. A subcommand missing here has no option that
# takes a value, and only --no-verify's abbreviations are resolved (see git_long_name).
# To guard another option, add its data here and the check that blocks it to git_violation.
GIT_OPTIONS = {
    "am": git_spec("Cp", "S", """
        --interactive --no-verify --binary --3way --quiet --signoff --utf8 --keep --keep-non-patch
        --message-id --keep-cr --scissors --quoted-cr= --whitespace= --ignore-space-change
        --ignore-whitespace --directory= --exclude= --include= --patch-format= --reject
        --resolvemsg= --continue --resolved --skip --abort --quit --show-current-patch --retry
        --allow-empty --committer-date-is-author-date --ignore-date --rerere-autoupdate --gpg-sign
        --empty= --rebasing --verify --no-interactive --no-binary --no-3way --no-quiet
        --no-signoff --no-utf8 --no-keep --no-keep-non-patch --no-message-id --no-keep-cr
        --no-scissors --no-whitespace --no-ignore-space-change --no-ignore-whitespace
        --no-directory --no-exclude --no-include --no-patch-format --no-reject --no-resolvemsg
        --no-committer-date-is-author-date --no-ignore-date --no-rerere-autoupdate --no-gpg-sign
        --no-rebasing""", means={"-n": NO_VERIFY}),
    "branch": git_spec("u", "t", """
        --verbose --quiet --track --set-upstream --set-upstream-to= --unset-upstream --color
        --remotes --contains --no-contains --with --without --abbrev --all --delete --move
        --omit-empty --copy --list --show-current --create-reflog --edit-description
        --delete-merged= --dry-run --force --merged --no-merged --forked= --column --sort=
        --points-at= --ignore-case --recurse-submodules --format= --no-verbose --no-quiet
        --no-track --no-set-upstream --no-set-upstream-to --no-unset-upstream --no-color
        --no-abbrev --no-delete --no-move --no-omit-empty --no-copy --no-list --no-show-current
        --no-create-reflog --no-edit-description --no-dry-run --no-force --no-column --no-sort
        --no-points-at --no-ignore-case --no-recurse-submodules --no-format""",
                       guarded="--delete --move --force --delete-merged"),
    "commit": git_spec("FmcCtU", "Su", """
        --quiet --verbose --file= --author= --date= --message= --reedit-message= --reuse-message=
        --fixup= --squash= --reset-author --trailer= --signoff --template= --edit --cleanup=
        --status --gpg-sign --all --include --interactive --patch --unified= --inter-hunk-context=
        --only --no-verify --dry-run --short --branch --ahead-behind --porcelain --long --null
        --amend --no-post-rewrite --untracked-files --pathspec-from-file= --pathspec-file-nul
        --allow-empty --allow-empty-message --verify --post-rewrite --no-quiet --no-verbose
        --no-file --no-author --no-date --no-message --no-reedit-message --no-reuse-message
        --no-fixup --no-squash --no-reset-author --no-trailer --no-signoff --no-template --no-edit
        --no-cleanup --no-status --no-gpg-sign --no-all --no-include --no-interactive --no-patch
        --no-only --no-dry-run --no-short --no-branch --no-ahead-behind --no-porcelain --no-long
        --no-null --no-amend --no-untracked-files --no-pathspec-from-file --no-pathspec-file-nul
        --no-allow-empty --no-allow-empty-message""", means={"-n": NO_VERIFY}),
    # From `git config -h` (the legacy form's actions) and `git config <sub> -h` for list, get,
    # set, unset, rename-section, remove-section and edit: the completion helper lists only those.
    "config": git_spec("ft", "", """
        --global --system --local --worktree --file= --blob= --get --get-all --get-regexp
        --get-urlmatch --replace-all --add --unset --unset-all --rename-section --remove-section
        --list --edit --get-color --get-colorbool --null --name-only --show-origin --show-scope
        --show-names --type= --bool --int --bool-or-int --bool-or-str --path --expiry-date
        --default= --comment= --fixed-value --includes --all --regexp --value= --url= --append
        --no-global --no-system --no-local --no-worktree --no-file --no-blob --no-null
        --no-name-only --no-show-origin --no-show-scope --no-show-names --no-type --no-default
        --no-comment --no-fixed-value --no-includes --no-all --no-regexp --no-value --no-url
        --no-append""", guarded=""),
    # --file takes a value (`git merge -h`: `-F, --file <path>`), though completion omits its "=".
    "merge": git_spec("sXmF", "S", """
        --stat --summary --compact-summary --log --squash --commit --edit --cleanup= --ff
        --ff-only --rerere-autoupdate --verify-signatures --strategy= --strategy-option=
        --message= --file= --into-name= --verbose --quiet --abort --quit --continue
        --allow-unrelated-histories --progress --gpg-sign --autostash --overwrite-ignore --signoff
        --no-verify --verify --no-stat --no-summary --no-compact-summary --no-log --no-squash
        --no-commit --no-edit --no-cleanup --no-ff --no-rerere-autoupdate --no-verify-signatures
        --no-strategy --no-strategy-option --no-message --no-into-name --no-verbose --no-quiet
        --no-abort --no-quit --no-continue --no-allow-unrelated-histories --no-progress
        --no-gpg-sign --no-autostash --no-overwrite-ignore --no-signoff"""),
    "rebase": git_spec("CxsX", "Sr", """
        --onto= --keep-base --no-verify --quiet --verbose --no-stat --trailer= --signoff
        --committer-date-is-author-date --reset-author-date --ignore-date --ignore-whitespace
        --whitespace= --force-rebase --no-ff --continue --skip --abort --quit --edit-todo
        --show-current-patch --apply --merge --interactive --preserve-merges --rerere-autoupdate
        --empty= --keep-empty --autosquash --update-refs --gpg-sign --autostash --exec=
        --allow-empty-message --rebase-merges --fork-point --strategy= --strategy-option= --root
        --reschedule-failed-exec --reapply-cherry-picks --verify --stat --ff --no-onto
        --no-keep-base --no-quiet --no-verbose --no-trailer --no-signoff
        --no-committer-date-is-author-date --no-reset-author-date --no-ignore-date
        --no-ignore-whitespace --no-whitespace --no-force-rebase --no-preserve-merges
        --no-rerere-autoupdate --no-keep-empty --no-autosquash --no-update-refs --no-gpg-sign
        --no-autostash --no-exec --no-allow-empty-message --no-rebase-merges --no-fork-point
        --no-strategy --no-strategy-option --no-root --no-reschedule-failed-exec
        --no-reapply-cherry-picks"""),
    "checkout": git_spec("bBU", "t", """
        --guess --overlay --auto-advance --quiet --recurse-submodules --progress --merge --conflict=
        --detach --track --force --orphan= --overwrite-ignore --ignore-other-worktrees --ours
        --theirs --patch --unified= --inter-hunk-context= --ignore-skip-worktree-bits
        --pathspec-from-file= --pathspec-file-nul --no-guess --no-overlay --no-auto-advance
        --no-quiet --no-recurse-submodules --no-progress --no-merge --no-conflict --no-detach
        --no-track --no-force --no-orphan --no-overwrite-ignore --no-ignore-other-worktrees
        --no-patch --no-ignore-skip-worktree-bits --no-pathspec-from-file --no-pathspec-file-nul""",
                         guarded=""),
    "fetch": git_spec("jo", "", """
        --verbose --quiet --all --set-upstream --append --atomic --upload-pack= --force --multiple
        --tags --jobs= --prefetch --prune --prune-tags --recurse-submodules --dry-run --porcelain
        --write-fetch-head --keep --update-head-ok --progress --depth= --shallow-since=
        --shallow-exclude= --deepen= --unshallow --refetch --submodule-prefix=
        --recurse-submodules-default= --update-shallow --refmap= --server-option= --ipv4 --ipv6
        --negotiation-restrict= --negotiation-tip= --negotiation-include= --negotiate-only
        --filter= --auto-maintenance --auto-gc --show-forced-updates --write-commit-graph --stdin
        --no-verbose --no-quiet --no-all --no-set-upstream --no-append --no-atomic
        --no-upload-pack --no-force --no-multiple --no-tags --no-jobs --no-prefetch --no-prune
        --no-prune-tags --no-recurse-submodules --no-dry-run --no-porcelain --no-write-fetch-head
        --no-keep --no-update-head-ok --no-progress --no-depth --no-shallow-since
        --no-shallow-exclude --no-deepen --no-submodule-prefix --no-recurse-submodules-default
        --no-update-shallow --no-server-option --no-negotiation-restrict --no-negotiation-tip
        --no-negotiation-include --no-negotiate-only --no-filter --no-auto-maintenance
        --no-auto-gc --no-show-forced-updates --no-write-commit-graph --no-stdin""",
                      guarded="--update-head-ok", means={"-u": "--update-head-ok", "-m": "--multiple"}),
    "pull": git_spec("sXo", "rSj", """
        --verbose --quiet --progress --recurse-submodules --rebase --stat --summary
        --compact-summary --log --signoff --squash --commit --edit --cleanup= --ff --ff-only
        --verify --verify-signatures --autostash --strategy= --strategy-option= --gpg-sign
        --allow-unrelated-histories --all --append --upload-pack= --force --tags --prune --jobs
        --dry-run --keep --depth= --shallow-since= --shallow-exclude= --deepen= --unshallow
        --update-shallow --refmap= --server-option= --ipv4 --ipv6 --negotiation-restrict=
        --negotiation-tip= --negotiation-include= --show-forced-updates --set-upstream
        --no-verbose --no-quiet --no-progress --no-recurse-submodules --no-rebase --no-stat
        --no-summary --no-compact-summary --no-log --no-signoff --no-squash --no-commit --no-edit
        --no-cleanup --no-ff --no-verify --no-verify-signatures --no-autostash --no-strategy
        --no-strategy-option --no-gpg-sign --no-allow-unrelated-histories --no-all --no-append
        --no-upload-pack --no-force --no-tags --no-prune --no-jobs --no-dry-run --no-keep
        --no-depth --no-shallow-since --no-shallow-exclude --no-deepen --no-update-shallow
        --no-server-option --no-ipv4 --no-ipv6 --no-negotiation-restrict --no-negotiation-tip
        --no-negotiation-include --no-show-forced-updates --no-set-upstream"""),
    "switch": git_spec("cC", "t", """
        --create= --force-create= --guess --discard-changes --quiet --recurse-submodules
        --progress --merge --conflict= --detach --track --force --orphan= --overwrite-ignore
        --ignore-other-worktrees --no-create --no-force-create --no-guess --no-discard-changes
        --no-quiet --no-recurse-submodules --no-progress --no-merge --no-conflict --no-detach
        --no-track --no-force --no-orphan --no-overwrite-ignore --no-ignore-other-worktrees""",
                       guarded="--force-create"),
    # The options of every worktree sub-subcommand (add, list, lock, move, prune, remove, repair).
    "worktree": git_spec("bB", "", """
        --checkout --detach --dry-run --expire= --force --guess-remote --lock --orphan --porcelain
        --quiet --reason= --relative-paths --track --verbose --no-checkout --no-detach
        --no-dry-run --no-expire --no-force --no-guess-remote --no-lock --no-orphan
        --no-porcelain --no-quiet --no-reason --no-relative-paths --no-track --no-verbose""",
                         guarded=""),
}


class Word(str):
    """One shell word with its quotes removed. quoted_at is the index in the text of its first
    character that was inside quotes, or None when nothing was quoted."""

    quoted_at: int | None

    def __new__(cls, text: str, quoted_at: int | None = None) -> Word:
        word = super().__new__(cls, text)
        word.quoted_at = quoted_at
        return word

    @property
    def quoted(self) -> bool:
        return self.quoted_at is not None

    def quoted_before(self, end: int) -> bool:
        """Whether any of the word's first `end` characters was inside quotes."""
        return self.quoted_at is not None and self.quoted_at < end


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


def split_git(args: list[Word]) -> tuple[list[tuple[str, str | None]], str, list[Word]]:
    """git's global options before the subcommand as (name, value), the subcommand, its arguments."""
    options, i = [], 0
    while i < len(args) and args[i].startswith("-"):
        word = args[i]
        name, eq, value = word.partition("=") if word.startswith("--") else (word, "", "")
        if word.quoted_before(len(name)):   # a quoted option name is a word git runs as given
            break
        i += 1
        if eq:
            options.append((name, value))
        elif GIT_GLOBAL_VALUES.get(name) in ("next", "either") and i < len(args):
            options.append((name, args[i]))
            i += 1
        else:
            options.append((name, None))
    return options, (args[i] if i < len(args) else ""), args[i + 1:]


def git_long_name(spec: GitOptions | None, name: str) -> str:
    """The long option git reads `name` as: itself, the one option it abbreviates, or, when it is
    ambiguous, the guarded option it abbreviates; else `name` as written."""
    if spec is None:
        return NO_VERIFY if len(name) >= len("--no-veri") and NO_VERIFY.startswith(name) else name
    if name in spec.long:
        return name
    found = [option for option in spec.long if option.startswith(name)]
    if len(found) == 1:
        return found[0]
    return next((option for option in spec.guarded if option in found), name)


def git_options(sub: str, args: list[Word]) -> tuple[list[tuple[str, str | None]], list[Word]]:
    """The options git parses from a subcommand's arguments as (name, value), and its operands."""
    spec = GIT_OPTIONS.get(sub)
    values, optional = (spec.values, spec.optional) if spec else ("", "")
    takes = values + optional
    options, operands, i = [], [], 0
    while i < len(args):
        word = args[i]
        i += 1
        if word == "--" and not word.quoted:
            operands += args[i:]
            break
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            if word.quoted_before(len(name)):
                operands.append(word)
                continue
            name = git_long_name(spec, name)
            if eq:
                options.append((name, value))
            elif spec and spec.long.get(name) and i < len(args):
                options.append((name, args[i]))
                i += 1
            else:
                options.append((name, None))
        elif word.startswith("-") and word != "-":
            letters = word[1:]
            # A bundle's option name runs to its first letter that takes a value, or to its end.
            end = next((k + 1 for k, letter in enumerate(letters) if letter in takes), len(letters))
            if word.quoted_before(1 + end):
                operands.append(word)
                continue
            for k, letter in enumerate(letters):
                if letter in takes:
                    value = letters[k + 1:] or None
                    if value is None and letter in values and i < len(args):
                        value = args[i]
                        i += 1
                    options.append(("-" + letter, value))
                    break
                options.append(("-" + letter, None))
        else:
            operands.append(word)
    return options, operands


def in_effect(names: list[str], option: str) -> bool:
    """Whether a flag is on: given, and not turned off by its --no- form after it."""
    negated = "--no-" + option[2:]
    return [name for name in names if name in (option, negated)][-1:] == [option]


def writes_branch(refspec: str) -> bool:
    """Whether a fetch refspec stores into a local branch: its destination is under refs/heads/,
    or a short name, which git expands to one. A negative refspec (^<src>) stores nothing."""
    _, colon, dst = refspec.lstrip("+").partition(":")
    branch = dst.startswith("refs/heads/") or not dst.startswith("refs/")
    return bool(dst) and branch and not refspec.startswith("^")


def config_writes(names: list[str], operands: list[Word]) -> list[Word]:
    """The key a git config command sets: `set`'s name, or the legacy form's name given a value."""
    if operands[:1] == ["set"]:
        return operands[1:2]
    legacy = operands[:1] and operands[0] not in CONFIG_SUBCOMMANDS
    return operands[:1] if legacy and len(operands) > 1 and not CONFIG_READS & set(names) else []


def sets_hooks_path(assignment: str) -> bool:
    """Whether a shell assignment configures core.hooksPath for git through the environment."""
    name, _, value = assignment.partition("=")
    if re.fullmatch(r"GIT_CONFIG_KEY_\d+", name):
        return value.lower() == HOOKS_PATH
    return name == "GIT_CONFIG_PARAMETERS" and HOOKS_PATH in value.lower()


def git_violation(args: list[Word]) -> str | None:
    global_options, sub, rest = split_git(args)
    options, operands = git_options(sub, rest)
    spec = GIT_OPTIONS.get(sub)
    names = [spec.means.get(name, name) if spec else name for name, _ in options]
    if NO_VERIFY in names:
        return "git hooks may not be skipped"
    keys = [value.partition("=")[0] for name, value in global_options if name in ("-c", "--config-env") and value]
    keys += config_writes(names, operands) if sub == "config" else []
    if any(key.lower() == HOOKS_PATH for key in keys):
        return HOOKS_OFF
    if sub in ("push", "send-pack", "http-push"):
        return "pushing is reserved for the scheduler; coders never push"
    if sub == "update-ref":
        return "moving refs directly is not allowed; the scheduler merges phases"
    deletes_merged = "--delete-merged" in names and not in_effect(names, "--dry-run")
    if sub == "branch" and (BRANCH_FLAGS & set(names) or deletes_merged):
        return "deleting, renaming, copying over or force-moving branches is not allowed in a phase worktree"
    adds = sub == "worktree" and operands[:1] == ["add"]
    if (sub == "checkout" or adds) and "-B" in names or sub == "switch" and {"-C", "--force-create"} & set(names):
        return ("resetting a branch is not allowed; use git checkout -b or git switch -c for a new branch,"
                " or git reset to move your own")
    if sub == "worktree" and operands[:1] in (["remove"], ["prune"], ["move"]):
        return "the scheduler manages worktrees"
    if sub in ("fetch", "pull"):
        # The first operand is the repository; with --multiple or --all every operand is one.
        repositories_only = sub == "fetch" and (in_effect(names, "--multiple") or in_effect(names, "--all"))
        refspecs = [value for name, value in options if name == "--refmap" and value]
        refspecs += [] if repositories_only else operands[1:]
        if in_effect(names, "--update-head-ok") or any(writes_branch(r) for r in refspecs):
            return "fetching into a local branch is not allowed; fetch into refs/remotes/ instead"
    return None


def gh_violation(args: list[Word]) -> str | None:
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


def simple_commands(command: str, separators: bool = True) -> list[list[Word]]:
    """Split a command line at its separators (outside quotes) into simple commands of Words.
    With separators=False they are ordinary text, as in the string env -S splits into words."""
    commands, words, text, quoted_at = [], [], None, None
    for m in TOKEN.finditer(command):
        kind, token = m.lastgroup, m.group()
        if kind == "separator" and not separators:
            kind = None
        if kind in ("separator", "blank"):
            if text is not None:
                words.append(Word(text, quoted_at))
                text = None
            if kind == "separator":
                commands.append(words)
                words = []
            continue
        if text is None:
            text, quoted_at = "", None
        if kind == "quoted":
            token = token[1:-1] if token[0] == "'" else re.sub(r'\\([\\"$`])', r"\1", token[1:-1])
            if token and quoted_at is None:
                quoted_at = len(text)
        text += token
    if text is not None:
        words.append(Word(text, quoted_at))
    return commands + [words]


def wrapped_command(spec: Wrapper, words: list[Word]) -> list[Word]:
    """The words after a wrapper's options and positional words. A string given to a split option
    (env -S 'git push') becomes words in its place, which env reads as more of its arguments."""
    while words and words[0].startswith("-") and words[0] != "-":
        word, words = words[0], words[1:]
        if word == "--":
            break
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            if not eq and name in spec.long and words:
                value, words = words[0], words[1:]
        else:
            # A bundle's options run to its first letter that takes a value: the rest, or the next word.
            k = next((k for k, letter in enumerate(word[1:], 1) if letter in spec.values), None)
            if k is None:
                continue
            name, value = "-" + word[k], word[k + 1:]
            if not value and words:
                value, words = words[0], words[1:]
        if name in spec.split:
            words = simple_commands(value, separators=False)[0] + words
    return words[spec.positional:]


def strip_prefixes(words: list[Word]) -> tuple[list[Word], list[Word]]:
    """The assignments before the real command (FOO=bar git push, env FOO=bar git push), and the
    command, with them, shell keywords and wrappers with their options dropped."""
    assignments = []
    while words:
        name = os.path.basename(words[0])
        if ASSIGNMENT.match(words[0]):
            assignments.append(words[0])
            words = words[1:]
        elif words[0] in KEYWORDS:   # do git push
            words = words[1:]
        elif name in WRAPPERS:
            words = wrapped_command(WRAPPERS[name], words[1:])
        else:
            break
    return assignments, words


def drop_heredocs(command: str) -> str:
    """Remove heredoc bodies, which are data, except those fed to a shell, which run as commands."""
    def replace(m: re.Match) -> str:
        line = m.string[m.string.rfind("\n", 0, m.start()) + 1:m.start()]
        _, words = strip_prefixes(simple_commands(line)[-1])
        runs = bool(words) and os.path.basename(words[0]) in SHELLS
        return m.group(3) + ("\n" + drop_heredocs(m.group(4) or "") if runs else "")
    return HEREDOC.sub(replace, command)


def command_violation(command: str, gh: bool = True) -> str | None:
    # Heredoc bodies are data: drop them, then split into commands.
    for words in simple_commands(drop_heredocs(command.replace("\\\n", " "))):
        assignments, words = strip_prefixes(words)
        name, args = (os.path.basename(words[0]), words[1:]) if words else ("", [])
        assignments += [arg for arg in args if ASSIGNMENT.match(arg)] if name in DECLARATIONS else []
        reason = (HOOKS_OFF if any(sets_hooks_path(a) for a in assignments)
                  else git_violation(args) if name == "git"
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
