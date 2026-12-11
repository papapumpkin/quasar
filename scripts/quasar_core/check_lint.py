"""Lint rules for a nebula's `checks:` and `proof:` commands, behind `quasar validate`.

Each rule looks for a weakness visible in the one-line shell string itself: a check
that cannot fail, a pipeline whose status ignores its producer, a grep for a short
pattern, a phase check that only asserts absence, a proof that hides its output.
The rules are heuristics, so a finding is only ever a warning, and a command ending
in the shell comment `# quasar-lint: allow <rule>[,<rule>...]` is exempt from the
rules it names. A command that cannot be parsed (unbalanced quotes or parentheses)
gets no findings.
"""

from __future__ import annotations

import os
import re
import shlex

# (kind, scope) -> the rules that apply to that list of commands, in reporting order
APPLIES = {
    ("checks", "nebula"): ("cannot-fail", "unpiped-status", "short-pattern"),
    ("checks", "phase"): ("cannot-fail", "unpiped-status", "short-pattern", "only-negative"),
    ("proof", "phase"): ("unpiped-status", "silent-proof"),
}
ALLOW_RE = re.compile(r"(?:^|\s)#\s*quasar-lint:\s*allow\s+([\w-]+(?:\s*,\s*[\w-]+)*)\s*$")
LIST_OPS = ("&&", "||", ";", "&")
ALWAYS_PASSES = {("||", "true"), ("||", ":"), ("||", "exit 0"), (";", "true"), (";", ":"), (";", "exit 0")}
STATUS_HIDERS = {"head", "tail", "sed", "awk", "cat", "tee", "sort", "uniq", "cut", "tr", "wc"}
MIN_PATTERN = 15
# Matched against the masked command, so quoted text never matches.
STDOUT_TO_NULL = re.compile(r"(?:^|[^\d>&])((?:&|1)?>>?\s*/dev/null)(?![\w/.-])")
REDIRECTION = re.compile(r"(?:(?<=[\s;&|()])|^)(?:\d+|&)?(?:>>|>&|>\||>|<&|<<<|<)\s*[^\s;&|()<>]*")
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")

GREPS = {"grep", "egrep", "fgrep"}
GREP_FLAGS = set("abcEFGhHiIlLnoPqrRsTUvVwxyzZ")
GREP_VALUE_SHORT = set("efmABCdD")
GREP_VALUE_LONG = {"--regexp", "--file", "--max-count", "--after-context", "--before-context",
                   "--context", "--directories", "--devices", "--include", "--exclude",
                   "--exclude-dir", "--label"}
GREP_FLAGS_LONG = {"--extended-regexp", "--fixed-strings", "--basic-regexp", "--perl-regexp",
                   "--ignore-case", "--no-ignore-case", "--word-regexp", "--line-regexp",
                   "--null-data", "--no-messages", "--invert-match", "--byte-offset",
                   "--line-buffered", "--line-number", "--with-filename", "--no-filename",
                   "--only-matching", "--quiet", "--silent", "--binary", "--text", "--count",
                   "--files-with-matches", "--files-without-match", "--null", "--recursive",
                   "--dereference-recursive", "--initial-tab", "--color", "--colour"}


class Parsed:
    """A command without its trailing comment, split at its top-level operators.

    `masked` has the same length as `text`, with every quoted character but the quotes
    replaced by "_". `ops` lists the top-level operators as (start, end, operator):
    `&&`, `||`, `;` (also for a newline), `&` and `|` (also for `|&`). `nested` holds
    the text inside each top-level `$(...)`, `(...)` and backquote pair."""

    def __init__(self, text: str, masked: str, ops: list, nested: list[str]):
        self.text, self.masked, self.ops, self.nested = text, masked, ops, nested

    def split(self, at) -> list[tuple[int, int, str]]:
        """The non-empty pieces between the top-level operators in `at`, as
        (start, end, operator before the piece)."""
        out, start, before = [], 0, ""
        for s, e, op in self.ops + [(len(self.text), len(self.text), "")]:
            if op in at or not op:
                if self.text[start:s].strip():
                    out.append((start, s, before))
                start, before = e, op
        return out

    def piece(self, span) -> str:
        return " ".join(self.text[span[0]:span[1]].split())

    def words(self, span) -> list[str] | None:
        """The words of the simple command at `span`, without redirections, a leading
        `!` or leading assignments; None if they can't be split."""
        start, end = span[0], span[1]
        text = list(self.text[start:end])
        for m in REDIRECTION.finditer(self.masked[start:end]):
            text[m.start():m.end()] = " " * (m.end() - m.start())
        try:
            tokens = shlex.split("".join(text))
        except ValueError:
            return None
        while tokens and (tokens[0] == "!" or ASSIGNMENT.match(tokens[0])):
            tokens.pop(0)
        return tokens


