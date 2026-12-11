"""Paired task evals: an agent does real tasks in fixture copies, without and with the skill.

Behind `tasks`: the tasks file, the arms, the trials and their checks, and the report.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, NamedTuple

from quasar_core.skilleval import common
from quasar_core.skilleval import modelcall


TASKS_VERSION = 1
TASKS_RESULTS_KEYS = ("version", "method", "skill", "skill_sha256", "tasks_file", "tasks_sha256", "model",
                      "trials", "cost_usd", "cost_usd_total", "arms", "results", "summary")
RUN_KEYS = ("passed", "tampered", "error", "cost_usd", "cached", "seconds", "turns", "skill_loaded")
SUMMARY_KEYS = ("pass_at_k", "pass_hat_k", "mean_cost_usd", "mean_seconds", "load_rate")
# How a trial is run (see run_trial). Part of every trial's cache key, so a change to the
# runner never reuses runs made under the old one.
TASK_RUNNER = "tasks-1"
DEFAULT_CHECK_TIMEOUT = 300
# Result subtypes that mean the agent stopped at a limit it was given: its work is checked as it stands.
LIMIT_SUBTYPES = ("error_max_turns", "error_max_budget_usd")
NEUTRAL_GIT = {"user.name": "dev", "user.email": "dev@localhost", "commit.gpgsign": "false",
               "core.hooksPath": "/dev/null"}


class Task(NamedTuple):
    """One task of a tasks file, its directories resolved against the file's."""
    id: str
    prompt: str
    fixture: Path
    check: str
    check_files: Path | None
    protect: list[str]
    timeout: float


def load_tasks(path: Path) -> list[Task]:
    """The tasks of a tasks file. Raises InputError saying what is wrong."""
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise common.InputError(f"{path}: can't read tasks ({e.strerror or e})") from None
    except ValueError as e:
        raise common.InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict) or doc.get("version") != TASKS_VERSION or not isinstance(doc.get("tasks"), list):
        raise common.InputError(f"{path}: not a version {TASKS_VERSION} tasks file with a 'tasks' list")
    if not doc["tasks"]:
        raise common.InputError(f"{path}: the tasks list is empty")
    tasks, seen = [], set()
    for i, t in enumerate(doc["tasks"], 1):
        if not isinstance(t, dict) or not common.is_text(t.get("id")):
            raise common.InputError(f"{path}: task {i} is not an object with a non-empty string id")
        where = f"{path}: task {t['id']}"
        if t["id"] in seen:
            raise common.InputError(f"{where}: the id is used more than once")
        seen.add(t["id"])
        for k in ("prompt", "fixture", "check"):
            if not common.is_text(t.get(k)):
                raise common.InputError(f"{where}: '{k}' is not a non-empty string")
        dirs = {}
        for k in ("fixture", "check_files"):
            if t.get(k) is None:
                continue
            if not common.is_text(t[k]) or not (path.parent / t[k]).is_dir():
                raise common.InputError(f"{where}: '{k}' {t[k]!r} is not a directory next to the tasks file")
            dirs[k] = path.parent / t[k]
        protect = t.get("protect", [])
        if not isinstance(protect, list) or not all(common.is_text(g) for g in protect):
            raise common.InputError(f"{where}: 'protect' is not a list of glob strings")
        timeout = t.get("timeout", DEFAULT_CHECK_TIMEOUT)
        if not common.is_number(timeout) or timeout <= 0:
            raise common.InputError(f"{where}: 'timeout' is not a positive number of seconds")
        atoms = t.get("atoms", [])
        if not isinstance(atoms, list) or not all(common.is_text(a) for a in atoms):
            raise common.InputError(f"{where}: 'atoms' is not a list of atom ids")
        tasks.append(Task(t["id"], t["prompt"], dirs["fixture"], t["check"], dirs.get("check_files"),
                          protect, float(timeout)))
    return tasks


class TaskArm(NamedTuple):
    """How one arm prepares a trial directory (see TASK_ARMS)."""
    setup: Callable[[Path, Path], list[str]]   # (trial directory, skill file) -> extra CLI arguments
    installs: bool                             # whether the agent must choose to load the skill (skill_loaded)


def arm_installed(trial: Path, skill: Path) -> list[str]:
    target = trial / ".claude" / "skills" / common.skill_name(skill) / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(skill, target)
    return []


# Task arms: name to TaskArm. An arm spec is NAME or NAME:PATH, PATH being another skill file.
TASK_ARMS: dict[str, TaskArm] = {
    "without": TaskArm(lambda trial, skill: [], False),
    "installed": TaskArm(arm_installed, True),
    "inline": TaskArm(lambda trial, skill: ["--append-system-prompt", skill.read_text()], False),
}


