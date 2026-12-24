"""Tests for the Dream screens in a browser: the list, one finding and a draft.

Run: python3 tests/run.py test_studio_dream_web"""

import json
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_lessons  # noqa: E402
import studio_world  # noqa: E402
import test_studio_dream  # noqa: E402
import test_studio_plan_web  # noqa: E402
import test_studio_sessions_web  # noqa: E402
import test_studio_web  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import state  # noqa: E402

EVIL = test_studio_sessions_web.EVIL
LEASE = test_studio_dream.LEASE
READ = "document.querySelector('.refresh .meta')?.textContent.startsWith('Read at')"
LIST = f"{READ} && document.querySelector('.dream-head') !== null"
FINDING = f"{READ} && document.querySelector('.finding h2') !== null"
DRAFT = "document.querySelector('#draft')?.checkVisibility() === true"
EVIDENCE = "document.querySelector('.result-card') !== null && document.querySelector('.phase-head h2') !== null"


class DreamPageCase(test_studio_dream.DreamCase, test_studio_sessions_web.SessionPageCase):
    def open_finding(self, id="L1", **kwargs):
        return self.open(f"#/dream/{self.project}/{id}", FINDING, **kwargs)

    def open_draft(self, page=None, text="Try it.", **fields):
        made = self.draft(text=text, **fields)
        address = f"#/dream/{self.project}/draft/{made['id']}"
        if page is None:
            return self.open(address, DRAFT), made
        self.go(page, address, DRAFT)
        return page, made

    def value(self, page):
        return page.eval("document.querySelector('#draft').value")

    def sources(self, page):
        """Each source's nebula, phase and round, its marks, and its address."""
        return page.eval("""[...document.querySelectorAll('.source')].map((n) => [n.querySelector('strong').textContent, n.querySelector('.meta').textContent,
            [...n.querySelectorAll('.badge')].map((b) => b.textContent), n.querySelector('a')?.getAttribute('href') ?? null])""")


