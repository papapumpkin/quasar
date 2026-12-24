"""Tests for the Plan, Changes and Comments screens in a browser.

Run: python3 tests/run.py test_studio_plan_web"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_world  # noqa: E402
import test_studio_plan  # noqa: E402
import test_studio_sessions_web  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import state  # noqa: E402

NAME, UNKNOWN = test_studio_plan.NAME, test_studio_plan.UNKNOWN
QUOTE = "Make three retries after a failed upload."
TITLE = "Retry failed uploads"
PLAN = "document.querySelectorAll('.phase').length === 3"
CHANGES = "document.querySelector('.diffs').children.length + document.querySelectorAll('.changes .notice').length > 0"
COMMENTS = "document.querySelector('.remark, .comment-screen .notice') !== null"
EVIL = test_studio_sessions_web.EVIL


class PlanPageCase(test_studio_plan.PlanCase, test_studio_sessions_web.SessionPageCase):
    # Both parents post: `post` is the one of plans, and sessions are launched with `launch`.
    def launch(self, *args, **kwargs):
        post, self.post = self.post, lambda *a, **k: test_studio_sessions_web.SessionPageCase.post(self, *a, **k)
        try:
            return super().launch(*args, **kwargs)
        finally:
            self.post = post

    def open_tab(self, tab="plan", ready=PLAN, **kwargs):
        return self.open(self.nebula_address(tab), ready, **kwargs)

    def tab(self, page, tab, ready):
        self.go(page, self.nebula_address(tab), ready)

    def write_comment(self, page, words, section="Constraints"):
        """Open the form of a section, unless it is open, and type."""
        if not page.eval(f"document.querySelector('[aria-label=\"Comment on {section}\"]:is(textarea)') !== null"):
            page.eval(f"document.querySelector('button[aria-label=\"Comment on {section}\"]').click()")
        self.type_into(page, f"textarea[aria-label='Comment on {section}']", words)

    def written(self, page, section="Constraints"):
        return page.eval(f"document.querySelector('textarea[aria-label=\"Comment on {section}\"]')?.value ?? null")

    def lose_answers(self, page):
        """The page's requests that change something arrive, but their answers are lost."""
        page.eval("""window.realFetch ??= window.fetch;
            window.fetch = async (path, options) => {
              const answer = await window.realFetch(path, options);
              if (options?.method === 'POST') throw new TypeError('lost');
              return answer;
            }""")

    def count(self, page, tab):
        return page.eval(f"Number(document.querySelector('.nebula-tabs a[href$=\"/{tab}\"] .count').firstChild?.data ?? 0)")


