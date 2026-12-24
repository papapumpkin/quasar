"""Nebulas in any stage, for Studio's page tests and for its screenshots. Everything is invented
and written into a temporary QUASAR_HOME."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

from quasar_core import core  # noqa: E402
from quasar_core import nebula_store  # noqa: E402

SHA = "a" * 40
SPEC = """\
---
title: {title}
---
## Goal
{goal}

## Decisions
- 2026-12-01: Start small.
"""
PHASE = """\
---
id: {pid}
title: {title}
depends_on: [{after}]
checks:
  - test -f {pid}.txt
proof:
  - ls
---
## Goal
Do {pid}.

## Context
None.

## Contracts
None.

## Done when
- It works.

## Out of scope
Everything else.
"""


def utc(ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))


def event(kind: str, phase: str, ago: float, **fields) -> dict:
    return {"ts": utc(ago), "event": kind, "phase": phase, **fields}


def age(folder: Path, ago: float) -> None:
    """Make every file of a nebula look last modified `ago` seconds before now."""
    at = time.time() - ago
    for path in folder.rglob("*"):
        if path.is_file():
            os.utime(path, (at, at))


def comment(cid: str, *bodies: str, ago: float = 600, resolved: bool = False) -> dict:
    """A comment whose entries are by the person and the agent in turn."""
    return {"id": cid, "quote": "", "section": "Goal", "section_id": "goal", "at": utc(ago), "resolved": resolved,
            "thread": [{"author": ("you", "agent")[n % 2], "at": utc(ago), "body": body}
                       for n, body in enumerate(bodies)]}


def nebula(repo: Path, name: str, title: str, phases: dict[str, str], *, ago: float = 600,
           titles: dict[str, str] | None = None, notes: dict[str, str] | None = None, defects: int = 1,
           capped: str | None = None, approved: bool = False, comments: list[dict] = (),
           goal: str = "Demonstrate one stage.", after: dict[str, str] | None = None) -> nebula_store.Nebula:
    """Write a nebula whose phases, one after the other, have these statuses, or write it again.
    `after` gives what phases depend on instead, such as "a, b".
    `capped` is a phase that failed as many reviews as the scheduler allows. A phase that has
    passed landed `ago` seconds ago. `phases` that are all pending give a draft."""
    neb = nebula_store.Nebula(name, repo)
    neb.phases_dir.mkdir(parents=True, exist_ok=True)
    (neb.dir / "nebula.md").write_text(SPEC.format(title=title, goal=goal))
    previous = ""
    for n, pid in enumerate(phases, 1):
        text = PHASE.format(pid=pid, title=(titles or {}).get(pid, f"Phase {pid}"), after=(after or {}).get(pid, previous))
        (neb.phases_dir / f"{n:02d}-{pid}.md").write_text(text)
        previous = pid
    state, events = {"phases": {}}, []
    for pid, status in phases.items():
        saved = state["phases"][pid] = {"status": status, "counts": dict.fromkeys(core.COUNTS, 0)}
        if notes and pid in notes:
            saved["note"] = notes[pid]
        if status != "pending":
            events.append(event("start", pid, ago + 60))
        if status == "passed":
            events.append(event("land", pid, ago, sha=SHA, outcome="landed"))
        if status == "spec-defect":
            saved["counts"]["spec_defects"] = defects
            events.append(event("set", pid, ago, status="spec-defect"))
        if pid == capped:
            saved |= {"commit": SHA, "counts": {**saved["counts"], "failed_reviews": core.REVIEW_CAP}}
            events += [event("review", pid, ago, sha=SHA, verdict="fail", round=n)
                       for n in range(1, core.REVIEW_CAP + 1)]
    neb.save_state(state)
    (neb.dir / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    (neb.dir / "comments.json").write_text(json.dumps({"next": len(comments) + 1, "comments": list(comments)}))
    if approved:
        nebula_store.approve_nebula(neb, neb.fingerprint())
    age(neb.dir, ago)
    return neb
