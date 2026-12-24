"""Tests for the Run and Evidence screens in a browser, against real runs made with quasar's
commands and no agent.

Run: python3 tests/run.py test_studio_evidence_web"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_run  # noqa: E402
import studio_world  # noqa: E402
import test_studio_evidence  # noqa: E402
import test_studio_plan_web  # noqa: E402
import test_studio_sessions_web  # noqa: E402
import test_studio_web  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import runs  # noqa: E402
from quasar_core.studio import store  # noqa: E402
from quasar_core.studio import times  # noqa: E402

NAME = studio_run.NAME
EVIL = test_studio_sessions_web.EVIL
RUN = "document.querySelectorAll('.phase-list .item').length > 0 && document.querySelector('.starting:not([hidden]) h2, .summary p') !== null"
EVIDENCE = "document.querySelector('.result-card') !== null && document.querySelector('.phase-head h2') !== null"
SESSION = "document.querySelector('.session dl').children.length > 0"   # its buttons come with it
NO_SESSION = "document.querySelector('.session .explained').children.length > 0"
REFUSED = "document.querySelector('.evidence .notice') !== null"
FORK = {"collect": "passed", "generalist": "running", "challenger": "running", "compare": "pending"}


class RunPageCase(test_studio_evidence.RunCase, test_studio_sessions_web.SessionPageCase):
    def launch(self, *args, **kwargs):
        post, self.post = self.post, lambda *a, **k: test_studio_sessions_web.SessionPageCase.post(self, *a, **k)
        try:
            return super().launch(*args, **kwargs)
        finally:
            self.post = post

    def open_run(self, name=NAME, **kwargs):
        return self.open(self.nebula_address("run", name), RUN, **kwargs)

    def open_evidence(self, rest="backoff", ready=EVIDENCE, name=NAME, **kwargs):
        return self.open(self.nebula_address(f"evidence/{rest}", name), ready, **kwargs)

    def rows(self, page):
        """Each phase's title, badge, what it waits for and its place in the order."""
        return page.eval("""[...document.querySelectorAll('.phase-list .item')].map((n) => ['strong', '.badge', '.item-detail', '.meta']
            .map((s) => n.querySelector(s)?.textContent ?? ''))""")

    def fork(self, statuses=None, **fields):
        return self.nebula("replay", "Challenger replay", statuses or FORK, titles={
            "collect": "Collect cases", "generalist": "Generalist", "challenger": "Challenger", "compare": "Compare"},
            after={"challenger": "collect", "compare": "generalist, challenger"}, **fields)

    def defect(self, note="429 and 500 differ"):
        self.run_.pass_phase("classify")
        self.run_.start("backoff")
        report = self.repo.parent / "report.md"
        report.write_text(f"SPEC-DEFECT\nCriterion: D1 {EVIL}\n")
        self.run_.command("set", "backoff", "spec-defect", "--note", note, "--report", str(report))