class PlanScreenTests(PlanPageCase):
    def test_l1_the_plan_at_a_glance_and_a_phase_one_step_away(self):
        page = self.open_tab()
        self.wait_text(page, TITLE, ".pane")   # the parts of the page come from several answers
        self.wait_text(page, "Draft", ".pane")
        shown = self.text(page, ".pane")
        for words in (TITLE, "Draft", "tried again a limited number of times", "Stop on every 4xx response.",
                      "upload.sh pretends to upload", "Limit the attempts of one upload", "After classify", "Depends on nothing"):
            self.assertIn(words, shown)
        self.assertNotIn("grep -c", shown)
        self.press(page, "02", ".phases")
        page.wait_for("document.querySelector('.phase:nth-child(2)').open")
        opened = self.text(page, ".phase:nth-child(2)")
        for words in ("Done when", "An upload is retried three times.", "Checks", "grep -c '^attempt '", "Proof commands"):
            self.assertIn(words, opened)

    def test_l1_an_empty_and_an_unreadable_nebula_say_so(self):
        blank = self.neb.dir.parent / "blank"
        blank.mkdir()
        broken = studio_world.nebula(self.repo, "broken", "Broken", {"a": "pending"})
        (broken.dir / "state.json").write_text("{")
        page = self.open(self.nebula_address(name="blank"), "document.querySelector('.plan .notice') !== null")
        self.assertIn("No plan yet", self.text(page))
        self.go(page, self.nebula_address(name="broken"), "document.querySelector('.plan .notice') !== null")
        self.assertIn("The plan can't be read", self.text(page))
        self.assertIn("state.json isn't complete JSON", self.text(page))
        self.assertNotIn("Approve plan", self.text(page))
        self.go(page, self.nebula_address(name="blank"), "document.querySelector('.plan .notice') !== null")
        test_studio_plan.studio_fixture.write_revision(blank, 1)   # the agent writes the plan
        page.wait_for(f"{PLAN} && !document.querySelector('main').innerText.includes('No plan yet')")   # two answers

    def test_l1_an_edit_appears_by_itself_and_keeps_what_is_open(self):
        self.look()
        page = self.open_tab()
        self.press(page, "02", ".phases")
        page.eval("document.querySelector('.phase:nth-child(2) summary').focus()")
        self.write(2)
        self.wait_text(page, "Make three total attempts, including the first.", limit=5)
        page.wait_for("document.querySelector('.phase:nth-child(2) > summary').innerText.includes('Changed')")
        self.assertTrue(page.eval("document.querySelector('.phase:nth-child(2)').open"))
        self.assertTrue(page.eval("document.activeElement === document.querySelector('.phase:nth-child(2) summary')"))
        self.assertIn("at most three times in total", self.text(page, ".phase:nth-child(2)"))

    def test_l10_nothing_in_a_plan_or_comment_can_run(self):
        self.edit("nebula.md", "- Stop on every", f"- {EVIL} [a](javascript:window.hacked=1) [here](#/dream) "
                                                  "[out](https://example.com/) Stop on every")
        self.edit("nebula.md", "title: Retry failed uploads", f"title: '{EVIL}'")
        self.edit("phases/01-classify.md", "title: Tell", f"title: {EVIL} Tell")
        view.add_comment(self.neb, EVIL, EVIL, EVIL, section_id="constraints", revision=self.look())
        self.edit("nebula.md", "Stop on every", "Halt on every")
        for tab, ready in (("plan", PLAN), ("changes", CHANGES), ("comments", COMMENTS)):
            with self.subTest(tab=tab):
                page = self.open_tab(tab, ready)
                self.wait_text(page, EVIL)
                page.eval("document.querySelectorAll('main details').forEach((d) => { d.open = true; })")
                if tab == "comments":
                    self.wait_text(page, "Stop on every", ".original")
                self.assertEqual(page.eval("[document.querySelectorAll('main :is(img, script)').length, window.hacked ?? null]"), [0, None])
                links = page.eval("[...document.querySelectorAll('.prose a')].map((a) => a.getAttribute('href'))")
                self.assertEqual(set(links), set() if tab == "changes" else {"https://example.com/"})


class ChangesScreenTests(PlanPageCase):
    def lines(self, page):
        return page.eval("""Object.fromEntries([...document.querySelectorAll('.diff')].map((d) => [d.querySelector('strong').textContent,
            ['del', 'ins'].map((tag) => [...d.querySelectorAll(tag + ' > :last-child')].map((n) => n.lastChild.data))]))""")

    def test_l2_changes_show_what_was_replaced_and_the_tab_counts_them(self):
        self.revise(1)
        page = self.open_tab("changes", CHANGES)
        self.assertIn("No changes", self.text(page))
        self.assertEqual(self.count(page, "changes"), 0)
        self.write(2)
        page.wait_for("document.querySelectorAll('.diff').length === 3", limit=5)
        replaced = test_studio_plan.REPLACED
        phase = "Phase 2: Limit the attempts of one upload › "
        self.assertEqual(self.lines(page), {"Constraints": [*replaced["constraints"]],
                                            phase + "Done when": [*replaced["phase-backoff-done-when"]],
                                            phase + "Checks": [*replaced["phase-backoff-checks"]]})
        for tab, ready in (("changes", CHANGES), ("plan", PLAN), ("comments", COMMENTS)):
            self.tab(page, tab, ready)
            page.wait_for("document.querySelector('.nebula-tabs a[href$=\"/changes\"] .count').firstChild?.data === '3'")
        self.tab(page, "plan", PLAN)
        page.wait_for("document.querySelector('.plan > p > a')?.textContent === 'Review 3 changes'")

    def test_l2_only_spacing_is_said_to_be_that(self):
        self.look()
        self.edit("nebula.md", "## Constraints\n", "## Constraints\n\n\n")
        page = self.open_tab("changes", CHANGES)
        self.wait_text(page, "Only spacing or comments changed")
        self.assertEqual(self.count(page, "changes"), 0)

    def test_l5_the_page_says_what_it_compares_with(self):
        first = self.revise(1)
        self.revise(2)
        page = self.open_tab("changes", CHANGES)
        self.assertIn("You haven't marked a version as reviewed yet, so this compares with the first version Studio saw.", self.text(page))
        self.press(page, "Mark as reviewed", "main")
        self.wait_text(page, "Since your last review.")
        self.wait_text(page, "No changes")
        self.assertNotIn("Mark as reviewed", self.text(page))
        self.revise(1)
        page.wait_for("document.querySelectorAll('.diff').length === 3")
        self.assertIn("Since your last review.", self.text(page))
        self.go(page, self.nebula_address(f"changes/{UNKNOWN}"), CHANGES)
        self.assertIn("That version can't be compared", self.text(page))
        self.press(page, "Compare with your last review", "main")
        page.wait_for(f"location.hash === {json.dumps(self.nebula_address('changes'))} && document.querySelectorAll('.diff').length === 3")
        self.go(page, self.nebula_address(f"changes/{first}"), CHANGES)
        self.assertIn(f"Since version {first[:8]}.", self.text(page))


