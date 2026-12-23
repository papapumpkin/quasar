"""Commands about a whole nebula, from listing and validating it to its PR text.

dir, list, validate, ready, status (and its handoff), context, render, findings,
stack, summary and clean."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from quasar_core import core
from quasar_core import gitops
from quasar_core import nebula_store
from quasar_core import proof_runs
from quasar_core import review_doc
from quasar_core import review_records
from quasar_core import spectext


def cmd_dir(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    try:
        neb.dir.mkdir(parents=True)
    except FileExistsError:
        pass
    else:
        _record_origin(neb)
    neb.phases_dir.mkdir(exist_ok=True)
    print(neb.dir)
    return 0


def _record_origin(neb: nebula_store.Nebula) -> None:
    """Keep the Rex terminal a new nebula is planned in, so that Studio can find its session."""
    block = os.environ.get("REX_BLOCK", "")
    if re.fullmatch(rf"block:{core.UUID}", block):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        (neb.dir / "origin.json").write_text(json.dumps({"rex_block": block, "at": at}) + "\n")


def cmd_list(args) -> int:
    for d in nebula_store.nebula_dirs(nebula_store.quasar_home() / nebula_store.repo_key(gitops.repo_root("."))):
        state = json.loads((d / "state.json").read_text()) if (d / "state.json").exists() else {"phases": {}}
        counts: dict[str, int] = {}
        for ph in state["phases"].values():
            counts[ph["status"]] = counts.get(ph["status"], 0) + 1
        summary = ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "not started"
        print(f"{d.name}\t{summary}")
    return 0


@nebula_store.locked
def cmd_validate(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    _, phases, errors, warnings = neb.load_spec()
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"error: {e}")
    if errors:
        return core.EXIT_FAIL
    neb.save_state(neb.synced_state(phases))
    print(f"ok: {len(phases)} phases, no cycles")
    return 0


@nebula_store.locked
def cmd_ready(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    _, phases, state = neb.require_valid()
    neb.save_state(state)
    for pid in nebula_store.ready_phases(phases, state):
        print(pid)
    return 0


def cmd_handoff(neb: nebula_store.Nebula, pid: str) -> int:
    _, phases, state, ph = nebula_store._running_phase(neb, pid)
    if nebula_store.run_runtime(state) == "sbx":
        from quasar_core import sbx_pilot
        sbx_pilot.open_runtime(state).validate(ph["sbx_guest"])
        notes = {dep: state["phases"][dep].get("note") for dep in phases[pid]["depends_on"]}
        print(json.dumps({"start": nebula_store.phase_handoff(neb, phases[pid], ph), "dependency_notes": notes,
                          "review": str(neb.reviews_dir / f"{pid}.md")}, indent=2))
        return 0
    if not ph.get("worktree"):
        raise core.QuasarError(f"phase {pid} lacks a recorded worktree; restore its phase state")
    for branch in (neb.branch, ph["branch"]):
        if not gitops.branch_exists(neb.repo, branch):
            raise core.QuasarError(f"restore missing branch {branch} before recovering the coder")
    wt = Path(ph["worktree"])
    if not gitops._is_repo_worktree(neb.repo, wt):
        raise core.QuasarError(f"restore the recorded phase worktree at {wt} before recovering the coder")
    head = gitops.git("symbolic-ref", "--quiet", "HEAD", cwd=wt, check=False)
    recorded_ref = gitops.branch_ref(ph["branch"])
    rebase_in_progress = not head and gitops.rebase_head_name(wt) == recorded_ref
    if head != recorded_ref and not rebase_in_progress:
        raise core.QuasarError(f"restore {wt} to its recorded phase branch {ph['branch']} "
                               "before recovering the coder")
    notes = {dep: state["phases"][dep].get("note") for dep in phases[pid]["depends_on"]}
    print(json.dumps({"start": nebula_store.phase_handoff(neb, phases[pid], ph), "dependency_notes": notes,
                      "review": str(neb.reviews_dir / f"{pid}.md"),
                      "rebase_in_progress": rebase_in_progress}, indent=2))
    return 0


def cmd_status(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    if args.handoff is not None:
        return cmd_handoff(neb, args.handoff)
    _, phases, errors, _ = neb.load_spec()
    state = neb.synced_state(phases)
    if args.json:
        for ph in state["phases"].values():
            ph.setdefault("start_sha", None)
        print(json.dumps(state, indent=2, sort_keys=True))
        return 0
    ready = set(nebula_store.ready_phases(phases, state)) if not errors else set()
    print(f"nebula {neb.name}  branch {neb.branch}  dir {neb.dir}")
    at = (state.get("approval") or {}).get("at")
    print("approval: " + {"none": "none", "current": f"current ({at})",
                          "changed": f"changed since {at}"}[nebula_store.approval_status(neb, state)])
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
                                             for k in core.COUNTS))
    if errors:
        print("spec has errors; run `validate`")
    return 0


def phase_context(neb: nebula_store.Nebula, pid: str) -> dict:
    """How full the phase's latest coder's context is, from its transcript: the tokens of
    its last request and what its tool results put there. `unknown` says why there is no
    transcript to read (no coder recorded, or no transcript found), else it is None."""
    from quasar_core import ledger
    coders = [e for e in ledger.read_ledger(neb.dir) if e.get("event") == "agent"
              and e.get("role") == "coder" and e.get("phase") == pid]
    facts = {"phase": pid, "agent_id": None, "transcript": None, "unknown": None, "tokens": None,
             "tool_results": None, "tool_result_chars": None, "repeated": None,
             "repeated_chars": None, "largest_chars": None, "largest_tool": None}
    if not coders:
        facts["unknown"] = f"no coder recorded for {pid}"
        return facts
    agent_id = coders[-1].get("agent_id")
    facts["agent_id"] = agent_id if isinstance(agent_id, str) else None
    recorded = coders[-1].get("transcript")
    if isinstance(recorded, str) and Path(recorded).is_file():
        transcript = Path(recorded)
    else:
        transcript = ledger.find_transcript(agent_id) if isinstance(agent_id, str) else None
    if transcript is None:
        facts["unknown"] = f"no transcript found for coder {agent_id}"
        return facts
    facts["transcript"] = str(transcript)
    facts["tokens"] = ledger.transcript_last_request(transcript)
    context = ledger.transcript_context(transcript)
    facts.update({"tool_results": 0, "tool_result_chars": 0, "repeated": 0, "repeated_chars": 0}
                 if context is None else
                 {"tool_results": context["results"], "tool_result_chars": context["result_chars"],
                  "repeated": context["repeated"], "repeated_chars": context["repeated_chars"],
                  "largest_chars": context["largest_chars"], "largest_tool": context["largest_tool"]})
    return facts


def context_line(facts: dict) -> str:
    if facts["unknown"]:
        return f"context: unknown ({facts['unknown']})"
    from quasar_core import dream_signals
    size = dream_signals.count
    tokens = "unknown" if facts["tokens"] is None else facts["tokens"]
    line = f"context: {tokens} tokens at the last request; tool results {facts['tool_results']}"
    if facts["tool_results"]:
        line += (f" ({size(facts['tool_result_chars'])}), repeated {facts['repeated']} "
                 f"({size(facts['repeated_chars'])}), largest {size(facts['largest_chars'])} "
                 f"from {facts['largest_tool']}")
    return line


def cmd_context(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    if not (neb.dir / "nebula.md").exists():
        raise core.QuasarError(f"missing {neb.dir / 'nebula.md'}")
    if args.phase not in neb.load_spec()[1]:
        raise core.QuasarError(f"unknown phase {args.phase!r}")
    facts = phase_context(neb, args.phase)
    print(json.dumps(facts, indent=2) if args.json else context_line(facts))
    return 0


def stack_entries(neb: nebula_store.Nebula, phases: dict[str, dict], state: dict) -> list[dict]:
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
            raise core.QuasarError(f"phase {pid} has no recorded branch; recover its ownership record before retrying")
        neb.require_branch_owner(claims, branch, pid)
        # `clean --all` deletes phase branches, but their commits stay on the nebula branch.
        ref = gitops.branch_ref(branch) if gitops.branch_exists(neb.repo, branch) else ph["commit"]
        tip = gitops.git("rev-parse", "--verify", f"{ref}^{{commit}}", cwd=neb.repo)
        if tip != ph.get("commit"):
            raise core.QuasarError(f"{branch} moved after {pid} passed ({tip[:10]} != "
                                   f"{str(ph.get('commit'))[:10]})")
        if prev_commit and not gitops.is_ancestor(neb.repo, prev_commit, tip):
            raise core.QuasarError(f"{branch} does not build on the phase before it")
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
    neb = nebula_store.Nebula(args.nebula)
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


def _phase_pr_body(neb: nebula_store.Nebula, meta: dict, phases: dict[str, dict], state: dict,
                   pid: str) -> None:
    entries = stack_entries(neb, phases, state)
    me = next((e for e in entries if e["phase"] == pid), None)
    if me is None and state["phases"].get(pid, {}).get("status") == "passed":
        raise core.QuasarError(f"phase {pid} passed without landing, so it has no pull request")
    if me is None:
        raise core.QuasarError(f"phase {pid} has not passed")
    # Verify every proof before printing anything.
    proof = proof_runs.proof_for_pr(neb, pid, state["phases"][pid])
    also = [(other, proof_runs.proof_for_pr(neb, other, state["phases"][other]))
            for other in unlanded_phases(phases, state, entries).get(pid, [])]
    secs = spectext.sections(spectext.parse_frontmatter(Path(phases[pid]["path"]).read_text())[1])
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
    neb = nebula_store.Nebula(args.nebula)
    meta, phases, errors, _ = neb.load_spec()
    state = neb.synced_state(phases)
    if args.phase:
        if errors:
            raise core.QuasarError("nebula is invalid; run `validate`")
        _phase_pr_body(neb, meta, phases, state, args.phase)
        return 0
    # Verify every proof before printing anything.
    proofs = {pid: proof_runs.proof_for_pr(neb, pid, state["phases"].get(pid, {})) for pid in phases}
    body = spectext.sections(spectext.parse_frontmatter((neb.dir / "nebula.md").read_text())[1]) \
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


def cmd_findings(args) -> int:
    root = nebula_store.quasar_home() / nebula_store.repo_key(gitops.repo_root("."))
    known = [p.name for p in nebula_store.nebula_dirs(root)]
    unknown = [n for n in args.nebulas if n not in known]
    if unknown:
        raise core.QuasarError(f"no nebula named {', '.join(unknown)} for this repository "
                               "(see `quasar.py list`)")
    rounds: list[dict] = []
    for name in sorted(set(args.nebulas)) if args.nebulas else known:
        reviews = root / name / "reviews"
        if not reviews.is_dir():
            continue
        for phase_dir in sorted(p for p in reviews.iterdir() if p.is_dir()):
            rounds += [review_records.review_round(name, phase_dir.name, f)
                       for f in review_records.round_files(phase_dir)]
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


def cmd_render(args) -> int:
    text = review_doc.nebula_document(nebula_store.Nebula(args.nebula))[1]
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        print(out.resolve())
    else:
        sys.stdout.write(text)
    return 0


@nebula_store.locked
def cmd_clean(args) -> int:
    neb = nebula_store.Nebula(args.nebula)
    state = neb.load_state()
    claims = neb.branch_claims()
    if state.get("base_sha"):
        neb.require_branch_owner(claims, neb.branch)
    for pid, ph in state["phases"].items():
        if branch := ph.get("branch"):
            neb.require_branch_owner(claims, branch, pid)
            if args.all and ph.get("cleaned_branch") == branch and gitops.branch_exists(neb.repo, branch):
                raise core.QuasarError(f"cleaned phase branch {branch} already exists; "
                                       "verify its history and remove the conflicting ref before retrying")
        elif ph.get("worktree"):
            raise core.QuasarError(f"phase {pid} has no recorded branch; recover its ownership record before cleanup")
    failed = False
    for ph in state["phases"].values():
        if ph.get("worktree") and Path(ph["worktree"]).exists():
            gitops.git("worktree", "remove", "--force", ph["worktree"], cwd=neb.repo, check=False)
        branch = ph.get("branch")
        if args.all and branch and gitops.branch_exists(neb.repo, branch):
            try:
                gitops.git("branch", "-D", branch, cwd=neb.repo)
            except core.QuasarError as error:
                print(error, file=sys.stderr)
                failed = True
                continue
            if ph["status"] != "passed":
                ph["cleaned_branch"] = branch
                neb.save_state(state)
    shutil.rmtree(neb.checkouts_dir, ignore_errors=True)   # left by interrupted checks
    gitops.git("worktree", "prune", cwd=neb.repo, check=False)
    if not failed:
        print("ok: worktrees and phase branches removed" if args.all else
              "ok: worktrees removed; phase branches kept")
    return 0
