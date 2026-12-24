"""Where nebulas live and what they hold: the Nebula class with its spec, state and lock.

Also their dependency graph, approval, ready phases, whether a phase is still
running as recorded, the counts kept per phase and the coder runtime a run is
fixed to."""

from __future__ import annotations

import contextlib
import fcntl
import functools
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from quasar_core import core
from quasar_core import gitops
from quasar_core import spectext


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
    return sorted(p for p in root.iterdir() if p.is_dir() and p.name not in core.RESERVED)


MAX_WORTH_REVIEWING = 5


def worth_reviewing_warnings(text: str) -> list[str]:
    """What is wrong with the text of a `## Decisions worth reviewing` section."""
    where = "nebula.md: '## Decisions worth reviewing'"
    entries = spectext.worth_reviewing(text)
    if not entries:
        return [f"{where} has no entries; leave the section out when nothing qualifies"]
    out = []
    if len(entries) > MAX_WORTH_REVIEWING:
        out.append(f"{where} has {len(entries)} entries; keep the {MAX_WORTH_REVIEWING} that matter "
                   "most and leave the rest to Decisions")
    for name, values in entries:
        missing = [f"'{label}:'" for label in spectext.WORTH_REVIEWING_LABELS if not values.get(label)]
        if missing:
            out.append(f"{where}: {name!r} has nothing for {', '.join(missing)}")
    return out


def fixed_hash(text: str) -> str:
    """Hash of everything in the nebula.md `text` that is fixed while a phase runs.
    Decisions and Decisions worth reviewing are left out because the planner adds
    to them mid-run, and `pr` because the PR shape only matters once every phase
    has passed."""
    meta, body = spectext.parse_frontmatter(text)
    meta = {k: v for k, v in meta.items() if k != "pr"}
    fixed = {k: v for k, v in spectext.sections(body).items()
             if k not in ("decisions", spectext.WORTH_REVIEWING)}
    return hashlib.sha256(json.dumps([meta, fixed], sort_keys=True).encode()).hexdigest()


