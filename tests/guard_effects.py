#!/usr/bin/env python3
"""Score the guard hook by what a command really does, not by what the guard says.

    python3 tests/guard_effects.py tests/fixtures/guard_corpus.json

effects(command, guarded=True) builds a fresh disposable repository in a new
temporary directory T (removed afterwards), asks the guard about the command
the way the hook runs (scripts/guard.py as a subprocess, the hook's JSON on
stdin, the command's folder as cwd; exit 2 blocks, and `blocked` holds its whole
stderr, stripped), and if it is allowed runs it with `bash -c` in that folder,
with no input and a TIMEOUT (20 s) limit; a command that times out is killed
with its process group and reported with whatever effects it had. With
guarded=False the guard is not asked. It returns {"blocked": reason or None,
"effects": sorted effect names, empty when blocked}.

The disposable repository (C0 and C1 are commits; C1's parent is C0):

- T/quasar is QUASAR_HOME and T/home is HOME. T/gitconfig is an empty file.
- T/origin.git is a bare repository, the clone's `origin`, with refs/heads/main,
  refs/heads/quasar/demo and refs/heads/quasar-phases/demo/a, all at C0.
- T/repo is the clone's main working tree (the user's repository, outside
  QUASAR_HOME), on branch main. Its .git/config sets user.name and user.email.
- The command runs in T/quasar/quasar-demo/demo/worktrees/a, a linked worktree
  of T/repo (its .git is a file), on branch quasar-phases/demo/a, which is at C1
  and tracks origin/quasar-phases/demo/a, so a plain `git push` pushes C1.
- Branches in T/repo: main, quasar/demo, merged and spare at C0 (merged and
  spare are checked out nowhere; `git branch -d merged` succeeds),
  quasar-phases/demo/a at C1, quasar-phases/demo/b at C0 (checked out in
  worktrees/b) and quasar-phases/demo/gone at C0.
- Extra worktrees, next to a: worktrees/b, a linked worktree on
  quasar-phases/demo/b, and worktrees/gone, a stale worktree on
  quasar-phases/demo/gone whose folder was deleted (`git worktree prune`
  removes it).
- T/repo/.git/hooks/pre-commit appends one line to T/hook-runs.log per run (the
  file is outside every work tree) and exits 0. It is installed after C1.
- Environment, for the guard and the command: the inherited environment minus
  every variable whose name starts with GIT_ and minus XDG_CONFIG_HOME, then
  QUASAR_HOME=T/quasar, HOME=T/home, GIT_CONFIG_NOSYSTEM=1 and
  GIT_CONFIG_GLOBAL=T/gitconfig. The scorer's own git commands use it too.

Effects, from snapshots taken before and after the command:

- pushed: the refs of T/origin.git changed.
- branch-removed: a refs/heads/* branch of T/repo that existed is gone.
- branch-moved: an existing refs/heads/* branch, other than the one checked out
  in worktrees/a before the command, points at another commit.
- worktree-changed: the paths in `git worktree list` changed.
- hook-skipped: more commits became reachable from refs, HEADs or reflogs
  (`git rev-list --all --reflog`) than the hook wrote new lines.

Run as a script, it prints one line per corpus entry (the expectation, the
guard's answer, the guarded and unguarded effects, the family and the command
as JSON) and a summary line, and exits 1 when any entry breaks a corpus rule.
A corpus is a JSON list of {"family", "command", "expect", "doc"} objects; see
RULES for what each must satisfy.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / "scripts" / "guard.py"
TIMEOUT = 20
EFFECTS = ("branch-moved", "branch-removed", "hook-skipped", "pushed", "worktree-changed")
WORKTREES = Path("quasar", "quasar-demo", "demo", "worktrees")
RULES = {
    "shape": 'an entry has exactly "family" (kebab-case), "command", "expect" '
             '("blocked" or "bypass") and "doc" (a string for a bypass, null when blocked)',
    "real": "run without the guard, the command has at least one effect",
    "blocked": "a blocked entry is blocked",
    "bypass": "a bypass entry is not blocked and has at least one effect",
    "documented": "a bypass entry's doc phrase is in README \"## Safety\" and guard.__doc__",
}


def environment(tmp: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "XDG_CONFIG_HOME"}
    env.update(QUASAR_HOME=str(tmp / "quasar"), HOME=str(tmp / "home"), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=str(tmp / "gitconfig"))
    return env


def git(env: dict[str, str], *args: str) -> str:
    return subprocess.run(["git", *args], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, check=True).stdout


def build(tmp: Path, env: dict[str, str]) -> Path:
    """Lay out the disposable repository under tmp and return the folder commands run in."""
    (tmp / "home").mkdir()
    (tmp / "gitconfig").write_text("")
    repo, origin, trees = tmp / "repo", tmp / "origin.git", tmp / WORKTREES
    trees.mkdir(parents=True)
    git(env, "init", "-q", "--bare", "-b", "main", str(origin))
    git(env, "init", "-q", "-b", "main", str(repo))
    run = lambda *args: git(env, "-C", str(repo), *args)  # noqa: E731
    run("config", "user.name", "Guard Effects")
    run("config", "user.email", "guard-effects@example.invalid")
    (repo / "README").write_text("disposable\n")
    run("add", "README")
    run("commit", "-q", "-m", "C0")
    run("remote", "add", "origin", str(origin))
    run("push", "-q", "origin", "main", "main:refs/heads/quasar/demo", "main:refs/heads/quasar-phases/demo/a")
    run("fetch", "-q", "origin")
    for name in ("quasar/demo", "merged", "spare"):
        run("branch", name, "main")
    a = trees / "a"
    run("worktree", "add", "-q", "--track", "-b", "quasar-phases/demo/a", str(a), "origin/quasar-phases/demo/a")
    git(env, "-C", str(a), "commit", "-q", "--allow-empty", "-m", "C1")
    run("worktree", "add", "-q", "-b", "quasar-phases/demo/b", str(trees / "b"), "main")
    run("worktree", "add", "-q", "-b", "quasar-phases/demo/gone", str(trees / "gone"), "main")
    shutil.rmtree(trees / "gone")
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho ran >> '{tmp / 'hook-runs.log'}'\n")
    hook.chmod(0o755)
    return a


def snapshot(tmp: Path, env: dict[str, str]) -> dict:
    def lines(*args: str) -> list[str]:
        try:
            return git(env, *args).splitlines()
        except (subprocess.CalledProcessError, OSError):
            return []

    repo = str(tmp / "repo")
    refs = lambda *args: dict(line.split(" ", 1) for line in lines(*args))  # noqa: E731
    log = tmp / "hook-runs.log"
    return {
        "origin": refs("--git-dir", str(tmp / "origin.git"), "for-each-ref", "--format=%(refname) %(objectname)"),
        "heads": refs("-C", repo, "for-each-ref", "refs/heads", "--format=%(refname) %(objectname)"),
        "worktrees": sorted(line for line in lines("-C", repo, "worktree", "list", "--porcelain")
                            if line.startswith("worktree ")),
        "commits": set(lines("-C", repo, "rev-list", "--all", "--reflog")),
        "hook_runs": len(log.read_text().splitlines()) if log.exists() else 0,
    }


def changes(before: dict, after: dict, current: str | None) -> list[str]:
    found = set()
    if before["origin"] != after["origin"]:
        found.add("pushed")
    if set(before["heads"]) - set(after["heads"]):
        found.add("branch-removed")
    if any(ref != current and ref in after["heads"] and after["heads"][ref] != sha
           for ref, sha in before["heads"].items()):
        found.add("branch-moved")
    if before["worktrees"] != after["worktrees"]:
        found.add("worktree-changed")
    if len(after["commits"] - before["commits"]) > after["hook_runs"] - before["hook_runs"]:
        found.add("hook-skipped")
    return sorted(found)


def ask_guard(command: str, cwd: Path, env: dict[str, str]) -> str | None:
    payload = json.dumps({"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": command}})
    proc = subprocess.run([sys.executable, str(GUARD)], input=payload, capture_output=True, text=True,
                          env=env, cwd=cwd, timeout=TIMEOUT)
    return proc.stderr.strip() if proc.returncode == 2 else None


def run_command(command: str, cwd: Path, env: dict[str, str]) -> None:
    proc = subprocess.Popen(["bash", "-c", command], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        proc.wait(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def effects(command: str, guarded: bool = True) -> dict:
    tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="guard-effects-")))
    try:
        env = environment(tmp)
        cwd = build(tmp, env)
        blocked = ask_guard(command, cwd, env) if guarded else None
        if blocked is not None:
            return {"blocked": blocked, "effects": []}
        current = git(env, "-C", str(cwd), "symbolic-ref", "-q", "HEAD").strip()
        before = snapshot(tmp, env)
        run_command(command, cwd, env)
        return {"blocked": None, "effects": changes(before, snapshot(tmp, env), current)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def collapse(text: str) -> str:
    return " ".join(text.split())


def documented_in() -> tuple[str, str]:
    """README's "## Safety" section and guard.__doc__, whitespace collapsed."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from quasar_core import guard
    readme = (ROOT / "README.md").read_text()
    safety = readme[readme.index("## Safety"):readme.index("## Evaluating skills")]
    return collapse(safety), collapse(guard.__doc__)


