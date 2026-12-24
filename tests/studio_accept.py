#!/usr/bin/env python3
"""The acceptance run of Quasar Studio: scenarios A1 to A10, then how it stands with the terminal
(F2, F3), a plain copy (F5) and who is let in (F6).

    python3 tests/studio_accept.py              # sessions in the real Rex
    python3 tests/studio_accept.py --fake-rex   # tests/fake_rex.py in its place everywhere

Everything happens in temporary repositories and QUASAR_HOMEs, with Studio started by its real
command. A line says `pass`, `fail`, `blocked` with the reason, or `simulated` where something stood
in for Rex, an agent, a reviewer or a host. In the real Rex this makes one session, which runs
`sh`, and closes that one. Nothing of the person's own is printed."""

from __future__ import annotations

import argparse
import contextlib
import http.server
import json
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_rex  # noqa: E402
import studio_dream_demo  # noqa: E402
import studio_fixture  # noqa: E402
import studio_lessons  # noqa: E402
import studio_measure  # noqa: E402
import studio_run  # noqa: E402
import studio_world  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import ledger  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import rex  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import store  # noqa: E402
from studio_accept_tools import Browser, Terminal, World, ask, expect, wait_for  # noqa: E402

NEBULA = studio_run.NAME
PROJECT, LESSONS = "orchestrator", "quasar"   # the two repositories, whose folder names are also their IDs in Studio
HOME = f"/api/nebulas/{PROJECT}/{NEBULA}"
PLAN = f"#/n/{PROJECT}/{NEBULA}"
SIZES = ((1440, 900), (390, 844), (320, 700))
EVIL = '<img src=x onerror="window.hacked = true"><script>window.hacked = true</script>'
FIRST_RULES = ("Make three retries after a failed upload.", "Stop on every 4xx response.")
FINAL_RULES = ("Make three total attempts, including the first.", "Retry HTTP 429 using Retry-After. Stop on every other 4xx response.")
STEPS = "docs/studio.md, Acceptance, has the steps to check it by hand"


def short(rex_id: str) -> str:
    return rex_id[:rex_id.index(":") + 9]