class ArmSpec(NamedTuple):
    label: str    # as given, its path stored by the stored-paths rule
    kind: str
    skill: Path


def parse_arms(raw: str, skill: Path) -> list[ArmSpec]:
    """The --arms list. Raises InputError on an unknown kind, a missing skill file or a repeated arm."""
    arms = []
    for spec in filter(None, (s.strip() for s in raw.split(","))):
        kind, sep, other = spec.partition(":")
        if kind not in TASK_ARMS:
            raise common.InputError(f"unknown arm {kind!r} (known: {', '.join(TASK_ARMS)})")
        if sep and not other:
            raise common.InputError(f"arm {spec!r} names no skill file after ':'")
        path = Path(other) if sep else skill
        if not path.is_file():
            raise common.InputError(f"arm {kind}: {common.stored_path(path)}: no such file")
        label = f"{kind}:{common.stored_path(path)}" if sep else kind
        if label in [a.label for a in arms]:
            raise common.InputError(f"arm {label!r} is given more than once")
        arms.append(ArmSpec(label, kind, path))
    if not arms:
        raise common.InputError("--arms names no arm")
    return arms


def tree_digest(root: Path | None) -> str | None:
    """A sha256 of every file's relative path and bytes under root (None for no directory)."""
    if root is None:
        return None
    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file()):
        h.update(f.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def protected_hashes(trial: Path, globs: list[str]) -> dict[str, str]:
    return {p.relative_to(trial).as_posix(): common.sha256_file(p)
            for g in globs for p in trial.glob(g) if p.is_file()}


def run_bounded(cmd, *, cwd: Path, timeout: float, env: dict | None = None, stdin_text: str = "",
                shell: bool = False) -> tuple[int, str, str] | None:
    """(exit code, stdout, stderr) of cmd, or None when it ran past timeout. It runs in its own process
    group, which is killed when it ends or times out, so no tool process it started outlives it."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, shell=shell, text=True, start_new_session=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        out = None
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if out is None:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
        proc.wait()
        return None
    return proc.returncode, out, err


def git_init(trial: Path) -> None:
    """Make trial a repository with one commit by a neutral author, ignoring the user's git config."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    steps = [["git", "init", "-q"], *(["git", "config", k, v] for k, v in NEUTRAL_GIT.items()),
             ["git", "add", "-A"], ["git", "commit", "-q", "--allow-empty", "-m", "Initial commit"]]
    for cmd in steps:
        proc = subprocess.run(cmd, cwd=trial, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if proc.returncode != 0:
            raise modelcall.ModelError(f"{' '.join(cmd[:2])} failed: {(proc.stderr or proc.stdout).strip()[-300:]}")


def agent_command(path: str, model: str, max_turns: int, extra: list[str]) -> list[str]:
    """The claude command for one trial: tools on, and nothing from the user's own setup."""
    return [path, "-p", "--model", model, "--output-format", "stream-json", "--verbose",
            "--max-turns", str(max_turns), "--setting-sources", "project", "--strict-mcp-config",
            "--no-session-persistence", "--disallowedTools", "WebFetch,WebSearch",
            "--permission-mode", "bypassPermissions", *extra]


def stream_events(stdout: str) -> list[dict]:
    events = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def loaded_skill(events: list[dict], name: str) -> bool:
    """Whether a tool_use loaded the installed skill: a Skill call naming it or a Read of its file."""
    suffix = f".claude/skills/{name}/SKILL.md"
    for event in events:
        message = event.get("message") if event.get("type") == "assistant" else None
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            used = block.get("input") if isinstance(block, dict) and block.get("type") == "tool_use" else None
            if not isinstance(used, dict):
                continue
            if block.get("name") == "Skill" and str(used.get("skill", "")).rsplit(":", 1)[-1] == name:
                return True
            if block.get("name") == "Read" and str(used.get("file_path", "")).endswith(suffix):
                return True
    return False


def place_check_files(src: Path, trial: Path) -> bool:
    """Copy src's files into trial, replacing whatever the agent left at those paths. False when a
    path can't be written inside trial (the agent's tree blocks it)."""
    root = trial.resolve()
    for f in sorted(p for p in src.rglob("*") if p.is_file()):
        dest = trial / f.relative_to(src)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if root != dest.parent.resolve() and root not in dest.parent.resolve().parents:
                return False
            if dest.is_dir() and not dest.is_symlink():
                shutil.rmtree(dest)
            elif dest.exists() or dest.is_symlink():
                dest.unlink()
            shutil.copyfile(f, dest)
        except OSError:
            return False
    return True


def run_trial(task: Task, arm: ArmSpec, *, model: str, max_turns: int, run_timeout: float) -> dict:
    """One agent run of task in arm, in a fresh copy of the fixture; the run's record (not cached)."""
    run = {"passed": None, "tampered": False, "error": None, "cost_usd": 0.0, "cached": False,
           "seconds": 0.0, "turns": None, "skill_loaded": None}
    trial = Path(tempfile.gettempdir()) / f"project-{secrets.token_hex(6)}"
    try:
        shutil.copytree(task.fixture, trial, ignore=shutil.ignore_patterns(".git"))
        try:
            extra = TASK_ARMS[arm.kind].setup(trial, arm.skill)
            git_init(trial)
            exe, path = modelcall.claude_executable()
        except (modelcall.ModelError, OSError) as e:
            return {**run, "error": common.scrub(str(e), trial)}
        before = protected_hashes(trial, task.protect)
        env = {**os.environ, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        start = time.monotonic()
        try:
            done = run_bounded(agent_command(path, model, max_turns, extra), cwd=trial, env=env,
                               stdin_text=task.prompt, timeout=run_timeout)
        except OSError as e:
            return {**run, "error": common.scrub(f"can't run '{exe}': {e.strerror or e}", trial)}
        run["seconds"] = round(time.monotonic() - start, 3)
        if done is None:
            return {**run, "error": f"the agent ran past {run_timeout:g}s (--run-timeout)"}
        code, stdout, stderr = done
        events = stream_events(stdout)
        result = next((e for e in reversed(events) if e.get("type") == "result"), None)
        if result is not None:
            cost = result.get("total_cost_usd")
            run["cost_usd"] = float(cost) if common.is_number(cost) else 0.0
            turns = result.get("num_turns")
            run["turns"] = turns if isinstance(turns, int) and not isinstance(turns, bool) else None
        if result is None:
            tail = (stderr.strip() or stdout.strip())[-500:]
            error = f"'{exe}' exited {code}: {tail}" if code else f"'{exe}' printed no result event: {tail[:200]!r}"
            return {**run, "error": common.scrub(error, trial)}
        if result.get("subtype") not in LIMIT_SUBTYPES and (code != 0 or result.get("is_error")):
            error = f"'{exe}' reported an error ({result.get('subtype')}): {str(result.get('result', ''))[:500]}"
            return {**run, "error": common.scrub(error, trial)}
        if TASK_ARMS[arm.kind].installs:
            run["skill_loaded"] = loaded_skill(events, common.skill_name(arm.skill))
        if protected_hashes(trial, task.protect) != before:
            return {**run, "passed": False, "tampered": True}
        if task.check_files is not None and not place_check_files(task.check_files, trial):
            return {**run, "passed": False}
        checked = run_bounded(task.check, cwd=trial, shell=True, timeout=task.timeout)
        return {**run, "passed": checked is not None and checked[0] == 0}
    finally:
        shutil.rmtree(trial, ignore_errors=True)


def trial_key(task: Task, arm: ArmSpec, index: int, digests: dict, *, model: str, max_turns: int,
              run_timeout: float) -> str:
    blob = json.dumps({"runner": TASK_RUNNER, "arm": arm.kind, "skill": arm.skill.read_text(),
                       "skill_name": common.skill_name(arm.skill), "task": task.id, "prompt": task.prompt,
                       "check": task.check,
                       "timeout": task.timeout, "protect": task.protect, **digests[task.id], "model": model,
                       "max_turns": max_turns, "run_timeout": run_timeout, "trial": index}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def cached_run(path: Path) -> dict | None:
    try:
        run = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(run, dict) or run_problem(run) or run["error"] is not None:
        return None
    return {**run, "cached": True}


def pass_k(runs: list[dict]) -> tuple[bool | None, bool | None]:
    """(pass@k, pass^k) over the non-errored runs: any passed, every one passed; None when all errored."""
    done = [r["passed"] for r in runs if r["error"] is None]
    return (any(done), all(done)) if done else (None, None)


def arm_summary(entries: list[dict]) -> dict:
    """An arm's summary: shares of tasks with pass@k and pass^k true (nulls skipped), means over its
    non-errored runs, and the share of those that loaded the skill (null when not measured)."""
    done = [r for e in entries for r in e["runs"] if r["error"] is None]
    loads = [r["skill_loaded"] for r in done if r["skill_loaded"] is not None]
    return {
        "pass_at_k": common.mean([e["pass_at_k"] for e in entries if e["pass_at_k"] is not None]),
        "pass_hat_k": common.mean([e["pass_hat_k"] for e in entries if e["pass_hat_k"] is not None]),
        "mean_cost_usd": common.mean([r["cost_usd"] for r in done]),
        "mean_seconds": common.mean([r["seconds"] for r in done]),
        "load_rate": common.mean(loads),
    }


def run_tasks(tasks_path: Path, skill: Path, arms: list[ArmSpec], *, trials: int, model: str, max_turns: int,
              run_timeout: float, cache_dir: Path | None, jobs: int) -> dict:
    """Run every task in every arm trials times (cached runs reused); the results document."""
    tasks = load_tasks(tasks_path)
    digests = {t.id: {"fixture": tree_digest(t.fixture), "check_files": tree_digest(t.check_files)} for t in tasks}
    items = [(t, a, i) for t in tasks for a in arms for i in range(trials)]

    def trial(item):
        task, arm, index = item
        path = None
        if cache_dir is not None:
            key = trial_key(task, arm, index, digests, model=model, max_turns=max_turns, run_timeout=run_timeout)
            path = Path(cache_dir) / "tasks" / key[:2] / f"{key}.json"
            stored = cached_run(path)
            if stored is not None:
                return stored
        run = run_trial(task, arm, model=model, max_turns=max_turns, run_timeout=run_timeout)
        if path is not None and run["error"] is None:
            common.write_atomic(path, json.dumps(run))
        return run

    runs = common.parallel(trial, items, jobs)
    results = []
    for n, (task, arm) in enumerate((t, a) for t in tasks for a in arms):
        chosen = runs[n * trials:(n + 1) * trials]
        at_k, hat_k = pass_k(chosen)
        results.append({"task": task.id, "arm": arm.label, "runs": chosen, "pass_at_k": at_k, "pass_hat_k": hat_k})
    return {
        "version": TASKS_VERSION,
        "method": "tasks",
        "skill": common.stored_path(skill),
        "skill_sha256": common.sha256_file(skill),
        "tasks_file": common.stored_path(tasks_path),
        "tasks_sha256": common.sha256_file(tasks_path),
        "model": model,
        "trials": trials,
        "cost_usd": round(sum(r["cost_usd"] for r in runs if not r["cached"]), 6),
        "cost_usd_total": round(sum(r["cost_usd"] for r in runs), 6),
        "arms": [a.label for a in arms],
        "results": results,
        "summary": {a.label: arm_summary([e for e in results if e["arm"] == a.label]) for a in arms},
    }


def cmd_tasks(args) -> int:
    skill = Path(args.skill)
    if not skill.is_file():
        raise common.InputError(f"{skill}: no such file")
    arms = parse_arms(args.arms, skill)
    doc = run_tasks(Path(args.tasks), skill, arms, trials=args.trials, model=args.model, max_turns=args.max_turns,
                    run_timeout=args.run_timeout, cache_dir=Path(args.cache), jobs=args.jobs)
    common.write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    errored = sum(r["error"] is not None for e in doc["results"] for r in e["runs"])
    print(f"tasks: {len(doc['results']) * doc['trials']} run(s), {errored} errored; "
          f"cost ${doc['cost_usd']:.4f} this run, ${doc['cost_usd_total']:.4f} in all")
    return 0


def run_problem(run) -> str | None:
    """What is wrong with one run record, or None."""
    if not isinstance(run, dict) or any(k not in run for k in RUN_KEYS):
        return f"a run is not an object with {', '.join(RUN_KEYS)}"
    if run["passed"] not in (True, False, None) or not isinstance(run["tampered"], bool):
        return "a run's passed or tampered is not a boolean"
    if not (run["error"] is None or isinstance(run["error"], str)) or (run["error"] is None) == (run["passed"] is None):
        return "a run's error does not fit its passed (an error exactly when passed is null)"
    if not common.is_number(run["cost_usd"]) or not common.is_number(run["seconds"]) \
            or not isinstance(run["cached"], bool):
        return "a run's cost_usd, seconds or cached has the wrong type"
    if run["turns"] is not None and (not isinstance(run["turns"], int) or isinstance(run["turns"], bool)):
        return "a run's turns is not an integer or null"
    if run["skill_loaded"] not in (True, False, None):
        return "a run's skill_loaded is not a boolean or null"
    return None


def tasks_problem(doc) -> str | None:
    """What is wrong with a tasks results document, or None."""
    missing = [k for k in TASKS_RESULTS_KEYS if k not in doc]
    if missing:
        return f"missing top-level key(s) {', '.join(missing)}"
    if doc["version"] != TASKS_VERSION:
        return f"version is {doc['version']!r}, expected {TASKS_VERSION}"
    for k in ("skill", "skill_sha256", "tasks_file", "tasks_sha256", "model"):
        if not common.is_text(doc[k]):
            return f"'{k}' is not a non-empty string"
    if not isinstance(doc["trials"], int) or isinstance(doc["trials"], bool) or doc["trials"] < 1:
        return "'trials' is not a positive integer"
    for k in ("cost_usd", "cost_usd_total"):
        if not common.is_number(doc[k]):
            return f"'{k}' is not a number"
    arms = doc["arms"]
    if not isinstance(arms, list) or not arms or not all(common.is_text(a) for a in arms) or len(set(arms)) != len(arms):
        return "'arms' is not a list of distinct non-empty strings"
    if not isinstance(doc["results"], list):
        return "'results' is not a list"
    for entry in doc["results"]:
        if not isinstance(entry, dict) or not common.is_text(entry.get("task")) or entry.get("arm") not in arms:
            return "a result has no task or an arm not in 'arms'"
        where = f"task {entry['task']} arm {entry['arm']}"
        if not isinstance(entry.get("runs"), list):
            return f"{where} has no 'runs' list"
        for run in entry["runs"]:
            problem = run_problem(run)
            if problem:
                return f"{where}: {problem}"
        expected = pass_k(entry["runs"])
        if (entry.get("pass_at_k"), entry.get("pass_hat_k")) != expected:
            return f"{where} pass_at_k and pass_hat_k are not {expected[0]!r} and {expected[1]!r} as its runs give"
    summary = doc["summary"]
    if not isinstance(summary, dict) or sorted(summary) != sorted(arms):
        return "'summary' does not have one entry per arm"
    for arm, s in summary.items():
        if not isinstance(s, dict) \
                or any(k not in s or not (s[k] is None or common.is_number(s[k])) for k in SUMMARY_KEYS):
            return f"summary of arm {arm} lacks a number or null for one of {', '.join(SUMMARY_KEYS)}"
    return None


def share(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0%}"


def task_cell(runs: list[dict]) -> str:
    """Passes over non-errored runs and the tampered count, plus errored runs when there are any."""
    done = [r for r in runs if r["error"] is None]
    cell = f"{sum(r['passed'] for r in done)}/{len(done)} · {sum(r['tampered'] for r in runs)} tampered"
    errored = len(runs) - len(done)
    return cell + (f" · {errored} errored" if errored else "")


def report_tasks(results: dict, args) -> int:
    """report for tasks results: the per-arm summary, then a task-by-arm table."""
    if args.html or args.skill:
        raise common.InputError("--html and --skill apply to probe results only")
    out = ["## Summary", "",
           f"- Skill: {results['skill']}",
           "- Method: tasks (an agent with tools does each task; a command checks the result)",
           f"- Tasks file: {results['tasks_file']}",
           f"- Model: {results['model']}; trials per task and arm: {results['trials']}",
           f"- Cost: ${results['cost_usd']:.4f} this run, ${results['cost_usd_total']:.4f} for all runs", "",
           "| Arm | pass@k | pass^k | Mean cost | Mean seconds | Skill loaded |",
           "| --- | --- | --- | --- | --- | --- |"]
    for arm in results["arms"]:
        s = results["summary"][arm]
        cost = "n/a" if s["mean_cost_usd"] is None else f"${s['mean_cost_usd']:.4f}"
        seconds = "n/a" if s["mean_seconds"] is None else f"{s['mean_seconds']:.1f}"
        out.append(f"| {arm} | {share(s['pass_at_k'])} | {share(s['pass_hat_k'])} | {cost} | {seconds} | "
                   f"{share(s['load_rate'])} |")
    out += ["", "pass@k: share of tasks where any run passed; pass^k: share where every run passed "
            "(errored runs left out). A tampered run changed a protected file and counts as failed.",
            "", "## Tasks", "",
            "| Task | " + " | ".join(results["arms"]) + " |",
            "| --- |" + " --- |" * len(results["arms"])]
    cells = {(e["task"], e["arm"]): task_cell(e["runs"]) for e in results["results"]}
    for task in dict.fromkeys(e["task"] for e in results["results"]):
        out.append(f"| {task} | " + " | ".join(cells.get((task, arm), "") for arm in results["arms"]) + " |")
    sys.stdout.write("\n".join(out) + "\n")
    return 0
