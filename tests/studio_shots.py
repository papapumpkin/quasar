#!/usr/bin/env python3
"""Pictures of Studio's screens at a desktop's and a phone's size, for a person or reviewer to
judge.

    python3 tests/studio_shots.py --out DIR SCREEN...   # `all` for every screen

It builds invented nebulas in a temporary QUASAR_HOME, opens each screen in headless Chrome,
saves <screen>-<size>.png in DIR and prints what each picture shows. A screen registers with
`screen(name, address)`; an address may name one of the IDs `studio` gives."""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_rex  # noqa: E402
import studio_fixture  # noqa: E402
import studio_lessons  # noqa: E402
import studio_run  # noqa: E402
import studio_world  # noqa: E402
import test_quasar  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import auth  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import dream  # noqa: E402
from quasar_core.studio import drafts  # noqa: E402
from quasar_core.studio import revisions  # noqa: E402
from quasar_core.studio import rex  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import service  # noqa: E402, F401  registers every route
from quasar_core.studio import sessions  # noqa: E402
from quasar_core.studio import state  # noqa: E402
from quasar_core.studio import store  # noqa: E402

SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
HOUR = 3600
SCREENS: dict[str, tuple[str, str]] = {}


def screen(name: str, address: str, ready: str = "document.querySelector('main .item') !== null") -> None:
    """Offer the screen at `address` as `name`. Its picture is taken once the script `ready` is true."""
    SCREENS[name] = address, ready


screen("inbox", "#/inbox")
screen("nebulas", "#/nebulas")
screen("new", "#/new", "document.querySelector('main button[type=submit]')?.disabled === false")
screen("sessions", "#/sessions", "document.querySelectorAll('main .item').length > 2 && document.querySelector('.hosts li') !== null")
screen("waiting", "#/sessions/{waiting}", "document.querySelector('.waiting h2') !== null && document.querySelector('.session dl').children.length > 0")

screen("plan", "#/n/orchestrator/retry-policy/plan", "document.querySelectorAll('.phase').length === 3 && document.querySelector('.session dl').children.length > 0")
screen("changes", "#/n/orchestrator/retry-policy/changes", "document.querySelector('.diff') !== null && document.querySelector('.session dl').children.length > 0")
screen("comments", "#/n/orchestrator/retry-policy/comments", "document.querySelector('.remark .need') !== null && document.querySelector('.session dl').children.length > 0")
screen("run", "#/n/quasar/challenger-replay/run", "document.querySelectorAll('.graph-node').length === 4 && document.querySelector('.session dl').children.length > 0")
screen("start", "#/n/orchestrator/worker-retry/run", "document.querySelector('.starting .main') !== null && document.querySelector('.session .explained').innerText.includes('without one')")
screen("decision", "#/n/quasar/spec-conflict/run", "document.querySelector('.needs') !== null && document.querySelector('.session .explained').innerText.includes('without one')")
screen("evidence", "#/n/orchestrator/upload-limits/evidence/backoff",
       "document.querySelector('.criterion.fail') !== null && document.querySelector('.session .explained').innerText.includes('without one')")
screen("evidence-list", "#/evidence")
screen("dream", "#/dream/quasar/L1", "document.querySelectorAll('.source').length > 3 && document.querySelector('.outcome') !== null && document.querySelector('.projects li') !== null")
screen("dream-list", "#/dream", "document.querySelectorAll('main .item').length > 3 && document.querySelector('.projects li') !== null")
screen("dream-draft", "#/dream/quasar/draft/{draft}", "document.querySelector('#draft')?.checkVisibility() === true")


def build_nebulas(quasar: Path, orchestrator: Path) -> None:
    """One nebula or more for every group of the inbox, in two projects."""
    make = studio_world.nebula
    make(quasar, "spec-conflict", "Resolve a spec conflict", {"collect": "passed", "compare": "spec-defect"},
         ago=480, titles={"compare": "Compare the results"}, notes={"compare": "Two criteria contradict each other"})
    make(orchestrator, "retry-limit", "Choose a retry limit", {"classify": "pending", "backoff": "pending"}, ago=1260)
    make(orchestrator, "job-handoff", "Hand over jobs between workers", {"lease": "passed", "handover": "running"},
         ago=2 * HOUR, comments=[studio_world.comment(
             "c1", "Is one lease enough?", "Yes: a worker renews its lease while it works.", ago=2 * HOUR)])
    make(quasar, "lease-expiry", "Expire leases on time", {"expiry": "running", "recovery": "pending"},
         ago=3 * HOUR, capped="expiry", titles={"expiry": "Reject an expired lease"})
    make(quasar, "challenger-replay", "Challenger replay",
         {"collect": "passed", "generalist": "passed", "challenger": "running", "compare": "pending"}, ago=240,
         titles={"collect": "Collect cases", "generalist": "Generalist", "challenger": "Challenger", "compare": "Compare"},
         after={"challenger": "collect", "compare": "generalist, challenger"})
    make(orchestrator, "worker-retry", "Retry a lost worker", {"detect": "pending"}, ago=5 * HOUR, approved=True)
    make(orchestrator, "cluster-rollout", "Cluster rollout", {"build": "passed", "ship": "passed"}, ago=26 * HOUR)