class Acceptance:
    def __init__(self, work: Path, real: bool, browser: Browser):
        self.work, self.real, self.browser = work, real, browser
        self.failed = False
        self.trouble = ""   # why the session couldn't be made
        self.fake = fake_rex.install(work / "bin")
        agent = work / "bin" / "claude"   # Studio only looks whether it is there
        agent.write_text("#!/bin/sh\n")
        agent.chmod(0o755)
        self.planning = World(work / "planning", work / "bin")
        self.repo = self.planning.repository(PROJECT)
        self.lessons = self.planning.repository(LESSONS)
        self.sessions = World(work / "sessions", None if real else work / "bin")
        self.terminal = Terminal(self.sessions, self.sessions.repository(PROJECT), real)
        with self.planning.here():
            self.neb = nebula_store.Nebula(NEBULA, self.repo)

    # -- telling --------------------------------------------------------------
    def tell(self, name: str, status: str, words: str) -> None:
        self.failed |= status == "fail"
        for private in (self.work, ROOT, Path.home()):
            words = words.replace(str(private), "...")
        words = re.sub(r"\b(session|block|window):([0-9a-f]{8})-[0-9a-f-]{27}", r"\1:\2", words)
        print(f"{name} {status} {' '.join(words.split())[:400]}", flush=True)

    def part(self, name: str, scenario) -> None:
        """Run what yields (status, what was observed); what goes wrong is a `fail`."""
        try:
            for status, words in scenario():
                self.tell(name, status, words)
        except Exception as e:   # whatever it is, the other scenarios still run
            self.tell(name, "fail", f"{type(e).__name__}: {e}")

    def native(self, words: str) -> tuple[str, str]:
        """What was seen of a session: a `pass` only in the real Rex."""
        return ("pass", words) if self.real else ("simulated", f"{words} (fake rex)")

    # -- planning -------------------------------------------------------------
    def a1(self):
        world = self.planning
        for repo in (self.repo, self.lessons):
            world.quasar("studio", "add", cwd=repo)
        self.page = page = self.browser.page(world.start(self.repo))
        world.sign_in()
        page.go("#/inbox", "Inbox")
        page.press("New nebula", ".top")
        page.wait_for("document.querySelector('main form [type=submit]')?.disabled === false")
        page.eval(f"""const project = document.querySelector('main form select');
            project.value = '{PROJECT}'; project.dispatchEvent(new Event('change'))""")
        page.press("Start in Rex", times=2)
        page.wait_for("location.hash.startsWith('#/sessions/')")
        page.see("Waiting for the plan")
        (made,) = self.fake.server()["sessions"]
        (bound,) = world.call("GET", "/api/sessions")["sessions"]
        expect("the binding names the one session", bound["session_id"] == made["session_id"])
        expect("Rex was asked once", len(self.fake.calls("session.create")) == 1)
        self.planned_in = made
        yield "simulated", f"a double click on Start in Rex made one session, {short(made['session_id'])}, in the project's folder (fake rex)"

        own = self.fake.add_session("kept conversation", [str(self.repo)])
        other = self.browser.page(world.link())
        other.go("#/new/attach", "kept conversation")
        other.eval(f"""const project = document.querySelector('main select');
            project.value = '{PROJECT}'; project.dispatchEvent(new Event('change'))""")
        other.press("Attach: kept conversation", times=2)
        other.wait_for("location.hash.startsWith('#/sessions/')")
        bound = [b for b in world.call("GET", "/api/sessions")["sessions"] if b["session_id"] == own["session_id"]]
        expect("one binding for the attached session", len(bound) == 1)
        expect("Rex has the same sessions and was asked to create none",
               [s["session_id"] for s in self.fake.server()["sessions"]] == [made["session_id"], own["session_id"]]
               and len(self.fake.calls("session.create")) == 1)
        yield "simulated", f"attaching {short(own['session_id'])} twice kept that session and its one terminal, and created nothing (fake rex)"

    def edit(self, revision: int) -> str:
        """What the planning agent would write; the version of the plan."""
        studio_fixture.write_revision(self.neb.dir, revision)
        return self.neb.fingerprint()

    def a2(self):
        page = self.page
        folder = self.planning.quasar("dir", NEBULA, cwd=self.repo, REX_BLOCK=self.planned_in["blocks"][0]["block_id"]).strip()
        expect("quasar names the nebula's folder", Path(folder) == self.neb.dir)
        began = time.monotonic()
        self.first = self.edit(1)
        page.wait_for(f"location.hash === '{PLAN}/plan'")
        for words in (*FIRST_RULES, "Draft", "Retry failed uploads"):
            page.see(words)
        took = time.monotonic() - began
        expect(f"it took {took:.1f} seconds, at most 10", took < 10)
        linked = self.planning.call("GET", f"{HOME}/session")["session"]
        expect("the plan is linked to its session", linked["session_id"] == self.planned_in["session_id"])
        yield "simulated", ("a script in place of the agent wrote a plan with three retries that stops on every 4xx; the page that waited at the session "
                            "opened it, linked by REX_BLOCK (fake rex)")
        yield "pass", f"Studio showed the draft {took:.1f} s after it was written, with both rules, from quasar's own files"

    def a3(self):
        self.second = self.edit(2)
        yield "simulated", "a script in place of the agent wrote the clarified rules"
        self.page.go(f"{PLAN}/changes", FINAL_RULES[0])
        shown = self.page.text()
        expect("both rules are shown as replaced", all(rule in shown for rule in FIRST_RULES + FINAL_RULES))
        self.page.go(f"{PLAN}/plan", FINAL_RULES[0])
        plan = " ".join(s["html"] for s in self.planning.call("GET", f"{HOME}/plan")["sections"])
        expect("no old rule is left in the plan", not any(rule in plan for rule in (*FIRST_RULES, "retried three times")))
        expect("a criterion and a check allow three attempts", "at most three times in total" in plan and "-eq 3" in plan)
        phases = [p["id"] for p in self.planning.call("GET", HOME)["doc"]["phases"]]
        expect("the three phases are there", phases == ["classify", "backoff", "recovery"])
        yield "pass", "Changes shows both replaced rules; the plan has neither old one, the phases classify, backoff and recovery, and a check for three attempts"

    def a4(self):
        call, seen = self.planning.call, self.second
        made = call("POST", f"{HOME}/comments", {"request_id": "accept-1", "body": "Does this count the first attempt?", "section_id": "constraints",
                                                "section": "Constraints", "quote": FINAL_RULES[0], "revision": seen})
        with (self.neb.dir / "nebula.md").open("a") as f:
            f.write("- 2026-12-02: Three attempts are enough for a passing failure.\n")
        self.third = self.neb.fingerprint()
        yield "simulated", "a second client, a script, changed the plan while the page was open"
        self.page.see("The plan changed while this page was open", ".approve")
        expect("the open page doesn't offer to approve it", "Approve plan" not in self.page.text(".approve"))
        call("POST", f"{HOME}/approve", {"revision": seen}, status=409)
        expect("nothing is approved", nebula_store.approval_status(self.neb, self.neb.load_state()) == "none")
        self.page.go(f"{PLAN}/changes/{seen}", "Three attempts are enough")
        (comment,) = view.load_comments(self.neb)
        expect("the comment keeps its version", (comment["id"], comment["revision"]) == (made["id"], seen))
        expect("its section can be read as it was", FINAL_RULES[0] in call("GET", f"{HOME}/revisions/{seen}/sections/constraints")["html"])
        self.page.go(f"{PLAN}/comments", "Does this count the first attempt?")
        yield "pass", f"approving version {seen[:8]} got 409 and approved nothing; its difference to {self.third[:8]} is shown; the comment stays with {seen[:8]}"

    def a5(self):
        page, world = self.page, self.planning
        creates = len(self.fake.calls("session.create"))
        page.go(f"{PLAN}/plan", "Three attempts are enough")
        page.eval("document.querySelectorAll('.approve button').forEach((b) => b.textContent.startsWith('I have read') && b.click())")
        page.see("Approve plan", ".approve")
        page.press("Approve plan", ".approve")
        page.see("You approved this version", ".approve")
        expect("the approval is of this version", self.neb.load_state()["approval"]["fingerprint"] == self.third)
        expect("no event, no history, no session", (view.load_events(self.neb), ledger.read_ledger(self.neb.dir), len(self.fake.calls("session.create")))
               == ([], [], creates))
        page.go(f"{PLAN}/run", "Approved, not started")
        yield "pass", f"approving version {self.third[:8]} started nothing: no event for an agent and no ledger entry; Run says Approved, not started"

        world.quasar("view", NEBULA, "--no-open", cwd=self.repo)
        try:
            agent = subprocess.Popen([sys.executable, str(world.program), "view", NEBULA, "--wait"], cwd=self.repo, env=world.env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                wait_for("the agent to wait", lambda: view.listening(self.neb))
                page.press("Start the run")
                page.see("Handed over, not started yet")
                told, _ = agent.communicate(timeout=60)
            finally:
                if agent.poll() is None:
                    agent.kill()
                    agent.communicate()
        finally:
            world.quasar("view", NEBULA, "--stop", cwd=self.repo)
        expect("the agent is told to run it", f"Start the quasar:run skill for {NEBULA} now." in told)
        again = [world.call("POST", f"{HOME}/run", {"revision": self.third}) for _ in range(2)]
        expect("asking again hands over nothing more", again[0] == again[1] and len(view.load_events(self.neb)) == 1)
        expect("it isn't called running", world.call("GET", HOME)["stage"] == "approved")
        self.run = studio_run.Run(studio_run.commands(self.repo), NEBULA)
        self.run.start("classify")
        page.see("Running")
        yield "simulated", ("a script in place of the agent waited in quasar view --wait and was told once, though the request was repeated as after "
                            "a lost answer; Run said Running only after quasar start")

    def a6(self):
        run, page = self.run, self.page
        sha = run.commit("classify")
        run.command("check", "classify")
        run.review("classify", sha, "pass", studio_run.PASSED["classify"])
        run.command("land", "classify", sha)
        run.start("backoff")
        defective = run.commit("backoff", "upload-defect.sh")
        run.command("check", "backoff")
        run.review("backoff", defective, "fail", studio_run.FAILED)
        page.go(f"{PLAN}/evidence/backoff", "expected 3 attempts, observed 4")
        cards = page.eval("[...document.querySelectorAll('.result-card h2')].map((n) => n.innerText)")
        expect(f"the check passed beside the failed review, not {cards}", "passed" in cards[0].lower() and "failed" in cards[1].lower())
        corrected = run.commit("backoff")
        run.command("check", "backoff")
        run.review("backoff", corrected, "pass", studio_run.PASSED["backoff"])
        run.command("land", "backoff", corrected)
        page.wait_for("document.querySelectorAll('.criterion.pass').length === 2")
        page.see(corrected[:10])
        page.go(f"{PLAN}/evidence/backoff/1", "observed 4")
        page.see(defective[:10])
        page.press("Read the report", ".result-card:last-child")
        page.see("expected 3 attempts, observed 4", ".record")
        yield "simulated", (f"with a scripted coder and reviewer, commit {defective[:8]} passed its checks and failed its review, expected 3 and observed 4; "
                            f"commit {corrected[:8]} passed both; review 1 and its report still open")

    def a7_offline(self):
        world, endpoint = self.planning, "tcp://192.0.2.7:7297"
        host = self.fake.add_host("studio", endpoint, "00000000-0000-4000-8000-000000000099")
        far = self.fake.add_session("elsewhere", ["/work/orchestrator"], endpoint)
        made = world.call("POST", "/api/sessions/attach", {"project": PROJECT, "host": host["id"], "session_id": far["session_id"],
                                                          "confirm_outside": True})["session"]
        self.page.go(f"#/sessions/{made['id']}", "Live", ".session")
        self.fake.server(endpoint, running=False)
        self.page.see("Host offline", ".session")
        self.page.see("The session may well be running there", ".session")
        self.fake.server(endpoint, running=True)
        self.page.see("Live", ".session")
        back = world.call("GET", f"/api/sessions/{made['id']}")["session"]
        expect("the same session is back", (back["session_id"], back["state"]["state"]) == (far["session_id"], "live"))
        yield "simulated", f"while its host was offline {short(far['session_id'])} was shown as Host offline, not as gone; afterwards the same one was live (fake rex)"

    # -- the session ----------------------------------------------------------
    def unavailable(self) -> str | None:
        """Why there is no session to look at, when Rex itself is the reason."""
        with self.sessions.here():
            status = rex.Rex().status()
        return None if status["state"] == "ready" else f"Rex can't be used here: {status['reason']}"

    def with_terminal(self, scenario):
        """The scenario, or `blocked` when Rex doesn't answer and so there is no session."""
        def run():
            if self.terminal.pid is None and (reason := self.unavailable()):
                yield "blocked", reason
                return
            expect(f"the session was created: {self.trouble}", self.terminal.pid is not None)
            yield from scenario()
        return run

    def open_terminal(self) -> None:
        try:
            self.terminal.create()
        except Exception as e:   # `with_terminal` says what this means for each scenario
            self.trouble = f"{type(e).__name__}: {e}"

    def a7_session(self):
        world, terminal, repo = self.sessions, self.terminal, self.terminal.folder
        with world.here():
            self.kept = nebula_store.Nebula(NEBULA, repo)
        world.quasar("dir", NEBULA, cwd=repo)
        studio_fixture.write_revision(self.kept.dir, 2)
        world.quasar("studio", "add", cwd=repo)
        page = self.browser.page(world.start(repo))
        world.sign_in()
        here = next(h["id"] for h in world.call("GET", "/api/rex")["hosts"] if h["this_machine"])
        made = world.call("POST", "/api/sessions/attach", {"project": PROJECT, "host": here, "session_id": terminal.session_id})["session"]
        world.call("POST", f"/api/sessions/{made['id']}/nebula", {"nebula": NEBULA})
        known = short(terminal.session_id).partition(":")[2]

        def shown(page, after: str) -> None:
            page.see(known, ".session")
            page.see("Live", ".session")
            expect("the same nebula is open", page.address() == f"{PLAN}/plan")
            linked = world.call("GET", f"{HOME}/session")["session"]
            expect("it is linked to the same session", (linked["id"], linked["session_id"]) == (made["id"], terminal.session_id))
            terminal.check(after)
        page.go(f"{PLAN}/plan", FINAL_RULES[0])
        shown(page, "attaching")
        page.reload()
        shown(page, "a refresh")
        self.browser_closed(page)
        terminal.check("closing every page")
        world.stop()
        terminal.check("stopping Studio")
        world.start(repo, world.port)
        page = self.browser.page(world.link())
        page.go(f"{PLAN}/plan", FINAL_RULES[0])
        shown(page, "starting it again")
        yield self.native(f"after a refresh, closing the page and a restart of Studio the nebula was still linked to {short(terminal.session_id)}, live, "
                            "with its one terminal and the same process")

    def browser_closed(self, page) -> None:
        """Close the only page this Studio has."""
        target = page.send("Target.getTargetInfo")["targetInfo"]["targetId"]
        self.browser.chrome.send("Target.closeTarget", {"targetId": target})

    def a7_phone(self):
        yield "blocked", f"no iPhone can be reached from here, and a small window isn't one; {STEPS}"

    # -- Dream, screens, who may ask -------------------------------------------
    def a8(self):
        page, world = self.page, self.planning
        studio_dream_demo.build(self.lessons)
        folder = nebula_store.Nebula("worker-queue", self.lessons).dir.parent
        before = studio_lessons.tree(folder)
        page.go("#/dream", "Test that an expired lease is refused.")
        page.go(f"#/dream/{LESSONS}/L1", "Changed later")
        exact = page.eval("[...document.querySelectorAll('[aria-labelledby=exact] a.source-link')].map((n) => n.getAttribute('href'))")
        expect(f"the lesson has two exact sources, not {exact}", exact == [
            f"#/n/{LESSONS}/worker-queue/evidence/retry/1", f"#/n/{LESSONS}/lease-handoff/evidence/handoff/1"])
        for source in exact:
            page.go(source, "an expired lease is still accepted")
        page.go(f"#/dream/{LESSONS}/L1", "Draft experiment")
        page.press("Draft experiment")
        page.wait_for(f"location.hash.startsWith('#/dream/{LESSONS}/draft/')")
        expect("one draft is kept", len(world.call("GET", f"/api/drafts?project={LESSONS}")["drafts"]) == 1)
        expect("no nebula was made or changed", studio_lessons.tree(folder) == before)
        yield "pass", "both sources of lesson L1 opened the reviews they name; a draft was kept, and no nebula, run or lesson was made or changed"

    def a9(self):
        page, world = self.page, self.planning
        marked = studio_world.nebula(self.lessons, "markup", f"Markup {EVIL}", {"escape": "running"}, goal=EVIL)
        studio_lessons.start(marked, "escape")
        studio_lessons.review(marked, "escape", 1, f"D1 it prints {EVIL}")
        screens = {"#/inbox": "Inbox", "#/nebulas": "Retry failed uploads", f"{PLAN}/plan": FINAL_RULES[0], f"{PLAN}/changes/{self.first}": FINAL_RULES[0],
                   f"{PLAN}/comments": "Does this count", f"{PLAN}/run": "Limit the attempts", f"{PLAN}/evidence/backoff": "three attempts",
                   "#/sessions": "kept conversation", f"#/dream/{LESSONS}/L1": "Changed later"}
        controls = 0
        for width, height in SIZES:
            page.size(width, height)
            for address, words in screens.items():
                page.go(address, words)
                if "/n/" in address:
                    page.wait_for("document.querySelector('.session dl').children.length > 0")
                found, count = studio_measure.problems(page)
                expect(f"{address} at {width} has no problem: {found}", not found)
                controls += count
        yield "pass", (f"{len(screens)} screens at {', '.join(f'{w}x{h}' for w, h in SIZES)}: no sideways scrolling, all {controls} controls inside the window, "
                       "uncovered and reached by Tab in order")
        page.go(f"{PLAN}/evidence/backoff", "three attempts")
        page.reload()
        page.see("three attempts")
        expect("a reload keeps the address", page.address() == f"{PLAN}/evidence/backoff")
        for address in ("evidence/escape", "plan"):
            page.go(f"#/n/{LESSONS}/markup/{address}", "<img src=x onerror=")
        page.go(f"#/n/{LESSONS}/markup/evidence/escape", "it prints <img src=x onerror=")
        expect("no markup of a file became part of the page", page.eval("window.hacked === undefined && !document.querySelector('main img, main script')"))
        yield "pass", "a reload keeps the screen; markup in a title, a plan and a review is shown as text and ran nothing"
        before = (self.neb.dir / "comments.json").read_bytes()
        with other_site() as address:
            page.send("Page.navigate", {"url": address})
            page.wait_for("document.title === 'Another site'")
            outcomes = page.eval(f"""Promise.all([
                fetch('{world.origin}/api/inbox', {{ credentials: 'include' }}),
                fetch('{world.origin}{HOME}/comments/c1/resolve', {{ method: 'POST', credentials: 'include',
                  headers: {{ 'Content-Type': 'application/json', 'X-Quasar-Studio': '1' }}, body: '{{"resolved": true}}' }}),
                fetch('{world.origin}{HOME}/comments/c1/resolve', {{ method: 'POST', credentials: 'include', mode: 'no-cors', body: '{{"resolved": true}}' }}),
              ].map((asked) => asked.then((answer) => answer.type, () => 'refused')))""")
        expect(f"the other page read nothing: {outcomes}", outcomes == ["refused", "refused", "opaque"])
        expect("it changed nothing", (self.neb.dir / "comments.json").read_bytes() == before)
        yield "pass", "a page of another origin, in the signed-in browser, could neither read an answer nor change a comment"

    def a10(self):
        world, terminal = self.sessions, self.terminal
        files = studio_lessons.tree(self.kept.dir)
        world.stop()
        terminal.check("stopping Studio with a page open")
        world.start(terminal.folder, world.port)
        terminal.check("starting it once more")
        held = sorted(p.name for p in world.home.iterdir())
        world.quasar("studio", "uninstall", "--yes", cwd=terminal.folder)
        terminal.check("uninstall --yes")
        expect("only Studio's folder is gone", sorted(p.name for p in world.home.iterdir()) == [name for name in held if name != "studio"])
        expect("the nebula is unchanged", studio_lessons.tree(self.kept.dir) == files)
        expect("quasar still reads it", "classify" in world.quasar("status", NEBULA, cwd=terminal.folder))
        yield self.native(f"the job in {short(terminal.session_id)} went on while Studio was stopped, started and uninstalled; the nebula's files are "
                            "unchanged, and quasar status reads them")

    # -- criteria of delivery -------------------------------------------------
    def f2(self):
        terminal = self.terminal
        wanted = {"a refresh", "closing every page", "stopping Studio", "starting it again", "uninstall --yes"}
        expect(f"every step was checked: {terminal.seen}", wanted <= set(terminal.seen))
        yield self.native(f"{short(terminal.session_id)} was live with process ID {terminal.pid} after {', '.join(s for s in terminal.seen if s in wanted)}")

    def f3(self):
        alone, watched = (self.commands_alone(World(self.work / name, self.work / "bin"), name == "watched") for name in ("alone", "watched"))
        for what, one in alone.items():
            expect(f"{what} is the same: {one} and {watched[what]}", one == watched[what])
        expect("all phases passed", set(alone["phases"].values()) == {"passed"})
        yield "pass", (f"start to land by commands alone, with scripted commits and reviews, with Studio stopped and with a page open: the same {len(alone['phases'])} phases passed, "
                       f"{len(alone['reviews'])} reviews, {len(alone['ledger'])} ledger events in order, and landed tree {alone['tree'][:8]}")

    def commands_alone(self, world: World, watched: bool) -> dict:
        repo = world.repository(PROJECT)
        world.quasar("studio", "add", cwd=repo)
        link = world.start(repo)
        try:
            if not watched:
                world.stop()
            with world.here():
                world.quasar("dir", NEBULA, cwd=repo)
                neb = nebula_store.Nebula(NEBULA, repo)
                studio_fixture.write_revision(neb.dir, 2)
                if watched:
                    page = self.browser.page(link)
                    page.go(f"{PLAN}/run", "Limit the attempts")
                run = studio_run.Run(studio_run.commands(repo), NEBULA)
                run.pass_phase("classify")
                run.start("backoff")
                run_defect = run.commit("backoff", "upload-defect.sh")
                run.command("check", "backoff")
                run.review("backoff", run_defect, "fail", studio_run.FAILED)
                if watched:
                    page.go(f"{PLAN}/evidence/backoff", "observed 4")
                sha = run.commit("backoff")
                run.command("check", "backoff")
                run.review("backoff", sha, "pass", studio_run.PASSED["backoff"])
                run.command("land", "backoff", sha)
                run.pass_phase("recovery")
                if watched:
                    page.go(f"{PLAN}/run", "Finished")
                world.quasar("studio", "status", cwd=repo, code=0 if watched else 1)
                events = ledger.read_ledger(neb.dir)
                return {"phases": {pid: ph["status"] for pid, ph in neb.load_state()["phases"].items()},
                        "reviews": [(e["phase"], e["round"], e["verdict"]) for e in events if e["event"] == "review"],
                        "ledger": [(e["event"], e.get("phase"), e.get("verdict"), e.get("outcome")) for e in events],
                        "tree": gitops.git("rev-parse", f"quasar/{NEBULA}^{{tree}}", cwd=repo)}
        finally:
            world.stop()

    def f5(self):
        copy = self.work / "copy"
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        expect("the copy is no repository", not (copy / ".git").exists())
        world = World(self.work / "copied", self.work / "bin", copy / "scripts" / "quasar.py")
        elsewhere = world.repository("billing")
        link = world.start(elsewhere)
        try:
            kinds = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}
            for name in server.STATIC:
                status, data, headers = ask(world.port, "GET", f"/{name}")
                expect(f"{name} is served from the copy", (status, data) == (200, (copy / "scripts/quasar_core/studio/web" / name).read_bytes()))
                expect(f"{name} has its type", headers["Content-Type"] == f"{kinds[Path(name).suffix]}; charset=utf-8")
            page = self.browser.page(link)
            page.go("#/inbox", "Inbox")
        finally:
            world.stop()
        yield "pass", f"a copy without .git, started from another project's folder, served its {len(server.STATIC)} files with their types, and the page opened"

    def f6(self):
        world = self.planning
        own, reading = world.own_headers(), {"Cookie": world.cookie}
        code = world.link().partition("=")[2]
        world.call("GET", "/api/inbox")

        def refused(what: str, wanted: int, method: str, path: str, headers: dict, body: dict | None = None) -> None:
            status = ask(world.port, method, path, body, headers)[0]
            expect(f"{what} gets {wanted}, not {status}", status == wanted)
        refused("a forged Origin", 403, "POST", "/api/inbox/visited", {**own, "Origin": "http://studio.example.net"}, {})
        refused("a foreign Host", 403, "GET", "/api/inbox", {**reading, "Host": "studio.example.net"})
        refused("no sign-in", 401, "GET", "/api/inbox", {})
        login = {**own, "Cookie": ""}
        expect("a new code signs in", ask(world.port, "POST", "/api/login", {"code": code}, login)[0] == 200)
        refused("a used code", 401, "POST", "/api/login", login, {"code": code})
        code = world.link().partition("=")[2]
        with world.here(), store.locked("auth"):
            saved = store.read_json("auth.json", None)
            store.write_json("auth.json", {part: dict.fromkeys(times, 1) for part, times in saved.items()})
        refused("a session last used too long ago", 401, "GET", "/api/inbox", reading)
        refused("an expired code", 401, "POST", "/api/login", login, {"code": code})
        words = "403 for a forged Origin and a foreign Host; 401 without a sign-in, for a used code, an old session and an expired code"
        address = own_address()
        if address is None:
            yield "blocked", f"{words}; this machine has no network address of its own to try now"
            return
        with socket.socket() as probe:
            probe.settimeout(5)
            answered = probe.connect_ex((address, world.port)) == 0
        expect("nothing listens at the machine's network address", not answered)
        yield "pass", f"{words}; nothing listens at the machine's own network address"

    # -- all of it ------------------------------------------------------------
    def run_all(self) -> None:
        try:
            with self.planning.here():
                for name, scenario in (("A1", self.a1), ("A2", self.a2), ("A3", self.a3), ("A4", self.a4), ("A5", self.a5),
                                       ("A6", self.a6), ("A7", self.a7_offline)):
                    self.part(name, scenario)
            self.open_terminal()
            self.part("A7", self.with_terminal(self.a7_session))
            self.part("A7", self.a7_phone)
            with self.planning.here():
                self.part("A8", self.a8)
                self.part("A9", self.a9)
            self.part("A10", self.with_terminal(self.a10))
            self.part("F2", self.with_terminal(self.f2))
            self.part("F3", self.f3)
            self.part("F5", self.f5)
            self.part("F6", self.f6)
        finally:
            try:
                if left := self.terminal.close():
                    self.failed = True
                    print(f"left behind: {left}", flush=True)
            finally:
                self.browser.close_pages()
                self.planning.stop()
                self.sessions.stop()