class RunScreenTests(RunPageCase):
    def test_e1_a_fork_and_join_as_a_picture_and_a_list(self):
        self.fork()
        page = self.open_run("replay")
        self.assertEqual(self.rows(page), [
            ["Phase 1: Collect cases", "Passed", "", "Depends on nothing"],
            ["Phase 2: Generalist", "Running", "", "After Collect cases · Can run alongside Challenger"],
            ["Phase 3: Challenger", "Running", "", "After Collect cases · Can run alongside Generalist"],
            ["Phase 4: Compare", "Waiting", "Waits for Generalist and Challenger", "After Generalist and Challenger"]])
        self.assertIn("1 of 4 phases passed. In progress: Generalist and Challenger.", " ".join(self.text(page, ".summary").split()))
        places = """(() => { const at = [...document.querySelectorAll('.graph-node')].map((n) => n.getBoundingClientRect());
            return [at.map((b) => Math.round(b.left)), at.map((b) => Math.round(b.top)), document.querySelectorAll('.graph svg:not(.icon) path').length]; })()"""
        (a, b, c, d), (_, up, low, _), edges = page.eval(places)
        self.assertTrue(a < b == c < d and up < low, page.eval(places))
        self.assertEqual(edges, 4)
        self.resize(page, 390)   # there the layers go from top to bottom
        page.wait_for(f"(() => {{ const [, tops] = {places}; return tops[0] < tops[1] && tops[1] === tops[2] && tops[2] < tops[3]; }})()")

    def test_e1_the_picture_holds_nothing_the_list_lacks(self):
        self.fork()
        page = self.open_run("replay")
        self.assertEqual(page.eval("[document.querySelector('.graph').getAttribute('aria-hidden'), document.querySelectorAll('.graph :is(a, button, [tabindex])').length]"), ["true", 0])
        self.assertTrue(page.eval("[...document.querySelectorAll('.graph-node')].every((n) => document.querySelector('.phase-list').textContent.includes(n.textContent))"))

    def test_e1_a_line_of_phases_and_what_each_waits_for(self):
        self.run_.start("classify")
        page = self.open_run()
        self.assertEqual([(row[1], row[2]) for row in self.rows(page)], [
            ("Running", ""), ("Waiting", "Waits for Tell passing failures from lasting ones"), ("Waiting", "Waits for Limit the attempts of one upload")])
        self.nebula("long", "Long", {f"p{n}": "passed" if n < 3 else "running" if n == 3 else "pending" for n in range(9)})
        self.go(page, self.nebula_address("run", "long"), "document.querySelectorAll('.graph-node.dot').length === 9")
        self.assertIn("Phase 4 of 9 · Phase p3", page.eval("document.querySelector('.graph > .meta').textContent"))

    def test_e2_starting_with_a_listener_hands_over_once(self):
        self.approve()
        self.listen()
        page = self.open_run()
        self.assertIn("Approved, not started", self.text(page, ".starting"))
        page.eval("""[...document.querySelectorAll('.starting button')].forEach((b) => { b.click(); b.click(); })""")
        self.wait_text(page, "Handed over, not started yet", ".starting")
        self.assertIn("No agent has taken it yet.", self.text(page, ".starting"))
        self.assertIn(f"/quasar:run {NAME}", self.text(page, ".starting"))
        self.reload(page, RUN)
        self.wait_text(page, "Handed over, not started yet", ".starting")
        self.assertNotIn("Start the run", self.text(page))
        self.assertNotIn("Running", self.text(page))
        self.assertEqual(len(self.approved_events()), 1)
        view.take_events(self.neb)
        self.wait_text(page, "An agent took it at", ".starting")

    def test_e2_a_lost_answer_repeats_nothing(self):
        self.approve()
        self.listen()
        page = self.open_run()
        test_studio_plan_web.PlanPageCase.lose_answers(self, page)
        self.press(page, "Start the run", ".starting")
        self.wait_text(page, "Trying again is safe", ".starting")
        self.wait_text(page, "Handed over, not started yet", ".starting")
        self.assertEqual(len(self.approved_events()), 1)

    def test_e2_without_a_listener_the_command_to_copy(self):
        self.approve()
        page = self.open_run()
        page.eval("Object.defineProperty(navigator, 'clipboard', {value: {writeText: async (text) => { window.copied = text; }}})")
        self.press(page, "Start the run", ".starting")
        self.wait_text(page, "nothing was started", ".starting")
        self.assertEqual(page.eval("[...document.querySelectorAll('.commands code')].map((c) => c.textContent)"), [f"/quasar:run {NAME}", f"$quasar:run {NAME}"])
        self.press(page, "Copy the command for Codex", ".starting")
        self.wait_text(page, "Copied", ".starting")
        self.assertEqual(page.eval("window.copied"), f"$quasar:run {NAME}")
        self.assertIsNone(store.read_json(runs.FILE, None))
        self.assertEqual(self.approved_events(), [])

    def test_e2_a_draft_cannot_be_started(self):
        self.age()
        page = self.open_run()
        self.assertIn("Not approved yet", self.text(page, ".starting"))
        self.assertNotIn("Start the run", self.text(page))

    def test_e3_no_start_in_three_minutes_then_again_then_running(self):
        self.approve()
        self.listen()
        page = self.open_run()
        self.press(page, "Start the run", ".starting")
        self.wait_text(page, "Handed over, not started yet", ".starting")
        self.assertNotIn("Hand over again", self.text(page))
        (kept,) = store.read_json(runs.FILE, None)
        store.write_json(runs.FILE, [{**kept, "at": times.utc(0)}])
        self.wait_text(page, "3 minutes have passed and no phase has started", ".starting")
        self.assertEqual(len(self.approved_events()), 1)   # the page repeats nothing by itself
        self.press(page, "Hand over again", ".starting")
        page.wait_for("!document.querySelector('.starting').innerText.includes('3 minutes')")
        self.assertEqual(len(self.approved_events()), 2)
        self.assertNotIn("Running", self.text(page))
        self.run_.start("classify")
        page.wait_for("document.querySelector('.starting').hidden && document.querySelector('.stage-mark').innerText === 'Running'")

    def test_e9_the_session_is_beside_the_run_and_its_state_apart(self):
        self.run_.start("classify")
        bound = self.launch()
        self.store.link_nebula(bound["id"], NAME)
        self.store.save_link(bound["id"], "rex://session/opaque")
        page = self.open_run()
        for address, ready in (("run", RUN), ("evidence/classify", EVIDENCE)):
            self.go(page, self.nebula_address(address), ready)
            page.wait_for("document.querySelector('.session .badge')?.textContent === 'Live'")
            self.assertEqual(self.text(page, ".stage-mark"), "Running")
            page.wait_for("document.querySelector('.beside-main a[href=\"rex://session/opaque\"]') !== null")
        self.fake.server(sessions=[])
        page.wait_for("document.querySelector('.session .badge')?.textContent === 'No longer exists'")
        self.assertEqual(self.text(page, ".stage-mark"), "Running")

    def test_e10_a_phase_that_needs_a_decision(self):
        self.defect()
        page = self.open_run()
        page.wait_for("document.querySelector('.needs') !== null")
        shown = self.text(page, ".needs")
        self.assertIn("429 and 500 differ", shown)
        self.assertIn("The answer is given in the terminal", shown)
        self.assertEqual(page.eval("document.querySelectorAll('main :is(input[type=radio], input[type=checkbox])').length + document.querySelectorAll('.needs button').length"), 0)
        self.press(page, "Read the report", ".needs")
        page.wait_for(f"location.hash.endsWith('/evidence/backoff/defect-1') && document.querySelector('.record')?.textContent.includes('SPEC-DEFECT')")
        self.assertIn(EVIL, page.eval("document.querySelector('.record').textContent"))
        self.assertIn("429 and 500 differ", self.text(page, ".needs"))
        self.assertIsNotNone(page.eval("document.querySelector('.session')?.innerText ?? null"))