def build_plan(orchestrator: Path, kept: revisions.Revisions) -> None:
    """The retry-policy plan at revision 2 after its first one was stored and commented on."""
    neb = nebula_store.Nebula("retry-policy", orchestrator)
    neb.dir.mkdir(parents=True)
    for revision in studio_fixture.REVISIONS:
        studio_fixture.write_revision(neb.dir, revision)
        studio_world.age(neb.dir, HOUR / revision)
        kept.look()
        if revision == 1:
            seen = neb.fingerprint()
    view.add_comment(neb, "Does the limit count the first attempt?", "Make three retries after a failed upload.", "Constraints",
                     section_id="constraints", revision=seen)
    view.add_reply(neb, "c1", "It does now: three attempts in total.", author="agent")
    view.add_comment(neb, "Say what the person sees when it gives up.", "", "Goal", section_id="goal", revision=neb.fingerprint())


def build_run(orchestrator: Path) -> None:
    """A real run whose second phase passes its checks and fails its review."""
    neb = nebula_store.Nebula("upload-limits", orchestrator)
    neb.dir.mkdir(parents=True)
    studio_fixture.write_revision(neb.dir, 2)
    run = studio_run.Run(studio_run.commands(orchestrator), neb.name)
    run.pass_phase("classify")
    run.start("backoff")
    sha = run.commit("backoff", "upload-defect.sh")
    run.command("check", "backoff")
    run.review("backoff", sha, "fail", studio_run.FAILED)


def build_dream(quasar: Path) -> str:
    """Three finished nebulas whose reviews failed, what was learned from them and a draft: its ID."""
    studio_run.commands(quasar)
    phases = {"worker-queue": "retry", "lease-handoff": "handoff", "cron-scheduler": "expiry"}
    made = {name: studio_world.nebula(quasar, name, f"The {name}", {phase: "passed"}, ago=240 * HOUR) for name, phase in phases.items()}
    for name, phase in phases.items():
        studio_lessons.start(made[name], phase)
        studio_lessons.review(made[name], phase, 1, "D2 a lease that expired a second ago is still accepted. Catch: a test with a past expiry")
        studio_lessons.land(made[name], phase, f"{phase}.py")
    studio_lessons.review(made["cron-scheduler"], "expiry", 2, "D2 an expired lease is accepted when the clock moves back. Catch: a test with a moved clock")
    studio_lessons.review(made["cron-scheduler"], "expiry", 3, "D1 the job runs twice")
    studio_lessons.commit(quasar, "handoff.py", "changed\n", "Hand over the lease with its expiry")
    studio_lessons.git(quasar, "revert", "--no-edit", made["worker-queue"].load_state()["phases"]["retry"]["commit"])
    studio_lessons.write_lessons(quasar, "## Lessons\n- [L1] Lease expiry: test that a lease is refused once it has expired. "
                                 "(seen: worker-queue, lease-handoff, cron-scheduler)\n"
                                 + studio_lessons.why("worker-queue retry round 1", "lease-handoff handoff round 1", "cron-scheduler expiry round 1")
                                 + "\n## Watching\n- [W1] Clocks that move back surprise schedulers. (seen: cron-scheduler)\n"
                                 "\n## Ideas\n- [I1] A second reviewer who reads only the tests finds expiry bugs sooner | compare: "
                                 "one reviewer, and one more who reads only tests (seen: cron-scheduler)\n")
    project = config.project("quasar")
    text = "Finding (I1): a second reviewer finds expiry bugs sooner\n\nCompare: one reviewer and two\nMeasure: rounds until the bug is found"
    return drafts.create("shots-1", project, dream.findings(project)["findings"][2]["id"], text)["id"]


