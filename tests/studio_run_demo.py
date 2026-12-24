#!/usr/bin/env python3
"""Show a phase whose checks pass while its review fails, its repair, and the first round still
readable, as Studio's routes tell it. The run is made with quasar's real commands in a temporary
repository, without an agent, and a real Studio server answers."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_rex  # noqa: E402
import studio_fixture  # noqa: E402
import studio_run  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import service  # noqa: E402
from studio_plan_demo import Browser, expect  # noqa: E402

PHASE = "backoff"


def tell(browser: Browser, query: str = "") -> dict:
    """Print a phase's latest check beside one review of it."""
    got = browser.get(f"/phases/{PHASE}/evidence{query}")
    found, entries = got["criteria"], got["timeline"]["entries"]
    review = next(e for e in entries if e["kind"] == "review" and e["round"] == found["round"])
    check = next(e for e in reversed(entries) if e["kind"] == "check" and e["sha"] == review["sha"])
    print(f"  {check['summary']} at {check['sha'][:10]}")
    print(f"  {review['summary']} at {review['sha'][:10]}, round {review['round']}"
          + (f" ({found['older']})" if found["older"] else ""))
    for c in found["criteria"]:
        print(f"    D{c['n']} {c['result']}: {c['words']}")
    return {"check": check, "review": review, **found}


def show(repo: Path) -> None:
    project = config.add_project(repo)["id"]
    neb = nebula_store.Nebula(studio_run.NAME, repo)
    neb.dir.mkdir(parents=True)
    studio_fixture.write_revision(neb.dir, 2)
    run = studio_run.Run(studio_run.commands(repo))
    browser = Browser(service.start(0)["port"], project)

    print("Phase classify runs and lands; phase backoff passes its checks and fails its review")
    run.pass_phase("classify")
    run.start(PHASE)
    defective = run.commit(PHASE, "upload-defect.sh")
    run.command("check", PHASE)
    run.review(PHASE, defective, "fail", studio_run.FAILED)
    first = tell(browser)
    expect("the checks are green and the review of the same commit failed", first["check"]["ok"] and not first["review"]["ok"])
    expect("D1 failed", first["criteria"][0]["result"] == "fail")

    print("\nThe agent corrects it, and a new review passes")
    corrected = run.commit(PHASE)
    run.command("check", PHASE)
    run.review(PHASE, corrected, "pass", studio_run.PASSED[PHASE])
    run.command("land", PHASE, corrected)
    second = tell(browser)
    expect("it is another commit", second["sha"] == corrected != defective)
    expect("every criterion passed", all(c["result"] == "pass" for c in second["criteria"]))

    print("\nThe first round, afterwards")
    old = tell(browser, "?round=1")
    expect("it is still the failed one", old["sha"] == defective and old["criteria"][0]["result"] == "fail")
    for kind in ("review", "check"):
        record = old[kind]["record"]
        text = browser.get(f"/phases/{PHASE}/evidence/{record['kind']}/{record['number']}")["text"]
        print(f"  {record['kind']} {record['number']}: {len(text.splitlines())} lines")
        expect("it names the first commit", defective in text)

    print("\nHistory")
    for e in browser.get(f"/phases/{PHASE}/evidence")["timeline"]["entries"]:
        print(f"  {e['kind']}: {e['summary']}" + (f" at {e['sha'][:10]}" if e["sha"] else ""))


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        repo = work / "orchestrator"
        repo.mkdir()
        fake_rex.install(work / "bin")
        os.environ.update(QUASAR_HOME=str(work / "home"), PATH=f"{work / 'bin'}{os.pathsep}{os.environ['PATH']}")
        gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
        try:
            show(repo)
        finally:
            service.stop()


if __name__ == "__main__":
    main()
