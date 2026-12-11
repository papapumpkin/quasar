"""Commands for coders in the sbx sandbox: coder, candidate and publish.

Also the publication checks that review shares with them."""

from __future__ import annotations

import json

from quasar_core import core
from quasar_core import gitops
from quasar_core import nebula_store
from quasar_core import proof_runs


def cmd_coder(args):
    neb = nebula_store.Nebula(args.nebula)
    with neb.lock():
        _, phases, state, ph = nebula_store._running_phase(neb, args.phase)
        if nebula_store.run_runtime(state) != "sbx":
            raise core.QuasarError("coder is for isolated runs")
        from quasar_core import sbx_pilot
        runtime = sbx_pilot.open_runtime(state)
        runtime.validate(ph["sbx_guest"])
        rebase = sbx_pilot.prepare_rebase(neb, state, ph, runtime)
        plan = phases[args.phase]["body"]
        notes = {dep: state["phases"][dep].get("note") for dep in phases[args.phase]["depends_on"]}
    if len(args.guidance) > 16384:
        raise core.QuasarError("isolated coder guidance exceeds its limit")
    prompt = ("Implement this Quasar phase using guest_command for reads, edits and commands. "
              "Use submit_candidate to export your changes when ready. Keep edits uncommitted in "
              "the guest so the scheduler can collect them.\n" + plan[:65536]
              + "\nDependency handoffs: " + json.dumps(notes)[:8192] + "\n" + rebase + "\n" + args.guidance)
    from quasar_core import ledger
    seen = len(ledger.read_ledger(neb.dir))
    try:
        print(sbx_pilot.coder_turn(neb, args.phase, prompt))
    finally:
        for event in ledger.read_ledger(neb.dir)[seen:]:
            if event.get("event") == "broker-blocked" and event.get("phase") == args.phase:
                print(f"broker blocked {event.get('operation') or 'unknown tool'}: {event.get('cause')}")
    return 0


@nebula_store.locked
def cmd_candidate(args):
    neb = nebula_store.Nebula(args.nebula)
    _, phases, state = neb.require_valid()
    if nebula_store.run_runtime(state) != "sbx":
        raise core.QuasarError("candidate is for isolated runs")
    from quasar_core import sbx_pilot
    store = sbx_pilot.Git(neb.repo)
    data = {"coder_runtime": "sbx", "phase": args.phase}
    if args.phase == "-":
        sha = publication_tip(neb, state, phases)
        base = state["base_sha"]
        if args.source is None:
            data["phases"] = [
                {"phase": pid, "commit": ph["commit"], "landed": ph.get("landed", True),
                 "proof": proof_runs.verified_proof(neb, pid, ph, ph["commit"])}
                for pid, ph in state["phases"].items() if pid in phases
            ]
    else:
        if args.phase not in phases:
            raise core.QuasarError(f"unknown phase {args.phase!r}")
        ph = state["phases"][args.phase]
        if ph["status"] == "running":
            _, _, state, ph = nebula_store._running_phase(neb, args.phase)
            sha = ph["sbx_candidate"]
        elif ph["status"] == "passed" and ph.get("spec_hash") == phases[args.phase]["hash"]:
            sha = ph["commit"]
        else:
            raise core.QuasarError("phase has no current review evidence")
        from quasar_core import sbx_pilot
        sbx_pilot.validate_evidence(neb, state, ph, sha)
        base = ph["sbx_parent"]
        if args.source is None:
            data["proof"] = proof_runs.verified_proof(neb, args.phase, ph, sha)
    data["commit"] = sha
    if args.source is None:
        data["diff"] = store.diff(base, sha)
    else:
        data.update(path=args.source, source=store.source(sha, args.source))
    result = json.dumps(data)
    if len(result.encode()) > 512 * 1024:
        raise core.QuasarError("isolated reviewer handoff exceeds its size limit")
    print(result)
    return 0


def publication_tip(neb, state, phases):
    for pid in phases:
        ph = state["phases"][pid]
        sha = ph.get("commit")
        if ph["status"] != "passed" or ph.get("approved_sha") != sha or ph.get("spec_hash") != phases[pid]["hash"]:
            raise core.QuasarError("isolated publication requires current approval of every phase")
        from quasar_core import sbx_pilot
        sbx_pilot.validate_evidence(neb, state, ph, sha)
        proof_runs.verified_proof(neb, pid, ph, sha)
        if gitops.git("rev-parse", gitops.branch_ref(ph["branch"]), cwd=neb.repo) != sha:
            raise core.QuasarError("isolated publication candidate ref changed")
    landed = [ph for ph in state["phases"].values() if ph.get("merge_index")]
    tip = max(landed, key=lambda ph: ph["merge_index"])["commit"] if landed else state["base_sha"]
    if gitops.git("rev-parse", gitops.branch_ref(neb.branch), cwd=neb.repo) != tip:
        raise core.QuasarError("isolated integration ref changed")
    return tip


def final_review_binding(state, tip):
    proofs = sorted((pid, ph.get("proof_hash")) for pid, ph in state["phases"].items())
    return {"sha": tip, "proofs": [list(entry) for entry in proofs]}


@nebula_store.locked
def cmd_publish(args):
    neb = nebula_store.Nebula(args.nebula)
    _, phases, state = neb.require_valid()
    if nebula_store.run_runtime(state) != "sbx":
        raise core.QuasarError("publish is for isolated runs")
    tip = publication_tip(neb, state, phases)
    if args.sha != tip or state.get("sbx_final_review") != final_review_binding(state, tip):
        raise core.QuasarError("publication requires a final review of the exact commit and evidence")
    from quasar_core import sbx_pilot
    sbx_pilot.publish(neb, state, tip, args.remote, args.ref)
    print(f"ok: published reviewed isolated commit {tip}")
    return 0