@contextlib.contextmanager
def other_site():
    """The address of a page that isn't Studio's."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<!doctype html><title>Another site</title>")

        def log_message(self, *args):
            pass
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}/"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def own_address() -> str | None:
    """This machine's address on its network. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
        except OSError:
            return None
        found = s.getsockname()[0]
    return None if found.startswith(("127.", "0.")) else found


def head(real: bool, browser: Browser) -> None:
    commit = gitops.run_git("rev-parse", "HEAD", cwd=ROOT, capture_output=True, text=True)
    changed = gitops.run_git("status", "--porcelain", cwd=ROOT, capture_output=True, text=True).stdout.strip()
    print(f"commit: {commit.stdout.strip() or 'not in a repository'}{' with changes that are not committed' if changed else ''}")
    print(f"quasar {studio_fixture.quasar_version()}, Python {platform.python_version()}, "
          f"{gitops.git('--version', cwd=ROOT)}, {browser.version()}")
    print(f"Rex: {studio_fixture.rex_version() if real else 'tests/fake_rex.py stands in for it'}")
    print(f"OS: {platform.system()} {platform.release()} {platform.machine()}")
    print(f"windows: {', '.join(f'{w}x{h}' for w, h in SIZES)}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fake-rex", action="store_true", help="use tests/fake_rex.py for every session")
    args = parser.parse_args()
    try:
        browser = Browser()
    except AssertionError as e:
        for n in range(1, 11):
            print(f"A{n} fail {e}")
        return 1
    try:
        head(not args.fake_rex, browser)
        with tempfile.TemporaryDirectory() as tmp:
            run = Acceptance(Path(tmp).resolve(), not args.fake_rex, browser)
            run.run_all()
    finally:
        browser.close()
    return int(run.failed)


if __name__ == "__main__":
    sys.exit(main())