class FindingScreenTests(DreamPageCase):
    def test_d1_every_source_opens_its_own_report(self):
        studio_lessons.defect(self.handoff, "queue", 1, "Criterion: D3 contradicts D2")
        self.lease_lesson("worker-retry lease round 1", "job-handoff queue defect 1", "job-handoff queue friction")
        page = self.open_finding()
        root = f"#/n/{self.project}"
        self.assertEqual(self.sources(page), [
            ["worker-retry", "Phase lease · review 1", ["Rejected in review"], f"{root}/worker-retry/evidence/lease/1"],
            ["job-handoff", "Phase queue · defect report 1", [], f"{root}/job-handoff/evidence/queue/defect-1"],
            ["worker-retry", "Phase lease · review 2", ["Possible source", "Rejected in review"], f"{root}/worker-retry/evidence/lease/2"],
            ["job-handoff", "Phase queue · review 1", ["Possible source", "Rejected in review"], f"{root}/job-handoff/evidence/queue/1"]])
        self.assertIn("job-handoff queue friction", self.text(page))
        for address, words in ((f"{root}/worker-retry/evidence/lease/1", "This is review 1."),
                               (f"{root}/job-handoff/evidence/queue/defect-1", "Defect report 1"),
                               (f"{root}/worker-retry/evidence/lease/2", "This is review 2.")):
            with self.subTest(address=address):
                self.go(page, f"#/dream/{self.project}/L1", FINDING)
                page.eval(f"document.querySelector('.source a[href=\"{address}\"]').click(); document.querySelector('.screen').classList.add('old')")
                page.wait_for(f"!document.querySelector('.old') && {EVIDENCE}")
                self.wait_text(page, words)

    def test_d1_the_right_project_opens_when_two_have_the_same_names(self):
        self.lease_lesson("worker-retry lease round 1")
        other = self.repo.parent / "other"
        shutil.copytree(self.repo, other, symlinks=True)
        second = config.add_project(other)["id"]
        twin = self.make("worker-retry", {"lease": "passed"}, other)
        studio_lessons.start(twin, "lease")
        studio_lessons.review(twin, "lease", 1, "D1 the other project's trouble")
        self.lessons("- [L1] The other lesson. (seen: worker-retry, x)\n" + studio_lessons.why("worker-retry lease round 1"), repo=other)
        page = self.open("#/dream", LIST)
        for project, title, words in ((self.project, LEASE, "an expired lease is accepted"), (second, "The other lesson.", "the other project's trouble")):
            self.go(page, "#/dream", LIST)
            page.eval(f"document.querySelector('.item a[href=\"#/dream/{project}/L1\"]').click()")
            page.wait_for(f"document.querySelector('.finding h2')?.textContent === {json.dumps(title)}")
            self.assertIn(words, self.text(page, ".source"))
            page.eval("document.querySelector('.source a').click()")
            page.wait_for(EVIDENCE)
            self.assertEqual(page.eval("location.hash"), f"#/n/{project}/worker-retry/evidence/lease/1")
            page.wait_for(f"[...document.querySelectorAll('.evidence .words, .evidence .plain')].some((n) => n.textContent.includes({json.dumps(words)}))")

    def test_d2_three_labels_with_what_each_means(self):
        sha = studio_lessons.land(self.retry, "lease", "lease.txt")
        studio_lessons.commit(self.repo, "lease.txt", "changed\n", f"Tidy {EVIL}")
        studio_lessons.git(self.repo, "commit", "-q", "--allow-empty", "-m", f"Take it back\n\nThis reverts commit {sha}.")
        self.lease_lesson("worker-retry lease round 1")
        page = self.open_finding()
        shown = self.text(page)
        for words in ("Rejected in review", "a reviewer failed that round", "Reverted after landing", "A later commit takes this work back.", "Take it back",
                      "Changed later", "That alone doesn't mean there was a bug.", f"Tidy {EVIL}", "Seen in 1 review of 1 phase"):
            self.assertIn(words, shown)
        self.assertEqual(page.eval("document.querySelectorAll('.outcome').length"), 1)
        self.assertIsNone(page.eval("window.hacked ?? null"))

    def test_d2_a_repeated_finding_of_reviews(self):
        (found,) = self.reviews()
        page = self.open("#/dream", LIST)
        self.assertEqual(self.titles(page), [found["title"]])
        self.press(page, found["title"], ".item")
        page.wait_for(FINDING)
        shown = self.text(page)
        self.assertIn("Seen in 2 reviews of 1 phase", shown)
        self.assertIn("What would catch it: a clock in the test", shown)
        self.assertIn("Not known. This phase hasn't landed.", shown)

    def test_d3_what_is_gone_is_said_and_the_rest_works(self):
        (self.retry.dir / "reviews" / "lease" / "001.md").unlink()
        self.lease_lesson("worker-retry lease round 1", "../job-handoff queue round 1", "job-handoff queue round 1")
        page = self.open_finding()
        got = self.sources(page)[:3]
        self.assertEqual([(marks, link is None) for _, _, marks, link in got],
                         [(["Rejected in review", "Not available"], True), (["Not available"], True), (["Rejected in review"], False)])
        self.go(page, f"#/dream/{self.project}/L77", "document.querySelector('.refresh .result')?.textContent.includes('no longer exists')")
        self.assertFalse(page.eval("document.querySelector('.drafting').checkVisibility()"))

    def test_d3_a_rewritten_base_branch_is_no_clean_history(self):
        studio_lessons.land(self.retry, "lease", "lease.txt")
        self.lease_lesson("worker-retry lease round 1")
        page = self.open_finding()
        self.assertIn("It landed, and no later commit is known", self.text(page, ".outcome"))
        studio_lessons.git(self.repo, "reset", "-q", "--hard", studio_lessons.git(self.repo, "commit-tree", "-m", "Begin anew", "HEAD^{tree}"))
        self.press(page, "Refresh")
        self.wait_text(page, "Not known. The branch main shares no history with the landed commit.", ".outcome")
        self.assertNotIn("It landed", self.text(page, ".outcome"))

    def test_d3_the_list_says_what_is_wrong_with_the_records(self):
        self.lessons(f"- [L1] {LEASE} (seen: worker-retry, vanished)\n", f"- [L1] {EVIL} (seen: worker-retry, job-handoff)\n")
        page = self.open("#/dream", LIST)
        self.assertEqual(self.titles(page)[0], LEASE)
        for words in ("duplicate id", "vanished, which this project has no folder of any more", EVIL):
            self.assertIn(words, page.eval("document.querySelector('.folded ul').textContent"))
        self.assertIsNone(page.eval("window.hacked ?? null"))
        shutil.rmtree(self.repo / ".git")
        self.press(page, "Refresh")
        self.wait_text(page, "can't be read")

    def test_an_empty_dream_says_so(self):
        for neb in (self.retry, self.handoff):
            shutil.rmtree(neb.dir)
        page = self.open("#/dream", LIST)
        self.assertIn("Nothing learned yet", self.text(page))
        self.assertIn("no lessons file yet", self.text(page))

    def test_d7_it_is_read_on_opening_and_on_refresh_only(self):
        self.lease_lesson("worker-retry lease round 1")
        page = self.open("#/dream", LIST)
        for address, ready in (("#/dream", LIST), (f"#/dream/{self.project}/L1", FINDING)):
            with self.subTest(address=address):
                self.go(page, address, ready)
                before = len([line for line in self.log if "/api/dream" in line])
                polls = len([line for line in self.log if "/api/inbox" in line])
                self.wait_polls(page, polls + 2)
                self.assertEqual(len([line for line in self.log if "/api/dream" in line]), before)
                self.press(page, "Refresh")
                page.wait_for(READ)
                self.wait_log("/api/dream", before + 1)

    def wait_log(self, words, count):
        done = threading.Event()
        for _ in range(200):
            if len([line for line in self.log if words in line]) >= count:
                return
            done.wait(0.05)
        self.fail(f"{words} wasn't asked for {count} times")

    def wait_polls(self, page, count):
        self.wait_log("/api/inbox", count)

    def test_back_from_a_report_returns_to_the_place(self):
        self.lease_lesson("worker-retry lease round 1")
        page = self.open_finding(width=320)
        page.eval("window.scrollTo(0, 300)")
        page.wait_for("window.scrollY === 300")
        page.eval("document.querySelector('.source a').click()")
        page.wait_for(EVIDENCE)
        page.eval("history.back()")
        page.wait_for(f"{FINDING} && window.scrollY === 300")


