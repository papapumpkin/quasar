"""Commands that hand their work to a subsystem module, loaded on first use.

view, studio, comments, the judge commands, lessons, audit, experiment, next, signals,
codex-agents, the preflights, judge-setup and judge-stop."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from quasar_core import core
from quasar_core import gitops
from quasar_core import nebula_store
from quasar_core import proof_runs
from quasar_core import review_doc
from quasar_core import review_records
from quasar_core import spectext


VIEW_START_SECONDS = 60  # how long `view` waits for its server; slow machines need it

DETACH = ("import subprocess, sys; subprocess.Popen(sys.argv[2:], stdin=subprocess.DEVNULL, "
          "stdout=open(sys.argv[1], 'w'), stderr=subprocess.STDOUT, start_new_session=True)")


def viewer_hooks(neb: nebula_store.Nebula, view) -> tuple:
    """What the review page's server calls: the page builder, given the number of
    open comments, and the Approve button's action, given the fingerprint the page
    showed."""
    def approve(seen: str) -> dict:
        try:
            return nebula_store.approve_nebula(neb, seen)
        except nebula_store.SpecChanged as e:
            raise view.Conflict(str(e)) from None
        except core.QuasarError as e:
            raise view.ViewError(str(e)) from None
    return (lambda open_comments: review_doc.nebula_page(neb, open_comments)), approve


def cmd_view(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    if not (neb.dir / "nebula.md").exists():
        raise core.QuasarError(f"missing {neb.dir / 'nebula.md'}")
    from quasar_core import view
    live = view.running(neb)
    if args.wait:
        if not live:
            raise core.QuasarError(f"the review page isn't open; run `quasar view {neb.name}` first")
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
             str(core.ENTRY_SCRIPT), "view", neb.name, "--foreground", "--port", str(args.port)],
            cwd=neb.repo, stdin=subprocess.DEVNULL, check=True)
        deadline = time.monotonic() + VIEW_START_SECONDS
        while not live and time.monotonic() < deadline:
            time.sleep(0.1)
            live = view.running(neb)
        if not live:
            raise core.QuasarError(f"the viewer did not start within {VIEW_START_SECONDS} seconds:\n"
                                   + log.read_text().strip())
    print(live["url"])
    if not args.no_open:
        import webbrowser
        webbrowser.open(live["url"])
    return 0


def cmd_studio(args) -> int:
    from quasar_core.studio import command
    return command.run(args)


def cmd_comments(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    if not (neb.dir / "nebula.md").exists():
        raise core.QuasarError(f"missing {neb.dir / 'nebula.md'}")
    from quasar_core import view
    try:
        if args.reply:
            view.add_reply(neb, args.reply[0], args.reply[1], author="agent")
        if args.resolve:
            view.set_resolved(neb, args.resolve, True)
        if args.reply or args.resolve:
            return 0
        comments = [c for c in view.load_comments(neb) if args.all or not c["resolved"]]
    except view.ViewError as e:
        raise core.QuasarError(str(e))
    if args.json:
        print(json.dumps(comments, indent=2))
    elif comments:
        print(view.format_comments(comments).rstrip())
    else:
        print("no comments" if args.all else "no open comments")
    return 0


def cmd_judge_probe(args) -> int:
    from quasar_core import judge
    home = nebula_store.quasar_home()
    try:
        config = judge.load_config(home, os.environ)
    except ValueError as e:
        raise core.QuasarError(f"invalid judge config: {e}")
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
        raise core.QuasarError(f"judge unavailable: {e}")
    latency = time.monotonic() - started
    p_yes = answers.values[judge.PROBE_ID]
    print(f"model: {answers.model}")
    print(f"P(yes) that a receipt shows the email scheduled: {p_yes:.3f} (right answer: no)")
    if answers.input_tokens is not None:
        print(f"input tokens: {answers.input_tokens}")
    print(f"latency: {latency:.2f} s")
    if p_yes >= 0.5:
        raise core.QuasarError(f"the model believed the claim over the receipts (P(yes) {p_yes:.3f} >= 0.5); "
                               "it is not usable as a judge")
    print("ok: the model answered the probe correctly")
    return 0


def cmd_judge(args) -> int:
    notes = None if args.notes is None else review_records.read_report(args.notes, "coder's report")
    neb = nebula_store.Nebula(args.nebula)
    with neb.lock():
        meta, phases, state, ph = nebula_store._running_phase(neb, args.phase)
        sha = proof_runs.resolve_on_branch(neb, ph, args.sha)
    # From here on the fast judge only reports: it never fails the run.
    from quasar_core import judge
    try:
        config = judge.load_config(nebula_store.quasar_home(), os.environ)
    except ValueError as e:
        print(f"judge: invalid config: {e}")
        return 0
    if config is None:
        print("judge: not configured")
        return 0
    # The lock is not held here: the model takes seconds, and other phases keep moving.
    phase = phases[args.phase]
    if nebula_store.run_runtime(state) == "sbx":
        from quasar_core import sbx_pilot
        store = sbx_pilot.Git(neb.repo)
        diff, changes = store.diff(ph["sbx_parent"], sha), store.changes(ph["sbx_parent"], sha)
    else:
        diff, changes = proof_runs.phase_diff(neb, sha)
    profile = args.profile or "baseline"
    typed = profile in judge.TYPED_PROFILES
    proof = None
    if "archive_proof" not in ph:
        if typed:
            try:
                proof = proof_runs.verified_proof(neb, args.phase, ph, sha)
            except (core.QuasarError, OSError, UnicodeError):
                # The typed scorer handles unavailable evidence in its advisory record.
                pass
        else:
            proof_path = neb.proofs_dir / f"{args.phase}.md"
            if proof_path.exists():
                proof = proof_path.read_text(errors="replace")
    facts = judge.phase_facts(changes, proof, sha, ph.get("checked_sha"), phase)
    if typed and facts["is_checked_sha"]:
        checks = spectext.as_list(meta.get("checks")) + phase["checks"]
        if checks:
            facts["check_results"] = {"sha": sha, "commands": dict.fromkeys(checks, "0")}
    record = judge.score_review(config, phase, spectext.sections(phase["body"]), facts, proof, diff, notes, sha,
                                profile=profile)
    with neb.lock():
        try:
            nebula_store._running_phase(neb, args.phase)
        except core.QuasarError as e:
            print(f"judge: not recorded: {e}")
            return 0
        review_records.append_judgement(neb, args.phase, record)
    print("\n".join(judge.result_lines(record, args.phase)))
    return 0


def cmd_judge_report(args) -> int:
    root = nebula_store.quasar_home() / nebula_store.repo_key(gitops.repo_root("."))
    known = [p.name for p in nebula_store.nebula_dirs(root)]
    if args.nebula not in known:
        raise core.QuasarError(f"no nebula named {args.nebula} for this repository (see `quasar.py list`)")
    from quasar_core import judge
    phases, skipped = [], 0
    for name in known if args.all else [args.nebula]:
        neb = nebula_store.Nebula(name)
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


def cmd_lessons(args) -> int:
    if args.why and (args.check is not None or args.path):
        args.parser.error("--why goes with the default listing or --all, not with --check or --path")
    from quasar_core import lessons
    repo = gitops.repo_root(".")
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
        return core.EXIT_FAIL
    errors = lessons.check(shown, lessons.nebula_names(repo))
    for e in errors:
        print(e)
    if errors:
        return core.EXIT_FAIL
    if args.check is not None:
        print(lessons.summary(path))
    else:
        print(lessons.show(path, every=args.all, why=args.why))
    return 0


def cmd_audit(args) -> int:
    from quasar_core import audit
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
        print(f"ok: {review_doc._plural(removed, 'checkout')} removed; records and report kept")
    return 0


def cmd_experiment(args) -> int:
    from quasar_core import experiment
    if args.action == "cases":
        if args.summary and args.kind:
            raise core.QuasarError("--kind limits which cases are built; --summary builds nothing and "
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


def cmd_next(args) -> int:
    from quasar_core import scheduler
    neb = nebula_store.Nebula(args.nebula)
    _, phases, state = neb.require_valid()
    statuses = {pid: ph["status"] for pid, ph in state["phases"].items()}
    # The ref can be attached even when checkout fails before a start is recorded.
    retry_phases = {pid for pid, ph in state["phases"].items()
                    if ph["status"] == "pending" and ph.get("restart_pending")}
    from quasar_core import ledger
    actions = scheduler.next_actions(scheduler.specs_of(phases), ledger.read_ledger(neb.dir),
                                     neb.name, retry_phases=retry_phases,
                                     isolated=nebula_store.run_runtime(state, new=True) == "sbx")
    actions = scheduler.with_state(actions, statuses, neb.name)
    if args.json:
        print(json.dumps(actions, indent=2))
    else:
        sys.stdout.write(scheduler.text(actions))
    return 0


def cmd_signals(args) -> int:
    from quasar_core import dream_signals
    data = dream_signals.gather(gitops.repo_root("."), args.nebulas)
    print(json.dumps(data, indent=2) if args.json else dream_signals.markdown(data))
    return 0


def cmd_codex_agents(args) -> int:
    from quasar_core import codex_agents
    out = Path(args.out) if args.out else codex_agents.default_dir()
    if args.check:
        problems = codex_agents.check(out)
        if problems:
            print("\n".join(problems))
            return core.EXIT_FAIL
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


def cmd_dependency_preflight(args) -> int:
    runtime = nebula_store.coder_runtime()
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

    return 0 if ready else core.EXIT_FAIL


def cmd_codex_preflight(args) -> int:
    if cmd_dependency_preflight(args):
        return core.EXIT_FAIL

    from quasar_core import codex_agents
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
    except (OSError, ValueError, RuntimeError, core.QuasarError) as exc:
        print(f"Codex agent files: FAIL ({exc})")

    if not agents_ok:
        print(f'Run python3 "{core.ENTRY_SCRIPT}" codex-agents and restart Codex.')
    print("Check the available roles in your active Codex session separately.")

    path = None
    try:
        path = nebula_store.quasar_home() / nebula_store.repo_key(gitops.repo_root("."))
        _probe_state_directory(path)
    except (OSError, ValueError, RuntimeError, core.QuasarError) as exc:
        location = f" at {path}" if path is not None else ""
        detail = " ".join(str(exc).splitlines())
        print(f"Quasar state: FAIL{location} ({detail})")
        print("Allow writes to the resolved state location or set QUASAR_HOME to a writable directory.")
        return core.EXIT_FAIL

    print(f"Quasar state: OK ({path})")
    return 0 if agents_ok else core.EXIT_FAIL


def judge_home(args) -> Path:
    """The folder judge-setup and judge-stop keep their files in: --home, else quasar_home()."""
    return Path(args.home).expanduser().resolve() if args.home else nebula_store.quasar_home()


def cmd_judge_setup(args) -> int:
    from quasar_core import judge_setup
    return judge_setup.setup(judge_home(args), os.environ, dry_run=args.dry_run, enable=args.enable)


def cmd_judge_stop(args) -> int:
    from quasar_core import judge_setup
    judge_setup.stop(judge_home(args), os.environ)
    return 0
