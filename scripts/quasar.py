#!/usr/bin/env python3
"""Quasar scheduler: the mechanical half of the nebula/quasar workflow.

Everything that needs judgment (planning, coding, reviewing) is done by agents.
Everything that must give the same answer every time lives here: where a
nebula is stored, whether its dependency graph is valid, which phases are
ready, running a phase's checks, and moving the nebula branch forward.

Only the Python standard library is used. Run `quasar.py --help` for commands.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import fcntl
import functools
import hashlib
import importlib
import json
import math
import os
import re
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path

STATUSES = ("pending", "running", "spec-defect", "passed")
PR_MODES = ("stacked", "single", "none")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
AUDITS = "audits"  # the folder beside a repository's nebulas that holds its audits
EXPERIMENTS = "experiments"  # the folder beside a repository's nebulas that holds its experiments
RESERVED = (AUDITS, EXPERIMENTS)  # folder names that are never nebulas
EXIT_FAIL = 1      # checks failed / validation failed / generic error
EXIT_BEHIND = 3    # phase branch must be rebased onto the nebula branch
EXIT_REVIEW = 4    # the commit to land needs a new review
EXIT_CAP = 5       # the phase has failed review REVIEW_CAP times
REVIEW_CAP = 5     # failed reviews per phase before the scheduler steps in
COUNTS = ("checks", "failed_reviews", "rebases", "spec_defects")
ROUND_FILE = re.compile(r"^\d{3}\.md$")   # reviews/<phase>/<NNN>.md and defects/<phase>/<NNN>.md
# proofs/<phase>/<CHECK_PROOFS>/<NNN>.md keeps the proof of every successful check, apart from
# the restart archives proofs/<phase>/<NNN>.md, which are named by restart index.
CHECK_PROOFS = "checks"
DEFAULT_TIMEOUT = 600    # seconds allowed for each setup, check or proof command
PROOF_KEEP_LINES = 200   # most output lines a proof command may print
PROOF_PR_LINES = 60      # output lines shown per proof command in a PR body
VIEW_START_SECONDS = 60  # how long `view` waits for its server; slow machines need it
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class QuasarError(Exception):
    pass


def error_text(error):
    """The error's message, then any detail from the failed command, then any notes
    added to it, such as a failed guest removal."""
    detail = getattr(error, "detail", None)
    message = f"{error} (sbx: {detail})" if detail else str(error)
    return "; ".join([message, *getattr(error, "__notes__", [])])


# --------------------------------------------------------------------------
# Frontmatter (a small YAML subset: scalars, inline lists, block lists)
# --------------------------------------------------------------------------

def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        inner = value[1:-1]
        return inner.replace('\\"', '"') if value[0] == '"' else inner.replace("''", "'")
    return value


def _split_inline_list(body: str) -> list[str]:
    items, buf, quote = [], "", None
    for ch in body:
        if quote:
            buf += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf += ch
        elif ch == ",":
            items.append(buf)
            buf = ""
        else:
            buf += ch
    if buf.strip():
        items.append(buf)
    return [_unquote(i) for i in items if i.strip()]


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Return (frontmatter dict, body). Supports `key: value`, `key: [a, b]`
    and `key:` followed by `  - item` lines. Comments start with ` #`."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise QuasarError("frontmatter opened with '---' but never closed")
    data: dict = {}
    key = None
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s+-\s?(.*)$", raw) or re.match(r"^-\s(.*)$", raw)
        if item and key is not None:
            if not isinstance(data.get(key), list):
                data[key] = []
            data[key].append(_unquote(item.group(1)))
            continue
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", raw)
        if not m:
            raise QuasarError(f"cannot parse frontmatter line: {raw!r}")
        key, value = m.group(1), m.group(2).strip()
        if value.startswith("#"):
            value = ""
        elif value and value[0] not in "\"'":
            value = re.sub(r"\s+#.*$", "", value)
        if value.startswith("[") and value.endswith("]"):
            data[key] = _split_inline_list(value[1:-1])
        elif value == "":
            data[key] = []
        else:
            data[key] = _unquote(value)
    return data, "\n".join(lines[end + 1:])


def code_marked(body: str):
    """Yield each line of `body` with whether it is fenced code (fences included)."""
    fence = None
    for line in body.splitlines():
        m = re.match(r"^\s{0,3}(`{3,}(?=[^`]*$)|~{3,})", line)   # ```` `x` ```` is not a fence
        if fence is None and m:
            fence = m.group(1)
        elif fence is None:
            yield line, False
            continue
        elif (m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence)
              and not line[m.end():].strip()):   # a line with an info string never closes
            fence = None
        yield line, True


def section_list(body: str) -> list[tuple[str, str]]:
    """The body's `## ` sections in order, as (heading, text). Text before the first
    heading comes first, under the heading "". Headings in fenced code don't count."""
    out: list[tuple[str, list[str]]] = [("", [])]
    for line, code in code_marked(body):
        m = None if code else re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            out.append((m.group(1).strip(), []))
        else:
            out[-1][1].append(line)
    return [(h, "\n".join(t).strip()) for h, t in out if h or "".join(t).strip()]


def sections(body: str) -> dict[str, str]:
    return {h.lower(): text for h, text in section_list(body) if h}


DELIVERABLE_KINDS = ("New", "Changed", "Moved", "Removed", "You'll notice")


def deliverable_lines(text: str) -> list[tuple[str, str, str]]:
    """Each non-blank line of a `## Deliverables` section, as (verdict, kind, text):
    ("item", kind, text) for a `- Kind: text` item; ("unknown kind" or "no text",
    "", line) for a top-level item that isn't one; ("not an item", "", line) for
    prose and nested bullets. `You’ll notice` (curly apostrophe) counts as `You'll notice`."""
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if not re.match(r"^[-*]\s", line):
            out.append(("not an item", "", line.strip()))
            continue
        m = re.match(r"^[-*]\s+([^:]*):(.*)$", line)
        kind = m.group(1).strip().replace("’", "'") if m else ""
        if kind not in DELIVERABLE_KINDS:
            out.append(("unknown kind", "", line.strip()))
        elif not m.group(2).strip():
            out.append(("no text", "", line.strip()))
        else:
            out.append(("item", kind, m.group(2).strip()))
    return out


def deliverables(body: str) -> list[tuple[str, str]]:
    """The (kind, text) items of a phase body's `## Deliverables` section, in order;
    [] when there is none. Lines that aren't valid items are left out."""
    return [(kind, text) for verdict, kind, text in
            deliverable_lines(sections(body).get("deliverables", "")) if verdict == "item"]


TOP_ITEM = re.compile(r"^(?:[-*+]|\d{1,9}[.)])\s")


def list_items(text: str) -> list[str]:
    """The top-level list items of a section's text, each with its continuation lines.
    Text before the first item is left out."""
    items: list[list[str]] = []
    for line, code in code_marked(text):
        if not code and TOP_ITEM.match(line):
            items.append([line])
        elif items:
            items[-1].append(line)
    return ["\n".join(item).rstrip() for item in items]


DECISION_DATE = re.compile(r"^(?:[-*+]|\d{1,9}[.)])\s+(?:\d{4}-\d{2}-\d{2}[^:\n]{0,40}:\s*)?")
UNQUOTED = str.maketrans("", "", "\"“”‘’'")


def _opening(text: str) -> str:
    return " ".join(text.translate(UNQUOTED).split()).casefold()


def decided_for_you(decisions: str, phase_ids) -> list[tuple[str, set[str]]]:
    """The Decisions entries the person should see as made on their behalf, in file
    order, each as (the entry's markdown, the phase ids it names in backticks). Left
    out: entries about planning ("Applied lesson", "Went against lesson" after the date),
    and an entry that a later one marks superseded by quoting its opening words."""
    entries = list_items(decisions)
    texts = [DECISION_DATE.sub("", entry, count=1) for entry in entries]
    hidden = set()
    for i, text in enumerate(texts):
        if not re.search(r"supersede[sd]", text, re.I):
            continue
        flat = " ".join(text.split())
        quotes = [_opening(q) for q in re.findall(r'"([^"]+)"', flat) + re.findall(r"“([^”]+)”", flat)]
        hidden |= {j for j in range(i) if any(q and _opening(texts[j]).startswith(q) for q in quotes)}
    ids = set(phase_ids)
    return [(entry, set(re.findall(r"`([^`\n]+)`", entry)) & ids)
            for i, (entry, text) in enumerate(zip(entries, texts))
            if i not in hidden and not text.startswith(("Applied lesson", "Went against lesson"))]


def as_list(value) -> list[str]:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


# --------------------------------------------------------------------------
# Git helpers
# --------------------------------------------------------------------------

def run_git(*args: str, cwd: str | Path, env: dict | None = None, **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run(["git", *args], cwd=cwd, env=env, **kwargs), started with
    posix_spawn instead of fork when it can be. Python forks for a child given a
    cwd or found by bare name, and forking a large process costs more than git
    itself, so git gets its folder with -C and its absolute path from the PATH
    subprocess.run would search. posix_spawn also needs close_fds=False: Python
    makes its file descriptors non-inheritable, so git still inherits only those
    made inheritable on purpose. A missing folder, or no git on that PATH, takes
    plain subprocess.run, which raises or fails as it always did."""
    exe = next((path for folder in os.get_exec_path(env)
                if os.path.isfile(path := os.path.join(folder, "git")) and os.access(path, os.X_OK)),
               None)
    if exe is None or not os.path.isdir(cwd):
        return subprocess.run(["git", *args], cwd=cwd, env=env, **kwargs)
    return subprocess.run([exe, "-C", os.fspath(cwd), *args], env=env, close_fds=False, **kwargs)


def git(*args: str, cwd: str | Path, check: bool = True, env: dict | None = None,
        stdin: str | None = None) -> str:
    proc = run_git(*args, cwd=cwd, env=env, input=stdin, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise QuasarError(f"git {' '.join(args)} failed:\n{proc.stderr.strip()}")
    return proc.stdout.strip()


def git_common_dir(worktree: str | Path) -> Path:
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=worktree))


def repo_root(start: str | Path) -> Path:
    """Main working tree of the repository containing `start` (also from a worktree)."""
    common_path = git_common_dir(start)
    if common_path.name == ".git":
        return common_path.parent
    # bare repo or unusual layout: fall back to the toplevel of `start`
    return Path(git("rev-parse", "--show-toplevel", cwd=start))


def branch_ref(branch: str) -> str:
    return f"refs/heads/{branch}"


def branch_names(repo: Path) -> set[str]:
    """Every local branch, from one git process, for a command that asks about
    several before it changes any."""
    return set(git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads/", cwd=repo).splitlines())


def branch_exists(repo: Path, branch: str) -> bool:
    return run_git("show-ref", "--verify", "--quiet", branch_ref(branch), cwd=repo).returncode == 0


def is_ancestor(repo: Path, a: str, b: str) -> bool:
    return run_git("merge-base", "--is-ancestor", a, b, cwd=repo).returncode == 0


# --------------------------------------------------------------------------
# Locations and state
# --------------------------------------------------------------------------

def quasar_home() -> Path:
    return Path(os.environ.get("QUASAR_HOME") or Path.home() / ".quasar").expanduser().resolve()


def repo_key(repo: Path) -> str:
    digest = hashlib.sha1(str(repo.resolve()).encode()).hexdigest()[:8]
    return f"{repo.name}-{digest}"


def nebula_dirs(root: Path) -> list[Path]:
    """The nebula folders under a repository's folder `root`: every folder but the
    audits and experiments folders."""
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and p.name not in RESERVED)


class Nebula:
    def __init__(self, name: str, cwd: str | Path = "."):
        if not NAME_RE.match(name):
            raise QuasarError(f"nebula name {name!r} must be lowercase letters, digits and '-'")
        if name in RESERVED:
            raise QuasarError(f"the name {name!r} is reserved for {name}; choose another nebula name")
        self.name = name
        self.repo = repo_root(cwd)
        self.dir = quasar_home() / repo_key(self.repo) / name
        self.phases_dir = self.dir / "phases"
        self.worktrees_dir = self.dir / "worktrees"
        self.state_path = self.dir / "state.json"
        self.proofs_dir = self.dir / "proofs"
        self.reviews_dir = self.dir / "reviews"
        self.defects_dir = self.dir / "defects"
        self.judgements_dir = self.dir / "judgements"
        self.checkouts_dir = self.dir / "checkouts"
        self.scratch_dir = self.dir / "scratch"
        self.branch = f"quasar/{name}"

    # -- spec ---------------------------------------------------------------
    def load_spec(self) -> tuple[dict, dict[str, dict], list[str], list[str]]:
        """Return (nebula frontmatter, phases by id, errors, warnings)."""
        errors: list[str] = []
        warnings: list[str] = []
        lint = _sibling("check_lint")
        nebula_md = self.dir / "nebula.md"
        meta: dict = {}
        if not nebula_md.exists():
            errors.append(f"missing {nebula_md}")
        else:
            try:
                meta, body = parse_frontmatter(nebula_md.read_text())
                if "goal" not in sections(body):
                    errors.append("nebula.md: missing '## Goal' section")
                if meta.get("pr", "stacked") not in PR_MODES:
                    errors.append(f"nebula.md: 'pr' must be one of {', '.join(PR_MODES)}")
                if not re.fullmatch(r"[1-9][0-9]{0,5}", str(meta.get("timeout", DEFAULT_TIMEOUT))):
                    errors.append("nebula.md: 'timeout' must be a whole number of seconds "
                                  "from 1 to 999999")
                warnings += lint.warnings("nebula.md", "checks", as_list(meta.get("checks")), "nebula")
            except QuasarError as e:
                errors.append(f"nebula.md: {e}")
        phases: dict[str, dict] = {}
        files = self.phase_files()
        if not files:
            errors.append(f"no phase files in {self.phases_dir}")
        for path in files:
            rel = path.name
            try:
                fm, body = parse_frontmatter(path.read_text())
            except QuasarError as e:
                errors.append(f"{rel}: {e}")
                continue
            pid = fm.get("id")
            if not isinstance(pid, str) or not NAME_RE.match(pid):
                errors.append(f"{rel}: 'id' must be lowercase letters, digits and '-'")
                continue
            if pid in phases:
                errors.append(f"{rel}: duplicate id {pid!r} (also in {phases[pid]['file']})")
                continue
            secs = sections(body)
            for required in ("goal", "done when"):
                if required not in secs or not secs[required]:
                    errors.append(f"{rel}: missing or empty '## {required.capitalize()}' section")
            if not as_list(fm.get("proof")):
                errors.append(f"{rel}: 'proof' needs at least one command whose output shows "
                              "the phase working")
            proof_labels = as_list(fm.get("proof_labels"))
            if len(proof_labels) > 64 or len(set(proof_labels)) != len(proof_labels) or any(
                    not re.fullmatch(r"[a-z][a-z0-9-]{0,79}", label) for label in proof_labels):
                errors.append(f"{rel}: 'proof_labels' must have up to 64 unique scenario labels")
            lands = str(fm.get("lands", "true")).lower()
            if lands not in ("true", "false"):
                errors.append(f"{rel}: 'lands' must be true or false")
            for recommended in ("context", "contracts", "out of scope"):
                if recommended not in secs:
                    warnings.append(f"{rel}: no '## {recommended.capitalize()}' section")
            if "deliverables" not in secs:
                warnings.append(f"{rel}: no '## Deliverables' section (what the person gets, "
                                "as '- Kind: text' items)")
            for verdict, _, line in deliverable_lines(secs.get("deliverables", "")):
                if verdict == "unknown kind":
                    errors.append(f"{rel}: '## Deliverables' item {line!r} needs a kind, one of "
                                  + ", ".join(DELIVERABLE_KINDS))
                elif verdict == "no text":
                    errors.append(f"{rel}: '## Deliverables' item {line!r} has no text after the colon")
                elif verdict == "not an item":
                    warnings.append(f"{rel}: '## Deliverables' line {line!r} is not a "
                                    "'- Kind: text' item and is left out")
            for kind in ("checks", "proof"):
                warnings += lint.warnings(rel, kind, as_list(fm.get(kind)), "phase")
            phases[pid] = {
                "id": pid,
                "file": rel,
                "path": str(path),
                "title": fm.get("title", pid),
                "depends_on": as_list(fm.get("depends_on")),
                "checks": as_list(fm.get("checks")),
                "proof": as_list(fm.get("proof")),
                "proof_labels": proof_labels,
                "lands": lands != "false",
                "hash": hashlib.sha256(path.read_bytes()).hexdigest(),
                "body": body,
            }
        for p in phases.values():
            for dep in p["depends_on"]:
                if dep == p["id"]:
                    errors.append(f"{p['file']}: depends on itself")
                elif dep not in phases:
                    errors.append(f"{p['file']}: depends_on unknown phase {dep!r}")
        cycle = find_cycle({k: [d for d in v["depends_on"] if d in phases] for k, v in phases.items()})
        if cycle:
            errors.append("dependency cycle: " + " -> ".join(cycle))
        return meta, phases, errors, warnings

    def phase_files(self) -> list[Path]:
        return sorted(self.phases_dir.glob("*.md")) if self.phases_dir.exists() else []

    def fingerprint(self) -> str:
        """Hash of the whole spec as a person read it: every byte of nebula.md
        (Decisions included) and of each phase file, each taken with its name."""
        h = hashlib.sha256()
        for path in [self.dir / "nebula.md"] + self.phase_files():
            data = path.read_bytes() if path.exists() else b""
            h.update(f"{path.name}\0{hashlib.sha256(data).hexdigest()}\n".encode())
        return h.hexdigest()

    def nebula_hash(self) -> str:
        """Hash of everything in nebula.md that is fixed while a phase runs. The
        Decisions log is left out because the planner appends to it mid-run, and
        `pr` because the PR shape only matters once every phase has passed."""
        meta, body = parse_frontmatter((self.dir / "nebula.md").read_text())
        meta = {k: v for k, v in meta.items() if k != "pr"}
        fixed = {k: v for k, v in sections(body).items() if k != "decisions"}
        return hashlib.sha256(json.dumps([meta, fixed], sort_keys=True).encode()).hexdigest()

    # -- state --------------------------------------------------------------
    @contextlib.contextmanager
    def lock(self):
        """Hold while loading, changing and saving state, so parallel commands can't
        overwrite each other. Never hold it while running checks or proof. It is not
        reentrant."""
        if not self.dir.exists():   # nothing to protect; don't create a mistyped nebula
            yield
            return
        with open(self.dir / ".lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def load_state(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {"nebula": self.name, "repo": str(self.repo), "branch": self.branch,
                "base": None, "base_sha": None, "phases": {}}

    def save_state(self, state: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".state-", suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, self.state_path)

    def synced_state(self, phases: dict[str, dict]) -> dict:
        state = self.load_state()
        for pid in phases:
            state["phases"].setdefault(pid, {"status": "pending"})
        for pid in list(state["phases"]):
            if pid not in phases and state["phases"][pid]["status"] == "pending":
                del state["phases"][pid]
        return state

    def require_valid(self) -> tuple[dict, dict[str, dict], dict]:
        meta, phases, errors, _ = self.load_spec()
        if errors:
            raise QuasarError("nebula is invalid; run `validate` for details:\n  " + "\n  ".join(errors))
        return meta, phases, self.synced_state(phases)

    def phase_branch(self, pid: str) -> str:
        return f"quasar-phases/{self.name}/{pid}"

    def branch_claims(self) -> dict[str, list[tuple[str, str | None]]]:
        """Find recorded integration and phase owners in this repository."""
        claims: dict[str, list[tuple[str, str | None]]] = {}
        for directory in nebula_dirs(self.dir.parent):
            path = directory / "state.json"
            if not path.exists():
                continue
            state = json.loads(path.read_text())
            if state.get("base_sha"):
                claims.setdefault(f"quasar/{directory.name}", []).append((directory.name, None))
            for pid, phase in state["phases"].items():
                if branch := phase.get("branch"):
                    claims.setdefault(branch, []).append((directory.name, pid))
        return claims

    def require_branch_owner(self, claims: dict, branch: str, pid: str | None = None,
                             *, allow_new: bool = False, branches: set[str] | None = None) -> None:
        """Raise unless `branch` is recorded as this nebula's (phase `pid`'s), or,
        with allow_new, it has no owner and is not among `branches`, the
        repository's local branches (from branch_names, required with allow_new)."""
        owners = claims.get(branch, [])
        if owners == [(self.name, pid)]:
            return
        if owners:
            labels = ", ".join(f"{name}/{phase}" if phase else f"{name} (integration)"
                               for name, phase in owners)
            raise QuasarError(f"branch {branch} has conflicting ownership (recorded: {labels}); "
                              "resolve the branch ownership records before retrying")
        if not allow_new or branch in branches:
            raise QuasarError(f"branch {branch} has no recorded owner; "
                              "verify its history and recover the ownership record before retrying")