def parse(command: str) -> Parsed | None:
    """Split `command` at its top-level shell operators, or None if it can't be parsed."""
    masked, ops, nested = [], [], []
    stack = [[None, None]]   # one [closer, open quote] per level of nesting
    nest_start = 0
    i, n = 0, len(command)
    while i < n:
        c, nxt = command[i], command[i + 1:i + 2]
        level = stack[-1]
        quote = level[1]
        width, opened, closed = 1, False, False
        if quote == "'":
            if c == "'":
                level[1] = None
        elif c == "\\":
            width = len(command[i:i + 2])
        elif c == '"' or c == "'" and not quote:
            level[1] = None if quote else c
        elif c == "$" and nxt == "(":
            stack.append([")", None])
            width, opened = 2, True
        elif c == "`" and level[0] == "`":
            stack.pop()
            closed = True
        elif c == "`":
            stack.append(["`", None])
            opened = True
        elif quote:
            pass
        elif c == "(":
            stack.append([")", None])
            opened = True
        elif c == ")":
            if level[0] != ")":
                return None
            stack.pop()
            closed = True
        elif c == "#" and (i == 0 or command[i - 1].isspace() or command[i - 1] in ";&|()"):
            break
        elif len(stack) == 1 and c in ";&|\n":
            op, width = _operator(command, i)
            if op:
                ops.append((i, i + width, op))
        if opened and len(stack) == 2:
            nest_start = i + width
        if closed and len(stack) == 1:
            nested.append(command[nest_start:i])
        keep = c in "'\"" and not quote or c == quote or opened or closed
        escaped = c == "\\" and quote != "'"
        masked.append("_" * width if escaped or quote and not keep else command[i:i + width])
        i += width
    if len(stack) != 1 or stack[0][1]:
        return None
    return Parsed(command[:i], "".join(masked), ops, nested)


def _operator(command: str, i: int) -> tuple[str | None, int]:
    """The operator starting at command[i] (one of `;&|` or a newline) and its width;
    None for the `&` and `|` of a redirection such as `2>&1`, `&>` or `>|`."""
    c, nxt, prev = command[i], command[i + 1:i + 2], command[i - 1:i]
    if c in ";\n":
        return ";", 1
    if c + nxt in ("&&", "||"):
        return c + nxt, 2
    if c == "&":
        return (None, 1) if prev in ("<", ">") or nxt == ">" else ("&", 1)
    if prev == ">":
        return None, 1
    return "|", 2 if nxt == "&" else 1


def allowed(command: str) -> set[str]:
    """The rules a trailing `# quasar-lint: allow ...` comment exempts the command from."""
    m = ALLOW_RE.search(command)
    return {r.strip() for r in m.group(1).split(",")} if m else set()


def grep_patterns(args: list[str]) -> list[str] | None:
    """The patterns of `grep <args>`, or None when the rule should not judge them: the
    grep reads its patterns from a file or has an option this parser does not know."""
    explicit, positional, i = [], [], 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            positional += args[i:]
            break
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if name == "--file" or name not in GREP_VALUE_LONG | GREP_FLAGS_LONG:
                return None
            if name in GREP_FLAGS_LONG:
                continue
            flag = name == "--regexp"
            value = value if eq else None
        elif arg.startswith("-") and arg != "-":
            rest = arg[1:].lstrip("".join(GREP_FLAGS) + "0123456789")
            if not rest:
                continue
            if rest[0] not in GREP_VALUE_SHORT or rest[0] == "f":
                return None
            flag, value = rest[0] == "e", rest[1:] or None
        else:
            positional.append(arg)
            continue
        if value is None:
            if i >= len(args):
                return None
            value, i = args[i], i + 1
        if flag:
            explicit.append(value)
    return explicit or positional[:1]


def _fix(rule: str, advice: str) -> str:
    return f"{advice}, or end the command with `# quasar-lint: allow {rule}` if it is deliberate"