class DraftScreenTests(DreamPageCase):
    TEXT = "Say \"no\" 'twice'\n\n$(touch hacked) `ls`\t\\n é 🙂\n  end\n"

    def setUp(self):
        super().setUp()
        self.lease_lesson("worker-retry lease round 1")

    def pretend_clipboard(self, page, works=True):
        page.eval("Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async (text) => { "
                  + ("window.copied = text;" if works else "throw new Error('no');") + " }}})")

    def test_d5_a_draft_begins_with_the_finding_its_sources_and_what_to_fill_in(self):
        for number in range(3, 14):
            studio_lessons.review(self.retry, "lease", number, f"D3 trouble {number}")
        page = self.open_finding()
        page.eval("[...document.querySelectorAll('.drafting button')].forEach((b) => { b.click(); b.click(); })")
        page.wait_for(DRAFT)
        lines = self.value(page).split("\n")
        self.assertEqual(lines[:5], [f"Finding (L1): {LEASE}", "", "Sources:",
                                     "- worker-retry, phase lease, review 1: D1 an expired lease is accepted. Catch: a test with a past expiry",
                                     "- Possible source: worker-retry, phase lease, review 2: D1 a lease from yesterday still counts. Catch: a clock in the test"])
        self.assertEqual(len([line for line in lines if "phase" in line]), 10)
        self.assertEqual(lines[13:], ["- and 4 more in Studio", "", "Compare: ", "Measure: "])
        self.assertEqual(len(self.drafts()["drafts"]), 1)
        self.press(page, "See the finding")
        page.wait_for(f"{FINDING} && document.querySelector('.drafting a') !== null")
        self.press(page, "Open your draft of", ".drafting")
        page.wait_for(DRAFT)

    def test_d5_an_ideas_own_comparison(self):
        self.lessons(ideas=["- [I1] Two reviewers find more | compare: one reviewer and two (seen: worker-retry)\n"])
        page = self.open_finding("I1")
        self.assertEqual(self.text(page, ".finding h2"), "Two reviewers find more")
        self.press(page, "Draft experiment")
        page.wait_for(DRAFT)
        text = self.value(page)
        self.assertIn("Finding (I1): Two reviewers find more\n", text)
        self.assertTrue(text.endswith("\nCompare: one reviewer and two\nMeasure: "))
        self.assertEqual(self.text(page, ".finding h2"), "Two reviewers find more")

    def test_d5_a_lost_answer_makes_no_second_draft(self):
        page = self.open_finding()
        test_studio_plan_web.PlanPageCase.lose_answers(self, page)
        self.press(page, "Draft experiment")
        self.wait_text(page, "it isn't known whether the draft was made")
        self.reload(page, FINDING)
        page.eval("document.querySelector('.drafting button').click()")
        page.wait_for(DRAFT)
        self.assertEqual(len(self.drafts()["drafts"]), 1)

    def test_d5_text_is_saved_unchanged_and_kept_until_then(self):
        page, made = self.open_draft()
        page.eval("document.querySelector('#draft').select()")
        page.send("Input.insertText", {"text": self.TEXT})
        self.wait_text(page, "Not saved yet")
        self.reload(page, DRAFT)
        self.assertEqual(self.value(page), self.TEXT)
        self.press(page, "Save")
        self.wait_text(page, "Saved in Studio.")
        self.assertEqual(self.drafts()["drafts"][0]["text"], self.TEXT)
        self.reload(page, DRAFT)
        self.assertEqual((self.value(page), "Not saved" in self.text(page)), (self.TEXT, False))
        with self.stopped():
            self.type_into(page, "#draft", "more")
            self.press(page, "Save")
            self.wait_text(page, "it isn't known whether this worked")
            self.assertIn("more", self.value(page))

    def test_d5_using_it_copies_and_offers_the_places_to_paste(self):
        linked = self.launch()
        self.store.save_link(linked["id"], "rex://session/opaque")
        bare = self.launch("r-2", label="without-link")
        page, _ = self.open_draft(text=self.TEXT)
        self.pretend_clipboard(page)
        asked = [c for c in self.fake.calls() if "send" in str(c)]
        self.press(page, "Use this draft")
        page.wait_for("document.querySelector('.choice li') !== null")
        self.assertEqual(page.eval("window.copied"), self.TEXT)
        self.assertIn("Nothing was sent or started", self.text(page))
        self.assertEqual(sorted(page.eval("[...document.querySelectorAll('.explained a')].map((a) => a.getAttribute('href'))")),
                         ["#/new", f"#/sessions/{bare['id']}", "rex://session/opaque"])
        self.assertEqual([c for c in self.fake.calls() if "send" in str(c)], asked)

    def test_d5_a_refused_copy_selects_the_text(self):
        page, _ = self.open_draft(text=self.TEXT)
        self.pretend_clipboard(page, works=False)
        self.press(page, "Use this draft")
        self.wait_text(page, "The text is selected now")
        page.wait_for("document.querySelector('.explained a[href=\"#/new\"]') !== null")
        self.assertEqual(page.eval("(() => { const f = document.querySelector('#draft'); return document.activeElement === f && f.value.slice(f.selectionStart, f.selectionEnd); })()"), self.TEXT)

    def test_d3_a_draft_outlives_its_finding(self):
        made = self.draft()
        self.lessons()
        page = self.open(f"#/dream/{self.project}/draft/{made['id']}", DRAFT)
        self.assertEqual((self.text(page, ".finding h2"), self.value(page)), (LEASE, "Try it."))
        self.press(page, "See the finding")
        self.wait_text(page, "no longer exists")
        self.go(page, f"#/dream/{self.project}/draft/d-000000000000", "document.querySelector('.finding + .drafting')?.hidden === true")
        self.wait_text(page, "There is no such draft")

    def test_d5_deleting_asks_first(self):
        page, _ = self.open_draft()
        self.press(page, "Delete")
        self.press(page, "Cancel", "dialog")
        page.wait_for("document.querySelector('dialog[aria-labelledby=question]') === null")
        self.assertEqual(len(self.drafts()["drafts"]), 1)
        self.press(page, "Delete")
        self.press(page, "Delete it", "dialog")
        page.wait_for(f"location.hash === '#/dream' && {LIST}")
        self.assertIn("The draft is deleted.", self.text(page))
        self.assertEqual(self.drafts()["drafts"], [])