def find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in graph}
    stack: list[str] = []

    def visit(n: str) -> list[str] | None:
        color[n] = GREY
        stack.append(n)
        for d in graph[n]:
            if color[d] == GREY:
                return stack[stack.index(d):] + [d]
            if color[d] == WHITE:
                found = visit(d)
                if found:
                    return found
        stack.pop()
        color[n] = BLACK
        return None

    for n in sorted(graph):
        if color[n] == WHITE:
            found = visit(n)
            if found:
                return found
    return None


class SpecChanged(QuasarError):
    pass


def approve_nebula(neb: Nebula, seen: str) -> dict:
    """Record that a person approved the nebula as they saw it: `seen` is the
    fingerprint the review page showed, and the spec must still match it. Only the
    review page calls this; no command approves."""
    with neb.lock():
        _, phases, errors, _ = neb.load_spec()
        if errors:
            raise QuasarError("nebula is invalid; run `validate` for details:\n  " + "\n  ".join(errors))
        fingerprint = neb.fingerprint()
        if seen != fingerprint:
            raise SpecChanged("the spec changed since the page loaded; read it again, then approve")
        state = neb.synced_state(phases)
        state["approval"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                             "fingerprint": fingerprint}
        neb.save_state(state)
        return state["approval"]


def approval_status(neb: Nebula, state: dict) -> str:
    """none, current (approved as the spec is now) or changed (edited since)."""
    approval = state.get("approval")
    if not approval:
        return "none"
    return "current" if approval.get("fingerprint") == neb.fingerprint() else "changed"


def ready_phases(phases: dict[str, dict], state: dict) -> list[str]:
    st = state["phases"]
    return [pid for pid in sorted(phases, key=lambda p: phases[p]["file"])
            if st.get(pid, {}).get("status") == "pending"
            and all(st.get(d, {}).get("status") == "passed" for d in phases[pid]["depends_on"])]


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def locked(func):
    """Run a whole command while holding the nebula's state lock."""
    @functools.wraps(func)
    def wrapper(args) -> int:
        with Nebula(args.nebula).lock():
            return func(args)
    return wrapper


def cmd_dir(args) -> int:
    neb = Nebula(args.nebula)
    neb.phases_dir.mkdir(parents=True, exist_ok=True)
    print(neb.dir)
    return 0


def cmd_list(args) -> int:
    for d in nebula_dirs(quasar_home() / repo_key(repo_root("."))):
        state = json.loads((d / "state.json").read_text()) if (d / "state.json").exists() else {"phases": {}}
        counts: dict[str, int] = {}
        for ph in state["phases"].values():
            counts[ph["status"]] = counts.get(ph["status"], 0) + 1
        summary = ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "not started"
        print(f"{d.name}\t{summary}")
    return 0


@locked
def cmd_validate(args) -> int:
    neb = Nebula(args.nebula)
    _, phases, errors, warnings = neb.load_spec()
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"error: {e}")
    if errors:
        return EXIT_FAIL
    neb.save_state(neb.synced_state(phases))
    print(f"ok: {len(phases)} phases, no cycles")
    return 0


@locked
def cmd_ready(args) -> int:
    neb = Nebula(args.nebula)
    _, phases, state = neb.require_valid()
    neb.save_state(state)
    for pid in ready_phases(phases, state):
        print(pid)
    return 0


def phase_handoff(neb: Nebula, phase: dict, ph: dict) -> dict:
    pid = phase["id"]
    return {"phase": pid, "worktree": ph.get("worktree"), "branch": ph["branch"],
            **({"coder_runtime": "sbx"} if ph.get("sbx_guest") else {}),
            "nebula_branch": neb.branch, "spec": phase["path"],
            "nebula_md": str(neb.dir / "nebula.md"), "lands": phase["lands"],
            "proof": str(neb.proofs_dir / f"{pid}.md"), "scratch": str(neb.scratch_dir)}


def rebase_head_name(worktree: Path) -> str | None:
    """Return the original Git ref of an in-progress rebase."""
    names = []
    for directory in ("rebase-merge", "rebase-apply"):
        path = git("rev-parse", "--path-format=absolute", "--git-path", f"{directory}/head-name",
                   cwd=worktree)
        try:
            names.append(Path(path).read_text(encoding="utf-8", errors="replace").strip())
        except FileNotFoundError:
            continue
    return names[0] if len(names) == 1 else None


def cmd_handoff(neb: Nebula, pid: str) -> int:
    _, phases, state, ph = _running_phase(neb, pid)
    if run_runtime(state) == "sbx":
        _sbx().open_runtime(state).validate(ph["sbx_guest"])
        notes = {dep: state["phases"][dep].get("note") for dep in phases[pid]["depends_on"]}
        print(json.dumps({"start": phase_handoff(neb, phases[pid], ph), "dependency_notes": notes,
                          "review": str(neb.reviews_dir / f"{pid}.md")}, indent=2))
        return 0
    if not ph.get("worktree"):
        raise QuasarError(f"phase {pid} lacks a recorded worktree; restore its phase state")
    for branch in (neb.branch, ph["branch"]):
        if not branch_exists(neb.repo, branch):
            raise QuasarError(f"restore missing branch {branch} before recovering the coder")
    wt = Path(ph["worktree"])
    if not _is_repo_worktree(neb.repo, wt):
        raise QuasarError(f"restore the recorded phase worktree at {wt} before recovering the coder")
    head = git("symbolic-ref", "--quiet", "HEAD", cwd=wt, check=False)
    recorded_ref = branch_ref(ph["branch"])
    rebase_in_progress = not head and rebase_head_name(wt) == recorded_ref
    if head != recorded_ref and not rebase_in_progress:
        raise QuasarError(f"restore {wt} to its recorded phase branch {ph['branch']} "
                          "before recovering the coder")
    notes = {dep: state["phases"][dep].get("note") for dep in phases[pid]["depends_on"]}
    print(json.dumps({"start": phase_handoff(neb, phases[pid], ph), "dependency_notes": notes,
                      "review": str(neb.reviews_dir / f"{pid}.md"),
                      "rebase_in_progress": rebase_in_progress}, indent=2))
    return 0


def cmd_status(args) -> int:
    neb = Nebula(args.nebula)
    if args.handoff is not None:
        return cmd_handoff(neb, args.handoff)
    _, phases, errors, _ = neb.load_spec()
    state = neb.synced_state(phases)
    if args.json:
        for ph in state["phases"].values():
            ph.setdefault("start_sha", None)
        print(json.dumps(state, indent=2, sort_keys=True))
        return 0
    ready = set(ready_phases(phases, state)) if not errors else set()
    print(f"nebula {neb.name}  branch {neb.branch}  dir {neb.dir}")
    at = (state.get("approval") or {}).get("at")
    print("approval: " + {"none": "none", "current": f"current ({at})",
                          "changed": f"changed since {at}"}[approval_status(neb, state)])
    for pid in sorted(state["phases"], key=lambda p: phases.get(p, {}).get("file", p)):
        ph = state["phases"][pid]
        status = ph["status"] + (" (ready)" if pid in ready else "")
        deps = ", ".join(phases.get(pid, {}).get("depends_on", [])) or "-"
        line = f"  {pid:<32} {status:<18} deps: {deps}"
        if not phases.get(pid, {}).get("lands", True):
            line += "  does not land"
        if ph.get("commit"):
            line += f"  commit {ph['commit'][:10]}"
        if ph.get("branch"):
            line += f"  branch {ph['branch']}"
        print(line)
        if ph.get("note"):
            print(f"      note: {ph['note']}")
        counts = ph.get("counts", {})
        if any(counts.values()):
            print("      counts: " + ", ".join(f"{k.replace('_', ' ')} {counts.get(k, 0)}"
                                             for k in COUNTS))
    if errors:
        print("spec has errors; run `validate`")
    return 0


def _integration_tip(neb: Nebula, meta: dict, state: dict, base_override: str | None,
                     branches: set[str]) -> str:
    if state.get("base_sha"):
        if neb.branch not in branches:
            raise QuasarError(f"recorded integration branch {neb.branch} is missing; "
                              "restore it from the last known integration commit before retrying")
        return git("rev-parse", "--verify", branch_ref(neb.branch), cwd=neb.repo)
    base = base_override or meta.get("base") or git("rev-parse", "--abbrev-ref", "HEAD", cwd=neb.repo)
    if base == "HEAD":
        raise QuasarError("repository is on a detached HEAD; pass --base or set `base:` in nebula.md")
    base_ref = branch_ref(base) if base in branches else base
    base_sha = git("rev-parse", "--verify", f"{base_ref}^{{commit}}", cwd=neb.repo)
    state["base"] = base
    state["base_sha"] = base_sha
    return base_sha


def _is_repo_worktree(repo: Path, worktree: Path) -> bool:
    return (worktree.is_dir()
            and git("rev-parse", "--show-toplevel", cwd=worktree, check=False) == str(worktree.resolve())
            and git_common_dir(worktree).resolve() == git_common_dir(repo).resolve())


@contextlib.contextmanager
def _start_worktree(neb: Nebula, state: dict, worktree: Path, branch: str, new_refs: dict[str, str]):
    """Create refs together and record ownership if Git attaches the worktree."""
    if new_refs:
        git("update-ref", "-m", "quasar start", "--stdin", "-z", cwd=neb.repo,
            stdin="".join(f"create {ref}\0{sha}\0" for ref, sha in new_refs.items()))
    add_worktree = not worktree.exists()
    try:
        if add_worktree:
            # Worktree add selects the local branch by name. A full ref detaches HEAD.
            git("worktree", "add", str(worktree), branch, cwd=neb.repo)
        yield
    except (OSError, QuasarError) as error:
        if add_worktree and _is_repo_worktree(neb.repo, worktree):
            neb.save_state(state)
            raise QuasarError(f"{error}\nWorktree retained at {worktree}. "
                              "Resolve the checkout error and retry `start`.") from error
        if new_refs:
            git("update-ref", "--stdin", "-z", cwd=neb.repo,
                stdin="".join(f"delete {ref}\0{sha}\0" for ref, sha in new_refs.items()))
        raise


def spec_changed(previous: dict, current: dict) -> bool:
    """Compare known hashes, honoring a reset recorded using the accepted state."""
    return current.get("review_reset") is True or any(
        previous.get(key) is not None and current.get(key) is not None
        and previous[key] != current[key] for key in ("spec_hash", "nebula_hash"))


def review_checkpoint(start: dict) -> int | None:
    """The failed-review count a legacy start event recorded, or None."""
    checkpoint = start.get("review_count")
    return checkpoint if type(checkpoint) is int and checkpoint >= 0 else None


def resets_review_count(previous: dict, start: dict) -> bool:
    """Whether `failed_reviews` resets or overwrites its count at the start event
    `start`, `previous` being the start before it ({} for none)."""
    return spec_changed(previous, start) or review_checkpoint(start) is not None


def failed_reviews(events: list[dict]) -> int:
    """Replay failed reviews across spec changes and a legacy count checkpoint."""
    fails, previous = 0, {}
    for event in events:
        if event.get("event") == "start":
            if spec_changed(previous, event):
                fails = 0
            checkpoint = review_checkpoint(event)
            if checkpoint is not None:
                fails = checkpoint
            previous = event
        elif event.get("event") == "review" and event.get("verdict") == "fail":
            fails += 1
    return fails


@locked
def cmd_start(args) -> int:
    neb = Nebula(args.nebula)
    meta, phases, state = neb.require_valid()
    mode = run_runtime(state, new=True)
    state["coder_runtime"] = mode
    pid = args.phase
    if pid not in phases:
        raise QuasarError(f"unknown phase {pid!r}")
    ph = state["phases"][pid]
    if ph["status"] == "passed":
        raise QuasarError(f"phase {pid} already passed")
    unmet = [d for d in phases[pid]["depends_on"] if state["phases"][d]["status"] != "passed"]
    if unmet:
        raise QuasarError(f"phase {pid} depends on phases that have not passed: {', '.join(unmet)}")
    claims = neb.branch_claims()
    branches = branch_names(neb.repo)
    neb.require_branch_owner(claims, neb.branch, allow_new=not state.get("base_sha"), branches=branches)
    recorded = ph.get("branch")
    branch = recorded or neb.phase_branch(pid)
    neb.require_branch_owner(claims, branch, pid, allow_new=not recorded, branches=branches)
    worktree = Path(ph.get("worktree") or neb.worktrees_dir / pid)
    recreate = bool(recorded and ph.get("cleaned_branch") == recorded)
    if recorded:
        exists = branch in branches
        if recreate and exists:
            raise QuasarError(f"cleaned phase branch {branch} already exists; "
                              "verify its history and remove the conflicting ref before retrying")
        if not recreate and not exists:
            raise QuasarError(f"recorded phase branch {branch} is missing; "
                              "restore it from the last known phase commit before running `start` again")
    else:
        legacy = f"quasar/{neb.name}--{pid}"
        if legacy not in claims and legacy in branches:
            neb.require_branch_owner(claims, legacy, pid)
    if mode == "sbx" and worktree.exists():
        raise QuasarError("isolated phase unexpectedly has a host worktree")
    if worktree.exists():
        if (not recorded or recreate or not _is_repo_worktree(neb.repo, worktree)
                or git("symbolic-ref", "--quiet", "HEAD", cwd=worktree, check=False) != branch_ref(branch)):
            raise QuasarError(f"worktree {worktree} is not on its recorded phase branch {branch}; "
                              "recover the phase worktree before running `start` again")
    initialized = state.get("base_sha")
    tip = _integration_tip(neb, meta, state, args.base, branches)
    new_refs = {}
    if not initialized:
        new_refs[branch_ref(neb.branch)] = tip
    if not recorded or recreate:
        new_refs[branch_ref(branch)] = tip
    restarting = recreate or ph.get("restart_pending")
    retained_state = state
    if restarting:
        retained_phase = {**ph, "status": "pending", "branch": branch, "worktree": str(worktree),
                          "restart_pending": True}
        retained_phase.pop("cleaned_branch", None)
        retained_state = {**state, "phases": {**state["phases"], pid: retained_phase}}
    hashes = {"spec_hash": phases[pid]["hash"], "nebula_hash": neb.nebula_hash()}
    ledger = _ledger()
    # Legacy start events omit the shared hash. Prefer the accepted phase state,
    # using a recorded hash where the corresponding state field is missing.
    accepted = {key: ph[key] for key in hashes if ph.get(key) is not None}
    history = [e for e in ledger.read_ledger(neb.dir) if e.get("phase") == pid] if recorded else []
    previous = next((e for e in reversed(history) if e.get("event") == "start"), {})
    review_reset = spec_changed({**previous, **accepted}, hashes)
    checkpoint = {}
    if previous and not review_reset:
        legacy = "nebula_hash" not in previous
        if "fails_since_start" not in ph and (not legacy or len(accepted) < len(hashes)):
            replayed_count = failed_reviews(history)
            if replayed_count:
                ph["fails_since_start"] = replayed_count
        if legacy:
            # A legacy start could reset the persisted count without recording
            # the shared spec change. Complete accepted state supplies that count.
            checkpoint["review_count"] = ph.get("fails_since_start", 0)
    if restarting or any(ph.get(key) != value for key, value in hashes.items()):
        # Checks and approvals belong to the accepted spec and the current attempt.
        for key in ("checked_sha", "proof_hash", "approved_sha"):
            ph.pop(key, None)
        if restarting or "spec_hash" in ph:
            ph["review_stale"] = True
    if review_reset:
        ph.pop("rejected_shas", None)
        ph.pop("fails_since_start", None)
    if restarting:
        ph.setdefault("archive_proof", ph.get("restart_count", 0))
        ph.pop("cleaned_branch", None)
        ph.pop("restart_pending", None)
        for key in ("commit", "landed", "merge_index"):
            ph.pop(key, None)
        ph["rejected_shas"] = []
        ph["restart_count"] = ph.get("restart_count", 0) + 1
    ph.update({"status": "running", "branch": branch, "worktree": str(worktree), **hashes})
    ph.pop("note", None)
    ph.pop("friction", None)
    ph.pop("defect_report", None)
    neb.scratch_dir.mkdir(mode=0o700, exist_ok=True)
    if mode == "sbx":
        ph.pop("worktree", None)
        if restarting:
            ph.pop("sbx_guest", None)
        _sbx().start_guest(neb, state, ph, tip, new_refs)
        neb.save_state(state)
    else:
        with _start_worktree(neb, retained_state, worktree, branch, new_refs):
            neb.save_state(state)
    restart = {}
    if restart_count := ph.get("restart_count"):
        restart = {"restart_count": restart_count,
                   "restart_after_cleanup": restart_count != previous.get("restart_count")}
    ledger.record(neb.dir, {"event": "start", "phase": pid, **hashes,
                            "review_reset": review_reset, **checkpoint, **restart,
                            **({"coder_runtime": "sbx"} if mode == "sbx" else
                               {"guidance_hash": ledger.guidance_hash(worktree)})})
    print(json.dumps(phase_handoff(neb, phases[pid], ph), indent=2))
    return 0