class CommentScreenTests(PlanPageCase):
    def select(self, page, words):
        """Select these words of the plan, as a person does before commenting."""
        page.eval(f"""(() => {{
          const walk = document.createTreeWalker(document.querySelector('.plan'), NodeFilter.SHOW_TEXT);
          while (walk.nextNode()) {{
            const at = walk.currentNode.data.indexOf({json.dumps(words)});
            if (at < 0) continue;
            getSelection().setBaseAndExtent(walk.currentNode, at, walk.currentNode, at + {len(words)});
            return;
          }}
          throw new Error('no such text');
        }})()""")

    def click(self, page, selector):
        """A real click, which moves focus and selection as a person's does."""
        x, y = page.eval(f"""(() => {{ const n = document.querySelector({json.dumps(selector)}); n.scrollIntoView({{block: 'center'}});
            const b = n.getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; }})()""")
        for kind in ("mousePressed", "mouseReleased"):
            page.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})

    def test_l6_a_comment_is_marked_when_the_plan_moves_on(self):
        first = self.look()
        page = self.open_tab()
        self.select(page, QUOTE)
        self.click(page, "button[aria-label='Comment on Constraints']")
        page.wait_for("document.activeElement.localName === 'textarea'")
        page.send("Input.insertText", {"text": "Why three?"})
        self.press(page, "Add comment", "main")
        self.wait_text(page, "Comment added.")
        (made,) = self.stored()
        self.assertEqual((made["quote"], made["section"], made["section_id"], made["revision"], made["thread"][0]["body"]),
                         (QUOTE, "Constraints", "constraints", first, "Why three?"))
        self.comment("Say more.", "q-2", section_id="goal", section="Goal")
        self.tab(page, "comments", COMMENTS)
        self.assertNotIn("Needs another look", self.text(page))
        self.write(2)
        self.wait_text(page, "Needs another look", ".remark")
        self.assertIn("The text it quotes isn't in the plan any more.", self.text(page, ".remark"))
        self.assertNotIn("Needs another look", self.text(page, ".remark:nth-child(2)"))   # its section is the same
        self.press(page, "The section as it was", ".remark")
        self.wait_text(page, "Stop on every 4xx response.", ".original")
        self.press(page, "What changed in the plan since", ".remark")
        page.wait_for("document.querySelectorAll('.diff').length === 3")
        self.assertEqual(page.eval("location.hash"), self.nebula_address(f"changes/{first}"))

    def test_l6_a_changed_section_marks_a_comment_without_a_quote(self):
        self.look()
        self.comment()
        self.comment("On what stays", "q-2", quote="Use only sh and\nthe usual text tools.")
        self.write(2)
        page = self.open_tab("comments", COMMENTS)
        page.wait_for("document.querySelectorAll('.remark .need').length === 2")
        self.assertEqual(self.text(page).count("Its section has changed since."), 2)
        self.edit("nebula.md", "## Constraints", "## Limits")
        self.wait_text(page, "Its section isn't in the plan any more.")

    def test_l6_a_comment_of_the_existing_page_says_its_original_is_unknown(self):
        view.add_comment(self.neb, "From the other page", "Use only   sh and the\nusual text tools.", "Constraints", section_id="constraints")
        page = self.open_tab("comments", COMMENTS)
        self.assertIn("the version it is about isn't known", self.text(page))
        self.assertNotIn("Needs another look", self.text(page))
        self.assertNotIn("The section as it was", self.text(page))
        self.edit("nebula.md", "Use only `sh` and", "Use `sh` and")
        self.wait_text(page, "Needs another look")

    def test_l6_reply_resolve_and_send(self):
        self.comment()
        page = self.open_tab("comments", COMMENTS)
        self.assertIn("1 comment hasn't been sent to your agent yet.", self.text(page))
        self.press(page, "Send to your agent", "main")
        self.wait_text(page, "1 comment sent.")
        self.assertEqual([e["kind"] for e in view.take_events(self.neb)], ["comments"])
        view.add_reply(self.neb, "c1", "Three is enough.", author="agent")
        self.wait_text(page, "Three is enough.")
        self.type_into(page, "textarea[aria-label='Reply to comment c1']", "I see.")
        view.add_reply(self.neb, "c1", "One more thing.", author="agent")
        self.wait_text(page, "One more thing.")
        self.assertEqual(page.eval("[document.activeElement.localName, document.activeElement.value]"), ["textarea", "I see."])
        self.press(page, "Reply to c1", ".remark")
        self.wait_text(page, "I see.", ".thread")
        self.press(page, "Resolve", ".remark")
        self.wait_text(page, "1 resolved comment")
        self.assertTrue(self.stored()[0]["resolved"])
        self.go(page, self.nebula_address("comments/c1"), COMMENTS)
        self.press(page, "Reopen", ".remark")
        page.wait_for("document.querySelector('.remark .badge').textContent === 'Open'")
        self.go(page, self.nebula_address("comments/c7"), COMMENTS)
        self.assertIn("No such comment", self.text(page))

    def test_l7_unsent_text_survives_everything(self):
        first = self.look()
        page = self.open_tab()
        self.write_comment(page, "Half a thou")
        self.write(2)
        self.wait_text(page, "The plan has changed since; the comment stays with the version you read.")
        self.assertEqual(self.written(page), "Half a thou")
        self.assertTrue(page.eval("document.activeElement.localName === 'textarea'"))
        for tab, ready in (("changes", CHANGES), ("comments", COMMENTS)):
            self.tab(page, tab, ready)
        self.tab(page, "plan", PLAN)
        self.assertEqual(self.written(page), "Half a thou")
        self.reload(page, PLAN)
        self.assertEqual(self.written(page), "Half a thou")
        with self.stopped():
            page.eval("document.querySelector('.write').requestSubmit()")
            self.wait_text(page, "isn't known whether this arrived")
        self.assertEqual(self.written(page), "Half a thou")
        # Its section goes away, and comes back.
        self.edit("nebula.md", "## Constraints", "## Limits")
        self.wait_text(page, "Your unsent comment on Constraints, which isn't in the plan any more")
        self.assertEqual(self.written(page), "Half a thou")
        self.edit("nebula.md", "## Limits", "## Constraints")
        page.wait_for("document.querySelector('.early textarea') !== null")
        self.auth.sign_out_all()
        page.eval("document.querySelector('.write')?.requestSubmit()")
        page.wait_for("document.querySelector('.signed-out') !== null")
        self.cookie = "quasar_studio=" + self.auth.sign_in(self.auth.new_code())
        page.send("Page.navigate", {"url": f"{self.own}/#login={self.auth.new_code()}"})
        page.wait_for("document.querySelector('.signed-out') === null && document.querySelector('.screen') !== null")
        self.go(page, self.nebula_address(), PLAN)
        self.assertEqual((self.written(page), self.stored()), ("Half a thou", []))
        page.eval("document.querySelector('.write').requestSubmit()")
        self.wait_text(page, "Comment added.")
        self.assertEqual([(c["revision"], c["thread"][0]["body"]) for c in self.stored()], [(first, "Half a thou")])
        self.reload(page, PLAN)
        self.assertIsNone(self.written(page))

    def test_l7_sending_again_after_a_lost_answer_adds_no_second(self):
        page = self.open_tab()
        self.write_comment(page, "Only once")
        self.lose_answers(page)
        page.eval("document.querySelector('.write').requestSubmit()")
        self.wait_text(page, "isn't known whether this arrived")
        self.assertEqual(len(self.stored()), 1)
        self.server.services.snapshots = self.snapshots = state.Snapshots()
        self.server.services.revisions = test_studio_plan.revisions.Revisions(self.snapshots)
        with self.stopped():
            pass   # another server
        self.reload(page, PLAN)
        self.assertEqual(self.written(page), "Only once")
        page.eval("document.querySelector('.write').requestSubmit(); document.querySelector('.write')?.requestSubmit()")
        self.wait_text(page, "Comment added.")
        self.assertEqual(len(self.stored()), 1)
        self.tab(page, "comments", COMMENTS)
        self.type_into(page, "textarea", "A reply")
        self.lose_answers(page)
        self.press(page, "Reply to c1", ".remark")
        self.wait_text(page, "isn't known whether this arrived")
        self.reload(page, COMMENTS)
        self.press(page, "Reply to c1", ".remark")
        page.wait_for("document.querySelector('.remark textarea').value === ''")
        self.assertEqual([e["body"] for e in self.stored()[0]["thread"]], ["Only once", "A reply"])

    def test_l7_a_draft_for_a_forgotten_version_moves_to_the_current_one(self):
        page = self.open_tab()
        self.write_comment(page, "Still true")
        page.eval(f"""(() => {{ const kept = JSON.parse(localStorage.getItem('quasar-studio-places'));
            for (const place of Object.values(kept)) for (const name of Object.keys(place.texts)) {{
              place.texts[name] = JSON.stringify({{ ...JSON.parse(place.texts[name]), revision: '{UNKNOWN}' }}); }}
            localStorage.setItem('quasar-studio-places', JSON.stringify(kept)); }})()""")
        self.reload(page, PLAN)
        page.eval("document.querySelector('.write').requestSubmit()")
        self.wait_text(page, "Studio has no such version of this plan")
        self.press(page, "Comment on the current version instead", "main")
        self.press(page, "Add comment", "main")
        self.wait_text(page, "Comment added.")
        self.assertEqual(self.stored()[0]["revision"], self.neb.fingerprint())


