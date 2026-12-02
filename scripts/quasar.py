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
import fcntl
import functools
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

STATUSES = ("pending", "running", "spec-defect", "passed")
PR_MODES = ("stacked", "single")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
EXIT_FAIL = 1      # checks failed / validation failed / generic error
EXIT_BEHIND = 3    # phase branch must be rebased onto the nebula branch
EXIT_REVIEW = 4    # the commit to land needs a new review
EXIT_CAP = 5       # the phase has failed review REVIEW_CAP times
REVIEW_CAP = 5     # failed reviews per phase before the scheduler steps in
COUNTS = ("checks", "failed_reviews", "rebases", "spec_defects")
DEFAULT_TIMEOUT = 600    # seconds allowed for each setup, check or proof command
PROOF_KEEP_LINES = 200   # output lines kept per proof command
PROOF_PR_LINES = 60      # output lines shown per proof command in a PR body
VIEW_START_SECONDS = 60  # how long `view` waits for its server; slow machines need it
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class QuasarError(Exception):
    pass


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


def sections(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    current = None
    for line in body.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            current = m.group(1).strip().lower()
            out[current] = ""
        elif current is not None:
            out[current] += line + "\n"
    return {k: v.strip() for k, v in out.items()}


def as_list(value) -> list[str]:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


# --------------------------------------------------------------------------
# Git helpers
# --------------------------------------------------------------------------

def git(*args: str, cwd: str | Path, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise QuasarError(f"git {' '.join(args)} failed:\n{proc.stderr.strip()}")
    return proc.stdout.strip()


def repo_root(start: str | Path) -> Path:
    """Main working tree of the repository containing `start` (also from a worktree)."""
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=start)
    common_path = Path(common)
    if common_path.name == ".git":
        return common_path.parent
    # bare repo or unusual layout: fall back to the toplevel of `start`
    return Path(git("rev-parse", "--show-toplevel", cwd=start))


def branch_exists(repo: Path, branch: str) -> bool:
    return subprocess.run(["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                          cwd=repo).returncode == 0


def is_ancestor(repo: Path, a: str, b: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", a, b], cwd=repo).returncode == 0


# --------------------------------------------------------------------------
# Locations and state
# --------------------------------------------------------------------------

def quasar_home() -> Path:
    return Path(os.environ.get("QUASAR_HOME") or Path.home() / ".quasar").expanduser().resolve()


def repo_key(repo: Path) -> str:
    digest = hashlib.sha1(str(repo.resolve()).encode()).hexdigest()[:8]
    return f"{repo.name}-{digest}"


class Nebula:
    def __init__(self, name: str, cwd: str | Path = "."):
        if not NAME_RE.match(name):
            raise QuasarError(f"nebula name {name!r} must be lowercase letters, digits and '-'")
        self.name = name
        self.repo = repo_root(cwd)
        self.dir = quasar_home() / repo_key(self.repo) / name
        self.phases_dir = self.dir / "phases"
        self.worktrees_dir = self.dir / "worktrees"
        self.state_path = self.dir / "state.json"
        self.proofs_dir = self.dir / "proofs"
        self.reviews_dir = self.dir / "reviews"
        self.checkouts_dir = self.dir / "checkouts"
        self.branch = f"quasar/{name}"

    # -- spec ---------------------------------------------------------------
    def load_spec(self) -> tuple[dict, dict[str, dict], list[str], list[str]]:
        """Return (nebula frontmatter, phases by id, errors, warnings)."""
        errors: list[str] = []
        warnings: list[str] = []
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
            lands = str(fm.get("lands", "true")).lower()
            if lands not in ("true", "false"):
                errors.append(f"{rel}: 'lands' must be true or false")
            for recommended in ("context", "contracts", "out of scope"):
                if recommended not in secs:
                    warnings.append(f"{rel}: no '## {recommended.capitalize()}' section")
            phases[pid] = {
                "id": pid,
                "file": rel,
                "path": str(path),
                "title": fm.get("title", pid),
                "depends_on": as_list(fm.get("depends_on")),
                "checks": as_list(fm.get("checks")),
                "proof": as_list(fm.get("proof")),
                "lands": lands != "false",
                "hash": hashlib.sha256(path.read_bytes()).hexdigest(),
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
        Decisions log is left out because the planner appends to it mid-run."""
        meta, body = parse_frontmatter((self.dir / "nebula.md").read_text())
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
        return f"quasar/{self.name}--{pid}"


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


def approve_nebula(neb: Nebula) -> dict:
    """Record that a person approved the nebula as it is now. Only the review page
    calls this; no command approves."""
    with neb.lock():
        _, phases, errors, _ = neb.load_spec()
        if errors:
            raise QuasarError("nebula is invalid; run `validate` for details:\n  " + "\n  ".join(errors))
        state = neb.synced_state(phases)
        state["approval"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                             "fingerprint": neb.fingerprint()}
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
    root = quasar_home() / repo_key(repo_root("."))
    if not root.exists():
        return 0
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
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


def cmd_status(args) -> int:
    neb = Nebula(args.nebula)
    _, phases, errors, _ = neb.load_spec()
    state = neb.synced_state(phases)
    if args.json:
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


def _ensure_nebula_branch(neb: Nebula, meta: dict, state: dict, base_override: str | None) -> None:
    if state.get("base_sha") and branch_exists(neb.repo, neb.branch):
        return
    base = base_override or meta.get("base") or git("rev-parse", "--abbrev-ref", "HEAD", cwd=neb.repo)
    if base == "HEAD":
        raise QuasarError("repository is on a detached HEAD; pass --base or set `base:` in nebula.md")
    base_sha = git("rev-parse", "--verify", f"{base}^{{commit}}", cwd=neb.repo)
    if not branch_exists(neb.repo, neb.branch):
        git("branch", neb.branch, base_sha, cwd=neb.repo)
    state["base"] = base
    state["base_sha"] = base_sha


@locked
def cmd_start(args) -> int:
    neb = Nebula(args.nebula)
    meta, phases, state = neb.require_valid()
    pid = args.phase
    if pid not in phases:
        raise QuasarError(f"unknown phase {pid!r}")
    ph = state["phases"][pid]
    if ph["status"] == "passed":
        raise QuasarError(f"phase {pid} already passed")
    unmet = [d for d in phases[pid]["depends_on"] if state["phases"][d]["status"] != "passed"]
    if unmet:
        raise QuasarError(f"phase {pid} depends on phases that have not passed: {', '.join(unmet)}")
    _ensure_nebula_branch(neb, meta, state, args.base)
    branch = neb.phase_branch(pid)
    worktree = neb.worktrees_dir / pid
    if not worktree.exists():
        neb.worktrees_dir.mkdir(parents=True, exist_ok=True)
        if branch_exists(neb.repo, branch):
            git("worktree", "add", str(worktree), branch, cwd=neb.repo)
        else:
            git("worktree", "add", "-b", branch, str(worktree), neb.branch, cwd=neb.repo)
    hashes = {"spec_hash": phases[pid]["hash"], "nebula_hash": neb.nebula_hash()}
    if any(ph.get(k) != v for k, v in hashes.items()):
        # Results for the old spec say nothing about the new one.
        for key in ("checked_sha", "proof_hash", "approved_sha", "fails_since_start"):
            ph.pop(key, None)
    ph.update({"status": "running", "branch": branch, "worktree": str(worktree), **hashes})
    ph.pop("note", None)
    neb.save_state(state)
    print(json.dumps({"phase": pid, "worktree": str(worktree), "branch": branch,
                      "nebula_branch": neb.branch, "spec": phases[pid]["path"],
                      "nebula_md": str(neb.dir / "nebula.md"), "lands": phases[pid]["lands"],
                      "proof": str(neb.proofs_dir / f"{pid}.md")}, indent=2))
    return 0


def _running_phase(neb: Nebula, pid: str) -> tuple[dict, dict[str, dict], dict, dict]:
    meta, phases, state = neb.require_valid()
    if pid not in phases:
        raise QuasarError(f"unknown phase {pid!r}")
    ph = state["phases"][pid]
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


def run_shell(command: str, cwd: Path, timeout: int) -> tuple[int | None, str]:
    """Run a command with no input. Returns (exit code, output); the code is None if
    it timed out. Anything it left running in its process group is killed."""
    # Output goes to a file, not a pipe: a leftover process holding a pipe open
    # would keep us waiting after the command itself had ended.
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(["bash", "-c", command], cwd=cwd, env=command_env(),
                                stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = proc.wait(timeout)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            # macOS can raise PermissionError when the group is already gone.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.kill()
            proc.wait()
        out.seek(0)
        return code, out.read().decode(errors="replace")


def print_failure(scope: str, command: str, code: int | None, lines: list[str],
                  timeout: int, tail: int) -> None:
    reason = f"timed out after {timeout}s" if code is None else f"exit {code}"
    print(f"FAIL [{scope}] {command} ({reason})")
    for line in lines[-tail:]:
        print(f"    {line}")


def run_command(scope: str, command: str, cwd: Path, timeout: int, tail: int) -> bool:
    code, output = run_shell(command, cwd, timeout)
    if code == 0:
        print(f"pass [{scope}] {command}")
        return True
    print_failure(scope, command, code, output.strip().splitlines(), timeout, tail)
    return False


def cmd_check(args) -> int:
    neb = Nebula(args.nebula)
    with neb.lock():
        meta, phases, _, started = _running_phase(neb, args.phase)
    phase, wt = phases[args.phase], Path(started["worktree"])
    dirty = git("status", "--porcelain", "--untracked-files=no", cwd=wt)
    if dirty:
        print("fail: worktree has uncommitted changes to tracked files; commit before checking")
        print(dirty)
        return EXIT_FAIL
    head = git("rev-parse", "HEAD", cwd=wt)
    checks = [("nebula", c) for c in as_list(meta.get("checks"))] + \
             [("phase", c) for c in phase["checks"]]
    timeout = int(meta.get("timeout", DEFAULT_TIMEOUT))
    proof = None
    # The lock is not held here: commands can be slow, and other phases keep moving.
    with clean_checkout(neb, args.phase, head) as checkout:
        ok = all(run_command("setup", c, checkout, timeout, args.tail)
                 for c in as_list(meta.get("setup")))
        if ok:
            # Run every check, even after a failure, so the coder sees them all.
            ok = all([run_command(scope, c, checkout, timeout, args.tail) for scope, c in checks])
            if not checks:
                print("no command checks defined")
        if ok:
            proof = run_proof(phase, checkout, head, timeout, args.tail)
    with neb.lock():
        # Reload: other phases, or this one, may have changed in the meantime.
        _, _, state, ph = _running_phase(neb, args.phase)
        if any(ph.get(k) != started.get(k) for k in ("spec_hash", "nebula_hash")):
            raise QuasarError("the spec changed while checks were running; run `check` again")
        count(ph, "checks")
        if proof is None:
            ph.pop("checked_sha", None)
            ph.pop("proof_hash", None)
            neb.save_state(state)
            return EXIT_FAIL
        neb.proofs_dir.mkdir(parents=True, exist_ok=True)
        (neb.proofs_dir / f"{args.phase}.md").write_bytes(proof.encode())
        ph["checked_sha"] = head
        ph["proof_hash"] = hashlib.sha256(proof.encode()).hexdigest()
        neb.save_state(state)
    print(f"ok: all checks pass and proof captured at {head[:10]}")
    print(f"proof: {neb.proofs_dir / (args.phase + '.md')}")
    return 0


def run_proof(phase: dict, checkout: Path, head: str, timeout: int, tail: int) -> str | None:
    """Run the phase's proof commands in a checkout of `head`. Returns the proof
    document, or None if a command failed or changed the checked-out code."""
    parts = [f"# Proof: {phase['title']}", "", f"Commit: `{head}`", ""]
    ok = True
    for command in phase["proof"]:
        code, output = run_shell(command, checkout, timeout)
        lines = ANSI_RE.sub("", output).rstrip().splitlines()
        kept = lines[:PROOF_KEEP_LINES]
        if len(lines) > len(kept):
            kept.append(f"... ({len(lines) - len(kept)} more lines)")
        parts += [f"## `{command}`", "", f"exit {code}", "", "````text", *kept, "````", ""]
        if code == 0:
            print(f"proof [0] {command}")
        else:
            ok = False
            print_failure("proof", command, code, lines, timeout, tail)
    changed = git("status", "--porcelain", "--untracked-files=no", cwd=checkout)
    if changed:
        ok = False
        print("FAIL [proof] setup, check or proof commands changed tracked files; "
              "they must leave the code as committed:")
        print(changed)
    if git("rev-parse", "HEAD", cwd=checkout) != head:
        ok = False
        print("FAIL [proof] setup, check or proof commands moved the checkout to another commit")
    return "\n".join(parts) if ok else None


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
    base = git("merge-base", neb.branch, sha, cwd=neb.repo)
    proc = subprocess.run(
        ["git", "diff", "--binary", "--full-index", "--no-renames", "--no-color",
         "--no-ext-diff", "--no-textconv", "--submodule=short", "--ignore-submodules=none",
         "--diff-algorithm=myers", "--unified=0", "--inter-hunk-context=0",
         "--src-prefix=a/", "--dst-prefix=b/", base, sha],
        cwd=neb.repo, capture_output=True)
    if proc.returncode != 0:
        raise QuasarError("git diff failed:\n" + proc.stderr.decode(errors="replace").strip())
    # Lines of file content start with ' ', '+' or '-', so these match only headers.
    return re.sub(rb"(?m)^@@ .*$", b"@@", re.sub(rb"(?m)^index .*\n", b"", proc.stdout))


def resolve_on_branch(neb: Nebula, ph: dict, ref: str) -> str:
    sha = git("rev-parse", "--verify", f"{ref}^{{commit}}", cwd=neb.repo)
    if not is_ancestor(neb.repo, sha, ph["branch"]):
        raise QuasarError(f"{ref} is not on {ph['branch']}")
    return sha


@locked
def cmd_review(args) -> int:
    report = None
    if args.report is not None:
        try:
            report = Path(args.report).read_text()
        except (OSError, UnicodeDecodeError) as e:
            raise QuasarError(f"cannot read the review report {args.report}: {e}")
    neb = Nebula(args.nebula)
    _, _, state, ph = _running_phase(neb, args.phase)
    sha = resolve_on_branch(neb, ph, args.sha)
    if args.verdict == "pass":
        if ph.get("checked_sha") != sha:
            raise QuasarError(f"checks and proof have not passed at {sha[:10]}; run `check` first")
        verified_proof(neb, args.phase, ph, sha)
        ph["approved_sha"] = sha
    else:
        count(ph, "failed_reviews")
        ph["fails_since_start"] = ph.get("fails_since_start", 0) + 1
    neb.save_state(state)
    if report is not None:
        neb.reviews_dir.mkdir(parents=True, exist_ok=True)
        (neb.reviews_dir / f"{args.phase}.md").write_text(
            f"Verdict: {args.verdict} at {sha}\n\n{report}")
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


@locked
def cmd_land(args) -> int:
    neb = Nebula(args.nebula)
    _, phases, state, ph = _running_phase(neb, args.phase)
    lands = phases[args.phase]["lands"]
    head = git("rev-parse", ph["branch"], cwd=neb.repo)
    sha = resolve_on_branch(neb, ph, args.sha)
    if sha != head:
        raise QuasarError(f"{sha[:10]} is not the head of {ph['branch']} ({head[:10]}); "
                          "only the branch head can land")
    if lands and not is_ancestor(neb.repo, neb.branch, head):
        count(ph, "rebases")
        neb.save_state(state)
        print(f"behind: {ph['branch']} does not contain the latest {neb.branch}. "
              f"Rebase it onto {neb.branch}, run `check` again, then land the new commit.")
        return EXIT_BEHIND
    if ph.get("checked_sha") != head:
        raise QuasarError(f"checks and proof have not passed at {head[:10]}; run `check` first")
    verified_proof(neb, args.phase, ph, head)
    approved = ph.get("approved_sha")
    if approved != head:
        # A clean rebase keeps an approval only when the phase's changes are identical.
        if not approved or phase_changes(neb, approved) != phase_changes(neb, head):
            print(f"review: {head[:10]} has not been approved"
                  + (f" and its changes differ from those approved at {approved[:10]}"
                     if approved else "") + ". Review it, then `review` and `land` again.")
            return EXIT_REVIEW
        ph["approved_sha"] = head
    if not lands:
        # Throwaway work: the phase passes on its proof, and its commits stay on
        # its own local branch, off the nebula branch and out of every pull request.
        ph.update({"status": "passed", "commit": head, "landed": False})
        if args.note:
            ph["note"] = args.note
        neb.save_state(state)
        git("worktree", "remove", "--force", ph["worktree"], cwd=neb.repo, check=False)
        print(f"ok: {args.phase} passed without landing. Its work stays on {ph['branch']}; "
              f"{neb.branch} is unchanged")
        return 0
    # Fast-forward the nebula branch by moving the ref directly. That is only safe
    # while no working tree has the branch checked out.
    checked_out = [l.split(" ", 1)[1] for l in
                   git("worktree", "list", "--porcelain", cwd=neb.repo).splitlines()
                   if l.startswith("branch ")]
    if f"refs/heads/{neb.branch}" in checked_out:
        raise QuasarError(f"{neb.branch} is checked out in a working tree; switch that tree "
                          "to another branch so the scheduler can advance it")
    git("update-ref", f"refs/heads/{neb.branch}", head, git("rev-parse", neb.branch, cwd=neb.repo),
        cwd=neb.repo)
    order = 1 + max((p.get("merge_index", 0) for p in state["phases"].values()), default=0)
    ph.update({"status": "passed", "commit": head, "merge_index": order})
    if args.note:
        ph["note"] = args.note
    neb.save_state(state)
    # The phase branch stays: it marks where this phase ends on the nebula branch,
    # which is the head of its pull request when PRs are stacked.
    git("worktree", "remove", "--force", ph["worktree"], cwd=neb.repo, check=False)
    print(f"ok: {neb.branch} -> {head[:10]} ({args.phase} passed, #{order} in the stack)")
    return 0


@locked
def cmd_set(args) -> int:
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
    neb.save_state(state)
    print(f"ok: {args.phase} -> {args.status}")
    return 0


def stack_entries(neb: Nebula, phases: dict[str, dict], state: dict) -> list[dict]:
    """Passed phases in the order they landed on the nebula branch, each based on
    the one before. Phases that passed without landing are left out. Raises if
    the branches no longer line up."""
    passed = sorted((pid for pid, ph in state["phases"].items()
                     if ph.get("status") == "passed" and pid in phases and ph.get("landed", True)),
                    key=lambda pid: state["phases"][pid].get("merge_index", 0))
    entries, base, prev_commit = [], state.get("base"), state.get("base_sha")
    for i, pid in enumerate(passed, 1):
        ph = state["phases"][pid]
        branch = ph.get("branch") or neb.phase_branch(pid)
        # `clean --all` deletes phase branches, but their commits stay on the nebula branch.
        ref = branch if branch_exists(neb.repo, branch) else ph["commit"]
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
    entries = stack_entries(neb, phases, state)
    unfinished = [pid for pid, ph in state["phases"].items() if ph["status"] != "passed"]
    not_landed = [pid for pid, ph in state["phases"].items()
                  if ph["status"] == "passed" and not ph.get("landed", True)]
    print(json.dumps({"mode": meta.get("pr", "stacked"), "base": state.get("base"),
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
    out, fence = [], None
    for line in body.splitlines():
        m = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if m and fence is None:
            fence = m.group(1)
        elif m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
            fence = None
        elif fence is None and re.match(r"^#{1,5}\s", line):
            line = "#" + line
        out.append(line)
    return "\n".join(out).strip()


def _command_block(label: str, commands: list[str]) -> str:
    if not commands:
        return ""
    fence = "```"
    while any(fence in c for c in commands):
        fence += "`"
    return f"**{label}**\n\n{fence}bash\n" + "\n".join(commands) + f"\n{fence}\n"


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def nebula_document(neb: Nebula) -> tuple[str, str]:
    """The whole nebula as one markdown document for a person to read and review.
    Returns (title, markdown)."""
    nebula_md = neb.dir / "nebula.md"
    if not nebula_md.exists():
        raise QuasarError(f"missing {nebula_md}")
    meta, phases, errors, warnings = neb.load_spec()
    state = neb.synced_state(phases)
    try:
        body = parse_frontmatter(nebula_md.read_text())[1]
    except QuasarError:
        body = nebula_md.read_text()
    order = sorted(phases, key=lambda p: phases[p]["file"])
    status = {pid: state["phases"].get(pid, {}).get("status", "pending") for pid in order}
    counts = [f"{sum(1 for s in status.values() if s == key)} {STATUS_LABELS[key].lower()}"
              for key in STATUSES if key in status.values()]
    facts = [f"`{neb.name}`", f"{len(order)} phase{'' if len(order) == 1 else 's'}"
             + (f" ({', '.join(counts)})" if counts else "")]
    base = state.get("base") or meta.get("base")
    if base:
        facts.append(f"base `{base}`")
    facts.append(f"pull requests: {meta.get('pr', 'stacked')}")

    title = meta.get("title", neb.name)
    out = [f"# {title}", "", " · ".join(facts), ""]
    if errors or warnings:
        out += ["> **The spec has errors.** Run `validate` after fixing them." if errors else
                "> **`validate` has warnings.**", ">"]
        out += [f"> - {'error' if m in errors else 'warning'}: {m}" for m in errors + warnings]
        out.append("")

    if order:
        out += ["## Phases", "", "| # | Phase | Depends on | Status |", "| --- | --- | --- | --- |"]
        for i, pid in enumerate(order, 1):
            deps = ", ".join(f"`{d}`" for d in phases[pid]["depends_on"]) or "none"
            label = STATUS_LABELS[status[pid]] + ("" if phases[pid]["lands"] else ", does not land")
            out.append(f"| {i} | {_cell(phases[pid]['title'])} (`{pid}`) | {deps} | {label} |")
        out.append("")

    out += [body.strip(), ""]
    run = "".join(block + "\n" for block in (
        _command_block("Setup, run in each clean checkout", as_list(meta.get("setup"))),
        _command_block("Checks, run after every phase", as_list(meta.get("checks")))) if block)
    if run:
        out += ["## Commands", "", run.strip(), ""]
    if meta.get("timeout"):
        out += [f"Each command may take up to {meta['timeout']} seconds.", ""]

    for i, pid in enumerate(order, 1):
        ph, st = phases[pid], state["phases"].get(pid, {})
        deps = ", ".join(f"`{d}`" for d in ph["depends_on"]) or "none"
        line = f"`{pid}` · {STATUS_LABELS[status[pid]]} · depends on {deps}"
        if not ph["lands"]:
            line += " · does not land (throwaway work, kept out of the pull requests)"
        if st.get("commit"):
            line += f" · commit `{st['commit'][:10]}`"
        out += ["---", "", f"## Phase {i}: {ph['title']}", "", line, ""]
        try:
            phase_body = parse_frontmatter(Path(ph["path"]).read_text())[1]
        except QuasarError:
            phase_body = ""
        out += [_demote_headings(phase_body), ""]
        for block in (_command_block("Checks", ph["checks"]), _command_block("Proof", ph["proof"])):
            if block:
                out += [block]
        if st.get("note"):
            out += [f"**{'Handoff' if status[pid] == 'passed' else 'Note'}:** {st['note']}", ""]
    return title, "\n".join(out).rstrip() + "\n"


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


def _viewer(neb: Nebula):
    """The view module, after making sure the nebula exists."""
    if not (neb.dir / "nebula.md").exists():
        raise QuasarError(f"missing {neb.dir / 'nebula.md'}")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import view
    return view


def cmd_view(args) -> int:
    neb = Nebula(args.nebula)
    view = _viewer(neb)
    live = view.running(neb)
    if args.stop:
        if live:
            os.kill(live["pid"], signal.SIGTERM)
        print("ok: viewer stopped" if live else "ok: viewer was not running")
        return 0
    if args.foreground:
        view.serve(neb, lambda: nebula_document(neb), port=args.port)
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
    neb = Nebula(args.nebula)
    view = _viewer(neb)
    try:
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


@locked
def cmd_clean(args) -> int:
    neb = Nebula(args.nebula)
    state = neb.load_state()
    for pid, ph in state["phases"].items():
        if ph.get("worktree") and Path(ph["worktree"]).exists():
            git("worktree", "remove", "--force", ph["worktree"], cwd=neb.repo, check=False)
        branch = ph.get("branch")
        if args.all and branch and branch_exists(neb.repo, branch):
            git("branch", "-D", branch, cwd=neb.repo, check=False)
    shutil.rmtree(neb.checkouts_dir, ignore_errors=True)   # left by interrupted checks
    git("worktree", "prune", cwd=neb.repo, check=False)
    print("ok: worktrees and phase branches removed" if args.all else
          "ok: worktrees removed; phase branches kept")
    return 0


# --------------------------------------------------------------------------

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

    sp = sub.add_parser("list", help="list nebulas for the current repository")
    sp.set_defaults(func=cmd_list)
    add("dir", cmd_dir, "print (and create) the nebula's directory")
    add("validate", cmd_validate, "check the spec: required sections, ids, dependencies, cycles")
    add("ready", cmd_ready, "print phases whose dependencies have all passed")
    sp = add("status", cmd_status, "show every phase's status")
    sp.add_argument("--json", action="store_true")
    sp = add("start", cmd_start, "create (or reuse) the phase's worktree and mark it running", phase=True)
    sp.add_argument("--base", help="base branch for the nebula branch (first start only)")
    sp = add("check", cmd_check, "run checks and capture proof in a clean checkout of the phase's commit", phase=True)
    sp.add_argument("--tail", type=int, default=60, help="lines of output to show per failing check")
    sp = add("review", cmd_review, "record a reviewer's verdict on a commit (exit 5: review cap reached)",
             phase=True)
    sp.add_argument("sha")
    sp.add_argument("verdict", choices=["pass", "fail"])
    sp.add_argument("--report", metavar="FILE",
                    help="the reviewer's full report; saved as reviews/<phase>.md once the "
                         "verdict is recorded")
    sp.description = ("Record a reviewer's verdict. pass needs checks and proof passed at the sha "
                      f"and approves it. Exit 0; exit {EXIT_CAP} on a fail once the phase has "
                      f"failed {REVIEW_CAP} reviews under its current spec; exit 1 on errors.")
    sp = add("land", cmd_land, "pass the phase: fast-forward the nebula branch to its checked, "
             "approved head (exit 3: rebase; exit 4: needs review)", phase=True)
    sp.add_argument("sha", help="the phase branch's head")
    sp.add_argument("--note", help="handoff note for dependent phases")
    sp.description = ("Pass the phase and fast-forward the nebula branch to it (or, for lands: "
                      f"false, record the pass). Exit 0: passed; {EXIT_BEHIND}: rebase onto the "
                      f"nebula branch, check, land again; {EXIT_REVIEW}: the sha needs a review; "
                      "1: not running, spec changed, not the branch head, or not checked.")
    sp = add("set", cmd_set, "set a phase's status (pending, running, spec-defect)", phase=True)
    sp.add_argument("status", choices=[s for s in STATUSES if s != "passed"])
    sp.add_argument("--note")
    sp = add("summary", cmd_summary, "print a markdown pull request body for the nebula, or one phase")
    sp.add_argument("--phase", help="body for this phase's PR in a stack")
    sp = add("render", cmd_render, "print the whole nebula as one markdown document for review")
    sp.add_argument("--out", help="write the document to this file and print its path")
    sp = add("view", cmd_view, "open the nebula in the browser as a page you can comment on")
    sp.add_argument("--no-open", action="store_true", help="print the address without opening a browser")
    sp.add_argument("--stop", action="store_true", help="stop the viewer")
    sp.add_argument("--foreground", action="store_true", help="serve from this process until stopped")
    sp.add_argument("--port", type=int, default=0, help="port to serve on (default: any free port)")
    sp = add("comments", cmd_comments, "print the open review comments, or answer them")
    sp.add_argument("--all", action="store_true", help="include resolved comments")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--reply", nargs=2, metavar=("ID", "TEXT"), help="add a reply to a comment")
    sp.add_argument("--resolve", metavar="ID", help="mark a comment resolved")
    add("stack", cmd_stack, "print the passed phases in stack order, each with its PR base")
    sp = add("clean", cmd_clean, "remove the nebula's worktrees (phase branches are kept)")
    sp.add_argument("--all", action="store_true", help="also delete every phase branch, including unfinished work")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except QuasarError as e:
        print(f"error: {e}", file=sys.stderr)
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
