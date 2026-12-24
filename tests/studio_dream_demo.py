#!/usr/bin/env python3
"""Show what Dream tells of past nebulas, as Studio's routes give it: a lesson with its sources, a
finding that two reviews repeated, what became of the work, and a draft. The nebulas are invented,
and a real Studio server answers."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_rex  # noqa: E402
import studio_lessons  # noqa: E402
import studio_run  # noqa: E402
import studio_world  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import service  # noqa: E402
from studio_plan_demo import Browser, expect  # noqa: E402

TEXT = "Compare: `one` and $(two)\n\nMeasure: \"rounds\" until it's found\n"


def build(repo: Path) -> None:
    """Two nebulas with failed reviews and landed work, and a lesson that names two of the reviews."""
    studio_run.commands(repo)
    queue = studio_world.nebula(repo, "worker-queue", "Queue the work", {"retry": "passed"})
    lease = studio_world.nebula(repo, "lease-handoff", "Hand over leases", {"handoff": "passed"})
    for neb, phase in ((queue, "retry"), (lease, "handoff")):
        studio_lessons.start(neb, phase)
        studio_lessons.review(neb, phase, 1, "D2 an expired lease is still accepted. Catch: a test with a past expiry")
    studio_lessons.review(lease, "handoff", 2, "D1 the lease is handed over twice. Catch: a test with two workers")
    studio_lessons.review(lease, "handoff", 3, "D1 both workers hold the lease. Catch: a test with two workers")
    first = studio_lessons.land(queue, "retry", "queue.py")
    studio_lessons.land(lease, "handoff", "lease.py")
    studio_lessons.commit(repo, "lease.py", "changed\n", "Log each handover")
    studio_lessons.git(repo, "revert", "--no-edit", first)
    studio_lessons.write_lessons(repo, "## Lessons\n- [L1] Test that an expired lease is refused. (seen: worker-queue, lease-handoff)\n"
                                 + studio_lessons.why("worker-queue retry round 1", "lease-handoff handoff round 1"))


def tell(found: dict) -> None:
    print(f"  {found['id']}: {found['title']}")
    print(f"  occurrences {found['occurrences']}, reviews {found['round_count']}")
    for s in found["sources"]:
        print(f"    {s['link']}: {s['nebula']}, phase {s['phase']}, {s['kind']} {s['round']}, {s['verdict']}: {s['excerpt']}")


def show(repo: Path, project: str) -> None:
    browser = Browser(service.start(0)["port"], project)

    def get(path: str) -> dict:
        status, data = browser.ask("GET", path)
        expect(f"GET {path.split('?')[0]} answers", status == 200)
        return data

    print("A lesson and its sources")
    lesson, repeated = get(f"/api/dream?project={project}")["findings"]
    tell(lesson)
    exact = [s for s in lesson["sources"] if s["link"] == "exact"]
    expect("two exact rounds in two nebulas", len({s["nebula"] for s in exact}) == 2 == lesson["round_count"])
    expect("the other failed rounds are only candidates", [s["round"] for s in lesson["sources"][2:]] == [2, 3])

    print("\nA finding that two reviews of one phase repeated")
    tell(repeated)
    expect("two rounds of one phase are one occurrence", (repeated["occurrences"], repeated["round_count"]) == (1, 2))
    expect("what would catch it is apart", repeated["catch"] == "a test with two workers")

    print("\nThe three labels")
    opened = get(f"/api/dream/{project}/L1")
    for s in exact:
        print(f"  Rejected in review: {s['nebula']}, phase {s['phase']}, round {s['round']}")
    for o in opened["outcomes"]:
        for label, commits in (("Reverted after landing", o["reverts"]), ("Changed later", o["follow_ups"])):
            for c in commits:
                print(f"  {label}: {o['nebula']}, phase {o['phase']}, by \"{c['subject']}\"")
    expect("one phase was reverted and the other one changed later",
           [(len(o["reverts"]), len(o["follow_ups"])) for o in opened["outcomes"]] == [(1, 0), (0, 1)])

    print("\nA draft of an experiment")
    status, made = browser.ask("POST", "/api/drafts", {"request_id": "demo-1", "project": project, "finding": "L1", "text": TEXT})
    expect("it is made", status == 200)
    again = browser.ask("POST", "/api/drafts", {"request_id": "demo-1", "project": project, "finding": "L1", "text": TEXT})[1]
    (kept,) = get(f"/api/drafts?project={project}")["drafts"]
    print(f"  {kept['text']!r}")
    expect("it reads back unchanged", kept["text"] == TEXT)
    expect("the same request made no second one", again["id"] == made["id"] == kept["id"])


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        repo = work / "orchestrator"
        repo.mkdir()
        fake_rex.install(work / "bin")
        os.environ.update(QUASAR_HOME=str(work / "home"), PATH=f"{work / 'bin'}{os.pathsep}{os.environ['PATH']}")
        gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
        project = config.add_project(repo)["id"]
        build(repo)
        (folder,) = [p for p in (work / "home").iterdir() if p.name != "studio"]
        before = studio_lessons.tree(folder)
        try:
            show(repo, project)
        finally:
            service.stop()
        after = studio_lessons.tree(folder)
        print("\nThe nebula folders and the lessons file")
        print(f"  before {before[:16]}, after {after[:16]}")
        expect("nothing in them changed", before == after)


if __name__ == "__main__":
    main()
