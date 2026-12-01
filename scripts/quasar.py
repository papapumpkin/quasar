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
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

STATUSES = ("pending", "running", "spec-defect", "passed")
PR_MODES = ("stacked", "single")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
EXIT_FAIL = 1      # checks failed / validation failed / generic error
EXIT_BEHIND = 3    # phase branch must be rebased onto the nebula branch
PROOF_KEEP_LINES = 200   # output lines kept per proof command
PROOF_PR_LINES = 60      # output lines shown per proof command in a PR body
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
            except QuasarError as e:
                errors.append(f"nebula.md: {e}")
        phases: dict[str, dict] = {}
        files = sorted(self.phases_dir.glob("*.md")) if self.phases_dir.exists() else []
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

    # -- state --------------------------------------------------------------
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


def ready_phases(phases: dict[str, dict], state: dict) -> list[str]:
    st = state["phases"]
    return [pid for pid in sorted(phases, key=lambda p: phases[p]["file"])
            if st.get(pid, {}).get("status") == "pending"
            and all(st.get(d, {}).get("status") == "passed" for d in phases[pid]["depends_on"])]


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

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
    for pid in sorted(state["phases"], key=lambda p: phases.get(p, {}).get("file", p)):
        ph = state["phases"][pid]
        status = ph["status"] + (" (ready)" if pid in ready else "")
        deps = ", ".join(phases.get(pid, {}).get("depends_on", [])) or "-"
        line = f"  {pid:<32} {status:<18} deps: {deps}"
        if ph.get("commit"):
            line += f"  commit {ph['commit'][:10]}"
        print(line)
        if ph.get("note"):
            print(f"      note: {ph['note']}")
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
    ph.update({"status": "running", "branch": branch, "worktree": str(worktree),
               "spec_hash": phases[pid]["hash"]})
    ph.pop("note", None)
    neb.save_state(state)
    print(json.dumps({"phase": pid, "worktree": str(worktree), "branch": branch,
                      "nebula_branch": neb.branch, "spec": phases[pid]["path"],
                      "nebula_md": str(neb.dir / "nebula.md"),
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
            f"phase file {phases[pid]['file']} changed after the phase started. Quasars may not "
            "edit their spec. If this was a deliberate spec fix, run `start` again to accept it.")
    return meta, phases, state, ph


def cmd_check(args) -> int:
    neb = Nebula(args.nebula)
    meta, phases, state, ph = _running_phase(neb, args.phase)
    wt = Path(ph["worktree"])
    dirty = git("status", "--porcelain", "--untracked-files=no", cwd=wt)
    if dirty:
        print("fail: worktree has uncommitted changes to tracked files; commit before checking")
        print(dirty)
        return EXIT_FAIL
    head = git("rev-parse", "HEAD", cwd=wt)
    commands = [("nebula", c) for c in as_list(meta.get("checks"))] + \
               [("phase", c) for c in phases[args.phase]["checks"]]
    failed = False
    for scope, command in commands:
        proc = subprocess.run(["bash", "-c", command], cwd=wt, capture_output=True, text=True)
        if proc.returncode == 0:
            print(f"pass [{scope}] {command}")
        else:
            failed = True
            output = (proc.stdout + proc.stderr).strip().splitlines()
            print(f"FAIL [{scope}] {command} (exit {proc.returncode})")
            for line in output[-args.tail:]:
                print(f"    {line}")
    if not commands:
        print("no command checks defined")
    if not failed:
        failed = not run_proof(neb, phases[args.phase], wt, head, args.tail)
    if failed:
        ph.pop("checked_sha", None)
        neb.save_state(state)
        return EXIT_FAIL
    ph["checked_sha"] = head
    neb.save_state(state)
    print(f"ok: all checks pass and proof captured at {head[:10]}")
    print(f"proof: {neb.proofs_dir / (args.phase + '.md')}")
    return 0


def run_proof(neb: Nebula, phase: dict, wt: Path, head: str, tail: int) -> bool:
    """Run the phase's proof commands and record their output as evidence.
    The file is written by this script, never by an agent, so it is exactly what
    the commands printed at `head`."""
    parts = [f"# Proof: {phase['title']}", "", f"Commit: `{head}`", ""]
    ok = True
    for command in phase["proof"]:
        proc = subprocess.run(["bash", "-c", command], cwd=wt, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        lines = ANSI_RE.sub("", proc.stdout).rstrip().splitlines()
        kept = lines[:PROOF_KEEP_LINES]
        if len(lines) > len(kept):
            kept.append(f"... ({len(lines) - len(kept)} more lines)")
        parts += [f"## `{command}`", "", f"exit {proc.returncode}", "", "````text", *kept, "````", ""]
        if proc.returncode == 0:
            print(f"proof [{proc.returncode}] {command}")
        else:
            ok = False
            print(f"FAIL [proof] {command} (exit {proc.returncode})")
            for line in lines[-tail:]:
                print(f"    {line}")
    changed = git("status", "--porcelain", "--untracked-files=no", cwd=wt)
    if changed:
        ok = False
        print("FAIL [proof] proof commands changed tracked files; they must only demonstrate:")
        print(changed)
    if ok:
        neb.proofs_dir.mkdir(parents=True, exist_ok=True)
        (neb.proofs_dir / f"{phase['id']}.md").write_text("\n".join(parts))
    return ok


def proof_for_pr(neb: Nebula, pid: str) -> str | None:
    """The recorded proof, trimmed for a pull request body."""
    path = neb.proofs_dir / f"{pid}.md"
    if not path.exists():
        return None
    out, inside, shown = [], False, 0
    for line in path.read_text().splitlines()[2:]:   # drop the '# Proof' title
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


def cmd_approve(args) -> int:
    neb = Nebula(args.nebula)
    _, _, state, ph = _running_phase(neb, args.phase)
    sha = git("rev-parse", "--verify", f"{args.sha}^{{commit}}", cwd=neb.repo)
    if not is_ancestor(neb.repo, sha, ph["branch"]):
        raise QuasarError(f"{args.sha} is not on {ph['branch']}")
    ph["approved_sha"] = sha
    neb.save_state(state)
    print(f"ok: {args.phase} approved at {sha[:10]}")
    return 0


def cmd_merge(args) -> int:
    neb = Nebula(args.nebula)
    _, _, state, ph = _running_phase(neb, args.phase)
    head = git("rev-parse", ph["branch"], cwd=neb.repo)
    if not ph.get("approved_sha"):
        raise QuasarError(f"phase {args.phase} has no reviewer approval")
    if not is_ancestor(neb.repo, neb.branch, head):
        print(f"behind: {ph['branch']} does not contain the latest {neb.branch}. "
              f"Rebase it onto {neb.branch}, run `check` again, then merge.")
        return EXIT_BEHIND
    if ph.get("checked_sha") != head:
        raise QuasarError(f"checks and proof have not passed at {head[:10]}; run `check` first")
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


def cmd_set(args) -> int:
    neb = Nebula(args.nebula)
    _, phases, errors, _ = neb.load_spec()
    state = neb.synced_state(phases)
    if args.phase not in state["phases"]:
        raise QuasarError(f"unknown phase {args.phase!r}")
    if args.status == "passed":
        raise QuasarError("use `merge` to mark a phase passed")
    ph = state["phases"][args.phase]
    ph["status"] = args.status
    if args.note is not None:
        ph["note"] = args.note
    neb.save_state(state)
    print(f"ok: {args.phase} -> {args.status}")
    return 0


def stack_entries(neb: Nebula, phases: dict[str, dict], state: dict) -> list[dict]:
    """Passed phases in the order they landed on the nebula branch, each based on
    the one before. Raises if the branches no longer line up."""
    passed = sorted((pid for pid, ph in state["phases"].items()
                     if ph.get("status") == "passed" and pid in phases),
                    key=lambda pid: state["phases"][pid].get("merge_index", 0))
    entries, base, prev_commit = [], state.get("base"), state.get("base_sha")
    for i, pid in enumerate(passed, 1):
        ph = state["phases"][pid]
        branch = ph.get("branch") or neb.phase_branch(pid)
        if not branch_exists(neb.repo, branch):
            raise QuasarError(f"branch {branch} for passed phase {pid} no longer exists")
        tip = git("rev-parse", branch, cwd=neb.repo)
        if tip != ph.get("commit"):
            raise QuasarError(f"{branch} moved after {pid} passed ({tip[:10]} != "
                              f"{str(ph.get('commit'))[:10]})")
        if prev_commit and not is_ancestor(neb.repo, prev_commit, tip):
            raise QuasarError(f"{branch} does not build on the phase before it")
        entries.append({"index": i, "phase": pid, "title": phases[pid]["title"],
                        "branch": branch, "base": base, "commit": tip, "note": ph.get("note")})
        base, prev_commit = branch, tip
    return entries


def cmd_stack(args) -> int:
    neb = Nebula(args.nebula)
    meta, phases, state = neb.require_valid()
    entries = stack_entries(neb, phases, state)
    unfinished = [pid for pid, ph in state["phases"].items() if ph["status"] != "passed"]
    print(json.dumps({"mode": meta.get("pr", "stacked"), "base": state.get("base"),
                      "nebula_branch": neb.branch, "unfinished": unfinished,
                      "entries": entries}, indent=2))
    return 0


def _phase_pr_body(neb: Nebula, meta: dict, phases: dict[str, dict], state: dict,
                   pid: str) -> None:
    entries = stack_entries(neb, phases, state)
    me = next((e for e in entries if e["phase"] == pid), None)
    if me is None:
        raise QuasarError(f"phase {pid} has not passed")
    secs = sections(parse_frontmatter(Path(phases[pid]["path"]).read_text())[1])
    title = meta.get("title", neb.name)
    print(f"Part {me['index']} of {len(entries)} of **{title}**, a stacked series. "
          f"Review and merge from the bottom up.\n")
    for heading in ("goal", "done when", "contracts"):
        if secs.get(heading):
            print(f"### {heading.capitalize()}\n\n{secs[heading]}\n")
    proof = proof_for_pr(neb, pid)
    print(f"### Proof\n\n{proof}\n" if proof else "### Proof\n\n(none recorded)\n")
    if me.get("note"):
        print(f"### Handoff\n\n{me['note']}\n")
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
        if ph.get("note"):
            line += f": {ph['note']}"
        print(line)
        proof = proof_for_pr(neb, pid)
        if proof:
            print(f"\n  <details><summary>Proof</summary>\n\n{proof}\n\n  </details>\n")
    if state.get("base_sha"):
        print(f"\nBase: `{state['base']}` at `{state['base_sha'][:10]}`")
    return 0


def cmd_clean(args) -> int:
    neb = Nebula(args.nebula)
    state = neb.load_state()
    for pid, ph in state["phases"].items():
        if ph.get("worktree") and Path(ph["worktree"]).exists():
            git("worktree", "remove", "--force", ph["worktree"], cwd=neb.repo, check=False)
        branch = ph.get("branch")
        if branch and branch_exists(neb.repo, branch) and (args.all or ph["status"] != "running"):
            git("branch", "-D", branch, cwd=neb.repo, check=False)
    git("worktree", "prune", cwd=neb.repo, check=False)
    print("ok: worktrees removed")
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
    sp = add("check", cmd_check, "run nebula-wide and phase checks in the phase worktree", phase=True)
    sp.add_argument("--tail", type=int, default=60, help="lines of output to show per failing check")
    sp = add("approve", cmd_approve, "record the reviewer's approval of a commit", phase=True)
    sp.add_argument("sha")
    sp = add("merge", cmd_merge, "fast-forward the nebula branch to a checked, approved phase", phase=True)
    sp.add_argument("--note", help="handoff note for dependent phases")
    sp = add("set", cmd_set, "set a phase's status (pending, running, spec-defect)", phase=True)
    sp.add_argument("status", choices=[s for s in STATUSES if s != "passed"])
    sp.add_argument("--note")
    sp = add("summary", cmd_summary, "print a markdown pull request body for the nebula, or one phase")
    sp.add_argument("--phase", help="body for this phase's PR in a stack")
    add("stack", cmd_stack, "print the passed phases in stack order, each with its PR base")
    sp = add("clean", cmd_clean, "remove the nebula's worktrees and finished phase branches")
    sp.add_argument("--all", action="store_true", help="also delete branches of running phases")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except QuasarError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