class EvidenceScreenTests(RunPageCase):
    def cards(self, page):
        return page.eval("[...document.querySelectorAll('.result-card')].map((n) => [n.querySelector('.badge').textContent, n.querySelector('.meta code')?.textContent ?? null])")

    def open_record(self, page, inside, words):
        self.press(page, words, inside)
        page.wait_for(f"document.querySelector({json.dumps(inside + ' [open] .record')})?.textContent.length > 0")
        return page.eval(f"document.querySelector({json.dumps(inside + ' [open] .record')}).textContent")

    def test_e4_green_checks_beside_a_failed_review_and_the_repair(self):
        first = self.fail_review()
        page = self.open_evidence()
        self.assertEqual(self.cards(page), [["Checks passed", first[:10]], ["Review failed", first[:10]]])
        boxes = page.eval("[...document.querySelectorAll('.result-card')].map((n) => Math.round(n.getBoundingClientRect().top))")
        self.assertEqual(boxes[0], boxes[1])
        failed = self.text(page, ".criterion.fail")
        for words in ("D1", "Failed", "at most three times in total", "expected 3 attempts, observed 4"):
            self.assertIn(words, failed)
        self.assertIn("attempt 3 500", self.open_record(page, ".result-card:first-child", "Read the proof"))
        second = self.repair()
        page.wait_for("document.querySelector('.result-card:last-child .badge').textContent === 'Review passed'")
        self.assertEqual(self.cards(page), [["Checks passed", second[:10]], ["Review passed", second[:10]]])
        self.assertEqual(page.eval("document.querySelectorAll('.criterion.fail').length"), 0)
        self.press(page, "See review 1", ".history")
        page.wait_for("location.hash.endsWith('/backoff/1') && document.querySelector('.criterion.fail') !== null")
        self.assertEqual(self.cards(page), [["Checks passed", first[:10]], ["Review failed", first[:10]]])
        self.assertIn("This review is of an earlier commit.", self.text(page))
        self.assertIn("observed 4", self.open_record(page, ".result-card:last-child", "Read the report"))
        self.assertIn(first, self.open_record(page, ".result-card:first-child", "Read the proof"))
        self.press(page, "Show the latest", "main")
        page.wait_for("document.querySelector('.result-card:last-child .badge')?.textContent === 'Review passed'")

    def test_e4_what_is_open_stays_open_while_the_page_asks_again(self):
        self.fail_review()
        page = self.open_evidence()
        self.open_record(page, ".history", "Read the report")
        page.eval("document.querySelector('.history [open] summary').focus()")
        self.repair()
        page.wait_for("document.querySelectorAll('.history .event').length === 5")
        self.assertTrue(page.eval("document.activeElement === document.querySelector('.history [open] summary')"))

    def test_e5_lines_without_a_number_and_an_earlier_plan(self):
        self.run_.start("classify")
        sha = self.run_.commit("classify")
        self.run_.review("classify", sha, "fail", f"VERDICT: FAIL\nCriteria:\n- [FAIL] It is slow {EVIL}\nBlocking issues:\n- A bug\n")
        page = self.open_evidence("classify")
        self.assertIn("Not reviewed", self.text(page, ".criterion"))
        self.assertIn("Not linked to a criterion", self.text(page, ".evidence"))
        self.assertIn(f"[FAIL] It is slow {EVIL}", self.text(page, ".evidence"))
        self.assertIn("A bug", self.text(page, ".evidence"))
        self.edit("phases/01-classify.md", "One script", "A script")
        self.wait_text(page, "This review judged an earlier version of this phase's plan")
        self.assertEqual(page.eval("[document.querySelectorAll('main :is(img, script)').length, window.hacked ?? null]"), [0, None])

    def test_e5_approved_at_one_commit_and_landed_as_another(self):
        neb = self.nebula("moved", "Moved", {"a": "passed"})
        old, new = "b" * 40, studio_world.SHA
        report = neb.dir / "reviews" / "a" / "001.md"
        report.parent.mkdir(parents=True)
        report.write_text(f"Verdict: pass at {old}\n\nCriteria:\n- [PASS] D1 it works\n")
        saved = neb.load_state()
        saved["phases"]["a"]["commit"] = new
        neb.save_state(saved)
        spec_hash = neb.load_spec()[1]["a"]["hash"]
        (neb.dir / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in (
            studio_world.event("start", "a", 90, spec_hash=spec_hash), studio_world.event("review", "a", 80, sha=old, verdict="pass", round=1),
            studio_world.event("land", "a", 70, sha=new, outcome="landed"))))
        page = self.open_evidence("a", name="moved")
        shown = " ".join(self.text(page, ".evidence > .explained").split())
        self.assertIn(f"Approved at {old[:10]}, landed as {new[:10]} with the same changes.", shown)
        self.assertNotIn("earlier", shown)

    def test_e6_damage_is_shown_as_damage(self):
        self.fail_review()
        (self.neb.dir / "reviews" / "backoff" / "001.md").unlink()
        (self.neb.dir / "proofs" / "backoff" / "checks" / "001.md").unlink()
        (self.neb.dir / "proofs" / "backoff.md").unlink()
        with open(self.neb.dir / "ledger.jsonl", "a") as f:
            f.write('{"half\n')
        page = self.open_evidence()
        for words in ("The proof of this check is missing.", "The report of review 1 is missing.", "1 line of this nebula's history can't be read"):
            self.wait_text(page, words)
        self.assertEqual(page.eval("[...document.querySelectorAll('.criterion')].map((n) => n.className)"), ["panel criterion not-reviewed"] * 2)
        (self.neb.dir / "ledger.jsonl").unlink()
        page.wait_for("document.querySelector('.result-card .badge').textContent === 'Checks: none'")
        self.assertNotIn("passed", self.text(page, ".pair"))
        self.assertNotIn("failed", self.text(page, ".pair"))

    def test_e6_a_failed_check_says_its_output_is_not_kept(self):
        self.run_.pass_phase("classify")
        self.run_.start("backoff")
        (self.run_.worktrees["backoff"] / "upload.sh").write_text("exit 1\n")
        self.run_.git("backoff", "add", ".")
        self.run_.git("backoff", "commit", "-qm", "Begin")
        self.run_.command("check", "backoff", code=1)
        page = self.open_evidence()
        self.assertIn("The output of a failed check isn't kept.", self.text(page, ".result-card"))
        self.assertIn("grep -c", self.text(page, ".result-card .failed"))

    def test_e7_a_long_record_loads_in_parts_as_text(self):
        self.fail_review()
        path = self.neb.dir / "reviews" / "backoff" / "001.md"
        path.write_text(path.read_text() + EVIL + "x" * 250_000 + "the end")
        page = self.open_evidence()
        self.assertNotIn("the end", self.open_record(page, ".result-card:last-child", "Read the report"))
        self.press(page, "Show more", ".result-card:last-child")
        page.wait_for("document.querySelector('.result-card:last-child .record').textContent.endsWith('the end')")
        self.assertEqual(page.eval("document.querySelector('.result-card:last-child .record').textContent"), path.read_text())
        self.assertNotIn("Show more", self.text(page))
        self.assertEqual(page.eval("[document.querySelectorAll('main :is(img, script)').length, window.hacked ?? null]"), [0, None])

    def test_an_address_without_evidence_says_so(self):
        self.fail_review()
        page = self.open_evidence("backoff/7", REFUSED)
        self.assertIn("This phase has no review 7", self.text(page))
        self.press(page, "Show the latest", ".evidence")
        page.wait_for("document.querySelector('.criterion.fail') !== null")
        self.go(page, self.nebula_address("evidence/nobody"), REFUSED)
        self.assertIn("This nebula has no phase nobody", self.text(page))

    def test_e11_the_list_leads_with_disagreements(self):
        self.fail_review()
        page = self.open("#/evidence", "document.querySelectorAll('main .item').length === 2")
        self.assertEqual(self.titles(page, "[aria-labelledby=group-disagree]"), ["Limit the attempts of one upload"])
        self.assertEqual(self.titles(page, "[aria-labelledby=group-others]"), ["Tell passing failures from lasting ones"])
        page.eval("document.querySelector('main .item a').click()")
        page.wait_for("document.querySelector('.criterion.fail') !== null")
        self.repair()
        self.go(page, "#/evidence", "document.querySelectorAll('[aria-labelledby=group-others] .item').length === 2")


