"""The scheduler's next step, decided from a nebula's phases and ledger.

`next_actions` makes the decisions of the run skill's sections 2 to 5 from the
phase specs and the ledger events alone, so a ledger prefix replays exactly.
The live CLI also supplies pending retries for retained checkouts. It uses
`with_state` to flag disagreements between the actions and state.json before
printing the result.

An action is {"action", "phase", "sha", "command", "say"}. `ACTIONS` below gives
each kind's command and what to say (either may be None); `<name>`, `<phase>`,
`<sha>` and the other fields in braces are filled in, while `<...>` placeholders
in angle brackets are left for the scheduler to fill.
"""

from __future__ import annotations

import quasar

FINAL = "-"   # the phase of the whole-nebula action

# kind: (command, say). Fields: {name}, {phase}, {sha}, {deps}, {fails}, {cap}.
ACTIONS: dict[str, tuple[str | None, str | None]] = {
    "start": ("quasar start {name} {phase}",
              "Spawn a coder agent with fresh context, given the start JSON and its "
              "dependencies' handoff notes, then record it with `quasar agent {name} {phase} coder <agent-id>`."),
    "blocked": (None, "Waits for its dependencies to pass: {deps}."),
    "wait": (None, "The coder is working; a resumed session that has lost it runs "
                   "`quasar start {name} {phase}` again and spawns a fresh coder."),
    "check": ("quasar check {name} {phase}", None),
    "review": ("quasar review {name} {phase} {sha} pass|fail --report <file>",
               "Spawn a new reviewer agent with fresh context for {sha10}, record it with "
               "`quasar agent {name} {phase} reviewer <agent-id>`, then record its verdict."),
    "land": ('quasar land {name} {phase} {sha} --note "<the coder\'s Handoff text>" '
             '--friction "<the coder\'s Friction text>"', None),
    "fix": (None, "Send the blocking findings in reviews/{phase}.md to the live coder. "
                  "If none is live, use `quasar status {name} --handoff {phase}` and spawn a replacement with "
                  "those findings. Record it with `quasar agent {name} {phase} coder <agent-id>`."),
    "review-cap": (None, "The phase has failed {fails} reviews under this spec (cap {cap}): as "
                         "the planner, fix the spec and run `quasar start`, or mark it spec-defect."),
    "rebase": (None, "Ask the live coder to run `git rebase refs/heads/quasar/{name}`, run check and report READY. "
                     "If none is live, use `quasar status {name} --handoff {phase}` and spawn a replacement with "
                     "that instruction. If the handoff reports a rebase in progress, resolve conflicts and "
                     "run `git rebase --continue`. Record the coder with "
                     "`quasar agent {name} {phase} coder <agent-id>`."),
    "fix-spec": ("quasar set {name} {phase} pending",
                 "Fix the spec as the planner, then set the phase pending so it can start again."),
    "done": (None, None),
    "final-review": ("quasar agent {name} - reviewer <agent-id>",
                     "Wait for a live final reviewer. If none is live and you have no verdict, "
                     "spawn a fresh reviewer in nebula mode and record it with "
                     "`quasar agent {name} - reviewer <agent-id>`. A PASS is required for publication."),
    "check-state": (None, "The ledger says {derived} but state.json says {status}, so the two "
                          "disagree: follow the run skill for this phase."),
}

# The status state.json should hold for each action kind.
STATUS_OF = {"done": "passed", "fix-spec": "spec-defect", "start": "pending", "blocked": "pending",
             **{k: "running" for k in ("wait", "check", "review", "land", "fix", "review-cap", "rebase")}}

PHASE_EVENTS = ("start", "check", "review", "land", "set", "candidate-submitted")