def _running_phase(neb: Nebula, pid: str) -> tuple[dict, dict[str, dict], dict, dict]:
    meta, phases, state = neb.require_valid()
    if pid not in phases:
        raise QuasarError(f"unknown phase {pid!r}; restore its phase spec if it was removed")
    ph = state["phases"][pid]
    if ph.get("restart_pending"):
        raise QuasarError(f"phase {pid} restart is pending; run `start` again")
    if ph["status"] != "running":
        raise QuasarError(f"phase {pid} is {ph['status']}, not running")
    if ph.get("spec_hash") != phases[pid]["hash"]:
        raise QuasarError(
            f"phase file {phases[pid]['file']} changed after the phase started. Coders may not "
            "edit their spec. If this was a deliberate spec fix, run `start` again to accept it.")
    if ph.get("nebula_hash") != neb.nebula_hash():
        raise QuasarError(
            "nebula.md changed after the phase started (only Decisions may). If this was a "
            "deliberate spec fix, run `start` again to accept it.")
    claims = neb.branch_claims()
    neb.require_branch_owner(claims, neb.branch)
    branch = ph.get("branch")
    if not branch:
        raise QuasarError(f"phase {pid} has no recorded branch; recover its ownership record before retrying")
    neb.require_branch_owner(claims, branch, pid)
    if ph.get("cleaned_branch") == branch:
        raise QuasarError(f"phase {pid} was explicitly cleaned; run `start` again")
    return meta, phases, state, ph


def count(ph: dict, key: str) -> int:
    """Add one to a phase's running count of `key` and return the new value."""
    counts = ph.setdefault("counts", {})
    for k in COUNTS:
        counts.setdefault(k, 0)
    counts[key] += 1
    return counts[key]


@contextlib.contextmanager
def clean_checkout(neb: Nebula, pid: str, sha: str):
    """A temporary worktree holding exactly `sha`: no untracked or ignored files."""
    neb.checkouts_dir.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(dir=neb.checkouts_dir, prefix=f"{pid}-"))
    try:
        git("worktree", "add", "--detach", str(path), sha, cwd=neb.repo)
        yield path
    finally:
        git("worktree", "remove", "--force", str(path), cwd=neb.repo, check=False)
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
            git("worktree", "prune", cwd=neb.repo, check=False)


def command_env() -> dict[str, str]:
    """The environment for commands, with color off so it can't break checks."""
    env = {k: v for k, v in os.environ.items() if k not in ("FORCE_COLOR", "CLICOLOR_FORCE")}
    return {**env, "NO_COLOR": "1", "CLICOLOR": "0", "PYTHON_COLORS": "0", "PY_COLORS": "0",
            "CARGO_TERM_COLOR": "never"}