class RefusalTests(RunPageCase):
    def test_a_refused_approval_is_said_on_its_own_visit_only(self):
        self.age()
        old = self.neb.fingerprint()
        page = self.open(self.nebula_address("plan"), test_studio_plan_web.PLAN)
        page.eval("""window.realFetch = window.fetch; window.fetch = async (path, options) => options?.method === 'POST' && path.endsWith('/approve')
            ? new Response(JSON.stringify({error: 'the plan changed', code: 'conflict'}), {status: 409}) : window.realFetch(path, options)""")
        self.press(page, "Approve plan", ".approve")
        there = self.nebula_address(f"changes/{old}")
        page.wait_for(f"location.hash === {json.dumps(there)} && document.querySelector('.changes > .result')?.textContent.startsWith('The plan changed.')")
        self.go(page, "#/inbox")
        self.go(page, there, test_studio_plan_web.CHANGES)
        self.assertEqual(page.eval("document.querySelector('.changes > .result').textContent"), "")
        # Refused on the screen of the changes itself, it is said there and not again later.
        self.press(page, "Approve plan", ".approve")
        page.wait_for("document.querySelector('.approve .result').textContent === 'The plan changed.'")
        self.go(page, "#/inbox")
        self.go(page, there, test_studio_plan_web.CHANGES)
        self.assertEqual(page.eval("document.querySelector('.changes > .result').textContent"), "")

    def test_settings_an_older_studio_did_not_store_are_not_called_unchanged(self):
        page = self.open(self.nebula_address("plan"), test_studio_plan_web.PLAN)
        (path,) = (store.studio_home() / "revisions" / self.project / NAME).glob("[0-9a-f]*.json")
        kept = json.loads(path.read_text())
        for section in kept["sections"]:
            section.pop("form", None)
        path.write_text(json.dumps(kept))
        self.edit("nebula.md", "pr: none", "pr: single")
        self.go(page, self.nebula_address("changes"), test_studio_plan_web.CHANGES)
        self.wait_text(page, "Whether one of those changed isn't known.")
        self.assertNotIn("Only spacing", self.text(page))
        self.edit("nebula.md", "Use only", "Only use")
        self.wait_text(page, "The settings are not compared")
        self.assertEqual(page.eval("document.querySelector('.diffs').children.length"), 1)

    def test_a_heading_that_looks_like_a_phase_is_none(self):
        self.edit("nebula.md", "## Constraints", "## Phase 1: Background\nLong ago.\n\n## Constraints")
        page = self.open(self.nebula_address("plan"), test_studio_plan_web.PLAN)
        self.assertEqual(page.eval("[...document.querySelectorAll('.phase > summary strong')].map((n) => n.textContent)")[0],
                         "Tell passing failures from lasting ones")
        self.assertIn("Phase 1: Background", page.eval("[...document.querySelectorAll('.folded > summary strong')].map((n) => n.textContent)"))