class Nebula:
    def __init__(self, name: str, cwd: str | Path = ".", repo: str | Path | None = None):
        """The nebula `name` of the repository `cwd` is in. A caller that knows the repository's
        main working tree, as `gitops.repo_root` gives it, passes it as `repo`, and git isn't run."""
        if not core.NAME_RE.match(name):
            raise core.QuasarError(f"nebula name {name!r} must be lowercase letters, digits and '-'")
        if name in core.RESERVED:
            raise core.QuasarError(f"the name {name!r} is reserved for {name}; choose another nebula name")
        self.name = name
        self.repo = gitops.repo_root(cwd) if repo is None else Path(repo)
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
        from quasar_core import check_lint as lint
        nebula_md = self.dir / "nebula.md"
        meta: dict = {}
        if not nebula_md.exists():
            errors.append(f"missing {nebula_md}")
        else:
            try:
                meta, body = spectext.parse_frontmatter(nebula_md.read_text())
                secs = spectext.sections(body)
                if "goal" not in secs:
                    errors.append("nebula.md: missing '## Goal' section")
                if meta.get("pr", "stacked") not in core.PR_MODES:
                    errors.append(f"nebula.md: 'pr' must be one of {', '.join(core.PR_MODES)}")
                if not re.fullmatch(r"[1-9][0-9]{0,5}", str(meta.get("timeout", core.DEFAULT_TIMEOUT))):
                    errors.append("nebula.md: 'timeout' must be a whole number of seconds "
                                  "from 1 to 999999")
                if spectext.WORTH_REVIEWING in secs:
                    warnings += worth_reviewing_warnings(secs[spectext.WORTH_REVIEWING])
                warnings += lint.warnings("nebula.md", "checks", spectext.as_list(meta.get("checks")), "nebula")
            except core.QuasarError as e:
                errors.append(f"nebula.md: {e}")
        phases: dict[str, dict] = {}
        files = self.phase_files()
        if not files:
            errors.append(f"no phase files in {self.phases_dir}")
        for path in files:
            rel = path.name
            try:
                fm, body = spectext.parse_frontmatter(path.read_text())
            except core.QuasarError as e:
                errors.append(f"{rel}: {e}")
                continue
            pid = fm.get("id")
            if not isinstance(pid, str) or not core.NAME_RE.match(pid):
                errors.append(f"{rel}: 'id' must be lowercase letters, digits and '-'")
                continue
            if pid in phases:
                errors.append(f"{rel}: duplicate id {pid!r} (also in {phases[pid]['file']})")
                continue
            secs = spectext.sections(body)
            for required in ("goal", "done when"):
                if required not in secs or not secs[required]:
                    errors.append(f"{rel}: missing or empty '## {required.capitalize()}' section")
            if not spectext.as_list(fm.get("proof")):
                errors.append(f"{rel}: 'proof' needs at least one command whose output shows "
                              "the phase working")
            proof_labels = spectext.as_list(fm.get("proof_labels"))
            if len(proof_labels) > 64 or len(set(proof_labels)) != len(proof_labels) or any(
                    not re.fullmatch(r"[a-z][a-z0-9-]{0,79}", label) for label in proof_labels):
                errors.append(f"{rel}: 'proof_labels' must have up to 64 unique scenario labels")
            lands = str(fm.get("lands", "true")).lower()
            if lands not in ("true", "false"):
                errors.append(f"{rel}: 'lands' must be true or false")
            for recommended in ("context", "contracts", "out of scope"):
                if recommended not in secs:
                    warnings.append(f"{rel}: no '## {recommended.capitalize()}' section")
            for kind in ("checks", "proof"):
                warnings += lint.warnings(rel, kind, spectext.as_list(fm.get(kind)), "phase")
            phases[pid] = {
                "id": pid,
                "file": rel,
                "path": str(path),
                "title": fm.get("title", pid),
                "depends_on": spectext.as_list(fm.get("depends_on")),
                "checks": spectext.as_list(fm.get("checks")),
                "proof": spectext.as_list(fm.get("proof")),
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
        """The `fixed_hash` of nebula.md as it is now."""
        return fixed_hash((self.dir / "nebula.md").read_text())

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
            raise core.QuasarError("nebula is invalid; run `validate` for details:\n  " + "\n  ".join(errors))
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
            raise core.QuasarError(f"branch {branch} has conflicting ownership (recorded: {labels}); "
                                   "resolve the branch ownership records before retrying")
        if not allow_new or branch in branches:
            raise core.QuasarError(f"branch {branch} has no recorded owner; "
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


class SpecChanged(core.QuasarError):
    pass


def approve_nebula(neb: Nebula, seen: str) -> dict:
    """Record that a person approved the nebula as they saw it: `seen` is the
    fingerprint the review page showed, and the spec must still match it. Only the
    review page calls this; no command approves."""
    with neb.lock():
        _, phases, errors, _ = neb.load_spec()
        if errors:
            raise core.QuasarError("nebula is invalid; run `validate` for details:\n  " + "\n  ".join(errors))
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


def locked(func):
    """Run a whole command while holding the nebula's state lock."""
    @functools.wraps(func)
    def wrapper(args) -> int:
        with Nebula(args.nebula).lock():
            return func(args)
    return wrapper


def phase_handoff(neb: Nebula, phase: dict, ph: dict) -> dict:
    pid = phase["id"]
    return {"phase": pid, "worktree": ph.get("worktree"), "branch": ph["branch"],
            **({"coder_runtime": "sbx"} if ph.get("sbx_guest") else {}),
            "nebula_branch": neb.branch, "spec": phase["path"],
            "nebula_md": str(neb.dir / "nebula.md"), "lands": phase["lands"],
            "proof": str(neb.proofs_dir / f"{pid}.md"), "scratch": str(neb.scratch_dir)}


def _running_phase(neb: Nebula, pid: str) -> tuple[dict, dict[str, dict], dict, dict]:
    meta, phases, state = neb.require_valid()
    if pid not in phases:
        raise core.QuasarError(f"unknown phase {pid!r}; restore its phase spec if it was removed")
    ph = state["phases"][pid]
    if ph.get("restart_pending"):
        raise core.QuasarError(f"phase {pid} restart is pending; run `start` again")
    if ph["status"] != "running":
        raise core.QuasarError(f"phase {pid} is {ph['status']}, not running")
    if ph.get("spec_hash") != phases[pid]["hash"]:
        raise core.QuasarError(
            f"phase file {phases[pid]['file']} changed after the phase started. Coders may not "
            "edit their spec. If this was a deliberate spec fix, run `start` again to accept it.")
    if ph.get("nebula_hash") != neb.nebula_hash():
        raise core.QuasarError(
            "nebula.md changed after the phase started (only Decisions and Decisions worth "
            "reviewing may). If this was a deliberate spec fix, run `start` again to accept it.")
    claims = neb.branch_claims()
    neb.require_branch_owner(claims, neb.branch)
    branch = ph.get("branch")
    if not branch:
        raise core.QuasarError(f"phase {pid} has no recorded branch; recover its ownership record before retrying")
    neb.require_branch_owner(claims, branch, pid)
    if ph.get("cleaned_branch") == branch:
        raise core.QuasarError(f"phase {pid} was explicitly cleaned; run `start` again")
    return meta, phases, state, ph


def count(ph: dict, key: str) -> int:
    """Add one to a phase's running count of `key` and return the new value."""
    counts = ph.setdefault("counts", {})
    for k in core.COUNTS:
        counts.setdefault(k, 0)
    counts[key] += 1
    return counts[key]


def coder_runtime() -> str:
    runtime = os.environ.get("QUASAR_CODER_RUNTIME", "trusted")
    if runtime not in ("trusted", "sbx"):
        raise core.QuasarError("Set QUASAR_CODER_RUNTIME to trusted or sbx.")
    return runtime


def run_runtime(state: dict, *, new: bool = False) -> str:
    requested = os.environ.get("QUASAR_CODER_RUNTIME")
    saved = state.get("coder_runtime")
    if saved is None:
        saved = coder_runtime() if new and not state.get("base_sha") else "trusted"
    if saved not in ("trusted", "sbx") or (requested is not None and requested != saved):
        raise core.QuasarError("Coder runtime is fixed for this run. Start a new run to switch modes.")
    return saved
