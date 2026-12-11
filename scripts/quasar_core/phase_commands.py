"""Commands that take a phase through its loop: start, check, review, land, set
and agent."""

from __future__ import annotations

import contextlib
import hashlib
import json
import time
from pathlib import Path

from quasar_core import core
from quasar_core import gitops
from quasar_core import nebula_store
from quasar_core import proof_runs
from quasar_core import review_records
from quasar_core import sandbox_commands
from quasar_core import spectext


def _integration_tip(neb: nebula_store.Nebula, meta: dict, state: dict, base_override: str | None,
                     branches: set[str]) -> str:
    if state.get("base_sha"):
        if neb.branch not in branches:
            raise core.QuasarError(f"recorded integration branch {neb.branch} is missing; "
                                   "restore it from the last known integration commit before retrying")
        return gitops.git("rev-parse", "--verify", gitops.branch_ref(neb.branch), cwd=neb.repo)
    base = base_override or meta.get("base") or gitops.git("rev-parse", "--abbrev-ref", "HEAD", cwd=neb.repo)
    if base == "HEAD":
        raise core.QuasarError("repository is on a detached HEAD; pass --base or set `base:` in nebula.md")
    base_ref = gitops.branch_ref(base) if base in branches else base
    base_sha = gitops.git("rev-parse", "--verify", f"{base_ref}^{{commit}}", cwd=neb.repo)
    state["base"] = base
    state["base_sha"] = base_sha
    return base_sha


@contextlib.contextmanager
def _start_worktree(neb: nebula_store.Nebula, state: dict, worktree: Path, branch: str, new_refs: dict[str, str]):
    """Create refs together and record ownership if Git attaches the worktree."""
    if new_refs:
        gitops.git("update-ref", "-m", "quasar start", "--stdin", "-z", cwd=neb.repo,
                   stdin="".join(f"create {ref}\0{sha}\0" for ref, sha in new_refs.items()))
    add_worktree = not worktree.exists()
    try:
        if add_worktree:
            # Worktree add selects the local branch by name. A full ref detaches HEAD.
            gitops.git("worktree", "add", str(worktree), branch, cwd=neb.repo)
        yield
    except (OSError, core.QuasarError) as error:
        if add_worktree and gitops._is_repo_worktree(neb.repo, worktree):
            neb.save_state(state)
            raise core.QuasarError(f"{error}\nWorktree retained at {worktree}. "
                                   "Resolve the checkout error and retry `start`.") from error
        if new_refs:
            gitops.git("update-ref", "--stdin", "-z", cwd=neb.repo,
                       stdin="".join(f"delete {ref}\0{sha}\0" for ref, sha in new_refs.items()))
        raise