ISOLATED_ACTIONS = {
    "start": (ACTIONS["start"][0], "After start, launch `quasar coder {name} {phase}`."),
    "wait": ("quasar coder {name} {phase}", "Resume the isolated coder in its recorded guest if needed."),
    "review": ("quasar candidate {name} {phase}",
               "Give the bounded candidate data to a fresh reviewer. Use `quasar check {name} {phase}` "
               "for executable verification. Record the verdict using `quasar review {name} {phase} {sha} pass|fail --report <file>`."),
    "fix": ('quasar coder {name} {phase} --guidance "<blocking findings>"', None),
    "rebase": ('quasar coder {name} {phase} --guidance "Resubmit against the current integration base."', None),
    "final-review": ("quasar candidate {name} -",
                     "Give the bounded final diff from `quasar candidate {name} -` to a fresh reviewer. "
                     "Record its verdict using `quasar review {name} - <sha> pass|fail --report <file>`."),
}


def action(kind: str, phase: str, sha: str | None = None, name: str = "<name>",
           *, isolated: bool = False, **fields) -> dict:
    """One action of `kind`, its command and say filled in from ACTIONS."""
    command, say = ISOLATED_ACTIONS.get(kind, ACTIONS[kind]) if isolated else ACTIONS[kind]
    values = {"name": name, "phase": phase, "sha": sha, "sha10": (sha or "")[:10],
              "cap": quasar.REVIEW_CAP, **fields}
    return {"action": kind, "phase": phase, "sha": sha,
            "command": command.format(**values) if command else None,
            "say": say.format(**values) if say else None}


def phase_specs(neb) -> list[dict]:
    """The nebula's phases as [{id, depends_on, lands}] in phase order, read with
    quasar.py's own spec reader. Raises QuasarError when the spec has errors."""
    _, phases, errors, _ = neb.load_spec()
    if errors:
        raise quasar.QuasarError("nebula is invalid; run `validate` for details:\n  "
                                 + "\n  ".join(errors))
    return specs_of(phases)


def specs_of(phases: dict[str, dict]) -> list[dict]:
    """Phases as quasar.py's spec reader returns them, as [{id, depends_on, lands}]
    in phase order."""
    return [{"id": p["id"], "depends_on": list(p["depends_on"]), "lands": p["lands"]}
            for p in sorted(phases.values(), key=lambda p: p["file"])]


def checked_commit_can_land(events: list[dict]) -> bool:
    """Whether a successful check can reuse a prior review approval."""
    if any(e.get("coder_runtime") == "sbx" for e in events if e["event"] == "start"):
        prior = next((e for e in reversed(events[:-1])
                      if e["event"] in ("review", "start", "candidate-submitted")), {})
        return prior.get("verdict") == "pass" and prior.get("sha") == events[-1].get("sha")
    last_verdict = {}
    attempt = None
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        if event.get("event") == "start" and event.get("restart_after_cleanup") is True:
            attempt = index + 1
            break
        if event.get("event") in ("land", "review"):
            last_verdict = last_verdict or event
    can_land = last_verdict.get("verdict") == "pass" or last_verdict.get("outcome") == "behind"
    return can_land and (attempt is None or _restart_approval(events[attempt:]))


def _restart_approval(events: list[dict]) -> bool:
    """Track the current approval and rejections within the cleanup restart."""
    approved = None
    rejected = set()
    for event in events:
        kind, sha = event.get("event"), event.get("sha")
        if kind == "start" and event.get("review_reset") is True:
            approved = None
            rejected.clear()
        elif kind == "land" and event.get("outcome") == "needs-review":
            approved = None
        elif kind == "review":
            if event.get("verdict") == "pass":
                approved = sha
                rejected.discard(sha)
            elif event.get("verdict") == "fail":
                rejected.add(sha)
                if approved == sha:
                    approved = None
    return approved is not None and events[-1].get("sha") not in rejected