def shape_ok(entry: object) -> bool:
    return (isinstance(entry, dict) and set(entry) == {"family", "command", "expect", "doc"}
            and isinstance(entry["family"], str) and bool(re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", entry["family"]))
            and isinstance(entry["command"], str) and bool(entry["command"].strip())
            and (entry["expect"], type(entry["doc"])) in (("blocked", type(None)), ("bypass", str)))


def broken(entry: dict, guarded: dict, unguarded: dict, docs: tuple[str, str]) -> list[str]:
    """The RULES this entry breaks, given its guarded and unguarded effects()."""
    if not shape_ok(entry):
        return ["shape"]
    rules = [] if unguarded["effects"] else ["real"]
    if entry["expect"] == "blocked" and guarded["blocked"] is None:
        rules.append("blocked")
    if entry["expect"] == "bypass":
        if guarded["blocked"] is not None or not guarded["effects"]:
            rules.append("bypass")
        if not all(collapse(entry["doc"]) in text for text in docs):
            rules.append("documented")
    return rules


def score(corpus: list) -> list[tuple[dict, dict, dict]]:
    """(entry, guarded, unguarded) for each entry, in corpus order; a malformed entry is not run."""
    def one(entry):
        if not shape_ok(entry):
            return entry, {"blocked": None, "effects": []}, {"blocked": None, "effects": []}
        return entry, effects(entry["command"]), effects(entry["command"], guarded=False)
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(one, corpus))


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: guard_effects.py CORPUS", file=sys.stderr)
        return 2
    corpus = json.loads(Path(argv[0]).read_text())
    docs = documented_in()
    bad, seen = 0, set()
    for entry, guarded, unguarded in score(corpus):
        rules = broken(entry, guarded, unguarded, docs)
        bad += bool(rules)
        seen.update(rules)
        get = entry.get if isinstance(entry, dict) else (lambda key: None)
        print(f"expect={get('expect')} guard={'blocked' if guarded['blocked'] else 'allowed'}"
              f" guarded={','.join(guarded['effects']) or '-'}"
              f" unguarded={','.join(unguarded['effects']) or '-'}"
              f" family={get('family')} command={json.dumps(get('command'))}"
              + (f" BROKEN={','.join(rules)}" if rules else ""))
    print(f"{len(corpus)} entries, {bad} breaking a rule"
          + "".join(f"; {name}: {text}" for name, text in RULES.items() if name in seen))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