@nebula_store.locked
def cmd_start(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    meta, phases, state = neb.require_valid()
    mode = nebula_store.run_runtime(state, new=True)
    state["coder_runtime"] = mode
    pid = args.phase
    if pid not in phases:
        raise core.QuasarError(f"unknown phase {pid!r}")
    ph = state["phases"][pid]
    if ph["status"] == "passed":
        raise core.QuasarError(f"phase {pid} already passed")
    unmet = [d for d in phases[pid]["depends_on"] if state["phases"][d]["status"] != "passed"]
    if unmet:
        raise core.QuasarError(f"phase {pid} depends on phases that have not passed: {', '.join(unmet)}")
    claims = neb.branch_claims()
    branches = gitops.branch_names(neb.repo)
    neb.require_branch_owner(claims, neb.branch, allow_new=not state.get("base_sha"), branches=branches)
    recorded = ph.get("branch")
    branch = recorded or neb.phase_branch(pid)
    neb.require_branch_owner(claims, branch, pid, allow_new=not recorded, branches=branches)
    worktree = Path(ph.get("worktree") or neb.worktrees_dir / pid)
    recreate = bool(recorded and ph.get("cleaned_branch") == recorded)
    if recorded:
        exists = branch in branches
        if recreate and exists:
            raise core.QuasarError(f"cleaned phase branch {branch} already exists; "
                                   "verify its history and remove the conflicting ref before retrying")
        if not recreate and not exists:
            raise core.QuasarError(f"recorded phase branch {branch} is missing; "
                                   "restore it from the last known phase commit before running `start` again")
    else:
        legacy = f"quasar/{neb.name}--{pid}"
        if legacy not in claims and legacy in branches:
            neb.require_branch_owner(claims, legacy, pid)
    if mode == "sbx" and worktree.exists():
        raise core.QuasarError("isolated phase unexpectedly has a host worktree")
    if worktree.exists():
        if (not recorded or recreate or not gitops._is_repo_worktree(neb.repo, worktree)
                or gitops.git("symbolic-ref", "--quiet", "HEAD", cwd=worktree, check=False) != gitops.branch_ref(branch)):
            raise core.QuasarError(f"worktree {worktree} is not on its recorded phase branch {branch}; "
                                   "recover the phase worktree before running `start` again")
    initialized = state.get("base_sha")
    tip = _integration_tip(neb, meta, state, args.base, branches)
    new_refs = {}
    if not initialized:
        new_refs[gitops.branch_ref(neb.branch)] = tip
    if not recorded or recreate:
        new_refs[gitops.branch_ref(branch)] = tip
    restarting = recreate or ph.get("restart_pending")
    retained_state = state
    if restarting:
        retained_phase = {**ph, "status": "pending", "branch": branch, "worktree": str(worktree),
                          "restart_pending": True}
        retained_phase.pop("cleaned_branch", None)
        retained_state = {**state, "phases": {**state["phases"], pid: retained_phase}}
    hashes = {"spec_hash": phases[pid]["hash"], "nebula_hash": neb.nebula_hash()}
    from quasar_core import ledger
    # Legacy start events omit the shared hash. Prefer the accepted phase state,
    # using a recorded hash where the corresponding state field is missing.
    accepted = {key: ph[key] for key in hashes if ph.get(key) is not None}
    history = [e for e in ledger.read_ledger(neb.dir) if e.get("phase") == pid] if recorded else []
    previous = next((e for e in reversed(history) if e.get("event") == "start"), {})
    review_reset = review_records.spec_changed({**previous, **accepted}, hashes)
    checkpoint = {}
    if previous and not review_reset:
        legacy = "nebula_hash" not in previous
        if "fails_since_start" not in ph and (not legacy or len(accepted) < len(hashes)):
            replayed_count = review_records.failed_reviews(history)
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
        from quasar_core import sbx_pilot
        sbx_pilot.start_guest(neb, state, ph, tip, new_refs)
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
    print(json.dumps(nebula_store.phase_handoff(neb, phases[pid], ph), indent=2))
    return 0


def cmd_check(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    with neb.lock():
        state = neb.load_state()
        mode = nebula_store.run_runtime(state)
        frozen = mode == "sbx" and state["phases"].get(args.phase, {}).get("status") == "passed"
        if frozen:
            meta, phases, state = neb.require_valid()
            if args.phase not in phases:
                raise core.QuasarError("the frozen phase plan is missing")
            started = proof_runs.frozen_phase(neb, phases, state, args.phase)
            head = started["commit"]
            if not started.get("start_sha"):
                print(f"note: phase {args.phase} passed before quasar recorded where it started; "
                      "QUASAR_PHASE_START is unset")
        else:
            meta, phases, state, phase_state = nebula_store._running_phase(neb, args.phase)
            if mode == "sbx":
                head = phase_state["sbx_candidate"]
            else:
                wt = Path(phase_state["worktree"])
                dirty = gitops.git("status", "--porcelain", "--untracked-files=no", cwd=wt)
                if dirty:
                    print("fail: worktree has uncommitted changes to tracked files; commit before checking")
                    print(dirty)
                    return core.EXIT_FAIL
                head = gitops.git("rev-parse", "HEAD", cwd=wt)
            phase_state["start_sha"] = gitops.git("merge-base", head, gitops.branch_ref(neb.branch), cwd=neb.repo)
            started = dict(phase_state)
            if mode == "sbx":
                for key in ("sbx_verification", "checked_sha", "proof_hash"):
                    phase_state.pop(key, None)
            neb.save_state(state)
    phase = phases[args.phase]
    checks = [("nebula", c) for c in spectext.as_list(meta.get("checks"))] + \
             [("phase", c) for c in phase["checks"]]
    timeout = int(meta.get("timeout", core.DEFAULT_TIMEOUT))
    proof, failed = None, []
    started_at = time.monotonic()
    # The lock is not held here: commands can be slow, and other phases keep moving.
    evidence = None
    if mode == "sbx":
        try:
            from quasar_core import sbx_pilot
            proof, failed, evidence = sbx_pilot.verify(
                neb, state, started, head, spectext.as_list(meta.get("setup")), checks, phase["proof"], timeout,
                proof_labels=phase["proof_labels"])
        except (core.QuasarError, OSError) as error:
            print(f"fail: isolated verification boundary: {core.error_text(error)}")
            failed = [{"scope": "isolation", "command": "(verify candidate)"}]
    else:
        env = {**proof_runs.command_env(), "QUASAR_PHASE_START": started["start_sha"]}
        with proof_runs.clean_checkout(neb, args.phase, head) as checkout:
            for c in spectext.as_list(meta.get("setup")):
                if not proof_runs.run_command("setup", c, checkout, timeout, args.tail, env):
                    failed.append({"scope": "setup", "command": c})
                    break
            if not failed:
                # Run every check, even after a failure, so the coder sees them all.
                failed += [{"scope": "check", "command": c} for scope, c in checks
                           if not proof_runs.run_command(scope, c, checkout, timeout, args.tail, env)]
                if not checks:
                    print("no command checks defined")
            if not failed:
                proof, failed = proof_runs.run_proof(phase, checkout, head, timeout, args.tail, env)
    if proof is not None:
        leaks = proof_runs.proof_secrets(proof)
        for command, kinds in leaks:
            print(f"FAIL [proof] {command} printed a likely secret ({kinds}); proof output goes "
                  "into the pull request, so change the command not to print it")
        if leaks:
            failed += [{"scope": "proof", "command": command} for command, _ in leaks]
            proof = None
        elif not frozen:
            proof += proof_runs.diff_secrets_section(neb, head)
    start_check = None
    if not frozen and proof is not None and phase["checks"] and started["start_sha"] != head:
        if mode == "sbx":
            print("note: phase checks were not run at the start commit: "
                  "the sbx runtime returns only exit statuses")
        else:
            start_check = proof_runs.checks_at_start(neb, args.phase, started, spectext.as_list(meta.get("setup")),
                                                     phase["checks"], timeout, env)
            proof += proof_runs.start_check_section(start_check)
            if start_check["passed"]:
                print(f"note: {len(start_check['passed'])} of {len(phase['checks'])} phase checks "
                      f"already passed at the start commit {start_check['sha'][:10]}; "
                      "the proof lists them")
    if frozen:
        with neb.lock():
            _, phases, current = neb.require_valid()
            if (nebula_store.run_runtime(current) != "sbx" or args.phase not in phases
                                 or current["phases"][args.phase] != started):
                raise core.QuasarError("isolated review evidence changed during verification")
            proof_runs.frozen_phase(neb, phases, current, args.phase)
        if proof is None:
            for failure in failed:
                print(f"fail [{failure['scope']}] {failure['command']}")
            return core.EXIT_FAIL
        print(proof)
        return 0
    seconds = round(time.monotonic() - started_at, 1)
    with neb.lock():
        # Reload: other phases, or this one, may have changed in the meantime.
        _, _, state, ph = nebula_store._running_phase(neb, args.phase)
        if any(ph.get(k) != started.get(k) for k in ("spec_hash", "nebula_hash")):
            raise core.QuasarError("the spec changed while checks were running; run `check` again")
        if ph.get("restart_count") != started.get("restart_count"):
            raise core.QuasarError("the phase restarted while checks were running; run `check` again")
        if mode == "sbx" and ph.get("sbx_candidate") != head:
            raise core.QuasarError("isolated candidate changed while checking")
        nebula_store.count(ph, "checks")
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
            from quasar_core import ledger
            ledger.record(neb.dir, event)
            return core.EXIT_FAIL
        neb.proofs_dir.mkdir(parents=True, exist_ok=True)
        proof_path = neb.proofs_dir / f"{args.phase}.md"
        archive = ph.pop("archive_proof", None)
        if archive is not None and proof_path.exists():
            archived_proof = neb.proofs_dir / args.phase / f"{archive:03d}.md"
            if not archived_proof.exists():
                review_records.write_atomic(archived_proof, proof_path.read_bytes())
        proof_runs.keep_check_proof(neb.proofs_dir / args.phase / core.CHECK_PROOFS, proof.encode())
        proof_path.write_bytes(proof.encode())
        ph["checked_sha"] = head
        ph["proof_hash"] = hashlib.sha256(proof.encode()).hexdigest()
        event["proof_hash"] = ph["proof_hash"]
        if evidence is not None:
            evidence["proof"] = ph["proof_hash"]
            ph["sbx_verification"] = evidence
        neb.save_state(state)
        from quasar_core import ledger
        ledger.record(neb.dir, event)
    print(f"ok: all checks pass and proof captured at {head[:10]}")
    print(f"proof: {neb.proofs_dir / (args.phase + '.md')}")
    return 0


@nebula_store.locked
def cmd_review(args) -> int:
    report = None if args.report is None else review_records.read_report(args.report, "review report")
    neb = nebula_store.Nebula(args.nebula)
    if args.phase == "-" and nebula_store.run_runtime(neb.load_state()) == "sbx":
        _, phases, state = neb.require_valid()
        tip = sandbox_commands.publication_tip(neb, state, phases)
        if args.sha != tip:
            raise core.QuasarError("final review SHA differs from the reviewed integration commit")
        if args.verdict == "pass":
            state["sbx_final_review"] = sandbox_commands.final_review_binding(state, tip)
        else:
            state.pop("sbx_final_review", None)
        neb.save_state(state)
        if report is not None:
            neb.reviews_dir.mkdir(parents=True, exist_ok=True)
            (neb.reviews_dir / "final.md").write_text(report)
        print(f"ok: final review {args.verdict} recorded at {tip}")
        return 0
    _, _, state, ph = nebula_store._running_phase(neb, args.phase)
    mode = nebula_store.run_runtime(state)
    sha = proof_runs.resolve_on_branch(neb, ph, args.sha)
    rejected = review_records.rejected_commits(neb, args.phase, ph)
    if args.verdict == "pass":
        if ph.get("checked_sha") != sha:
            raise core.QuasarError(f"checks and proof have not passed at {sha[:10]}; run `check` first")
        proof_runs.verified_proof(neb, args.phase, ph, sha)
        if mode == "sbx":
            from quasar_core import sbx_pilot
            sbx_pilot.validate_evidence(neb, state, ph, sha)
        ph["approved_sha"] = sha
        rejected.discard(sha)
    else:
        rejected.add(sha)
        if ph.get("approved_sha") == sha:
            ph.pop("approved_sha")
        nebula_store.count(ph, "failed_reviews")
        ph["fails_since_start"] = ph.get("fails_since_start", 0) + 1
    ph["rejected_shas"] = sorted(rejected)
    round_, numbered = None, {}
    if report is not None:
        saved = f"Verdict: {args.verdict} at {sha}\n\n{report}"
        round_ = review_records.keep_round(neb.reviews_dir / args.phase, saved)
        (neb.reviews_dir / f"{args.phase}.md").write_text(saved)
        ph["review_stale"] = False
        numbered = {"failed_done_when": review_records.failed_done_when(report) if args.verdict == "fail" else []}
    neb.save_state(state)
    review_records.append_judgement(neb, args.phase, {"kind": "review", "sha": sha,
                                                      "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                      "verdict": args.verdict})
    from quasar_core import ledger
    ledger.record(neb.dir, {"event": "review", "phase": args.phase, "sha": sha,
                            "verdict": args.verdict, "round": round_, **numbered})
    if args.verdict == "pass":
        print(f"ok: {args.phase} approved at {sha[:10]}")
        return 0
    fails = ph["fails_since_start"]
    if fails >= core.REVIEW_CAP:
        print(f"cap: {args.phase} has failed review {fails} times under this spec. Decide whether "
              "the spec is at fault before reviewing it again.")
        return core.EXIT_CAP
    print(f"ok: failed review {fails} of {core.REVIEW_CAP} recorded for {args.phase}")
    return 0


def _friction(ph: dict) -> dict:
    """The phase's friction for its passing `land` event, when one was given."""
    return {"friction": ph["friction"]} if "friction" in ph else {}


def restart_needs_review(neb: nebula_store.Nebula, pid: str, restart_count: int) -> bool:
    """Recover a review requirement recorded before land cleared approvals."""
    needs_review = False
    from quasar_core import ledger
    for event in reversed(ledger.read_ledger(neb.dir)):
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


@nebula_store.locked
def cmd_land(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    _, phases, state, ph = nebula_store._running_phase(neb, args.phase)
    mode = nebula_store.run_runtime(state)
    lands = phases[args.phase]["lands"]
    integration_ref = gitops.branch_ref(neb.branch)
    head = gitops.git("rev-parse", gitops.branch_ref(ph["branch"]), cwd=neb.repo)
    sha = proof_runs.resolve_on_branch(neb, ph, args.sha)
    if sha != head:
        raise core.QuasarError(f"{sha[:10]} is not the head of {ph['branch']} ({head[:10]}); "
                               "only the branch head can land")
    worktree = ph.get("worktree")
    if mode == "trusted" and gitops.worktree_has_tracked_changes(worktree):
        raise core.QuasarError(f"worktree has tracked changes: {worktree}. Commit or stash the changes, "
                               "run check and review if the commit changed, then retry land. Clear any "
                               "assume-unchanged or skip-worktree flags on the edited files first.")
    if args.friction is not None:
        ph["friction"] = args.friction
    if lands and not gitops.is_ancestor(neb.repo, integration_ref, head):
        nebula_store.count(ph, "rebases")
        neb.save_state(state)
        from quasar_core import ledger
        ledger.record(neb.dir, {"event": "land", "phase": args.phase, "sha": head, "outcome": "behind"})
        print(f"behind: {ph['branch']} does not contain the latest {neb.branch}.")
        if mode == "sbx":
            print("Resume the isolated coder and resubmit, then run check and review.")
        else:
            print(f"Run `git rebase {integration_ref}` in the phase worktree, "
                  f"run `check` again, then land the new commit.")
        return core.EXIT_BEHIND
    if ph.get("checked_sha") != head:
        raise core.QuasarError(f"checks and proof have not passed at {head[:10]}; run `check` first")
    proof_runs.verified_proof(neb, args.phase, ph, head)
    if mode == "sbx":
        from quasar_core import sbx_pilot
        sbx_pilot.validate_evidence(neb, state, ph, head)
    approved = ph.get("approved_sha")
    rejected = review_records.rejected_commits(neb, args.phase, ph)
    restart_count = ph.get("restart_count", 0)
    if approved in rejected or (
            approved and restart_count and restart_needs_review(neb, args.phase, restart_count)):
        approved = None
    # A clean rebase keeps a valid approval only when the phase's changes are identical.
    if head in rejected or not approved or (
            approved != head and (mode == "sbx" or proof_runs.phase_changes(neb, approved)
                                  != proof_runs.phase_changes(neb, head))):
        if restart_count:
            ph.pop("approved_sha", None)
        neb.save_state(state)
        from quasar_core import ledger
        ledger.record(neb.dir, {"event": "land", "phase": args.phase, "sha": head,
                                "outcome": "needs-review"})
        if head in rejected:
            reason = f"{head[:10]} has a failed review"
        else:
            reason = f"{head[:10]} has not been approved"
            if approved:
                reason += f" and its changes differ from those approved at {approved[:10]}"
        print(f"review: {reason}. Review it, then `review` and `land` again.")
        return core.EXIT_REVIEW
    ph["approved_sha"] = head
    if not lands:
        # Throwaway work: the phase passes on its proof, and its commits stay on
        # its own local branch, off the nebula branch and out of every pull request.
        ph.update({"status": "passed", "commit": head, "landed": False})
        if args.note:
            ph["note"] = args.note
        neb.save_state(state)
        from quasar_core import ledger
        ledger.record(neb.dir, {"event": "land", "phase": args.phase, "sha": head,
                                "outcome": "passed-no-land", **_friction(ph)})
        print(f"ok: {args.phase} passed without landing. Its work stays on {ph['branch']}; "
              f"{neb.branch} is unchanged")
        if worktree:
            print(f"worktree retained at {worktree}")
        return 0
    # Fast-forward the nebula branch by moving the ref directly. That is only safe
    # while no working tree has the branch checked out.
    checked_out = [l.split(" ", 1)[1] for l in
                   gitops.git("worktree", "list", "--porcelain", cwd=neb.repo).splitlines()
                   if l.startswith("branch ")]
    if integration_ref in checked_out:
        raise core.QuasarError(f"{neb.branch} is checked out in a working tree; switch that tree "
                               "to another branch so the scheduler can advance it")
    gitops.git("update-ref", integration_ref, head, gitops.git("rev-parse", integration_ref, cwd=neb.repo),
               cwd=neb.repo)
    order = 1 + max((p.get("merge_index", 0) for p in state["phases"].values()), default=0)
    ph.update({"status": "passed", "commit": head, "merge_index": order})
    if args.note:
        ph["note"] = args.note
    neb.save_state(state)
    from quasar_core import ledger
    ledger.record(neb.dir, {"event": "land", "phase": args.phase, "sha": head, "outcome": "landed",
                            **_friction(ph)})
    # The phase branch stays: it marks where this phase ends on the nebula branch,
    # which is the head of its pull request when PRs are stacked.
    print(f"ok: {neb.branch} -> {head[:10]} ({args.phase} passed, #{order} in the stack)")
    if worktree:
        print(f"worktree retained at {worktree}")
    return 0


@nebula_store.locked
def cmd_set(args) -> int:
    if args.report is not None and args.status != "spec-defect":
        raise core.QuasarError("--report is only for the spec-defect status")
    report = None if args.report is None else review_records.read_report(args.report, "spec-defect report")
    neb = nebula_store.Nebula(args.nebula)
    _, phases, errors, _ = neb.load_spec()
    state = neb.synced_state(phases)
    if args.phase not in state["phases"]:
        raise core.QuasarError(f"unknown phase {args.phase!r}")
    if args.status == "passed":
        raise core.QuasarError("use `land` to mark a phase passed")
    ph = state["phases"][args.phase]
    if args.status == "spec-defect" and ph["status"] != "spec-defect":
        nebula_store.count(ph, "spec_defects")
    ph["status"] = args.status
    if args.note is not None:
        ph["note"] = args.note
    event = {"event": "set", "phase": args.phase, "status": args.status, "note": args.note}
    if report is not None:
        try:
            round_ = review_records.keep_round(neb.defects_dir / args.phase, report)
        except OSError as e:
            raise core.QuasarError(f"cannot keep the spec-defect report: {e}")
        event["report"] = ph["defect_report"] = f"defects/{args.phase}/{round_:03d}.md"
    else:
        ph.pop("defect_report", None)
    neb.save_state(state)
    from quasar_core import ledger
    ledger.record(neb.dir, event)
    print(f"ok: {args.phase} -> {args.status}")
    return 0


AGENT_ROLES = ("coder", "reviewer", "spec-reviewer", "dreamer")


@nebula_store.locked
def cmd_agent(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    if not (neb.dir / "nebula.md").exists():
        raise core.QuasarError(f"missing {neb.dir / 'nebula.md'}")
    if args.role not in AGENT_ROLES:
        raise core.QuasarError(f"unknown role {args.role!r}; use one of {', '.join(AGENT_ROLES)}")
    if args.phase != "-" and args.phase not in neb.load_spec()[1]:
        raise core.QuasarError(f"unknown phase {args.phase!r}; use a phase id, or - for the whole nebula")
    from quasar_core import ledger
    transcript = ledger.find_transcript(args.agent_id)
    ledger.record(neb.dir, {"event": "agent", "phase": args.phase, "role": args.role,
                            "agent_id": args.agent_id,
                            "transcript": str(transcript) if transcript else None})
    print(f"ok: {args.role} {args.agent_id} recorded for {args.phase}")
    print(f"transcript: {transcript}" if transcript else "transcript: not found yet")
    return 0