def build_sessions(fake: fake_rex.FakeRex, bindings: sessions.Sessions) -> dict[str, str]:
    """Sessions of both projects in a fake Rex. Returns the binding IDs that addresses may name."""
    quasar, orchestrator = config.projects()
    fake.add_host("studio", "tcp://192.0.2.7:7297", "00000000-0000-4000-8000-000000000099")
    replay = bindings.launch("shots-1", quasar, "claude-code", "quasar-replay")
    bindings.link_nebula(replay["id"], "challenger-replay")
    bindings.save_link(replay["id"], f"rex://session/{replay['session_id'].partition(':')[2]}")
    fake.fault("session.create", exit=1, stderr="Error: the server is shutting down (status=503 code=unavailable)")
    bindings.launch("shots-2", quasar, "claude-code", "lease-expiry")
    fake.fault("session.create")
    own = fake.add_session("orchestrator", [orchestrator["path"]])
    bindings.link_nebula(bindings.attach(orchestrator, None, own["session_id"])["id"], "retry-limit")
    policy = bindings.launch("shots-4", orchestrator, "claude-code", "retry-policy")
    bindings.link_nebula(policy["id"], "retry-policy")
    bindings.save_link(policy["id"], f"rex://session/{policy['session_id'].partition(':')[2]}")
    waiting = bindings.launch("shots-3", orchestrator, "codex", "retry-uploads")
    bindings.save_link(waiting["id"], f"rex://session/{waiting['session_id'].partition(':')[2]}")
    return {"waiting": waiting["id"]}


@contextlib.contextmanager
def studio():
    """A Studio server in this process that shows invented nebulas and sessions: its address, its
    sign-in, and the IDs that addresses may name."""
    before = os.environ.get("QUASAR_HOME")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        os.environ["QUASAR_HOME"] = str(work / "home")
        try:
            repos = [work / name for name in ("quasar", "orchestrator")]
            for repo in repos:
                repo.mkdir()
                gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
                config.add_project(repo)
            build_nebulas(*repos)
            snapshots = state.Snapshots()
            kept = revisions.Revisions(snapshots)
            build_plan(repos[1], kept)
            build_run(repos[1])
            draft = build_dream(repos[0])
            signing = auth.Auth()
            fake = fake_rex.install(work / "rex")
            agents = {name: {**agent, "argv": ["sh"]} for name, agent in rex.AGENTS.items()}
            provider = rex.Rex(fake.program, agents)
            bindings = sessions.Sessions(provider, store.studio_home() / "sessions.json")
            made = {**build_sessions(fake, bindings), "draft": draft}
            httpd = server.make_server(types.SimpleNamespace(
                config=config, auth=signing, snapshots=snapshots, rex=provider, sessions=bindings, revisions=kept,
                secret="unused here"))
            httpd.log = lambda line: None
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{httpd.server_port}", signing, made
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join()
        finally:
            if before is None:
                del os.environ["QUASAR_HOME"]
            else:
                os.environ["QUASAR_HOME"] = before


def show(page: test_quasar.LivePage, name: str, made: dict[str, str], width: int, height: int) -> None:
    """Bring the page to a screen, in a window of this size."""
    address, ready = SCREENS[name]
    address = address.format(**made)
    page.send("Emulation.setDeviceMetricsOverride",
              {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
    page.eval(f"""if (location.hash !== {address!r}) {{
        document.querySelector('.screen').classList.add('old'); location.hash = {address!r}; }}""")
    page.wait_for(f"!document.querySelector('.old') && ({ready})")


def take(page: test_quasar.LivePage, name: str, out: Path, made: dict[str, str]) -> None:
    for size, (width, height) in SIZES.items():
        show(page, name, made, width, height)
        page.eval("window.scrollTo(0, 0); document.activeElement.blur()")
        data = base64.b64decode(page.send("Page.captureScreenshot", {"format": "png"})["data"])
        (out / f"{name}-{size}.png").write_bytes(data)
        heading = page.eval("document.querySelector('h1').innerText")
        items = page.eval("[...document.querySelectorAll('main .item')].filter((n) => n.checkVisibility()).length")
        content = page.eval("document.documentElement.scrollWidth")
        print(f"{name}-{size}.png  {width}x{height}  sha256 {hashlib.sha256(data).hexdigest()}\n"
              f"  heading: {heading}   items: {items}   content width: {content} of {width}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="the folder for the pictures")
    parser.add_argument("screens", nargs="+", choices=["all", *sorted(SCREENS)], metavar="SCREEN",
                        help=f"all, or some of {', '.join(sorted(SCREENS))}")
    parser.add_argument("--light", action="store_true", help="the light scheme instead of the dark one")
    args = parser.parse_args(argv)
    if not test_quasar.CHROME:
        sys.exit("no Chrome or Chromium found; set QUASAR_CHROME")
    args.out.mkdir(parents=True, exist_ok=True)
    browser = test_quasar.Chrome()
    case = unittest.TestCase()   # LivePage leaves its cleanup to a test
    case.chrome = browser
    try:
        with studio() as (origin, signing, made):
            page = test_quasar.LivePage(case, auth.link(origin, signing.new_code()))
            page.send("Emulation.setEmulatedMedia", {"features": [
                {"name": "prefers-color-scheme", "value": "light" if args.light else "dark"}]})
            page.wait_for("document.querySelector('main h1') !== null")
            for name in SCREENS if "all" in args.screens else args.screens:
                take(page, name, args.out, made)
            case.doCleanups()
    finally:
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