class DreamLookTests(DreamPageCase):
    def every_part(self):
        long = "Donaudampfschifffahrtsgesellschaftskapitaen " * 6
        studio_lessons.land(self.retry, "lease", "lease.txt")
        studio_lessons.commit(self.repo, "lease.txt", "changed\n", f"Tidy {long}")
        studio_lessons.review(self.retry, "lease", 3, f"D3 {long}")
        self.lessons(f"- [L1] {long} (seen: worker-retry, job-handoff)\n" + studio_lessons.why("worker-retry lease round 1", "x y round 1", "job-handoff queue round 1"),
                     "- [L1] again (seen: a, b)\n", ideas=[f"- [I1] {long} | compare: {long} (seen: worker-retry)\n"])
        self.store.save_link(self.launch()["id"], "rex://session/opaque")
        made = self.draft(text=long * 3)
        return (("#/dream", LIST), (f"#/dream/{self.project}/L1", FINDING), (f"#/dream/{self.project}/draft/{made['id']}", DRAFT))

    def test_d7_nothing_is_cut_off_and_the_colours_are_listed(self):
        used = set()
        page = self.open()
        for address, ready in self.every_part():
            self.go(page, address, ready)
            if "/draft/" in address:
                self.press(page, "Use this draft")
                page.wait_for("document.querySelector('.choice li') !== null")
            for width in test_studio_web.WIDTHS:
                with self.subTest(address=address, width=width):
                    self.resize(page, width)
                    self.assertEqual(self.problems(page, width), [])
                    used |= self.pairs(page)
        self.assert_pairs_listed(used)

    def test_d7_the_keyboard_reaches_everything(self):
        page = self.open()
        for address, ready in self.every_part():
            with self.subTest(address=address):
                self.go(page, address, f"{ready} && document.querySelector('.projects li') !== null")
                self.assert_keyboard_reaches_all(page)

    def test_d7_the_parts_of_the_design_are_there(self):
        self.lease_lesson("worker-retry lease round 1")
        page = self.open_finding()
        self.assertEqual(self.text(page, "h1"), "Dream")
        self.assertEqual(page.eval("document.querySelector('.finding .label').textContent"), "Recurring finding")
        self.assertGreater(page.eval("document.querySelectorAll('.motif.galaxy .dots').length"), 3)
        order = page.eval("""['.finding h2', '#exact', '.drafting .main', '#possible', '#outcomes'].map((s) => document.querySelector(s).getBoundingClientRect().top)""")
        self.assertEqual(order, sorted(order))
        self.assertEqual(page.eval("[...document.querySelectorAll('.source a')].every((a) => a.querySelector('.i-code') && a.querySelector('.i-out'))"), True)