def cannot_fail(p: Parsed):
    items = p.split(LIST_OPS)
    if len(items) < 2:
        return
    last, before = p.piece(items[-1]), items[-1][2]
    if (before, last) in ALWAYS_PASSES or before == "||" and last.split()[0] == "echo":
        tail = f"{before} {last}"
        yield ("cannot-fail", f"ends with `{tail}`, so it passes whatever happens",
               _fix("cannot-fail", f"remove `{tail}` so the check fails when the command does"))


def unpiped_status(p: Parsed):
    items = p.split(LIST_OPS)
    if "pipefail" in p.text or not items:
        return
    start, end, _ = items[-1]
    stages = [s for s in p.split(LIST_OPS + ("|",)) if start <= s[0] < end]
    words = p.words(stages[-1]) if len(stages) > 1 else None
    if words and os.path.basename(words[0]) in STATUS_HIDERS:
        advice = "start the command with `set -o pipefail;`"
        if os.path.basename(words[0]) == "head" and not any(w.startswith(("-c", "--bytes")) for w in words[1:]):
            # head exits once it has its lines, so under pipefail the command feeding it can die
            # of SIGPIPE and fail a command that worked; sed -n reads to the end instead.
            count = next((w.lstrip("-n") for w in words[1:] if w.lstrip("-n").isdigit()), "10")
            advice += (f" and replace `{p.piece(stages[-1])}` with `sed -n 1,{count}p`, which prints "
                       "the same lines but reads all its input, so pipefail can't fail the command "
                       "feeding it when head stops reading early")
        yield ("unpiped-status",
               f"its status is that of `{p.piece(stages[-1])}`, the last stage of its pipeline, "
               "not that of the command feeding it",
               _fix("unpiped-status", advice))


def short_pattern(p: Parsed):
    for words in _simple_commands(p):
        if not words or os.path.basename(words[0]) not in GREPS:
            continue
        for pattern in grep_patterns(words[1:]) or []:
            if len(pattern) < MIN_PATTERN:
                yield ("short-pattern",
                       f"grep pattern `{pattern}` has {len(pattern)} characters, "
                       "short enough to match text the change did not write",
                       _fix("short-pattern", "grep for a longer, more specific string "
                                             f"({MIN_PATTERN} characters or more)"))


def _simple_commands(p: Parsed):
    """The words of every simple command in `p`, those in subshells included."""
    for span in p.split(LIST_OPS + ("|",)):
        yield p.words(span)
    for inner in p.nested:
        sub = parse(inner)
        if sub:
            yield from _simple_commands(sub)


def only_negative(p: Parsed):
    items = [p.piece(span) for span in p.split(("&&", "||", ";"))]
    if items and items[0] == "set -o pipefail":
        items = items[1:]
    if items and all(_negation(item.split()) for item in items):
        yield ("only-negative",
               "every part asserts that something is absent, so a phase that did nothing passes it",
               _fix("only-negative", "add an assertion of what the phase produces, such as "
                                     "`test -f <new file> &&` or `grep -q '<new text>' <file> &&`"))


def _negation(words: list[str]) -> bool:
    return words[0].startswith("!") or words[0] in ("test", "[") and words[1:2] == ["!"]


def silent_proof(p: Parsed):
    m = STDOUT_TO_NULL.search(p.masked)
    if m:
        yield ("silent-proof",
               f"sends its standard output to /dev/null (`{m.group(1)}`), so the proof shows nothing",
               _fix("silent-proof", "let standard output through (`2>/dev/null` alone is fine)"))


RULES = {"cannot-fail": cannot_fail, "unpiped-status": unpiped_status,
         "short-pattern": short_pattern, "only-negative": only_negative,
         "silent-proof": silent_proof}


def findings(command: str, kind: str, scope: str) -> list[tuple[str, str, str]]:
    """(rule, what is wrong, the fix) for each weakness in one command of a `kind`
    ("checks" or "proof") list at `scope` ("nebula" or "phase")."""
    parsed = parse(command)
    if parsed is None:
        return []
    exempt = allowed(command)
    return [f for rule in APPLIES[(kind, scope)] if rule not in exempt
            for f in RULES[rule](parsed)]


def warnings(file: str, kind: str, commands: list[str], scope: str) -> list[str]:
    """One warning per finding, as `<file>: <kind> <n>: lint <rule>: <what> → <the fix>`."""
    return [f"{file}: {kind} {n}: lint {rule}: {what} → {fix}"
            for n, command in enumerate(commands, 1)
            for rule, what, fix in findings(command, kind, scope)]
