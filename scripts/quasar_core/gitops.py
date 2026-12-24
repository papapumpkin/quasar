"""Git helpers: running git, refs and branches, worktrees and an in-progress rebase."""

from __future__ import annotations

import contextlib
import contextvars
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from quasar_core import core


_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar("git_deadline", default=None)


@contextlib.contextmanager
def deadline(at: float):
    """End every git command this thread runs meanwhile once time.monotonic() reaches `at`, with
    subprocess.TimeoutExpired. Without this, git may take as long as it needs. A deadline
    inside another never extends the outer one."""
    outer = _deadline.get()
    token = _deadline.set(at if outer is None else min(at, outer))
    try:
        yield
    finally:
        _deadline.reset(token)


def run_git(*args: str, cwd: str | Path, env: dict | None = None, **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run(["git", *args], cwd=cwd, env=env, **kwargs), started with
    posix_spawn instead of fork when it can be. Python forks for a child given a
    cwd or found by bare name, and forking a large process costs more than git
    itself, so git gets its folder with -C and its absolute path from the PATH
    subprocess.run would search. posix_spawn also needs close_fds=False: Python
    makes its file descriptors non-inheritable, so git still inherits only those
    made inheritable on purpose. A missing folder, or no git on that PATH, takes
    plain subprocess.run, which raises or fails as it always did."""
    if (at := _deadline.get()) is not None:
        kwargs.setdefault("timeout", max(0, at - time.monotonic()))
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
        raise core.QuasarError(f"git {' '.join(args)} failed:\n{proc.stderr.strip()}")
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


def _is_repo_worktree(repo: Path, worktree: Path) -> bool:
    return (worktree.is_dir()
            and git("rev-parse", "--show-toplevel", cwd=worktree, check=False) == str(worktree.resolve())
            and git_common_dir(worktree).resolve() == git_common_dir(repo).resolve())


@contextlib.contextmanager
def worktree_index_without_flags(worktree: str):
    """Use a private copy of the index when Git could otherwise hide tracked edits."""
    def run(*args: str, env: dict | None = None, data: bytes | None = None) -> bytes:
        proc = run_git("--no-optional-locks", *args, cwd=worktree, env=env, input=data,
                       capture_output=True)
        if proc.returncode:
            raise core.QuasarError(f"git {' '.join(args)} failed:\n"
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