class LeftoverTests(test_studio_sessions_web.SessionPageCase):
    def test_no_plan_yet_never_stands_beside_a_new_plan(self):
        blank = self.neb.dir.parent / "blank"
        blank.mkdir()
        page = self.open(self.nebula_address(name="blank"), "document.querySelector('.plan .notice') !== null")
        self.assertIn("No plan yet", self.text(page))
        page.eval("""window.both = 0; new MutationObserver(() => {
            if (document.querySelector('.phase') && document.querySelector('.plan').innerText.includes('No plan yet')) window.both += 1;
          }).observe(document.querySelector('.plan'), {childList: true, subtree: true});
          // the snapshot's answers are held back, as those of a slow server
          const real = window.fetch; window.fetch = async (path, options) => {
            const answer = await real(path, options);
            if (path.endsWith('/blank')) await new Promise((go) => setTimeout(go, 700));
            return answer;
          };""")
        studio_world.nebula(self.repo, "blank", "Written now", {"a": "pending"})
        page.wait_for("document.querySelectorAll('.phase').length === 1")
        page.wait_for("document.querySelector('h1').textContent === 'Written now'")
        self.assertEqual(page.eval("window.both"), 0)
        self.assertNotIn("No plan yet", self.text(page))


class DemoTests(unittest.TestCase):
    def test_the_demo_shows_the_whole_scenario(self):
        done = subprocess.run([sys.executable, str(ROOT / "tests" / "studio_dream_demo.py")], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=180)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(": NO", done.stdout)
        self.assertNotIn(str(Path.home()), done.stdout)
        self.assertLessEqual(len(done.stdout.splitlines()), 70)


if __name__ == "__main__":
    unittest.main()