def _phase_action(pid: str, events: list[dict], name: str) -> dict:
    """The action for one phase from its own events, before dependencies are
    considered: "start" here means the phase is pending."""
    last = events[-1] if events else None
    if last is None:
        return action("start", pid, name=name)
    kind, sha = last.get("event"), last.get("sha")
    if kind == "start":
        return action("wait", pid, name=name)
    if kind == "set":
        status = last.get("status")
        if status == "pending":
            return action("start", pid, name=name)
        if status == "spec-defect":
            return action("fix-spec", pid, name=name)
        return action("wait", pid, name=name)
    if kind == "candidate-submitted":
        return action("check", pid, sha, name)
    if kind == "check":
        if last.get("ok") is not True:
            return action("wait", pid, name=name)
        next_kind = "land" if checked_commit_can_land(events) else "review"
        return action(next_kind, pid, sha, name)
    if kind == "review":
        if last.get("verdict") == "pass":
            return action("land", pid, sha, name)
        fails = quasar.failed_reviews(events)
        if fails >= quasar.REVIEW_CAP:
            return action("review-cap", pid, sha, name, fails=fails)
        return action("fix", pid, sha, name)
    outcome = last.get("outcome")
    if outcome in ("landed", "passed-no-land"):
        return action("done", pid, sha, name)
    if outcome == "behind":
        return action("rebase", pid, sha, name)
    return action("review", pid, sha, name)   # needs-review


def next_actions(phases: list[dict], events: list[dict], name: str = "<name>",
                 *, retry_phases: set[str] | None = None, isolated: bool = False) -> list[dict]:
    """The scheduler's actions now: one per phase, in phase order, then one
    `final-review` action (phase "-") when every phase is done. `name` is the
    nebula name written into the commands. Retained checkout failures in
    `retry_phases` are pending starts and follow the same dependency rules."""
    retry_phases = retry_phases or set()
    ids = {p["id"] for p in phases}
    own: dict[str, list[dict]] = {pid: [] for pid in ids}
    for e in events:
        if e.get("event") in PHASE_EVENTS and e.get("phase") in ids:
            own[e["phase"]].append(e)
    actions = {pid: action("start", pid, name=name) if pid in retry_phases
               else _phase_action(pid, own[pid], name) for pid in ids}
    done = {pid for pid, a in actions.items() if a["action"] == "done"}
    out = []
    for p in phases:
        a = actions[p["id"]]
        unmet = [d for d in p["depends_on"] if d not in done]
        if a["action"] == "start" and unmet:
            a = action("blocked", p["id"], name=name, deps=", ".join(unmet))
        out.append(a)
    if out and len(done) == len(out):
        out.append(action("final-review", FINAL, name=name))
    if isolated or any(event.get("coder_runtime") == "sbx" for event in events):
        for index, item in enumerate(out):
            if item["action"] in ISOLATED_ACTIONS:
                out[index] = action(item["action"], item["phase"], item["sha"], name, isolated=True)
    return out


def with_state(actions: list[dict], statuses: dict[str, str], name: str = "<name>") -> list[dict]:
    """`actions` with each phase's action replaced by `check-state` where the status it
    implies differs from state.json's (`statuses`: phase id to status). The final
    review is dropped when any phase disagrees."""
    out = []
    for a in actions:
        if a["phase"] == FINAL:
            continue
        derived, status = STATUS_OF[a["action"]], statuses.get(a["phase"])
        if derived != status:
            a = action("check-state", a["phase"], a["sha"], name, derived=derived, status=status)
        out.append(a)
    if all(a["action"] == "done" for a in out):
        out += [a for a in actions if a["phase"] == FINAL]
    return out


def text(actions: list[dict]) -> str:
    """One line per action with its command or instruction, omitting done and blocked."""
    lines = []
    for a in actions:
        if a["action"] in ("done", "blocked"):
            continue
        sha = f" {a['sha'][:10]}" if a["sha"] else ""
        instruction = a["say"] if a["action"] == "final-review" else a["command"] or a["say"]
        if a["action"] == "review" and a["command"].startswith("quasar candidate "):
            instruction = f"{instruction}. {a['say']}"
        lines.append(f"{a['action']} {a['phase']}{sha}: {instruction}")
    return "".join(line + "\n" for line in lines)