class ApprovalScreenTests(PlanPageCase):
    def approval(self):
        return nebula_store.Nebula(NAME, self.repo).load_state().get("approval")

    def test_l8_l9_approving_names_the_version_and_starts_nothing(self):
        self.comment()
        revision = self.look()
        page = self.open_tab()
        self.wait_text(page, "1 comment is still open.", ".approve")
        shown = self.text(page, ".approve")
        for words in (f"You approve version {revision[:8]}, the one on this page.", "running is a separate step", "1 comment is still open."):
            self.assertIn(words, shown)
        page.eval("""const approve = [...document.querySelectorAll('.approve button')].find((b) => b.textContent === 'Approve plan');
                     approve.click(); approve.click()""")
        self.wait_text(page, "You approved this version", ".approve")
        self.assertIn("Running the plan is a separate step.", self.text(page, ".approve"))
        self.assertNotIn("Approve plan", self.text(page))
        self.wait_text(page, "Approved, not started", ".stage-mark")
        self.assertEqual(self.approval()["fingerprint"], revision)
        self.assertEqual(view.take_events(self.neb), [])
        self.write(2)
        self.wait_text(page, "The plan changed while this page was open.", ".approve")
        self.assertNotIn("Approve plan", self.text(page))
        self.press(page, "I have read the new version", ".approve")
        self.wait_text(page, "The plan changed since you approved it.", ".approve")
        self.assertIn(f"You approve version {self.neb.fingerprint()[:8]}", self.text(page, ".approve"))

    def test_l8_a_version_changed_meanwhile_is_refused_and_shown(self):
        first = self.look()
        page = self.open_tab()
        self.wait_text(page, "Approve plan", ".approve")
        # The page hears nothing of the change until after the click.
        page.eval("""window.realFetch = window.fetch; window.held = true;
            window.fetch = (path, options) => (window.held && options?.method !== 'POST'
              ? new Promise((_, no) => options.signal.addEventListener('abort', () => no(new TypeError('held'))))
              : window.realFetch(path, options))""")
        self.write(2)
        self.press(page, "Approve plan", ".approve")
        page.wait_for(f"location.hash.endsWith('/changes/{first}')")
        page.eval("window.held = false; document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for("document.querySelectorAll('.diff').length === 3", limit=30)
        self.assertIn("The plan changed since you read it, so nothing was approved.", self.text(page))
        self.assertIsNone(self.approval())
        page.wait_for("document.querySelector('.approve')?.innerText.includes('Approve plan')")

    def test_l8_a_plan_with_errors_or_unreadable_offers_no_approval(self):
        page = self.open_tab()
        self.edit("phases/02-backoff.md", "## Goal", "## Aim")
        self.wait_text(page, "The plan isn't valid yet, so it can't be approved or run.")
        self.wait_text(page, "missing or empty '## Goal' section")
        self.assertNotIn("Approve plan", self.text(page))
        self.edit("phases/02-backoff.md", "## Aim", "## Goal")
        self.wait_text(page, "Approve plan")
        self.put("nebula.md", "---\ntitle: cut")
        self.wait_text(page, "it can't be approved now", ".approve")
        self.assertNotIn("Approve plan", self.text(page))
        self.assertIn("Stop on every 4xx response.", self.text(page))   # the last version that could be read


class PlanLookTests(PlanPageCase):
    def every_part(self):
        """The three screens with a changed plan, comments in every state and a session."""
        self.store.link_nebula(self.launch()["id"], NAME)
        self.store.save_link(self.store.all()[0]["id"], "rex://session/opaque")
        self.edit("nebula.md", "## Decisions", "## Notes\n| Status | Meaning |\n| --- | --- |\n| `429` | wait |\n\n```\n"
                  + "a long line of code " * 12 + "\n```\n\n" + "Donaudampfschifffahrtsgesellschaft" * 4 + "\n\n## Decisions")
        self.look()
        self.comment(quote=QUOTE)
        self.comment("Done", "q-2")
        self.post("/comments/c2/resolve", {"resolved": True})
        self.write(2)
        self.edit("phases/03-recovery.md", "## Context", "## Background")
        self.kept.look()
        return (("plan", PLAN), ("changes", CHANGES), ("comments", COMMENTS))

    def test_l11_every_control_is_usable_at_every_width(self):
        screens = self.every_part()
        page = self.open_tab()
        used = set()
        for width in (1440, 700, 390, 320):
            self.resize(page, width)
            for tab, ready in screens:
                with self.subTest(width=width, tab=tab):
                    self.tab(page, tab, f"{ready} && document.querySelector('.session dl').children.length > 0")
                    if tab == "comments":
                        page.wait_for("document.querySelector('.remark .need') !== null")
                    page.eval("document.querySelectorAll('main details').forEach((d) => { d.open = true; })")
                    if tab == "plan":
                        page.eval("document.querySelector('button[aria-label=\"Comment on Constraints\"]').click()")
                    self.assertEqual(self.problems(page, width), [])
                    used |= self.pairs(page)
        self.assert_pairs_listed(used)
        self.assertEqual(self.nameless(page), [])

    def test_l11_the_keyboard_reaches_every_control(self):
        screens = self.every_part()
        page = self.open_tab()
        for width in (1440, 390):
            self.resize(page, width)
            for tab, ready in screens:
                with self.subTest(width=width, tab=tab):
                    self.tab(page, tab, f"{ready} && document.querySelector('.session dl').children.length > 0")
                    self.assert_keyboard_reaches_all(page)

    def test_l11_the_session_is_beside_the_plan_or_behind_one_control(self):
        self.every_part()
        page = self.open_tab(ready="document.querySelector('.session dl').children.length > 0")
        seen = "['.fold', '.session'].map((s) => document.querySelector(s).checkVisibility())"
        place = "['.session', '.pane'].map((s) => document.querySelector(s).getBoundingClientRect()).map((b) => [b.left, b.top])"
        self.assertEqual(page.eval(seen), [False, True])
        (left, top), (main_left, main_top) = page.eval(place)
        self.assertEqual((left < main_left, top), (True, main_top))
        for width in (700, 390):
            with self.subTest(width=width):
                self.resize(page, width)
                self.assertEqual(page.eval(seen), [True, False])
                self.assertIn("Live", self.text(page, ".fold"))
                self.press(page, "Rex / retry-uploads", ".beside")
                self.assertEqual(page.eval(seen), [True, True])
                (left, top), (main_left, main_top) = page.eval(place)
                self.assertEqual((left, top < main_top), (main_left, True))
                self.press(page, "Rex / retry-uploads", ".beside")
        self.assertEqual(self.text(page, ".approve .rex").split(":")[0].strip(), "Open in Rex")

    def test_l11_every_file_of_the_page_is_served(self):
        files = {p.name for p in server.WEB.iterdir()}
        self.assertEqual(files, set(server.STATIC))


if __name__ == "__main__":
    unittest.main()