class RunLookTests(RunPageCase):
    def every_part(self):
        """Every address with its content: a run with a failed review, a decision, a start and the list."""
        self.fail_review()
        self.store.link_nebula(self.launch()["id"], NAME)
        self.store.save_link(self.store.all()[0]["id"], "rex://session/opaque")
        self.fork({**FORK, "generalist": "spec-defect"}, notes={"generalist": "Two criteria disagree"})
        ready = self.nebula("ready", "Ready to go", {"a": "pending"}, approved=True)
        view.record_approval(ready)
        self.nebula("capped", "Stop at the cap", {"a": "running", "b": "pending"}, capped="a")
        self.assertEqual(self.ask("POST", f"/api/nebulas/{self.project}/ready/run", {"revision": ready.fingerprint()})[0], 200)
        needs = f"document.querySelector('.needs') !== null && {NO_SESSION}"
        return ((self.nebula_address("run"), f"{RUN} && {SESSION}"), (self.nebula_address("run", "replay"), needs),
                (self.nebula_address("run", "ready"), f"document.querySelector('.commands li') !== null && {NO_SESSION}"),
                (self.nebula_address("run", "capped"), needs),
                (self.nebula_address("evidence/backoff"), f"{EVIDENCE} && {SESSION}"),
                (self.nebula_address("evidence/generalist", "replay"), f"{EVIDENCE} && {needs}"),
                ("#/evidence", "document.querySelector('main .item') !== null"))

    def test_e12_nothing_is_cut_off_and_the_colours_are_listed(self):
        used = set()
        page = self.open()
        for address, ready in self.every_part():
            self.go(page, address, ready)
            page.eval("document.querySelectorAll('.evidence .result-card details').forEach((d) => { d.open = true; })")
            for width in test_studio_web.WIDTHS:
                with self.subTest(address=address, width=width):
                    self.resize(page, width)
                    self.assertEqual(self.problems(page, width), [])
                    used |= self.pairs(page)
        self.assert_pairs_listed(used)

    def test_e12_the_keyboard_reaches_everything(self):
        page = self.open()
        for address, ready in self.every_part():
            with self.subTest(address=address):
                self.go(page, address, ready)
                self.assert_keyboard_reaches_all(page)

    def test_e12_a_phase_opens_from_the_keyboard(self):
        self.fail_review()
        page = self.open_run()
        page.eval("document.querySelectorAll('.phase-list a')[1].focus()")
        self.key(page, "Enter")
        page.wait_for("location.hash.endsWith('/evidence/backoff') && document.querySelector('.criterion.fail') !== null")


class DemoTests(unittest.TestCase):
    def test_the_demo_shows_the_whole_scenario(self):
        done = subprocess.run([sys.executable, str(ROOT / "tests" / "studio_run_demo.py")], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=180)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(": NO", done.stdout)
        self.assertNotIn(str(Path.home()), done.stdout)
        self.assertIn("expected 3 attempts, observed 4", done.stdout)
        self.assertLess(len(done.stdout.splitlines()), 110)


if __name__ == "__main__":
    unittest.main()