def run_shell(command: str, cwd: Path, timeout: int, env: dict[str, str]) -> tuple[int | None, str]:
    """Run a command with no input in `env`. Returns (exit code, output); the code is
    None if it timed out. Anything it left running in its process group is killed."""
    # Output goes to a file, not a pipe: a leftover process holding a pipe open
    # would keep us waiting after the command itself had ended.
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(["bash", "-c", command], cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
        # Popen.wait(timeout) polls with sleeps of up to 50ms; a thread blocked
        # in wait() returns the moment the command exits.
        waiter = threading.Thread(target=proc.wait)
        waiter.start()
        try:
            waiter.join(timeout)
            code = None if waiter.is_alive() else proc.returncode
        finally:
            # macOS can raise PermissionError when the group is already gone.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.kill()
            proc.wait()
            waiter.join()
        out.seek(0)
        return code, out.read().decode(errors="replace")


def print_failure(scope: str, command: str, code: int | None, lines: list[str],
                  timeout: int, tail: int) -> None:
    reason = f"timed out after {timeout}s" if code is None else f"exit {code}"
    print(f"FAIL [{scope}] {command} ({reason})")
    for line in lines[-tail:]:
        print(f"    {line}")


def run_command(scope: str, command: str, cwd: Path, timeout: int, tail: int,
                env: dict[str, str]) -> bool:
    code, output = run_shell(command, cwd, timeout, env)
    if code == 0:
        print(f"pass [{scope}] {command}")
        return True
    print_failure(scope, command, code, output.strip().splitlines(), timeout, tail)
    return False


def frozen_phase(neb, phases, state, pid):
    """Validate a passed phase without replacing its reviewed evidence."""
    ph = state["phases"][pid]
    sha = ph.get("commit")
    if (ph["status"] != "passed" or not sha or ph.get("approved_sha") != sha
            or ph.get("spec_hash") != phases[pid]["hash"]):
        raise QuasarError("isolated phase no longer has current frozen review evidence")
    _sbx().validate_evidence(neb, state, ph, sha)
    verified_proof(neb, pid, ph, sha)
    return ph


def cmd_check(args) -> int:
    neb = Nebula(args.nebula)
    with neb.lock():
        state = neb.load_state()
        mode = run_runtime(state)
        frozen = mode == "sbx" and state["phases"].get(args.phase, {}).get("status") == "passed"
        if frozen:
            meta, phases, state = neb.require_valid()
            if args.phase not in phases:
                raise QuasarError("the frozen phase plan is missing")
            started = frozen_phase(neb, phases, state, args.phase)
            head = started["commit"]
            if not started.get("start_sha"):
                print(f"note: phase {args.phase} passed before quasar recorded where it started; "
                      "QUASAR_PHASE_START is unset")
        else:
            meta, phases, state, phase_state = _running_phase(neb, args.phase)
            if mode == "sbx":
                head = phase_state["sbx_candidate"]
            else:
                wt = Path(phase_state["worktree"])
                dirty = git("status", "--porcelain", "--untracked-files=no", cwd=wt)
                if dirty:
                    print("fail: worktree has uncommitted changes to tracked files; commit before checking")
                    print(dirty)
                    return EXIT_FAIL
                head = git("rev-parse", "HEAD", cwd=wt)
            phase_state["start_sha"] = git("merge-base", head, branch_ref(neb.branch), cwd=neb.repo)
            started = dict(phase_state)
            if mode == "sbx":
                for key in ("sbx_verification", "checked_sha", "proof_hash"):
                    phase_state.pop(key, None)
            neb.save_state(state)
    phase = phases[args.phase]
    checks = [("nebula", c) for c in as_list(meta.get("checks"))] + \
             [("phase", c) for c in phase["checks"]]
    timeout = int(meta.get("timeout", DEFAULT_TIMEOUT))
    proof, failed = None, []
    started_at = time.monotonic()
    # The lock is not held here: commands can be slow, and other phases keep moving.
    evidence = None
    if mode == "sbx":
        try:
            proof, failed, evidence = _sbx().verify(
                neb, state, started, head, as_list(meta.get("setup")), checks, phase["proof"], timeout,
                proof_labels=phase["proof_labels"])
        except (QuasarError, OSError) as error:
            print(f"fail: isolated verification boundary: {error_text(error)}")
            failed = [{"scope": "isolation", "command": "(verify candidate)"}]
    else:
        env = {**command_env(), "QUASAR_PHASE_START": started["start_sha"]}
        with clean_checkout(neb, args.phase, head) as checkout:
            for c in as_list(meta.get("setup")):
                if not run_command("setup", c, checkout, timeout, args.tail, env):
                    failed.append({"scope": "setup", "command": c})
                    break
            if not failed:
                # Run every check, even after a failure, so the coder sees them all.
                failed += [{"scope": "check", "command": c} for scope, c in checks
                           if not run_command(scope, c, checkout, timeout, args.tail, env)]
                if not checks:
                    print("no command checks defined")
            if not failed:
                proof, failed = run_proof(phase, checkout, head, timeout, args.tail, env)
    start_check = None
    if not frozen and proof is not None and phase["checks"] and started["start_sha"] != head:
        if mode == "sbx":
            print("note: phase checks were not run at the start commit: "
                  "the sbx runtime returns only exit statuses")
        else:
            start_check = checks_at_start(neb, args.phase, started, as_list(meta.get("setup")),
                                          phase["checks"], timeout, env)
            proof += start_check_section(start_check)
            if start_check["passed"]:
                print(f"note: {len(start_check['passed'])} of {len(phase['checks'])} phase checks "
                      f"already passed at the start commit {start_check['sha'][:10]}; "
                      "the proof lists them")
    if frozen:
        with neb.lock():
            _, phases, current = neb.require_valid()
            if (run_runtime(current) != "sbx" or args.phase not in phases
                    or current["phases"][args.phase] != started):
                raise QuasarError("isolated review evidence changed during verification")
            frozen_phase(neb, phases, current, args.phase)
        if proof is None:
            for failure in failed:
                print(f"fail [{failure['scope']}] {failure['command']}")
            return EXIT_FAIL
        print(proof)
        return 0
    seconds = round(time.monotonic() - started_at, 1)
    with neb.lock():
        # Reload: other phases, or this one, may have changed in the meantime.
        _, _, state, ph = _running_phase(neb, args.phase)
        if any(ph.get(k) != started.get(k) for k in ("spec_hash", "nebula_hash")):
            raise QuasarError("the spec changed while checks were running; run `check` again")
        if ph.get("restart_count") != started.get("restart_count"):
            raise QuasarError("the phase restarted while checks were running; run `check` again")
        if mode == "sbx" and ph.get("sbx_candidate") != head:
            raise QuasarError("isolated candidate changed while checking")
        count(ph, "checks")
        event = {"event": "check", "phase": args.phase, "sha": head, "ok": proof is not None,
                 "failed": failed, "seconds": seconds}
        if start_check is not None:
            ph["start_check"] = start_check
            event["passed_at_start"] = start_check["passed"]
        if proof is None:
            ph.pop("sbx_verification", None)
            ph.pop("checked_sha", None)
            ph.pop("proof_hash", None)
            neb.save_state(state)
            _ledger().record(neb.dir, event)
            return EXIT_FAIL
        neb.proofs_dir.mkdir(parents=True, exist_ok=True)
        proof_path = neb.proofs_dir / f"{args.phase}.md"
        archive = ph.pop("archive_proof", None)
        if archive is not None and proof_path.exists():
            archived_proof = neb.proofs_dir / args.phase / f"{archive:03d}.md"
            if not archived_proof.exists():
                write_atomic(archived_proof, proof_path.read_bytes())
        keep_check_proof(neb.proofs_dir / args.phase / CHECK_PROOFS, proof.encode())
        proof_path.write_bytes(proof.encode())
        ph["checked_sha"] = head
        ph["proof_hash"] = hashlib.sha256(proof.encode()).hexdigest()
        event["proof_hash"] = ph["proof_hash"]
        if evidence is not None:
            evidence["proof"] = ph["proof_hash"]
            ph["sbx_verification"] = evidence
        neb.save_state(state)
        _ledger().record(neb.dir, event)
    print(f"ok: all checks pass and proof captured at {head[:10]}")
    print(f"proof: {neb.proofs_dir / (args.phase + '.md')}")
    return 0


def run_proof(phase: dict, checkout: Path, head: str, timeout: int, tail: int,
              env: dict[str, str]) -> tuple[str | None, list[dict]]:
    """Run the phase's proof commands in a checkout of `head`. Returns the proof
    document, or None if a command failed, printed more than PROOF_KEEP_LINES lines
    or changed the checked-out code, and what failed as {"scope": "proof", "command"}
    entries."""
    parts = [f"# Proof: {phase['title']}", "", f"Commit: `{head}`", ""]
    failed = []
    for command in phase["proof"]:
        code, output = run_shell(command, checkout, timeout, env)
        lines = ANSI_RE.sub("", output).rstrip().splitlines()
        parts += [f"## `{command}`", "", f"exit {code}", "", "````text", *lines, "````", ""]
        too_long = len(lines) > PROOF_KEEP_LINES
        if code == 0 and not too_long:
            print(f"proof [0] {command}")
            continue
        failed.append({"scope": "proof", "command": command})
        if code != 0:
            print_failure("proof", command, code, lines, timeout, tail)
        if too_long:
            print(f"FAIL [proof] {command} printed {len(lines)} lines, more than the "
                  f"{PROOF_KEEP_LINES} a proof keeps per command; filter the output in the "
                  "proof command (for example with grep or tail) so its result is not cut off")
    changed = git("status", "--porcelain", "--untracked-files=no", cwd=checkout)
    if changed:
        failed.append({"scope": "proof", "command": "(changed tracked files)"})
        print("FAIL [proof] setup, check or proof commands changed tracked files; "
              "they must leave the code as committed:")
        print(changed)
    if git("rev-parse", "HEAD", cwd=checkout) != head:
        failed.append({"scope": "proof", "command": "(moved the checkout)"})
        print("FAIL [proof] setup, check or proof commands moved the checkout to another commit")
    return (None if failed else "\n".join(parts)), failed


def checks_at_start(neb: Nebula, pid: str, started: dict, setup: list[str], checks: list[str],
                    timeout: int, env: dict[str, str]) -> dict:
    """Which of the phase's checks pass in a clean checkout of the commit the phase
    started from, after `setup`. Quiet: nothing is printed. Reuses the result cached
    in the phase's state while the start commit and the checks are unchanged."""
    sha = started["start_sha"]
    cached = started.get("start_check")
    if cached and cached["sha"] == sha and cached["checks"] == checks:
        return cached
    passed, error = [], None
    try:
        with clean_checkout(neb, pid, sha) as checkout:
            for command in setup:
                code, _ = run_shell(command, checkout, timeout, env)
                if code != 0:
                    reason = f"timed out after {timeout}s" if code is None else f"exit {code}"
                    error = f"setup command `{command}` failed ({reason})"
                    break
            else:
                passed = [c for c in checks if run_shell(c, checkout, timeout, env)[0] == 0]
    except QuasarError as e:
        error = f"could not check out the start commit ({error_text(e).strip().splitlines()[-1]})"
    return {"sha": sha, "checks": checks, "passed": passed, "error": error}


def start_check_section(result: dict) -> str:
    """The proof's closing section: which phase checks already passed at the start commit."""
    if result["error"]:
        body = [f"Could not run the phase checks there: {result['error']}."]
    elif result["passed"]:
        body = ["These phase checks already passed there, so they don't test this phase's "
                "change (they may still be useful guards):", "",
                *(f"- `{c}`" for c in result["passed"])]
    else:
        body = ["Every phase check failed there, so each one tests this phase's change."]
    return "\n".join(["", "## Phase checks at the start commit", "",
                      f"Start commit: `{result['sha']}`", "", *body, ""])


def verified_proof(neb: Nebula, pid: str, ph: dict, sha: str) -> str:
    """The proof `check` captured at `sha`. Raises if it is missing or was edited."""
    path = neb.proofs_dir / f"{pid}.md"
    data = path.read_bytes() if path.exists() else None
    if (data is None or ph.get("checked_sha") != sha
            or ph.get("proof_hash") != hashlib.sha256(data).hexdigest()):
        raise QuasarError(f"proof for {pid} is missing, was edited, or is for another commit. "
                          "If the phase is still running, run `check` again.")
    return data.decode()


def proof_for_pr(neb: Nebula, pid: str, ph: dict) -> str | None:
    """A passed phase's verified proof, trimmed for a pull request body."""
    if ph.get("status") != "passed":
        return None
    text = verified_proof(neb, pid, ph, ph["commit"])
    out, inside, shown = [], False, 0
    for line in text.splitlines()[2:]:   # drop the '# Proof' title
        if line.startswith("````"):
            if inside and shown > PROOF_PR_LINES:
                out.append(f"... (trimmed; full output in the nebula's proofs/{pid}.md)")
            inside, shown = not inside, 0
            out.append(line)
            continue
        if inside:
            shown += 1
            if shown > PROOF_PR_LINES:
                continue
        out.append(line.replace("## `", "#### `", 1) if line.startswith("## `") else line)
    return "\n".join(out).strip()


def phase_changes(neb: Nebula, sha: str) -> bytes:
    """The phase's changed lines per file, without what a clean rebase alters (blob
    ids, line numbers and the unchanged lines around each change), so a neighbouring
    edit from another phase doesn't count. Only changed lines are compared: the same
    change moved elsewhere in a file compares as equal. File names, added and removed
    files, modes, whitespace and binary content stay exact. `git patch-id` isn't used
    because by default it ignores whitespace, which can change what code does."""
    base = git("merge-base", branch_ref(neb.branch), sha, cwd=neb.repo)
    proc = run_git(
        "diff", "--binary", "--full-index", "--no-renames", "--no-color",
        "--no-ext-diff", "--no-textconv", "--submodule=short", "--ignore-submodules=none",
        "--diff-algorithm=myers", "--unified=0", "--inter-hunk-context=0",
        "--src-prefix=a/", "--dst-prefix=b/", base, sha, cwd=neb.repo, capture_output=True)
    if proc.returncode != 0:
        raise QuasarError("git diff failed:\n" + proc.stderr.decode(errors="replace").strip())
    # Lines of file content start with ' ', '+' or '-', so these match only headers.
    return re.sub(rb"(?m)^@@ .*$", b"@@", re.sub(rb"(?m)^index .*\n", b"", proc.stdout))


def phase_diff(neb: Nebula, sha: str) -> tuple[str, str]:
    """The phase's diff against where it left the nebula branch, for a reader, and
    its changed paths as `git diff --name-status -z` lists them. Renames are a
    delete plus an add."""
    base = git("merge-base", branch_ref(neb.branch), sha, cwd=neb.repo)
    out = []
    for extra in ([], ["--name-status", "-z"]):
        proc = run_git("diff", "--no-renames", "--no-color", "--no-ext-diff", *extra, base, sha,
                       cwd=neb.repo, capture_output=True)
        if proc.returncode != 0:
            raise QuasarError("git diff failed:\n" + proc.stderr.decode(errors="replace").strip())
        out.append(proc.stdout.decode(errors="replace"))
    return out[0], out[1]


def resolve_on_branch(neb: Nebula, ph: dict, ref: str) -> str:
    phase_ref = branch_ref(ph["branch"])
    revision = branch_ref(ref) if ref in (ph["branch"], neb.branch) else ref
    sha = git("rev-parse", "--verify", f"{revision}^{{commit}}", cwd=neb.repo)
    if not is_ancestor(neb.repo, sha, phase_ref):
        raise QuasarError(f"{ref} is not on {ph['branch']}")
    return sha


def append_judgement(neb: Nebula, phase: str, record: dict) -> None:
    """Append one line to judgements/<phase>.jsonl. Hold the nebula lock."""
    neb.judgements_dir.mkdir(parents=True, exist_ok=True)
    with open(neb.judgements_dir / f"{phase}.jsonl", "a") as f:
        f.write(json.dumps(record) + "\n")


def read_report(path: str, what: str) -> str:
    """The text of a report file the run wrote. A symlink as the last path component is
    refused (O_NOFOLLOW, so checking and opening are one step): a link planted at the
    report's path must not become the evidence for a verdict."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise QuasarError(f"refusing the {what} {path}: it is a symlink; write the report "
                              "itself to that path")
        raise QuasarError(f"cannot read the {what} {path}: {e}")
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise QuasarError(f"refusing the {what} {path}: it is not a regular file")
        with open(fd, "rb", closefd=False) as f:
            return f.read().decode()
    except (OSError, UnicodeDecodeError) as e:
        raise QuasarError(f"cannot read the {what} {path}: {e}")
    finally:
        os.close(fd)


def round_files(folder: Path) -> list[Path]:
    """The numbered rounds kept in `folder` (001.md, 002.md, ...), in order."""
    if not folder.is_dir():
        return []
    return sorted(f for f in folder.iterdir() if f.is_file() and ROUND_FILE.match(f.name))


def keep_round(folder: Path, text: str) -> int:
    """Write `text` as the next numbered round in `folder` and return its number."""
    folder.mkdir(parents=True, exist_ok=True)
    round_ = 1 + max((int(f.name[:3]) for f in round_files(folder)), default=0)
    (folder / f"{round_:03d}.md").write_text(text)
    return round_


def write_atomic(path: Path, data: bytes) -> None:
    """Write `data` to `path` atomically: staged beside it, then moved into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(data)
        staged.replace(path)


def keep_check_proof(folder: Path, data: bytes) -> Path:
    """Archive a captured proof as the next numbered file in `folder`, never replacing one.
    The caller holds the nebula lock, so no other check numbers a file at the same time."""
    round_ = 1 + max((int(f.name[:3]) for f in round_files(folder)), default=0)
    path = folder / f"{round_:03d}.md"
    write_atomic(path, data)
    return path


def rejected_commits(neb: Nebula, pid: str, ph: dict) -> set[str]:
    if "rejected_shas" in ph:
        return set(ph["rejected_shas"])
    # Older state keeps a count of failures under the current spec. Read back that
    # many failures to recover their latest verdicts without reviving older reviews.
    failures = ph.get("fails_since_start", 0)
    history = neb.judgements_dir / f"{pid}.jsonl"
    if not failures or not history.exists():
        return set()
    verdicts = {}
    for line in reversed(history.read_text().splitlines()):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not _judgement_readable(record) or record["kind"] != "review":
            continue
        verdicts.setdefault(record["sha"], record["verdict"])
        if record["verdict"] == "fail":
            failures -= 1
            if not failures:
                break
    return {sha for sha, verdict in verdicts.items() if verdict == "fail"}


@locked
def cmd_review(args) -> int:
    report = None if args.report is None else read_report(args.report, "review report")
    neb = Nebula(args.nebula)
    if args.phase == "-" and run_runtime(neb.load_state()) == "sbx":
        _, phases, state = neb.require_valid()
        tip = publication_tip(neb, state, phases)
        if args.sha != tip:
            raise QuasarError("final review SHA differs from the reviewed integration commit")
        if args.verdict == "pass":
            state["sbx_final_review"] = final_review_binding(state, tip)
        else:
            state.pop("sbx_final_review", None)
        neb.save_state(state)
        if report is not None:
            neb.reviews_dir.mkdir(parents=True, exist_ok=True)
            (neb.reviews_dir / "final.md").write_text(report)
        print(f"ok: final review {args.verdict} recorded at {tip}")
        return 0
    _, _, state, ph = _running_phase(neb, args.phase)
    mode = run_runtime(state)
    sha = resolve_on_branch(neb, ph, args.sha)
    rejected = rejected_commits(neb, args.phase, ph)
    if args.verdict == "pass":
        if ph.get("checked_sha") != sha:
            raise QuasarError(f"checks and proof have not passed at {sha[:10]}; run `check` first")
        verified_proof(neb, args.phase, ph, sha)
        if mode == "sbx":
            _sbx().validate_evidence(neb, state, ph, sha)
        ph["approved_sha"] = sha
        rejected.discard(sha)
    else:
        rejected.add(sha)
        if ph.get("approved_sha") == sha:
            ph.pop("approved_sha")
        count(ph, "failed_reviews")
        ph["fails_since_start"] = ph.get("fails_since_start", 0) + 1
    ph["rejected_shas"] = sorted(rejected)
    round_, numbered = None, {}
    if report is not None:
        saved = f"Verdict: {args.verdict} at {sha}\n\n{report}"
        round_ = keep_round(neb.reviews_dir / args.phase, saved)
        (neb.reviews_dir / f"{args.phase}.md").write_text(saved)
        ph["review_stale"] = False
        numbered = {"failed_done_when": failed_done_when(report) if args.verdict == "fail" else []}
    neb.save_state(state)
    append_judgement(neb, args.phase, {"kind": "review", "sha": sha,
                                       "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                       "verdict": args.verdict})
    _ledger().record(neb.dir, {"event": "review", "phase": args.phase, "sha": sha,
                               "verdict": args.verdict, "round": round_, **numbered})
    if args.verdict == "pass":
        print(f"ok: {args.phase} approved at {sha[:10]}")
        return 0
    fails = ph["fails_since_start"]
    if fails >= REVIEW_CAP:
        print(f"cap: {args.phase} has failed review {fails} times under this spec. Decide whether "
              "the spec is at fault before reviewing it again.")
        return EXIT_CAP
    print(f"ok: failed review {fails} of {REVIEW_CAP} recorded for {args.phase}")
    return 0


def _friction(ph: dict) -> dict:
    """The phase's friction for its passing `land` event, when one was given."""
    return {"friction": ph["friction"]} if "friction" in ph else {}


@contextlib.contextmanager
def worktree_index_without_flags(worktree: str):
    """Use a private copy of the index when Git could otherwise hide tracked edits."""
    def run(*args: str, env: dict | None = None, data: bytes | None = None) -> bytes:
        proc = run_git("--no-optional-locks", *args, cwd=worktree, env=env, input=data,
                       capture_output=True)
        if proc.returncode:
            raise QuasarError(f"git {' '.join(args)} failed:\n"
                              + proc.stderr.decode(errors="replace").strip())
        return proc.stdout

    flagged, absent_skipped = {}, {}
    # A sparse-aware listing hides stored skip-worktree flags on present paths.
    entries = run("-c", "core.sparseCheckout=false", "ls-files", "-v", "--stage", "-z")
    for entry in entries.split(b"\0"):
        flag, _, index_entry = entry.partition(b" ")
        _, _, name = index_entry.partition(b"\t")
        if flag.upper() == b"S" and not os.path.lexists(os.path.join(worktree, os.fsdecode(name))):
            absent_skipped[name] = index_entry
        elif flag.upper() == b"S" or flag.islower():
            flagged[name] = index_entry
    if absent_skipped:
        sparse = git("config", "--type=bool", "--get", "core.sparseCheckout",
                     cwd=worktree, check=False) == "true"
        if sparse:
            # Missing paths outside the active sparse selection are expected.
            selected = run("sparse-checkout", "check-rules", "-z",
                           data=b"\0".join(absent_skipped) + b"\0")
            flagged.update((name, absent_skipped[name]) for name in selected.split(b"\0") if name)
        else:
            flagged.update(absent_skipped)
    if not flagged:
        yield None
        return

    with tempfile.TemporaryDirectory(prefix="quasar-land-") as tmp:
        index = git("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=worktree)
        private_index = str(Path(tmp) / "index")
        shutil.copyfile(index, private_index)
        env = {**os.environ, "GIT_INDEX_FILE": private_index}
        config = ("-c", "core.fsmonitor=false", "-c", "core.splitIndex=false",
                  "-c", "core.ignoreStat=false")
        # Rebuild flagged entries from their staged data, clearing cached stat
        # information as well as the flags so Git must compare the file contents.
        run(*config, "update-index", "-z", "--index-info", env=env,
            data=b"\0".join(flagged.values()) + b"\0")
        yield env


def worktree_has_tracked_changes(worktree: str) -> bool:
    with worktree_index_without_flags(worktree) as env:
        return bool(git("--no-optional-locks", "-c", "core.fsmonitor=false", "status",
                        "--porcelain=v1", "--untracked-files=no", "--ignore-submodules=none",
                        cwd=worktree, env=env))


def restart_needs_review(neb: Nebula, pid: str, restart_count: int) -> bool:
    """Recover a review requirement recorded before land cleared approvals."""
    needs_review = False
    for event in reversed(_ledger().read_ledger(neb.dir)):
        if event.get("phase") != pid:
            continue
        kind = event.get("event")
        if kind == "start" and event.get("restart_after_cleanup") is True:
            return event.get("restart_count") == restart_count and needs_review
        if not needs_review:
            if kind == "land" and event.get("outcome") == "needs-review":
                needs_review = True
            elif kind == "review" and event.get("verdict") == "pass":
                return False
    return False


@locked
def cmd_land(args) -> int:
    neb = Nebula(args.nebula)
    _, phases, state, ph = _running_phase(neb, args.phase)
    mode = run_runtime(state)
    lands = phases[args.phase]["lands"]
    integration_ref = branch_ref(neb.branch)
    head = git("rev-parse", branch_ref(ph["branch"]), cwd=neb.repo)
    sha = resolve_on_branch(neb, ph, args.sha)
    if sha != head:
        raise QuasarError(f"{sha[:10]} is not the head of {ph['branch']} ({head[:10]}); "
                          "only the branch head can land")
    worktree = ph.get("worktree")
    if mode == "trusted" and worktree_has_tracked_changes(worktree):
        raise QuasarError(f"worktree has tracked changes: {worktree}. Commit or stash the changes, "
                          "run check and review if the commit changed, then retry land. Clear any "
                          "assume-unchanged or skip-worktree flags on the edited files first.")
    if args.friction is not None:
        ph["friction"] = args.friction
    if lands and not is_ancestor(neb.repo, integration_ref, head):
        count(ph, "rebases")
        neb.save_state(state)
        _ledger().record(neb.dir, {"event": "land", "phase": args.phase, "sha": head, "outcome": "behind"})
        print(f"behind: {ph['branch']} does not contain the latest {neb.branch}.")
        if mode == "sbx":
            print("Resume the isolated coder and resubmit, then run check and review.")
        else:
            print(f"Run `git rebase {integration_ref}` in the phase worktree, "
                  f"run `check` again, then land the new commit.")
        return EXIT_BEHIND
    if ph.get("checked_sha") != head:
        raise QuasarError(f"checks and proof have not passed at {head[:10]}; run `check` first")
    verified_proof(neb, args.phase, ph, head)
    if mode == "sbx":
        _sbx().validate_evidence(neb, state, ph, head)
    approved = ph.get("approved_sha")
    rejected = rejected_commits(neb, args.phase, ph)
    restart_count = ph.get("restart_count", 0)
    if approved in rejected or (
            approved and restart_count and restart_needs_review(neb, args.phase, restart_count)):
        approved = None
    # A clean rebase keeps a valid approval only when the phase's changes are identical.
    if head in rejected or not approved or (
            approved != head and (mode == "sbx" or phase_changes(neb, approved) != phase_changes(neb, head))):
        if restart_count:
            ph.pop("approved_sha", None)
        neb.save_state(state)
        _ledger().record(neb.dir, {"event": "land", "phase": args.phase, "sha": head,
                                   "outcome": "needs-review"})
        if head in rejected:
            reason = f"{head[:10]} has a failed review"
        else:
            reason = f"{head[:10]} has not been approved"
            if approved:
                reason += f" and its changes differ from those approved at {approved[:10]}"
        print(f"review: {reason}. Review it, then `review` and `land` again.")
        return EXIT_REVIEW
    ph["approved_sha"] = head
    if not lands:
        # Throwaway work: the phase passes on its proof, and its commits stay on
        # its own local branch, off the nebula branch and out of every pull request.
        ph.update({"status": "passed", "commit": head, "landed": False})
        if args.note:
            ph["note"] = args.note
        neb.save_state(state)
        _ledger().record(neb.dir, {"event": "land", "phase": args.phase, "sha": head,
                                   "outcome": "passed-no-land", **_friction(ph)})
        print(f"ok: {args.phase} passed without landing. Its work stays on {ph['branch']}; "
              f"{neb.branch} is unchanged")
        if worktree:
            print(f"worktree retained at {worktree}")
        return 0
    # Fast-forward the nebula branch by moving the ref directly. That is only safe
    # while no working tree has the branch checked out.
    checked_out = [l.split(" ", 1)[1] for l in
                   git("worktree", "list", "--porcelain", cwd=neb.repo).splitlines()
                   if l.startswith("branch ")]
    if integration_ref in checked_out:
        raise QuasarError(f"{neb.branch} is checked out in a working tree; switch that tree "
                          "to another branch so the scheduler can advance it")
    git("update-ref", integration_ref, head, git("rev-parse", integration_ref, cwd=neb.repo),
        cwd=neb.repo)
    order = 1 + max((p.get("merge_index", 0) for p in state["phases"].values()), default=0)
    ph.update({"status": "passed", "commit": head, "merge_index": order})
    if args.note:
        ph["note"] = args.note
    neb.save_state(state)
    _ledger().record(neb.dir, {"event": "land", "phase": args.phase, "sha": head, "outcome": "landed",
                               **_friction(ph)})
    # The phase branch stays: it marks where this phase ends on the nebula branch,
    # which is the head of its pull request when PRs are stacked.
    print(f"ok: {neb.branch} -> {head[:10]} ({args.phase} passed, #{order} in the stack)")
    if worktree:
        print(f"worktree retained at {worktree}")
    return 0


@locked
def cmd_set(args) -> int:
    if args.report is not None and args.status != "spec-defect":
        raise QuasarError("--report is only for the spec-defect status")
    report = None if args.report is None else read_report(args.report, "spec-defect report")
    neb = Nebula(args.nebula)
    _, phases, errors, _ = neb.load_spec()
    state = neb.synced_state(phases)
    if args.phase not in state["phases"]:
        raise QuasarError(f"unknown phase {args.phase!r}")
    if args.status == "passed":
        raise QuasarError("use `land` to mark a phase passed")
    ph = state["phases"][args.phase]
    if args.status == "spec-defect" and ph["status"] != "spec-defect":
        count(ph, "spec_defects")
    ph["status"] = args.status
    if args.note is not None:
        ph["note"] = args.note
    event = {"event": "set", "phase": args.phase, "status": args.status, "note": args.note}
    if report is not None:
        try:
            round_ = keep_round(neb.defects_dir / args.phase, report)
        except OSError as e:
            raise QuasarError(f"cannot keep the spec-defect report: {e}")
        event["report"] = ph["defect_report"] = f"defects/{args.phase}/{round_:03d}.md"
    else:
        ph.pop("defect_report", None)
    neb.save_state(state)
    _ledger().record(neb.dir, event)
    print(f"ok: {args.phase} -> {args.status}")
    return 0


AGENT_ROLES = ("coder", "reviewer", "spec-reviewer", "dreamer")


@locked
def cmd_agent(args) -> int:
    neb = Nebula(args.nebula)
    if not (neb.dir / "nebula.md").exists():
        raise QuasarError(f"missing {neb.dir / 'nebula.md'}")
    if args.role not in AGENT_ROLES:
        raise QuasarError(f"unknown role {args.role!r}; use one of {', '.join(AGENT_ROLES)}")
    if args.phase != "-" and args.phase not in neb.load_spec()[1]:
        raise QuasarError(f"unknown phase {args.phase!r}; use a phase id, or - for the whole nebula")
    ledger = _ledger()
    transcript = ledger.find_transcript(args.agent_id)
    ledger.record(neb.dir, {"event": "agent", "phase": args.phase, "role": args.role,
                            "agent_id": args.agent_id,
                            "transcript": str(transcript) if transcript else None})
    print(f"ok: {args.role} {args.agent_id} recorded for {args.phase}")
    print(f"transcript: {transcript}" if transcript else "transcript: not found yet")
    return 0


def stack_entries(neb: Nebula, phases: dict[str, dict], state: dict) -> list[dict]:
    """Passed phases in the order they landed on the nebula branch, each based on
    the one before. Phases that passed without landing are left out. Raises if
    the branches no longer line up."""
    passed = sorted((pid for pid, ph in state["phases"].items()
                     if ph.get("status") == "passed" and pid in phases and ph.get("landed", True)),
                    key=lambda pid: state["phases"][pid].get("merge_index", 0))
    entries, base, prev_commit = [], state.get("base"), state.get("base_sha")
    claims = neb.branch_claims()
    for i, pid in enumerate(passed, 1):
        ph = state["phases"][pid]
        branch = ph.get("branch")
        if not branch:
            raise QuasarError(f"phase {pid} has no recorded branch; recover its ownership record before retrying")
        neb.require_branch_owner(claims, branch, pid)
        # `clean --all` deletes phase branches, but their commits stay on the nebula branch.
        ref = branch_ref(branch) if branch_exists(neb.repo, branch) else ph["commit"]
        tip = git("rev-parse", "--verify", f"{ref}^{{commit}}", cwd=neb.repo)
        if tip != ph.get("commit"):
            raise QuasarError(f"{branch} moved after {pid} passed ({tip[:10]} != "
                              f"{str(ph.get('commit'))[:10]})")
        if prev_commit and not is_ancestor(neb.repo, prev_commit, tip):
            raise QuasarError(f"{branch} does not build on the phase before it")
        entries.append({"index": i, "phase": pid, "title": phases[pid]["title"],
                        "branch": branch, "base": base, "commit": tip, "note": ph.get("note")})
        base, prev_commit = branch, tip
    return entries


def unlanded_phases(phases: dict[str, dict], state: dict, entries: list[dict]) -> dict[str, list[str]]:
    """Phases that passed without landing, grouped by the stack entry whose pull
    request shows their proof: the last-landed phase they depend on, or else the
    top of the stack."""
    index = {e["phase"]: e["index"] for e in entries}
    hosts: dict[str, list[str]] = {}
    for pid in sorted(phases, key=lambda p: phases[p]["file"]):
        ph = state["phases"].get(pid, {})
        if ph.get("status") == "passed" and not ph.get("landed", True) and entries:
            deps = [d for d in phases[pid]["depends_on"] if d in index]
            host = max(deps, key=index.get) if deps else entries[-1]["phase"]
            hosts.setdefault(host, []).append(pid)
    return hosts


def cmd_stack(args) -> int:
    neb = Nebula(args.nebula)
    meta, phases, state = neb.require_valid()
    mode = meta.get("pr", "stacked")
    entries = [] if mode == "none" else stack_entries(neb, phases, state)
    unfinished = [pid for pid, ph in state["phases"].items() if ph["status"] != "passed"]
    not_landed = [pid for pid, ph in state["phases"].items()
                  if ph["status"] == "passed" and not ph.get("landed", True)]
    print(json.dumps({"mode": mode, "base": state.get("base"),
                      "nebula_branch": neb.branch, "unfinished": unfinished,
                      "not_landed": not_landed,
                      "entries": entries}, indent=2))
    return 0


def _phase_pr_body(neb: Nebula, meta: dict, phases: dict[str, dict], state: dict,
                   pid: str) -> None:
    entries = stack_entries(neb, phases, state)
    me = next((e for e in entries if e["phase"] == pid), None)
    if me is None and state["phases"].get(pid, {}).get("status") == "passed":
        raise QuasarError(f"phase {pid} passed without landing, so it has no pull request")
    if me is None:
        raise QuasarError(f"phase {pid} has not passed")
    # Verify every proof before printing anything.
    proof = proof_for_pr(neb, pid, state["phases"][pid])
    also = [(other, proof_for_pr(neb, other, state["phases"][other]))
            for other in unlanded_phases(phases, state, entries).get(pid, [])]
    secs = sections(parse_frontmatter(Path(phases[pid]["path"]).read_text())[1])
    title = meta.get("title", neb.name)
    print(f"Part {me['index']} of {len(entries)} of **{title}**, a stacked series. "
          f"Review and merge from the bottom up.\n")
    for heading in ("goal", "done when", "contracts"):
        if secs.get(heading):
            print(f"### {heading.capitalize()}\n\n{secs[heading]}\n")
    print(f"### Proof\n\n{proof}\n" if proof else "### Proof\n\n(none recorded)\n")
    if me.get("note"):
        print(f"### Handoff\n\n{me['note']}\n")
    if also:
        print("### Also run, not merged\n\nThese phases passed review on their proof. "
              "Their code was throwaway and is in no pull request.\n")
        for other, other_proof in also:
            print(f"<details><summary>{phases[other]['title']} (<code>{other}</code>)</summary>\n\n"
                  f"{other_proof}\n\n</details>\n")
    print("### Stack\n")
    for e in entries:
        label = f"`{e['branch']}`: {e['title']}"
        print(f"{e['index']}. " + (f"**{label} (this PR)**" if e["phase"] == pid else label))
    print(f"\nBase: `{me['base']}`")
    print(f"\nCommit: `{me['commit']}`")


def cmd_summary(args) -> int:
    neb = Nebula(args.nebula)
    meta, phases, errors, _ = neb.load_spec()
    state = neb.synced_state(phases)
    if args.phase:
        if errors:
            raise QuasarError("nebula is invalid; run `validate`")
        _phase_pr_body(neb, meta, phases, state, args.phase)
        return 0
    # Verify every proof before printing anything.
    proofs = {pid: proof_for_pr(neb, pid, state["phases"].get(pid, {})) for pid in phases}
    body = sections(parse_frontmatter((neb.dir / "nebula.md").read_text())[1]) \
        if (neb.dir / "nebula.md").exists() else {}
    print(f"## {meta.get('title', neb.name)}\n")
    if body.get("goal"):
        print(body["goal"] + "\n")
    print("### Phases\n")
    for pid in sorted(phases, key=lambda p: phases[p]["file"]):
        ph = state["phases"].get(pid, {})
        mark = "x" if ph.get("status") == "passed" else " "
        line = f"- [{mark}] **{phases[pid]['title']}** (`{pid}`)"
        if not phases[pid]["lands"]:
            line += " (run for its proof; its code is not in this pull request)"
        if ph.get("note"):
            line += f": {ph['note']}"
        if ph.get("branch"):
            line += f" (branch `{ph['branch']}`"
            if ph.get("commit"):
                line += f" at `{ph['commit'][:10]}`"
            line += ")"
        print(line)
        proof = proofs[pid]
        if proof:
            print(f"\n  <details><summary>Proof</summary>\n\n{proof}\n\n  </details>\n")
    if state.get("base_sha"):
        print(f"\nBase: `{state['base']}` at `{state['base_sha'][:10]}`")
    return 0


# --------------------------------------------------------------------------
# Review document
# --------------------------------------------------------------------------

STATUS_LABELS = {"pending": "Pending", "running": "Running", "spec-defect": "Spec defect",
                 "passed": "Passed"}


def _demote_headings(body: str) -> str:
    """Push every heading one level down, leaving fenced code alone."""
    return "\n".join("#" + line if not code and re.match(r"^#{1,5}\s", line) else line
                     for line, code in code_marked(body)).strip()


def _fenced(lines: list[str], lang: str = "") -> str:
    fence = "```"
    while any(line.lstrip().startswith(fence) for line in lines):
        fence += "`"
    return f"{fence}{lang}\n" + "\n".join(lines) + f"\n{fence}"


def _command_block(label: str, commands: list[str]) -> str:
    return f"**{label}**\n\n{_fenced(commands, 'bash')}\n" if commands else ""


def _code_span(text: str) -> str:
    ticks = "`" * (1 + max((len(run) for run in re.findall(r"`+", text)), default=0))
    return f"{ticks} {text} {ticks}" if "`" in text else f"`{text}`"


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def load_nebula(neb: Nebula) -> dict:
    """Everything `render` and the review page show, read and parsed once: the
    spec (each phase dict also has its `body`, `status` and run state `run`), the
    nebula.md body, phases in file order, state, errors and warnings."""
    nebula_md = neb.dir / "nebula.md"
    if not nebula_md.exists():
        raise QuasarError(f"missing {nebula_md}")
    meta, phases, errors, warnings = neb.load_spec()
    state = neb.synced_state(phases)
    text = nebula_md.read_text()
    try:
        body = parse_frontmatter(text)[1]
    except QuasarError:
        body = text
    order = sorted(phases, key=lambda p: phases[p]["file"])
    for pid in order:
        phases[pid]["run"] = state["phases"].get(pid, {})
        phases[pid]["status"] = phases[pid]["run"].get("status", "pending")
    return {"meta": meta, "body": body, "phases": phases, "order": order, "state": state,
            "errors": errors, "warnings": warnings, "title": meta.get("title", neb.name)}


def _deps(ph: dict) -> str:
    return ", ".join(f"`{d}`" for d in ph["depends_on"]) or "none"


def nebula_document(neb: Nebula) -> tuple[str, str]:
    """The whole nebula as one markdown document for agents and terminals.
    Returns (title, markdown)."""
    nb = load_nebula(neb)
    meta, phases, order, state = nb["meta"], nb["phases"], nb["order"], nb["state"]
    errors, warnings = nb["errors"], nb["warnings"]
    status = {pid: phases[pid]["status"] for pid in order}
    counts = [f"{sum(1 for s in status.values() if s == key)} {STATUS_LABELS[key].lower()}"
              for key in STATUSES if key in status.values()]
    facts = [f"`{neb.name}`", f"{len(order)} phase{'' if len(order) == 1 else 's'}"
             + (f" ({', '.join(counts)})" if counts else "")]
    base = state.get("base") or meta.get("base")
    if base:
        facts.append(f"base `{base}`")
    facts.append(f"pull requests: {meta.get('pr', 'stacked')}")

    title = nb["title"]
    out = [f"# {title}", "", " · ".join(facts), ""]
    if errors or warnings:
        out += ["> **The spec has errors.** Run `validate` after fixing them." if errors else
                "> **`validate` has warnings.**", ">"]
        out += [f"> - {'error' if m in errors else 'warning'}: {m}" for m in errors + warnings]
        out.append("")

    if order:
        out += ["## Phases", "", "| # | Phase | Depends on | Status |", "| --- | --- | --- | --- |"]
        for i, pid in enumerate(order, 1):
            label = STATUS_LABELS[status[pid]] + ("" if phases[pid]["lands"] else ", does not land")
            out.append(f"| {i} | {_cell(phases[pid]['title'])} (`{pid}`) | {_deps(phases[pid])} | {label} |")
        out.append("")

    out += [nb["body"].strip(), ""]
    run = _nebula_commands(meta)
    if run:
        out += ["## Commands", "", run, ""]

    for i, pid in enumerate(order, 1):
        ph, st = phases[pid], phases[pid]["run"]
        line = f"`{pid}` · {STATUS_LABELS[status[pid]]} · depends on {_deps(ph)}"
        if not ph["lands"]:
            line += " · does not land (throwaway work, kept out of the pull requests)"
        if st.get("commit"):
            line += f" · commit `{st['commit'][:10]}`"
        out += ["---", "", f"## Phase {i}: {ph['title']}", "", line, ""]
        out += [_demote_headings(ph["body"]), ""]
        for block in (_command_block("Checks", ph["checks"]), _command_block("Proof", ph["proof"])):
            if block:
                out += [block]
        if st.get("note"):
            out += [f"**{'Handoff' if status[pid] == 'passed' else 'Note'}:** {st['note']}", ""]
    return title, "\n".join(out).rstrip() + "\n"


def _nebula_commands(meta: dict) -> str:
    """The nebula's setup, checks and timeout as markdown, or "" if it has none."""
    run = "".join(block + "\n" for block in (
        _command_block("Setup, run in each clean checkout", as_list(meta.get("setup"))),
        _command_block("Checks, run after every phase", as_list(meta.get("checks")))) if block)
    if meta.get("timeout"):
        run += f"Each command may take up to {meta['timeout']} seconds.\n"
    return run.strip()


# --------------------------------------------------------------------------
# Review page: the human layer first, agent detail collapsed
# --------------------------------------------------------------------------

HUMAN_NEBULA = ("goal", "constraints", "out of scope")
HUMAN_PHASE = ("goal", "deliverables", "done when")
# The headings whose sections were the human layer when ids were first given out. Their
# ids are still reserved first, so that a nebula's existing comments stay anchored.
FIRST_NEBULA = ("goal", "constraints", "out of scope", "decisions")
FIRST_PHASE = ("goal", "done when", "out of scope")
MARKS = {"pass": "✓", "fail": "✗"}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _review_parts(text: str) -> list:
    """Markdown parts for a stored review: its verdict, the reviewer's criteria and
    Proof line with pass/fail marks, and the rest of the report collapsed."""
    first, _, report = text.partition("\n")
    m = re.match(r"Verdict: (pass|fail) at (\S+)", first)
    if not m:
        return ["### Review", text]
    parts = ["### Review", f"{MARKS[m.group(1)]} **{'Passed' if m.group(1) == 'pass' else 'Failed'}** "
                           f"at `{m.group(2)[:10]}`"]
    criteria, proof, rest, listing = [], "", [], False
    for line in report.splitlines():
        item = re.match(r"^\s*-\s*\[(PASS|FAIL)\]\s*(.*)$", line, re.I)
        proof_line = re.match(r"^Proof:\s*(PASS|FAIL)\b[:\s]*(.*)$", line, re.I)
        if re.match(r"^VERDICT:", line, re.I):
            continue
        if line.strip() == "Criteria:":
            listing = True
        elif listing and item:
            criteria.append(f"- {MARKS[item.group(1).lower()]} **{item.group(1).capitalize()}:** "
                            f"{item.group(2)}")
        elif listing and criteria and line[:1].isspace() and line.strip():
            criteria[-1] += " " + line.strip()
        elif proof_line and not proof:
            proof = f"**Proof:** {MARKS[proof_line.group(1).lower()]} {proof_line.group(2)}"
            listing = False
        else:
            listing = listing and not line.strip()
            rest.append(line)
    parts += ["\n".join(criteria), proof]
    if "".join(rest).strip():
        parts.append({"summary": "Rest of the report", "body": "\n".join(rest).strip()})
    return [p for p in parts if p]


REPORT_HEADER = re.compile(r"^(criteria|proof|blocking issues|suggestions):\s*(.*)$", re.I)
PROOF_FAIL = re.compile(r"^proof:\s*fail(?:[:\- ]|$)\s*[:-]?\s*(.*)$", re.I)


EMPTY_ITEM = re.compile(r"none[.,;:!]*(?:$|\s*\(|\s+catch:)", re.I)


def _empty_item(text: str) -> bool:
    """True for a "none" item: `none`, `None.`, `none (nothing blocks)`, `none Catch: ...`.
    An item that only starts with the word, such as `none of the tests run`, is not empty."""
    return EMPTY_ITEM.match(text.strip()) is not None


def review_findings(report: str) -> dict:
    """The failed criteria, the failed Proof line's text (or None) and the blocking
    issues of a reviewer's report. Tolerant: bold, blank lines and a preamble are
    fine, and a report with no recognisable structure just has no findings."""
    criteria: list[str] = []
    blocking: list[str] = []
    proof: list[str] | None = None
    section, current = None, None   # current: the list the last line was appended to
    column = None                   # the column of the current section's list items
    for raw in report.splitlines():
        line = raw.replace("**", "")
        stripped = line.strip()
        header = REPORT_HEADER.match(stripped)
        if header:
            section, current, column = header.group(1).lower(), None, None
            if section == "proof":
                fail = PROOF_FAIL.match(stripped)
                if fail and proof is None:
                    proof = [fail.group(1).strip()]
                    current = proof
            elif section == "blocking issues" and header.group(2).strip():
                blocking.append(header.group(2).strip())
            continue
        if not stripped:
            continue
        indent = len(line) - len(line.lstrip())
        if section in ("criteria", "blocking issues") and (stripped == "-" or stripped.startswith("- ")) \
                and (current is None or column is None or indent <= column):
            target = criteria if section == "criteria" else blocking
            target.append(stripped[1:].strip())
            current = target
            if column is None or indent < column:
                column = indent
        elif current is not None and indent > (column or 0):
            current[-1] += " " + stripped
        else:
            current = None
    return {
        "failed_criteria": [c for c in criteria if re.match(r"^\[FAIL\]", c, re.I) and not _empty_item(c)],
        "proof_failure": proof[0].strip() if proof is not None else None,
        "blocking": [b for b in blocking if b and not _empty_item(b)],
    }


FAILED_ITEM = re.compile(r"^\[FAIL\]\s*D(\d+)\b", re.I)


def failed_done_when(report: str) -> list[int]:
    """The sorted distinct numbers n of a phase review's `[FAIL] D<n>` Criteria lines."""
    return sorted({int(m.group(1)) for c in review_findings(report)["failed_criteria"]
                   if (m := FAILED_ITEM.match(c))})


def review_round(neb_name: str, phase: str, path: Path, round_: int | None = None) -> dict:
    """One recorded review round (reviews/<phase>/<NNN>.md, numbered by its name, or
    another file written by `review` given its round number) with its findings."""
    first, _, report = path.read_text(errors="replace").partition("\n")
    m = re.match(r"Verdict: (pass|fail) at (\S+)", first)
    if not m:   # not written by `review`; read the reviewer's own verdict line if any
        report = path.read_text(errors="replace")
        body = re.search(r"^\W*VERDICT:\W*(PASS|FAIL)", report, re.I | re.M)
        verdict, sha = (body.group(1).lower() if body else "fail"), ""
    else:
        verdict, sha = m.group(1), m.group(2)
    number = int(path.name[:3]) if round_ is None else round_
    return {"nebula": neb_name, "phase": phase, "round": number, "sha": sha,
            "verdict": verdict, **review_findings(report)}


def cmd_findings(args) -> int:
    root = quasar_home() / repo_key(repo_root("."))
    known = [p.name for p in nebula_dirs(root)]
    unknown = [n for n in args.nebulas if n not in known]
    if unknown:
        raise QuasarError(f"no nebula named {', '.join(unknown)} for this repository "
                          "(see `quasar.py list`)")
    rounds: list[dict] = []
    for name in sorted(set(args.nebulas)) if args.nebulas else known:
        reviews = root / name / "reviews"
        if not reviews.is_dir():
            continue
        for phase_dir in sorted(p for p in reviews.iterdir() if p.is_dir()):
            rounds += [review_round(name, phase_dir.name, f) for f in round_files(phase_dir)]
    firsts: dict[tuple, dict] = {}
    for r in rounds:
        firsts.setdefault((r["nebula"], r["phase"]), r)
    totals = {"phases_reviewed": len(firsts), "rounds_total": len(rounds),
              "rounds_failed": sum(r["verdict"] == "fail" for r in rounds),
              "first_review_passed": sum(r["verdict"] == "pass" for r in firsts.values())}
    if args.json:
        print(json.dumps({"rounds": rounds, **totals}, indent=2))
        return 0
    for r in rounds:
        if r["verdict"] != "fail":
            continue
        print(f"{r['nebula']} {r['phase']} round {r['round']} at {r['sha'][:10]}")
        for c in r["failed_criteria"]:
            print(f"  {c}")
        if r["proof_failure"] is not None:
            print(f"  proof: {r['proof_failure']}")
        for b in r["blocking"]:
            print(f"  blocking: {b}")
    print(f"{totals['phases_reviewed']} phases reviewed, {totals['rounds_total']} rounds, "
          f"{totals['rounds_failed']} failed; first review passed for "
          f"{totals['first_review_passed']} of {totals['phases_reviewed']} phases")
    return 0


PROOF_COMMAND = re.compile(r"(?ms)^## `([^\n]*)`\n\nexit (\S+)\n\n(`{4,})text\n(.*?)\n?\3$")


def _proof_parts(text: str) -> list:
    """Markdown parts for captured proof: each command's exit code, its output collapsed."""
    commit = re.search(r"^Commit: `?([0-9a-f]+)", text, re.M)
    parts: list = ["### Proof"] + ([f"Captured at `{commit.group(1)[:10]}`."] if commit else [])
    for command, code, _, output in PROOF_COMMAND.findall(text):
        parts.append({"summary": f"{MARKS['pass' if code == '0' else 'fail']} exit {code}: "
                                 f"{_code_span(command)}",
                      "body": _fenced(output.splitlines(), "text")})
    return parts


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _judgement_readable(record) -> bool:
    """Whether a judgements/<phase>.jsonl record has every key the page and
    judge.pair_reviews read, with the types they use. A line cut short by a judge
    killed mid-write, or any other bad line, fails and is skipped."""
    if not isinstance(record, dict) or not isinstance(record.get("sha"), str):
        return False
    if record.get("kind") == "review":
        return isinstance(record.get("verdict"), str)
    if record.get("kind") != "judge" or "error" not in record:
        return False
    if record.get("profile") in _judge().TYPED_PROFILES:
        return _judge().readable_record(record)
    if record["error"] is not None:
        return True
    verdict, answers = record.get("verdict"), record.get("answers")
    return (isinstance(record.get("decision"), str) and isinstance(record.get("model"), str)
            and isinstance(verdict, dict) and _is_number(verdict.get("accept"))
            and isinstance(answers, dict) and all(_is_number(p) for p in answers.values()))


def _judge_parts(text: str) -> list | None:
    """Parts for a phase's judgements/<phase>.jsonl: the latest shadow judgement,
    compared with the review it was paired with; None when nothing was judged yet."""
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if _judgement_readable(record):
            records.append(record)
    latest = next((r for r in reversed(records) if r.get("kind") == "judge"), None)
    if latest is None:
        return None
    judge = _judge()
    if latest["error"] is not None and latest.get("profile") not in judge.TYPED_PROFILES:
        return ["### Fast judge (shadow)", {"summary": f"judge unavailable: {latest['error']}",
                                            "body": "The model gave no answers for this commit."}]
    review = next((r for r, j in judge.pair_reviews(records) if j is latest), None)
    if latest.get("profile") in judge.TYPED_PROFILES:
        lines = judge.result_lines(latest, "")
        comparison = f"reviewer {review['verdict']}" if review else "not reviewed yet"
        summary = lines[0].removeprefix("judge: ").strip()
        return ["### Fast judge (shadow)", {
            "summary": f"{summary} · {_code_span(latest['model'])} · {comparison}",
            "body": "\n".join(line.strip() for line in lines[1:])}]

    decision = latest["decision"]
    if review is None:
        comparison = "not reviewed yet"
    elif decision == "unsure":
        comparison = "unsure, no comparison"
    elif decision == review["verdict"]:
        comparison = f"agrees with the reviewer ({review['verdict']})"
    else:
        comparison = f"disagrees: reviewer {review['verdict']}"
    low = [f"- `{qid}` p(yes)={p:.2f}" for qid, p in latest["answers"].items() if p < judge.LOW_YES]
    return ["### Fast judge (shadow)", {
        "summary": f"{decision} · p(accept)={latest['verdict']['accept']:.2f} · "
                   f"{_code_span(latest['model'])} · {comparison}",
        "body": "\n".join(low) or 'No question was answered "no".'}]


EFFORT_MIN_PHASES = 5   # past phases of a size before the page shows an estimate for it
_effort_cache: dict = {}


def done_when_count(body: str) -> int:
    return len(list_items(sections(body).get("done when", "")))


def size_group(items: int) -> str:
    """The size a phase is estimated by: its number of Done-when items, in three groups."""
    return "1-3" if items <= 3 else "4-6" if items <= 6 else "7+"


def _phase_sizes(folder: Path) -> dict[str, int]:
    """The Done-when item count of each readable phase file in a nebula folder, by id."""
    sizes: dict[str, int] = {}
    for path in sorted((folder / "phases").glob("*.md")):
        try:
            meta, body = parse_frontmatter(path.read_text())
        except (OSError, UnicodeDecodeError, QuasarError):
            continue
        if isinstance(meta.get("id"), str):
            sizes.setdefault(meta["id"], done_when_count(body))
    return sizes


def _landed_runs(folder: Path) -> dict[str, tuple[float, int]]:
    """For each phase the nebula in `folder` landed, by id: the seconds from its first
    start to its landing, and how many reviews it had by then."""
    ledger = _ledger()
    started: dict = {}
    reviews: dict[str, int] = {}
    landed: dict[str, tuple[float, int]] = {}
    for event in ledger.read_ledger(folder):
        pid, kind = event.get("phase"), event.get("event")
        if not isinstance(pid, str) or pid in landed:
            continue
        if kind == "start":
            started.setdefault(pid, ledger.parse_time(event.get("ts")))
        elif kind == "review":
            reviews[pid] = reviews.get(pid, 0) + 1
        elif kind == "land" and event.get("outcome") == "landed":
            end = ledger.parse_time(event.get("ts"))
            if started.get(pid) and end:
                landed[pid] = ((end - started[pid]).total_seconds(), reviews.get(pid, 0))
    return landed


def past_runs(neb: Nebula) -> dict[str, list[tuple[float, int]]]:
    """The phases this repository's other nebulas landed, as (seconds, reviews), by
    size group. Kept until one of their ledgers changes, since the page asks every
    few seconds."""
    root = quasar_home() / repo_key(neb.repo)
    ledger_file = _ledger().LEDGER_FILE
    stamps = []
    for folder in nebula_dirs(root):
        if folder.name != neb.name:
            with contextlib.suppress(OSError):
                stamps.append((folder, (folder / ledger_file).stat().st_mtime_ns))
    key = tuple((folder.name, stamp) for folder, stamp in stamps)
    cached = _effort_cache.get((root, neb.name))
    if cached and cached[0] == key:
        return cached[1]
    groups: dict[str, list[tuple[float, int]]] = {}
    for folder, _ in stamps:
        landed = _landed_runs(folder)
        sizes = _phase_sizes(folder) if landed else {}
        for pid, run in landed.items():
            if pid in sizes:
                groups.setdefault(size_group(sizes[pid]), []).append(run)
    _effort_cache[(root, neb.name)] = (key, groups)
    return groups


def phase_effort(groups: dict[str, list[tuple[float, int]]], body: str) -> tuple[float, float, int] | None:
    """(median seconds, median reviews, past phases) for a phase of this body's size,
    or None when fewer than EFFORT_MIN_PHASES past phases had that size."""
    runs = groups.get(size_group(done_when_count(body)), [])
    if len(runs) < EFFORT_MIN_PHASES:
        return None
    return (statistics.median(s for s, _ in runs), statistics.median(r for _, r in runs), len(runs))


def effort_text(seconds: float, reviews: float, past: int | None = None) -> str:
    """"about 40 min and 2 review rounds, going by 23 past phases here": the time to
    10 minutes below an hour and to the half hour above, reviews to a whole number."""
    minutes = seconds / 60
    rounded = max(10, math.floor(minutes / 10 + .5) * 10) if minutes < 60 else math.floor(minutes / 30 + .5) * 30
    hours, mins = divmod(int(rounded), 60)
    time_ = " ".join(filter(None, [hours and f"{hours} h", mins and f"{mins} min"]))
    by = f"{past} past phases" if past else "past phases"
    return f"about {time_} and {_plural(math.floor(reviews + .5), 'review round')}, going by {by} here"


def _open_comments_advice(comments: list[dict]) -> str:
    """What the person can do about their open comments, by where each one stands:
    not sent yet, sent and waiting for the agent, or answered by it."""
    replied = [c for c in comments if c["thread"][-1]["author"] == "agent"]
    unsent = [c for c in comments if c not in replied and c.get("sent", 0) < len(c["thread"])]
    waiting = len(comments) - len(replied) - len(unsent)
    them = lambda n: "it" if n == 1 else "them"
    advice = [(len(unsent), "not sent yet", f"send {them(len(unsent))} to your agent with the Send button "
                                            "above the comments, or ask it in chat"),
              (waiting, "sent", "your agent answers when it next listens, or ask it in chat"),
              (len(replied), "answered", f"read the agent's reply, then answer or resolve {them(len(replied))}")]
    advice = [a for a in advice if a[0]]
    if len(advice) == 1:
        return advice[0][2][0].upper() + advice[0][2][1:] + "."
    return "; ".join(f"{n} {state}: {what}" for n, state, what in advice) + "."


def _deliverable_items(items) -> dict:
    """A {"deliverables"} part: (kind, text) items, or (kind, text, phase number)."""
    return {"deliverables": [{"kind": item[0], "text": item[1], "phase": item[2] if len(item) > 2 else None}
                             for item in items]}


def nebula_page(neb: Nebula, open_comments=()) -> dict:
    """The review page as a flat list of sections in page order. Each has a stable
    `id`, a `kind` (human: shown open; agent: collapsed), the `parent` phase
    section's id or None, the comment `path` ("Phase 2: Title › Done when"), a
    short `label` and `parts`: markdown strings, {"summary", "body"} parts shown
    collapsed, {"chips": [{status, label, text}]}, {"live": markdown} or
    {"deliverables": [{kind, text, phase}]}. `open_comments` are the open comment
    threads. `fingerprint` is the spec's, taken before it is read, so an edit made
    while the page is built can't be approved unseen. `needs_you` holds a short reason
    for each item in the Needs you section, and is empty when nothing needs the person."""
    fingerprint = neb.fingerprint()
    nb = load_nebula(neb)
    meta, phases, order, state = nb["meta"], nb["phases"], nb["order"], nb["state"]
    approval = {"status": approval_status(neb, state), "at": (state.get("approval") or {}).get("at")}
    out: list[dict] = []   # in the order ids are reserved; sorted by `at` into page order at the end
    cards = {f"phase-{pid}" for pid in order}   # view.html finds each card by this exact id

    def add(sid: str, kind: str, path: str, parts: list, parent: str | None = None,
            label: str = "", card: bool = False, at: tuple = ()) -> dict:
        taken = {s["id"] for s in out} | (set() if card else cards)
        unique, n = sid, 2
        while unique in taken:
            unique, n = f"{sid}-{n}", n + 1
        out.append({"id": unique, "kind": kind, "parent": parent, "path": path,
                    "label": label or path.split(" › ")[-1].lower(),
                    "parts": [p for p in parts if p], "at": at})
        return out[-1]

    def slug(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "section"

    def chip(pid: str, text: str) -> dict:
        status = phases[pid]["status"]
        return {"status": status, "label": STATUS_LABELS[status], "text": text}

    names = {pid: f"Phase {i}: {phases[pid]['title']}" for i, pid in enumerate(order, 1)}
    nebula_secs = section_list(nb["body"])
    request = next((text for heading, text in nebula_secs if heading.lower() == "request"), "")
    facts = f"`{neb.name}` · pull requests: {meta.get('pr', 'stacked')}"
    add("overview", "human", "Overview", [
        f"# {nb['title']}\n\n{facts}",
        next((text for heading, text in nebula_secs if not heading), "")], at=(0,))

    # Questions the planner asked, until the person answers them, come first.
    asks = [c for c in open_comments if c["thread"][0]["author"] == "agent"
            and c["thread"][-1]["author"] == "agent"]
    others = len(open_comments) - len(asks)
    needs, reasons = [], []
    if asks:
        reasons.append(_plural(len(asks), "question") + " from the planner")
    if approval["status"] == "none":
        reasons.append("approve the nebula")
        needs.append("- **Approve the nebula.** Nobody has approved it yet; read it, then use "
                     "the Approve nebula button.")
    elif approval["status"] == "changed":
        reasons.append("approve it again")
        needs.append(f"- **Approve it again.** The spec changed since you approved it at "
                     f"{approval['at']}.")
    if nb["errors"]:
        reasons.append("fix validate errors")
        needs.append("- **`validate` found errors** to fix before it can run:\n"
                     + "\n".join(f"  - {e}" for e in nb["errors"]))
    if others:
        reasons.append(_plural(others, "open comment"))
        needs.append(f"- **{_plural(others, 'open comment')}.** " + _open_comments_advice(
            [c for c in open_comments if c not in asks]))
    for pid in order:
        if phases[pid]["status"] == "spec-defect":
            reasons.append(f"{names[pid]} is a spec defect")
            report_file = phases[pid]["run"].get("defect_report")
            report = None
            if report_file:
                try:
                    report = (neb.dir / report_file).read_text(errors="replace").strip()
                except OSError:
                    report = None
            if report:
                needs.append(f"- **{names[pid]} is a spec defect.** The coder reported:\n\n"
                             + textwrap.indent(report, "  "))
            else:
                needs.append(f"- **{names[pid]} is a spec defect.** "
                             + (phases[pid]["run"].get("note") or "No note was left."))
    asked = asks and {"live": "\n".join(
        f"- **The planner asks on {c['section'] or 'the nebula'}:** "
        f"{(c['thread'][0]['body'].strip().splitlines() or [''])[0]} [Answer it](#comment={c['id']})"
        for c in asks)}
    add("needs-you", "human", "Needs you",
        ["## Needs you", asked, "\n".join(needs) or (not asks and (
            "Nothing needs you: every phase passed." if order and all(phases[p]["status"] == "passed" for p in order)
            else "Nothing needs you right now."))], at=(1,))
    out[-1]["live"] = True

    decided = decided_for_you(next((text for heading, text in nebula_secs if heading.lower() == "decisions"), ""),
                              order)
    places = {"goal": 0, "constraints": 1, "out of scope": 4}   # delivers 2 and decided 3 go between
    titled = [s for s in nebula_secs if s[0] and s[0].lower() != "request"]
    for i, (heading, text) in enumerate(titled):
        if heading.lower() in FIRST_NEBULA:
            human = heading.lower() in HUMAN_NEBULA
            add(slug(heading), "human" if human else "agent", heading, [f"## {heading}", text],
                at=(2, places[heading.lower()]) if human else (3, 4))
    if request:
        add("request", "agent", "Request", ["## Request", request], at=(3, 0))
    for heading, text in titled:
        if heading.lower() not in FIRST_NEBULA:
            add(slug(heading), "agent", heading, [f"## {heading}", text], at=(3, 1))
    commands = _nebula_commands(meta)
    if commands:
        label = ", ".join(filter(None, [
            as_list(meta.get("setup")) and _plural(len(as_list(meta.get("setup"))), "setup command"),
            as_list(meta.get("checks")) and _plural(len(as_list(meta.get("checks"))), "check"),
            meta.get("timeout") and "timeout"]))
        add("commands", "agent", "Commands", ["## Commands", commands], label=label, at=(3, 2))
    if nb["warnings"]:
        add("warnings", "agent", "Validation warnings",
            ["## Validation warnings", "\n".join(f"- {w}" for w in nb["warnings"])],
            label=_plural(len(nb["warnings"]), "validation warning"), at=(3, 3))

    groups = past_runs(neb)
    efforts = {pid: phase_effort(groups, phases[pid]["body"]) for pid in order}
    delivered = [(kind, text, n) for n, pid in enumerate(order, 1) for kind, text in deliverables(phases[pid]["body"])]
    if delivered:
        total = order and all(efforts.values()) and {"live": "In all: " + effort_text(
            sum(e[0] for e in efforts.values()), sum(e[1] for e in efforts.values()))}
        add("delivers", "human", "What this nebula delivers", [
            "## What this nebula delivers", total,
            _deliverable_items(sorted(delivered, key=lambda item: item[0] == "You'll notice"))], at=(2, 2))
    general = [entry for entry, named in decided if not named]
    if general:
        add("decided", "human", "Decided for you", ["## Decided for you", "\n".join(general)], at=(2, 3))

    for n, pid in enumerate(order, 1):
        ph, run, card = phases[pid], phases[pid]["run"], f"phase-{pid}"
        secs = section_list(ph["body"])
        items = deliverables(ph["body"])
        facts = [f"`{pid}`", f"depends on {_deps(ph)}"]
        if items:
            facts.append(_plural(len(items), "deliverable"))
        if efforts[pid]:
            facts.append(effort_text(*efforts[pid]))
        if not ph["lands"]:
            facts.append("does not land (throwaway work, kept out of the pull requests)")
        if run.get("commit"):
            facts.append(f"commit `{run['commit'][:10]}`")
        counts = run.get("counts") or {}
        kind = {"passed": "Handoff", "spec-defect": "Spec defect"}.get(ph["status"], "Note")
        note = run.get("note") and {"live": f"**{kind}:** {run['note']}"}
        add(card, "human", names[pid], card=True, at=(4 + n, 0), parts=[
            f"## {names[pid]}", {"chips": [chip(pid, " · ".join(facts))]},
            next((_demote_headings(text) for heading, text in secs if not heading), ""), note,
            any(counts.values()) and {"live": ("Took: " if ph["status"] == "passed" else "So far: ") + ", ".join(
                _plural(counts[k], k.replace("_", " ").rstrip("s")) for k in COUNTS if counts.get(k))}])

        def heading_section(i: int, heading: str, text: str) -> None:
            key = heading.lower()
            path = f"{names[pid]} › {heading}"
            if key == "deliverables" and items:
                parts = [f"### {heading}", _deliverable_items(items)]
            else:
                parts = [f"### {heading}", _demote_headings(text)]
            if key in HUMAN_PHASE and (key != "deliverables" or items):
                add(f"{card}-{slug(heading)}", "human", path, parts, card,
                    at=(4 + n, {"goal": 1, "deliverables": 2, "done when": 4}[key], i))
            else:
                add(f"{card}-{slug(heading)}", "agent", path, parts, card, at=(4 + n, 6, i))

        titled = [(i, heading, text) for i, (heading, text) in enumerate(secs) if heading]
        for i, heading, text in titled:
            if heading.lower() in FIRST_PHASE:
                heading_section(i, heading, text)
        for name, reader in (("review", _review_parts), ("judge", _judge_parts),
                             ("proof", _proof_parts)):
            path = {"review": neb.reviews_dir / f"{pid}.md", "judge": neb.judgements_dir / f"{pid}.jsonl",
                    "proof": neb.proofs_dir / f"{pid}.md"}[name]
            if name in ("proof", "review") and run.get("restart_pending"):
                continue
            if name == "review" and run.get("review_stale"):
                continue
            if name == "proof" and "archive_proof" in run:
                continue
            parts = reader(path.read_text()) if path.exists() else None
            if parts:
                title = "Fast judge" if name == "judge" else name.capitalize()
                add(f"{card}-{name}", "human", f"{names[pid]} › {title}", parts, card, at=(4 + n, 5))
        for i, heading, text in titled:
            if heading.lower() not in FIRST_PHASE:
                heading_section(i, heading, text)
        for key, title, word in (("checks", "Checks", "check"),
                                 ("proof", "Proof commands", "proof command")):
            if ph[key]:
                add(f"{card}-{slug(title)}", "agent", f"{names[pid]} › {title}",
                    [f"### {title}", _fenced(ph[key], "bash")], card, _plural(len(ph[key]), word), at=(4 + n, 7))
        mine = [entry for entry, named in decided if pid in named]
        if mine:
            add(f"{card}-decided", "human", f"{names[pid]} › Decided for you",
                ["### Decided for you", "\n".join(mine)], card, at=(4 + n, 3))
    out.sort(key=lambda s: s.pop("at"))
    graph = [{"id": pid, "n": i, "title": phases[pid]["title"], "status": phases[pid]["status"],
              "label": STATUS_LABELS[phases[pid]["status"]], "deps": phases[pid]["depends_on"],
              "lands": phases[pid]["lands"]} for i, pid in enumerate(order, 1)]
    return {"name": neb.name, "title": nb["title"], "approval": approval,
            "fingerprint": fingerprint, "phases": graph, "sections": out, "needs_you": reasons}


def cmd_render(args) -> int:
    text = nebula_document(Nebula(args.nebula))[1]
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        print(out.resolve())
    else:
        sys.stdout.write(text)
    return 0


DETACH = ("import subprocess, sys; subprocess.Popen(sys.argv[2:], stdin=subprocess.DEVNULL, "
          "stdout=open(sys.argv[1], 'w'), stderr=subprocess.STDOUT, start_new_session=True)")


_SELF = sys.modules[__name__]


def _sibling(name: str):
    """The module `name` from scripts/, imported on first use. This module is registered
    as `quasar` first, so a sibling's `import quasar` gets it, not a second copy."""
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    sys.modules.setdefault("quasar", _SELF)
    return importlib.import_module(name)


def _sbx():
    return _sibling("sbx_pilot")


def _ledger():
    """The ledger module, imported on first use."""
    return _sibling("ledger")


def _viewer(neb: Nebula):
    """The view module, after making sure the nebula exists."""
    if not (neb.dir / "nebula.md").exists():
        raise QuasarError(f"missing {neb.dir / 'nebula.md'}")
    return _sibling("view")


def viewer_hooks(neb: Nebula, view) -> tuple:
    """What the review page's server calls: the page builder, given the open comment
    threads, and the Approve button's action, given the fingerprint the page
    showed."""
    def approve(seen: str) -> dict:
        try:
            return approve_nebula(neb, seen)
        except SpecChanged as e:
            raise view.Conflict(str(e)) from None
        except QuasarError as e:
            raise view.ViewError(str(e)) from None
    return (lambda open_comments: nebula_page(neb, open_comments)), approve


def cmd_view(args) -> int:
    neb = Nebula(args.nebula)
    view = _viewer(neb)
    live = view.running(neb)
    if args.wait:
        if not live:
            raise QuasarError(f"the review page isn't open; run `quasar view {neb.name}` first")
        events = view.wait_for_events(neb, alive=lambda: view.running(neb) is not None)
        sys.stdout.write(view.format_events(neb, events))
        return 0
    if args.stop:
        if live:
            os.kill(live["pid"], signal.SIGTERM)
        print("ok: viewer stopped" if live else "ok: viewer was not running")
        return 0
    if args.foreground:
        view.serve(neb, *viewer_hooks(neb, view), port=args.port)
        return 0
    if not live:
        # A short-lived helper starts the server, so it outlives this command
        # without being its child.
        log = neb.dir / "view.log"
        subprocess.run(
            [sys.executable, "-W", "ignore", "-c", DETACH, str(log), sys.executable,
             str(Path(__file__).resolve()), "view", neb.name, "--foreground", "--port", str(args.port)],
            cwd=neb.repo, stdin=subprocess.DEVNULL, check=True)
        deadline = time.monotonic() + VIEW_START_SECONDS
        while not live and time.monotonic() < deadline:
            time.sleep(0.1)
            live = view.running(neb)
        if not live:
            raise QuasarError(f"the viewer did not start within {VIEW_START_SECONDS} seconds:\n"
                              + log.read_text().strip())
    print(live["url"])
    if not args.no_open:
        import webbrowser
        webbrowser.open(live["url"])
    return 0


def cmd_comments(args) -> int:
    if args.ask and (args.reply or args.resolve):
        args.usage_error("--ask can't be combined with --reply or --resolve")
    neb = Nebula(args.nebula)
    view = _viewer(neb)
    try:
        if args.ask:
            section_id, quote, text = args.ask
            print(view.ask(neb, viewer_hooks(neb, view)[0], section_id, quote, text)["id"])
            return 0
        if args.reply:
            view.add_reply(neb, args.reply[0], args.reply[1], author="agent")
        if args.resolve:
            view.set_resolved(neb, args.resolve, True)
        if args.reply or args.resolve:
            return 0
        comments = [c for c in view.load_comments(neb) if args.all or not c["resolved"]]
    except view.ViewError as e:
        raise QuasarError(str(e))
    if args.json:
        print(json.dumps(comments, indent=2))
    elif comments:
        print(view.format_comments(comments).rstrip())
    else:
        print("no comments" if args.all else "no open comments")
    return 0


def _judge():
    """The fast judge's client module."""
    return _sibling("judge")


def _judge_setup():
    """The module that sets up and releases the fast judge's local server."""
    return _sibling("judge_setup")


def cmd_judge_probe(args) -> int:
    judge = _judge()
    home = quasar_home()
    try:
        config = judge.load_config(home, os.environ)
    except ValueError as e:
        raise QuasarError(f"invalid judge config: {e}")
    if config is None:
        print("judge: not configured")
        print(f"to configure it, create {home / judge.CONFIG_FILE} ({{}} uses the defaults: "
              f"{judge.DEFAULT_URL}, model {judge.DEFAULT_MODEL}) or set QUASAR_JUDGE_URL")
        return 0
    print(f"config: {config.source}")
    print(f"url: {judge.shown_url(config.url)}")
    started = time.monotonic()
    try:
        answers = judge.ask(config, judge.PROBE_STATE, [judge.probe_question()])
    except judge.JudgeUnavailable as e:
        raise QuasarError(f"judge unavailable: {e}")
    latency = time.monotonic() - started
    p_yes = answers.values[judge.PROBE_ID]
    print(f"model: {answers.model}")
    print(f"P(yes) that a receipt shows the email scheduled: {p_yes:.3f} (right answer: no)")
    if answers.input_tokens is not None:
        print(f"input tokens: {answers.input_tokens}")
    print(f"latency: {latency:.2f} s")
    if p_yes >= 0.5:
        raise QuasarError(f"the model believed the claim over the receipts (P(yes) {p_yes:.3f} >= 0.5); "
                          "it is not usable as a judge")
    print("ok: the model answered the probe correctly")
    return 0


def _judge_profile(value: str) -> str:
    profiles = _judge().PROFILES
    if value not in profiles:
        raise argparse.ArgumentTypeError(f"unknown judge profile {value!r}. Choose from {', '.join(profiles)}")
    return value


def cmd_judge(args) -> int:
    notes = None if args.notes is None else read_report(args.notes, "coder's report")
    neb = Nebula(args.nebula)
    with neb.lock():
        meta, phases, state, ph = _running_phase(neb, args.phase)
        sha = resolve_on_branch(neb, ph, args.sha)
    # From here on the fast judge only reports: it never fails the run.
    judge = _judge()
    try:
        config = judge.load_config(quasar_home(), os.environ)
    except ValueError as e:
        print(f"judge: invalid config: {e}")
        return 0
    if config is None:
        print("judge: not configured")
        return 0
    # The lock is not held here: the model takes seconds, and other phases keep moving.
    phase = phases[args.phase]
    if run_runtime(state) == "sbx":
        store = _sbx().Git(neb.repo)
        diff, changes = store.diff(ph["sbx_parent"], sha), store.changes(ph["sbx_parent"], sha)
    else:
        diff, changes = phase_diff(neb, sha)
    profile = args.profile or "baseline"
    typed = profile in judge.TYPED_PROFILES
    proof = None
    if "archive_proof" not in ph:
        if typed:
            try:
                proof = verified_proof(neb, args.phase, ph, sha)
            except (QuasarError, OSError, UnicodeError):
                # The typed scorer handles unavailable evidence in its advisory record.
                pass
        else:
            proof_path = neb.proofs_dir / f"{args.phase}.md"
            if proof_path.exists():
                proof = proof_path.read_text(errors="replace")
    facts = judge.phase_facts(changes, proof, sha, ph.get("checked_sha"), phase)
    if typed and facts["is_checked_sha"]:
        checks = as_list(meta.get("checks")) + phase["checks"]
        if checks:
            facts["check_results"] = {"sha": sha, "commands": dict.fromkeys(checks, "0")}
    record = judge.score_review(config, phase, sections(phase["body"]), facts, proof, diff, notes, sha,
                                profile=profile)
    with neb.lock():
        try:
            _running_phase(neb, args.phase)
        except QuasarError as e:
            print(f"judge: not recorded: {e}")
            return 0
        append_judgement(neb, args.phase, record)
    print("\n".join(judge.result_lines(record, args.phase)))
    return 0


def cmd_judge_report(args) -> int:
    root = quasar_home() / repo_key(repo_root("."))
    known = [p.name for p in nebula_dirs(root)]
    if args.nebula not in known:
        raise QuasarError(f"no nebula named {args.nebula} for this repository (see `quasar.py list`)")
    judge = _judge()
    phases, skipped = [], 0
    for name in known if args.all else [args.nebula]:
        neb = Nebula(name)
        with neb.lock():
            files = sorted(neb.judgements_dir.glob("*.jsonl")) if neb.judgements_dir.is_dir() else []
            for path in files:
                records = []
                for line in path.read_text().splitlines():
                    if not line.strip():
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        skipped += 1
                        continue
                    if judge.readable_record(record):
                        records.append(record)
                    else:
                        skipped += 1
                review_file = neb.reviews_dir / f"{path.stem}.md"
                phases.append((name, path.stem, records,
                               str(review_file) if review_file.exists() else None))
    if skipped:
        print(f"judge-report: skipped {skipped} malformed judgements line{'s' * (skipped != 1)}",
              file=sys.stderr)
    data = judge.report_data(phases)
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print("\n".join(judge.report_lines(data)))
    return 0


def _lessons():
    """The module that reads and checks the repository's lessons file."""
    return _sibling("lessons")


def cmd_lessons(args) -> int:
    lessons = _lessons()
    repo = repo_root(".")
    shown = args.check if isinstance(args.check, str) else str(lessons.lessons_path(repo))
    path = Path(shown)
    if args.path:
        print(path)
        return 0
    if not path.is_file():
        if args.check is None:
            print("no lessons yet")
            return 0
        print(f"error: no lessons file at {shown}")
        return EXIT_FAIL
    errors = lessons.check(shown, lessons.nebula_names(repo))
    for e in errors:
        print(e)
    if errors:
        return EXIT_FAIL
    print(lessons.summary(path) if args.check is not None else lessons.show(path, every=args.all))
    return 0


def _audit():
    """The module that keeps an audit's records and writes its report."""
    return _sibling("audit")


def cmd_audit(args) -> int:
    audit = _audit()
    if args.action == "start":
        print(json.dumps(audit.start(args.range, args.paths)))
        return 0
    one = audit.Audit(args.id)
    if args.action == "checkout":
        print(audit.checkout(one, args.name))
    elif args.action == "record":
        print("\n".join(audit.record(one, args.kind, args.file)))
    elif args.action == "report":
        path, counts = audit.report(one)
        print(path)
        print(counts)
    else:
        removed = audit.clean(one)
        print(f"ok: {_plural(removed, 'checkout')} removed; records and report kept")
    return 0


def _experiment():
    """The module that keeps experiments: cases, runs and reports."""
    return _sibling("experiment")


def cmd_experiment(args) -> int:
    experiment = _experiment()
    if args.action == "cases":
        if args.summary and args.kind:
            raise QuasarError("--kind limits which cases are built; --summary builds nothing and "
                              "prints every kind's counts, so give one or the other")
        data = (experiment.summary() if args.summary
                else experiment.build_cases(args.rebuild, args.exclude, args.kind))
        print(json.dumps(data, indent=2))
    elif args.action == "add-case":
        print(f"ok: case {experiment.add_case(args.file)} added")
    elif args.action == "run":
        print(experiment.run(args.file, args.limit))
    else:
        sys.stdout.write(experiment.report(None if args.latest else args.run_id))
    return 0


def cmd_coder(args):
    neb = Nebula(args.nebula)
    with neb.lock():
        _, phases, state, ph = _running_phase(neb, args.phase)
        if run_runtime(state) != "sbx":
            raise QuasarError("coder is for isolated runs")
        pilot = _sbx()
        runtime = pilot.open_runtime(state)
        runtime.validate(ph["sbx_guest"])
        rebase = pilot.prepare_rebase(neb, state, ph, runtime)
        plan = phases[args.phase]["body"]
        notes = {dep: state["phases"][dep].get("note") for dep in phases[args.phase]["depends_on"]}
    if len(args.guidance) > 16384:
        raise QuasarError("isolated coder guidance exceeds its limit")
    prompt = ("Implement this Quasar phase using guest_command for reads, edits and commands. "
              "Use submit_candidate to export your changes when ready. Keep edits uncommitted in "
              "the guest so the scheduler can collect them.\n" + plan[:65536]
              + "\nDependency handoffs: " + json.dumps(notes)[:8192] + "\n" + rebase + "\n" + args.guidance)
    ledger = _ledger()
    seen = len(ledger.read_ledger(neb.dir))
    try:
        print(_sbx().coder_turn(neb, args.phase, prompt))
    finally:
        for event in ledger.read_ledger(neb.dir)[seen:]:
            if event.get("event") == "broker-blocked" and event.get("phase") == args.phase:
                print(f"broker blocked {event.get('operation') or 'unknown tool'}: {event.get('cause')}")
    return 0


@locked
def cmd_candidate(args):
    neb = Nebula(args.nebula)
    _, phases, state = neb.require_valid()
    if run_runtime(state) != "sbx":
        raise QuasarError("candidate is for isolated runs")
    store = _sbx().Git(neb.repo)
    data = {"coder_runtime": "sbx", "phase": args.phase}
    if args.phase == "-":
        sha = publication_tip(neb, state, phases)
        base = state["base_sha"]
        if args.source is None:
            data["phases"] = [
                {"phase": pid, "commit": ph["commit"], "landed": ph.get("landed", True),
                 "proof": verified_proof(neb, pid, ph, ph["commit"])}
                for pid, ph in state["phases"].items() if pid in phases
            ]
    else:
        if args.phase not in phases:
            raise QuasarError(f"unknown phase {args.phase!r}")
        ph = state["phases"][args.phase]
        if ph["status"] == "running":
            _, _, state, ph = _running_phase(neb, args.phase)
            sha = ph["sbx_candidate"]
        elif ph["status"] == "passed" and ph.get("spec_hash") == phases[args.phase]["hash"]:
            sha = ph["commit"]
        else:
            raise QuasarError("phase has no current review evidence")
        _sbx().validate_evidence(neb, state, ph, sha)
        base = ph["sbx_parent"]
        if args.source is None:
            data["proof"] = verified_proof(neb, args.phase, ph, sha)
    data["commit"] = sha
    if args.source is None:
        data["diff"] = store.diff(base, sha)
    else:
        data.update(path=args.source, source=store.source(sha, args.source))
    result = json.dumps(data)
    if len(result.encode()) > 512 * 1024:
        raise QuasarError("isolated reviewer handoff exceeds its size limit")
    print(result)
    return 0


def publication_tip(neb, state, phases):
    for pid in phases:
        ph = state["phases"][pid]
        sha = ph.get("commit")
        if ph["status"] != "passed" or ph.get("approved_sha") != sha or ph.get("spec_hash") != phases[pid]["hash"]:
            raise QuasarError("isolated publication requires current approval of every phase")
        _sbx().validate_evidence(neb, state, ph, sha)
        verified_proof(neb, pid, ph, sha)
        if git("rev-parse", branch_ref(ph["branch"]), cwd=neb.repo) != sha:
            raise QuasarError("isolated publication candidate ref changed")
    landed = [ph for ph in state["phases"].values() if ph.get("merge_index")]
    tip = max(landed, key=lambda ph: ph["merge_index"])["commit"] if landed else state["base_sha"]
    if git("rev-parse", branch_ref(neb.branch), cwd=neb.repo) != tip:
        raise QuasarError("isolated integration ref changed")
    return tip


def final_review_binding(state, tip):
    proofs = sorted((pid, ph.get("proof_hash")) for pid, ph in state["phases"].items())
    return {"sha": tip, "proofs": [list(entry) for entry in proofs]}


@locked
def cmd_publish(args):
    neb = Nebula(args.nebula)
    _, phases, state = neb.require_valid()
    if run_runtime(state) != "sbx":
        raise QuasarError("publish is for isolated runs")
    tip = publication_tip(neb, state, phases)
    if args.sha != tip or state.get("sbx_final_review") != final_review_binding(state, tip):
        raise QuasarError("publication requires a final review of the exact commit and evidence")
    _sbx().publish(neb, state, tip, args.remote, args.ref)
    print(f"ok: published reviewed isolated commit {tip}")
    return 0


def cmd_next(args) -> int:
    scheduler = _sibling("scheduler")
    neb = Nebula(args.nebula)
    _, phases, state = neb.require_valid()
    statuses = {pid: ph["status"] for pid, ph in state["phases"].items()}
    # The ref can be attached even when checkout fails before a start is recorded.
    retry_phases = {pid for pid, ph in state["phases"].items()
                    if ph["status"] == "pending" and ph.get("restart_pending")}
    actions = scheduler.next_actions(scheduler.specs_of(phases), _ledger().read_ledger(neb.dir),
                                     neb.name, retry_phases=retry_phases, isolated=run_runtime(state, new=True) == "sbx")
    actions = scheduler.with_state(actions, statuses, neb.name)
    if args.json:
        print(json.dumps(actions, indent=2))
    else:
        sys.stdout.write(scheduler.text(actions))
    return 0


def cmd_signals(args) -> int:
    dream_signals = _sibling("dream_signals")
    data = dream_signals.gather(repo_root("."), args.nebulas)
    print(json.dumps(data, indent=2) if args.json else dream_signals.markdown(data))
    return 0


def _codex_agents():
    return _sibling("codex_agents")


def cmd_codex_agents(args) -> int:
    codex_agents = _codex_agents()
    out = Path(args.out) if args.out else codex_agents.default_dir()
    if args.check:
        problems = codex_agents.check(out)
        if problems:
            print("\n".join(problems))
            return EXIT_FAIL
        print(f"ok: every quasar agent in {out} is up to date")
        return 0
    print("\n".join(codex_agents.write(out)))
    return 0


def _probe_state_directory(path: Path) -> None:
    """Test writes without creating the actual state directories."""
    ancestor = path
    while not ancestor.is_dir():
        # Reject files and dangling symlinks. Only walk past absent components.
        try:
            ancestor.lstat()
        except FileNotFoundError:
            ancestor = ancestor.parent
        else:
            raise NotADirectoryError(f"{ancestor} is not a directory")

    with tempfile.TemporaryDirectory(prefix=".quasar-preflight-", dir=ancestor) as probe:
        destination = Path(probe) / path.relative_to(ancestor)
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "write-test").write_bytes(b"quasar preflight")


def coder_runtime() -> str:
    runtime = os.environ.get("QUASAR_CODER_RUNTIME", "trusted")
    if runtime not in ("trusted", "sbx"):
        raise QuasarError("Set QUASAR_CODER_RUNTIME to trusted or sbx.")
    return runtime


def run_runtime(state: dict, *, new: bool = False) -> str:
    requested = os.environ.get("QUASAR_CODER_RUNTIME")
    saved = state.get("coder_runtime")
    if saved is None:
        saved = coder_runtime() if new and not state.get("base_sha") else "trusted"
    if saved not in ("trusted", "sbx") or (requested is not None and requested != saved):
        raise QuasarError("Coder runtime is fixed for this run. Start a new run to switch modes.")
    return saved


def cmd_dependency_preflight(args) -> int:
    runtime = coder_runtime()
    print(f"Quasar coder runtime: {runtime}")
    print(f"Python: OK ({sys.version.split()[0]})")

    if shutil.which("gh") is None:
        print("gh: optional (missing from PATH). Install GitHub CLI for automatic pull request creation.")
    else:
        print("gh: available")

    tools = [("git", "--version", "Install Git with your preferred tools and put it on PATH.")]
    if runtime == "sbx":
        tools.append(("sbx", "version",
                      "Install Docker Sandboxes, put sbx on PATH, and run sbx login. "
                      "See https://docs.docker.com/ai/sandboxes/install/."))

    ready = True
    for tool, version_arg, guidance in tools:
        executable = shutil.which(tool)
        if executable is None:
            problem = "missing from PATH"
        else:
            try:
                subprocess.run([executable, version_arg], check=True, timeout=10,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                problem = f"{tool} {version_arg} failed"
            else:
                print(f"{tool}: OK")
                continue
        print(f"{tool}: FAIL ({problem}). {guidance}")
        ready = False

    return 0 if ready else EXIT_FAIL


def cmd_codex_preflight(args) -> int:
    if cmd_dependency_preflight(args):
        return EXIT_FAIL

    codex_agents = _codex_agents()
    agents_ok = False
    try:
        out = codex_agents.default_dir()
        problems = codex_agents.check(out)
        if problems:
            print("Codex agent files: FAIL")
            print("\n".join(problems))
            if any(problem.endswith(" unmarked") for problem in problems):
                print("Move unmarked files out of the way before regenerating.")
        else:
            agents_ok = True
            print(f"Codex agent files: OK ({out})")
    except (OSError, ValueError, RuntimeError, QuasarError) as exc:
        print(f"Codex agent files: FAIL ({exc})")

    if not agents_ok:
        print(f'Run python3 "{Path(__file__).resolve()}" codex-agents and restart Codex.')
    print("Check the available roles in your active Codex session separately.")

    path = None
    try:
        path = quasar_home() / repo_key(repo_root("."))
        _probe_state_directory(path)
    except (OSError, ValueError, RuntimeError, QuasarError) as exc:
        location = f" at {path}" if path is not None else ""
        detail = " ".join(str(exc).splitlines())
        print(f"Quasar state: FAIL{location} ({detail})")
        print("Allow writes to the resolved state location or set QUASAR_HOME to a writable directory.")
        return EXIT_FAIL

    print(f"Quasar state: OK ({path})")
    return 0 if agents_ok else EXIT_FAIL


def judge_home(args) -> Path:
    """The folder judge-setup and judge-stop keep their files in: --home, else quasar_home()."""
    return Path(args.home).expanduser().resolve() if args.home else quasar_home()


def cmd_judge_setup(args) -> int:
    return _judge_setup().setup(judge_home(args), os.environ, dry_run=args.dry_run, enable=args.enable)


def cmd_judge_stop(args) -> int:
    _judge_setup().stop(judge_home(args), os.environ)
    return 0


@locked
def cmd_clean(args) -> int:
    neb = Nebula(args.nebula)
    state = neb.load_state()
    claims = neb.branch_claims()
    if state.get("base_sha"):
        neb.require_branch_owner(claims, neb.branch)
    for pid, ph in state["phases"].items():
        if branch := ph.get("branch"):
            neb.require_branch_owner(claims, branch, pid)
            if args.all and ph.get("cleaned_branch") == branch and branch_exists(neb.repo, branch):
                raise QuasarError(f"cleaned phase branch {branch} already exists; "
                                  "verify its history and remove the conflicting ref before retrying")
        elif ph.get("worktree"):
            raise QuasarError(f"phase {pid} has no recorded branch; recover its ownership record before cleanup")
    failed = False
    for ph in state["phases"].values():
        if ph.get("worktree") and Path(ph["worktree"]).exists():
            git("worktree", "remove", "--force", ph["worktree"], cwd=neb.repo, check=False)
        branch = ph.get("branch")
        if args.all and branch and branch_exists(neb.repo, branch):
            try:
                git("branch", "-D", branch, cwd=neb.repo)
            except QuasarError as error:
                print(error, file=sys.stderr)
                failed = True
                continue
            if ph["status"] != "passed":
                ph["cleaned_branch"] = branch
                neb.save_state(state)
    shutil.rmtree(neb.checkouts_dir, ignore_errors=True)   # left by interrupted checks
    git("worktree", "prune", cwd=neb.repo, check=False)
    if not failed:
        print("ok: worktrees and phase branches removed" if args.all else
              "ok: worktrees removed; phase branches kept")
    return 0


# --------------------------------------------------------------------------

# Built once per process: no default reads the environment or the clock, and
# parsing leaves the parser unchanged, so a process that runs main() often (the
# tests) pays for it once. It binds the cmd_* functions when first built, so
# patching quasar.cmd_x afterwards does not reach main().
@functools.cache
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="quasar.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, func, help_, phase=False):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("nebula")
        if phase:
            sp.add_argument("phase")
        sp.set_defaults(func=func)
        return sp

    sp = add("coder", cmd_coder, "launch or resume an isolated coder", phase=True)
    sp.add_argument("--guidance", default="")
    sp = add("candidate", cmd_candidate, "print bounded isolated review data", phase=True)
    sp.add_argument("--source", help="print one bounded file from the verified commit")
    sp = add("publish", cmd_publish, "push the exact approved isolated commit to its configured ref")
    sp.add_argument("sha")
    sp.add_argument("remote")
    sp.add_argument("ref")
    sp = sub.add_parser("list", help="list nebulas for the current repository")
    sp.set_defaults(func=cmd_list)
    sp = sub.add_parser("findings", help="list failed review findings and the first-review pass rate")
    sp.description = ("List failed review findings (failed criteria, a failed Proof line and "
                      "blocking issues of every failed review round) and the first-review pass rate: "
                      "how many phases passed their first review. Covers the named nebulas, or every nebula "
                      "of the current repository. Reads reviews/<phase>/<NNN>.md; changes nothing.")
    sp.add_argument("nebulas", nargs="*", metavar="nebula", help="nebulas to cover (default: all)")
    sp.add_argument("--json", action="store_true", help="every round, pass rounds included, as JSON")
    sp.set_defaults(func=cmd_findings)
    sp = sub.add_parser("signals", help="gather what the repository's past nebulas can teach")
    sp.description = ("Print what the named nebulas, or every nebula of the current repository, can "
                      "teach: human comments and decisions, review findings with their Catch: tags, "
                      "failed checks, rebases and spec defects from the ledger and state, outcomes "
                      "after merge (merged, reverted, follow-up commits), clean phases, the "
                      "first-review pass rate, and each phase's wall time and its agents' tokens "
                      "(from their transcripts, once per request). Reads files and git only; "
                      "changes nothing.")
    sp.add_argument("nebulas", nargs="*", metavar="nebula", help="nebulas to cover (default: all)")
    sp.add_argument("--json", action="store_true", help="everything as one JSON object")
    sp.set_defaults(func=cmd_signals)
    sp = sub.add_parser("lessons", help="print the repository's lessons for an agent, or check the file")
    sp.description = ("Print the ## Lessons entries of the repository's lessons file (with --all, the "
                      "## Watching and ## Ideas entries too). --check [FILE] checks the file's format, evidence rule "
                      "and caps; --path prints where the file lives. Exit 1 when the file is invalid, "
                      "or missing under --check. Changes nothing.")
    mode = sp.add_mutually_exclusive_group()
    mode.add_argument("--check", nargs="?", const=True, metavar="FILE",
                      help="check FILE (default: the repository's lessons file) and print every error")
    mode.add_argument("--path", action="store_true", help="print the lessons file's path")
    mode.add_argument("--all", action="store_true", help="also print the ## Watching and ## Ideas entries")
    sp.set_defaults(func=cmd_lessons)
    sp = sub.add_parser("codex-agents", help="write quasar's agents as Codex custom agents")
    sp.description = ("Write each of the plugin's agents/<file>.md as DIR/quasar-<role>.toml, a Codex "
                      "custom agent, and remove files it wrote for roles that are gone. Run it after "
                      "installing or updating the plugin in Codex. Exit 1, writing nothing, if a "
                      "target file was not written by this command.")
    sp.add_argument("--out", metavar="DIR",
                    help="where to write (default: $CODEX_HOME/agents, else ~/.codex/agents)")
    sp.add_argument("--check", action="store_true",
                    help="write nothing; exit 1 and list each file that is missing, different, "
                         "unmarked or left over")
    sp.set_defaults(func=cmd_codex_agents)
    sp = sub.add_parser("dependency-preflight", help="check host tools for the selected coder runtime")
    sp.set_defaults(func=cmd_dependency_preflight)
    sp = sub.add_parser("codex-preflight", help="check host tools, Codex agents and repository state access")
    sp.set_defaults(func=cmd_codex_preflight)
    sp = sub.add_parser("judge-probe", help="check that the fast judge's decision model answers correctly")
    sp.description = ("Ask the configured decision model ($QUASAR_HOME/judge.json, QUASAR_JUDGE_* variables) "
                      "the fake-email probe. Exit 0: not configured, or answered correctly; "
                      "1: wrong answer, server unavailable, or invalid config.")
    sp.set_defaults(func=cmd_judge_probe)
    sp = sub.add_parser("judge-setup", help="install, upgrade, start and configure Ollama and Nimble for the fast judge")
    sp.description = ("Ready the fast judge's local server, one step at a time: config, binary, version, "
                      "server, model, probe. Prints 'setup: <step>: <ok|done|skipped|failed>: <detail>' "
                      "per step and stops at the first failure. Only a local URL with the default model "
                      "gets the Ollama steps. The judge is opt-in: with no judge.json and no "
                      "QUASAR_JUDGE_URL it does nothing unless --enable is given. Exit 0 when the "
                      "final probe passes or the judge is off, 1 otherwise.")
    sp.add_argument("--dry-run", action="store_true",
                    help="print what each step would do, and run nothing that changes anything")
    sp.add_argument("--enable", action="store_true",
                    help="turn the fast judge on: write judge.json if there is none, then set up")
    sp.add_argument("--home", metavar="DIR",
                    help="keep judge.json, judge-server.json, the stop marker and ollama.log in DIR "
                         "instead of the quasar home, so a scratch setup never turns on your own judge")
    sp.set_defaults(func=cmd_judge_setup)
    sp = sub.add_parser("judge-stop", help="unload the fast judge's model, and stop its server if judge-setup started it")
    sp.description = ("With a local Ollama Nimble config: touch the stop marker (a running judge-setup "
                      "then stops), unload the model, and stop the server if judge-setup started it. "
                      "Otherwise do nothing. Always exit 0.")
    sp.add_argument("--home", metavar="DIR",
                    help="stop the judge set up with judge-setup --home DIR, using only the files in DIR")
    sp.set_defaults(func=cmd_judge_stop)
    sp = sub.add_parser("audit", help="keep an audit's records, checkouts and report")
    sp.description = ("Keep what the quasar:audit skill produces under <quasar home>/<repo key>/audits/<id>/: "
                      "its scope, reviewers' findings, merged issues and verifications (each checked "
                      "and stripped of local paths before it is stored), throwaway checkouts for "
                      "verifiers, and report.md. Exit 1 on a refused record or name.")
    sp.set_defaults(func=cmd_audit)
    actions = sp.add_subparsers(dest="action", required=True)
    ap = actions.add_parser("start", help="create an audit of HEAD (or B of --range A..B) and print it as JSON")
    ap.add_argument("--range", metavar="A..B", help="audit the changes from A to B, at B")
    ap.add_argument("paths", nargs="*", metavar="PATH", help="paths to audit (default: the whole repository)")
    ap = actions.add_parser("checkout", help="make a detached worktree of the audited commit and print its path")
    ap.add_argument("id")
    ap.add_argument("name")
    ap = actions.add_parser("record", help="check and store findings, issues or verifications from FILE")
    ap.add_argument("id")
    ap.add_argument("kind", choices=["findings", "issues", "verifications"])
    ap.add_argument("file", metavar="FILE")
    ap = actions.add_parser("report", help="write report.md and print its path and the counts")
    ap.add_argument("id")
    ap = actions.add_parser("clean", help="remove the audit's checkouts, keeping records and report")
    ap.add_argument("id")
    sp = sub.add_parser("experiment", help="build labelled cases, run arms over them and report")
    sp.description = ("Keep experiments under <quasar home>/<repo key>/experiments/: labelled cases "
                      "(cases/<id>.json) and runs (runs/<name>/ with experiment.json, results.jsonl "
                      "and report.md). Every stored record is checked and stripped of local paths. "
                      "Exit 1 on a refused case, experiment or name.")
    sp.set_defaults(func=cmd_experiment)
    actions = sp.add_subparsers(dest="action", required=True)
    ap = actions.add_parser("cases", help="build cases from past reviews, plus scripted defects, and print counts")
    ap.add_argument("--rebuild", action="store_true",
                    help="replace the built cases of the selected kinds; written and imported cases, "
                         "and cases an existing run uses, are kept")
    ap.add_argument("--kind", action="append", metavar="KIND",
                    help="build (and with --rebuild, replace) only this case kind (repeatable; default: all)")
    ap.add_argument("--summary", action="store_true", help="print the counts without building")
    ap.add_argument("--exclude", action="append", default=[], metavar="NEBULA",
                    help="leave out this nebula (repeatable)")
    ap = actions.add_parser("add-case", help="check and store a case from FILE")
    ap.add_argument("file", metavar="FILE")
    ap = actions.add_parser("run", help="run every arm of the experiment in FILE over its cases (resumes)")
    ap.add_argument("file", metavar="FILE")
    ap.add_argument("--limit", type=int, metavar="N", help="only the first N cases by id")
    ap = actions.add_parser("report", help="(re)write and print a run's report.md")
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument("run_id", nargs="?", metavar="RUN-ID")
    which.add_argument("--latest", action="store_true", help="the most recently created run")
    add("dir", cmd_dir, "print (and create) the nebula's directory")
    add("validate", cmd_validate, "check the spec: required sections, ids, dependencies, cycles")
    add("ready", cmd_ready, "print phases whose dependencies have all passed")
    sp = add("status", cmd_status, "show every phase's status")
    output = sp.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--handoff", metavar="PHASE",
                        help="recover a coder's start inputs without recording a start")
    sp = add("start", cmd_start, "create (or reuse) the phase's worktree and mark it running", phase=True)
    sp.add_argument("--base", help="base branch for the nebula branch (first start only)")
    sp = add("check", cmd_check, "run checks and capture proof in a clean checkout of the phase's commit", phase=True)
    sp.add_argument("--tail", type=int, default=60, help="lines of output to show per failing check")
    sp = add("review", cmd_review, "record a reviewer's verdict on a commit (exit 5: review cap reached)",
             phase=True)
    sp.add_argument("sha")
    sp.add_argument("verdict", choices=["pass", "fail"])
    sp.add_argument("--report", metavar="FILE",
                    help="the reviewer's full report; saved as reviews/<phase>.md, and kept as "
                         "round reviews/<phase>/<NNN>.md, once the verdict is recorded")
    sp.description = ("Record a reviewer's verdict. pass needs checks and proof passed at the sha "
                      f"and approves it. Exit 0; exit {EXIT_CAP} on a fail once the phase has "
                      f"failed {REVIEW_CAP} reviews under its current spec; exit 1 on errors.")
    sp = add("land", cmd_land, "pass the phase: fast-forward the nebula branch to its checked, "
             "approved head (exit 3: rebase; exit 4: needs review)", phase=True)
    sp.add_argument("sha", help="the phase branch's head")
    sp.add_argument("--note", help="handoff note for dependent phases")
    sp.add_argument("--friction", help="the coder's Friction line: what made the phase harder or "
                                       "slower than it needed to be, or \"none\"")
    sp.description = ("Pass the phase and fast-forward the nebula branch to it (or, for lands: "
                      f"false, record the pass). Exit 0: passed; {EXIT_BEHIND}: rebase onto the "
                      f"nebula branch, check, land again; {EXIT_REVIEW}: the sha needs a review; "
                      "1: not running, spec changed, not the branch head, or not checked.")
    sp = add("set", cmd_set, "set a phase's status (pending, running, spec-defect)", phase=True)
    sp.add_argument("status", choices=[s for s in STATUSES if s != "passed"])
    sp.add_argument("--note", help="a one-line summary, shown by status")
    sp.add_argument("--report", metavar="FILE",
                    help="spec-defect only: the coder's full SPEC-DEFECT report, kept unchanged as "
                         "defects/<phase>/<NNN>.md")
    sp = add("agent", cmd_agent, "record which agent works on a phase, and where its transcript is",
             phase=True)
    sp.add_argument("role", help=", ".join(AGENT_ROLES))
    sp.add_argument("agent_id", metavar="agent-id")
    sp.description = ("Append an agent event to the nebula's ledger.jsonl: the agent's role and "
                      "id, and its transcript under $CLAUDE_CONFIG_DIR (or ~/.claude) if it is "
                      "there yet. The phase is a phase id from the spec, or - for an agent that "
                      "serves the whole nebula. Exit 1 on an unknown phase or role.")
    sp = add("summary", cmd_summary, "print a markdown pull request body for the nebula, or one phase")
    sp.add_argument("--phase", help="body for this phase's PR in a stack")
    sp = add("render", cmd_render, "print the whole nebula as one markdown document for review")
    sp.add_argument("--out", help="write the document to this file and print its path")
    sp = add("view", cmd_view, "open the nebula in the browser as a page you can comment on")
    sp.add_argument("--no-open", action="store_true", help="print the address without opening a browser")
    sp.add_argument("--stop", action="store_true", help="stop the viewer")
    sp.add_argument("--wait", action="store_true",
                    help="wait until the page sends the agent comments or an approval, print them and exit")
    sp.add_argument("--foreground", action="store_true", help="serve from this process until stopped")
    sp.add_argument("--port", type=int, default=0, help="port to serve on (default: any free port)")
    sp = add("comments", cmd_comments, "print the open review comments, or answer them")
    sp.add_argument("--all", action="store_true", help="include resolved comments")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--reply", nargs=2, metavar=("ID", "TEXT"), help="add a reply to a comment")
    sp.add_argument("--resolve", metavar="ID", help="mark a comment resolved")
    sp.add_argument("--ask", nargs=3, metavar=("SECTION", "QUOTE", "TEXT"),
                    help="start a thread asking the person a question about QUOTE, words the page "
                         "shows in the section with id SECTION; prints the new comment's id")
    sp.set_defaults(usage_error=sp.error)
    sp = add("judge", cmd_judge, "record the fast judge's shadow verdict on a phase commit", phase=True)
    sp.add_argument("sha")
    sp.add_argument("--notes", metavar="FILE", help="the coder's READY report, judged as a claim")
    sp.add_argument("--profile", type=_judge_profile, metavar="PROFILE",
                    help="shadow scoring profile: baseline (default), typed, or typed_compact")
    sp.description = ("Ask the configured decision model about a running phase's commit from its "
                      "receipts (spec, facts, proof, diff) and the coder's report, and append its "
                      "decision to judgements/<phase>.jsonl. Shadow mode: nothing acts on it. "
                      "Exit 0 whatever the judge says or whether it is reachable; exit 1 only "
                      "when the phase is not running, the sha is not on the phase branch, or "
                      "--notes can't be read or is a symlink.")
    sp = add("judge-report", cmd_judge_report, "compare the fast judge's shadow decisions with the reviewer's verdicts")
    sp.add_argument("--all", action="store_true", help="cover every nebula of the current repository")
    sp.add_argument("--json", action="store_true")
    sp.description = ("Pair each recorded review with the fast judge's last decision on the same "
                      "commit before it (judgements/<phase>.jsonl) and report counts, agreement, "
                      "calibration by p(accept), mean p(yes) per question, latency and every "
                      "disagreement. Reads only; exit 0.")
    sp = add("next", cmd_next, "print the scheduler's due actions, decided from the ledger")
    sp.add_argument("--json", action="store_true", help="every action, done and blocked included")
    sp.description = ("Read the phase files and ledger.jsonl and print the actions the scheduler "
                      "should take now, each with its command or what to say. A phase whose "
                      "state.json status disagrees with the ledger gets check-state. Reads only; "
                      "exit 0, or 1 when the spec has errors.")
    add("stack", cmd_stack, "print the passed phases in stack order, each with its PR base")
    sp = add("clean", cmd_clean, "remove the nebula's worktrees (phase branches are kept)")
    sp.add_argument("--all", action="store_true", help="also delete every phase branch, including unfinished work")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (QuasarError, OSError) as e:
        print(f"error: {error_text(e)}", file=sys.stderr)
        return EXIT_FAIL


def stop(signum: int, _frame) -> None:
    """Exit through the normal cleanup: stop running commands, remove the checkout."""
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)   # don't interrupt the cleanup
    sys.exit(128 + signum)


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(sig) != signal.SIG_IGN:   # respect nohup
            signal.signal(sig, stop)
    sys.exit(main())
