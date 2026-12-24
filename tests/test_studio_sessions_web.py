"""Tests for the New nebula, Attach and Sessions screens and the session panel in a browser,
against tests/fake_rex.py.

Run: python3 tests/run.py test_studio_sessions_web"""

import copy
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_rex  # noqa: E402
import test_studio_server  # noqa: E402
import test_studio_sessions  # noqa: E402
import test_studio_web  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import sessions  # noqa: E402

ENDPOINT, OTHER_HOST = test_studio_sessions.ENDPOINT, test_studio_sessions.OTHER_HOST
EVIL = '<img src=x onerror="window.hacked=1">'
SUBMIT = "document.querySelector('main form [type=submit]')"
LOST = {"exit": 1, "stderr": "Error: the connection was lost"}


class SessionPageCase(test_studio_sessions.SessionsCase, test_studio_web.PageCase):
    def nebula_address(self, tab="plan", name=test_studio_server.NAME):
        return f"#/n/{self.project}/{name}/{tab}"

    def open_session(self, binding, **kwargs):
        return self.open(f"#/sessions/{binding['id']}", "document.querySelector('.session dl').children.length > 0", **kwargs)

    def wait_text(self, page, words, selector="main", limit=20):
        page.wait_for(f"document.querySelector({json.dumps(selector)})?.innerText.includes({json.dumps(words)}) ?? false", limit)

    def type_into(self, page, selector, words):
        page.eval(f"document.querySelector({json.dumps(selector)}).focus()")
        page.send("Input.insertText", {"text": words})

    def opened(self, address):
        """The one window that a page has opened at `address`."""
        deadline, found = time.monotonic() + 10, []
        while not found and time.monotonic() < deadline:
            found = [t for t in self.chrome.send("Target.getTargets")["targetInfos"]
                     if t["url"].endswith(address) and t.get("openerId")]
            time.sleep(0.1)
        self.assertEqual(len(found), 1)
        return found[0]

    def wait_session(self, page):
        """Until the page shows a session's own screen; the binding ID in its address."""
        page.wait_for("/^#\\/sessions\\/[0-9a-f]+$/.test(location.hash) && document.querySelector('.session dl')?.children.length > 0")
        return page.eval("location.hash.split('/')[2]")

    def unknown(self, request_id="r-u"):
        """A launch Rex never confirmed, too long ago to be tried again."""
        self.fake.fault("session.create", **LOST)
        bound = self.launch(request_id)
        self.fake.fault("session.create")
        saved = json.loads(self.store.path.read_text())
        for b in saved["bindings"]:
            if b["id"] == bound["id"]:
                b["created_at"] = "2026-12-01T10:00:00Z"
        self.store.path.write_text(json.dumps(saved))
        return self.get_session(bound)

    def misplaced(self, request_id="r-m"):
        self.fake.server(new_cwds="/")
        with mock.patch.object(sessions, "CWD_SECONDS", 0.3):
            return self.launch(request_id)

    def failed(self, request_id="r-f"):
        self.fake.fault("session.create", exit=1, stderr="Error: shutting down (status=503 code=unavailable)")
        bound = self.launch(request_id)
        self.fake.fault("session.create")
        return bound


class NewNebulaTests(SessionPageCase):
    def test_n1_the_form_asks_for_project_host_and_agent(self):
        self.fake.add_host("studio", ENDPOINT, OTHER_HOST)
        self.fake.add_host("attic", "tcp://192.0.2.8:7297", "00000000-0000-4000-8000-000000000098")
        self.fake.server("tcp://192.0.2.8:7297", running=False)
        self.server.services.rex.installed = lambda agent: agent != "codex"
        page = self.open("#/new")
        self.assertEqual(page.eval("[...document.querySelectorAll('main .field-name')].map((n) => n.textContent)"),
                         ["Project", "Host", "Agent", "Rex session"])
        self.assertEqual(page.eval("document.querySelector('main form input').placeholder"), "Optional")
        options = page.eval("[...document.querySelectorAll('main option')].map((n) => [n.textContent, n.disabled])")
        self.assertEqual(options, [["repo", False], ["demo-laptop · Online", False], ["studio · Attach only", True],
                                   ["attic · Offline", True], ["Claude Code", False], ["Codex · Not found", True]])
        for reason in ("studio can't be chosen. A nebula is planned on the machine Studio runs on",
                       "attic can't be chosen. No Rex server is running there", "Codex can't be chosen. It isn't found"):
            self.assertIn(reason, self.text(page))

    def test_n1_without_rex_the_form_says_so(self):
        self.fake.server(running=False)
        page = self.open("#/new")
        self.assertIn("Starting a session starts Rex", self.text(page))
        Path(self.fake.program).unlink()
        self.wait_text(page, "Rex isn't installed")
        self.assertTrue(page.eval(SUBMIT + ".disabled"))
        config.remove_project(self.project)
        self.wait_text(page, "Studio has no projects yet")

    def test_n2_a_double_click_starts_one_session(self):
        self.fake.fault("session.create", after=True, sleep=0.5)
        page = self.open("#/new")
        self.type_into(page, "main form input", "retry-uploads")
        request = page.eval("JSON.parse(localStorage.getItem('quasar-studio-launch')).id")
        page.eval(f"{SUBMIT}.click(); {SUBMIT}.click(); document.querySelector('main form').requestSubmit()")
        made = self.wait_session(page)
        (bound,) = self.store.all()
        self.assertEqual((bound["id"], bound["request_id"], bound["label"]), (made, request, "retry-uploads"))
        self.assertEqual(len(self.fake.server()["sessions"]), 1)
        self.assertIsNone(page.eval("localStorage.getItem('quasar-studio-launch')"))
        self.go(page, "#/new")   # the next one is another
        self.assertNotEqual(page.eval("JSON.parse(localStorage.getItem('quasar-studio-launch')).id"), request)
        self.assertEqual(page.eval("document.querySelector('main form input').value"), "")

    def test_n2_a_reload_while_it_waits_finds_the_session(self):
        self.fake.fault("session.create", after=True, sleep=3)
        page = self.open("#/new")
        page.eval(f"{SUBMIT}.click()")
        deadline = time.monotonic() + 10
        while not self.store.all() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.reload(page, "location.hash !== '#/new' || document.querySelector('main form') !== null")
        made = self.wait_session(page)
        self.wait_text(page, "Live", ".session")
        (bound,) = self.store.all()
        self.assertEqual((bound["id"], len(self.fake.server()["sessions"])), (made, 1))

    def test_n2_an_unanswered_request_is_repeated_with_its_id(self):
        page = self.open("#/new")
        self.type_into(page, "main form input", "kept name")
        request = page.eval("JSON.parse(localStorage.getItem('quasar-studio-launch')).id")
        with self.stopped():
            page.eval(f"{SUBMIT}.click()")
            self.wait_text(page, "never makes a second one", "main form .result")
        self.reload(page, f"!({SUBMIT}?.disabled ?? true)")
        self.assertIn("The last start wasn't answered", self.text(page, "main form .result"))
        self.assertEqual(page.eval("document.querySelector('main form input').value"), "kept name")
        self.assertEqual(self.store.all(), [])   # nothing is started without the person
        page.eval(f"{SUBMIT}.click()")
        self.wait_session(page)
        (bound,) = self.store.all()
        self.assertEqual((bound["request_id"], bound["label"]), (request, "kept name"))

    def test_n2_a_second_tab_starts_a_session_of_its_own(self):
        first = self.open("#/new")
        first.send("Runtime.evaluate", {"expression": "window.open(location.href)", "userGesture": True})
        second = copy.copy(first)   # a tab of the same browser, which shares its local storage
        second.session = self.chrome.send("Target.attachToTarget", {
            "targetId": self.opened("#/new")["targetId"], "flatten": True})["sessionId"]
        second.wait_for(test_studio_web.READY)
        self.assertEqual(*(tab.eval("JSON.parse(localStorage.getItem('quasar-studio-launch')).id") for tab in (first, second)))
        first.eval(f"{SUBMIT}.click()")
        self.wait_session(first)
        self.type_into(second, "main form input", "second plan")
        second.eval(f"{SUBMIT}.click()")
        self.wait_session(second)
        self.assertEqual([b["label"] for b in self.store.all()], ["second plan", "repo planning"])
        self.assertEqual(len({b["session_id"] for b in self.store.all()}), 2)

    def test_n2_a_stored_launch_without_an_id_is_replaced(self):
        page = self.open()
        page.eval("localStorage.setItem('quasar-studio-launch', JSON.stringify({ label: 'x' }))")
        self.go(page, "#/new")
        page.eval(f"{SUBMIT}.click()")
        self.wait_session(page)

    def test_n2_a_refused_start_says_why_and_stays(self):
        page = self.open("#/new")
        self.server.services.rex.installed = lambda agent: False
        page.eval(f"{SUBMIT}.click()")
        self.wait_text(page, "The agent 'claude-code' isn't installed", "main form .result")
        self.assertEqual(page.eval("location.hash"), "#/new")

    def test_n2_each_outcome_says_what_happened_and_what_to_do(self):
        made = {"Not created": (self.failed(), ("Rex refused to create this session", "Shutting down", "Start again with New nebula")),
                "Not known if created": (self.unknown(), ("didn't confirm in time", "link it here if it is there")),
                "Live in another folder": (self.misplaced(), ("instead of the project's folder", "Change to the project's folder"))}
        page = self.open("#/sessions")
        for badge, (bound, sentences) in made.items():
            item = f"main .item:has(a[href='#/sessions/{bound['id']}'])"
            for words in (badge, *sentences):
                self.assertIn(words, self.text(page, item))
        for badge, (bound, sentences) in made.items():
            self.go(page, f"#/sessions/{bound['id']}", "document.querySelector('.session dl').children.length > 0")
            for words in (badge, *sentences, "Link another session"):
                self.assertIn(words, self.text(page, ".session"))
        self.press(page, "Use this session", ".session")
        page.wait_for("document.querySelector('dialog #question') !== null")
        self.assertIn("No terminal of that session is in the project's folder", self.text(page, "dialog:has(#question)"))
        self.press(page, "Use it all the same", "dialog")
        page.wait_for("document.querySelector('.session .badge').textContent === 'Live'")

    def test_n2_a_launch_rex_has_not_confirmed_can_be_repeated(self):
        self.fake.fault("session.create", **LOST)
        page = self.open_session(self.launch())
        self.assertIn("Rex hasn't confirmed this session yet", self.text(page, ".session"))
        self.assertIn("There is no session to plan in yet", self.text(page))
        self.fake.fault("session.create")
        self.press(page, "Ask Rex again", ".session")
        self.wait_text(page, "Waiting for the plan")
        self.assertEqual((len(self.store.all()), len(self.fake.server()["sessions"])), (1, 1))


class AttachTests(SessionPageCase):
    def test_n3_equal_labels_are_told_apart_and_outside_asks(self):
        inside = self.fake.add_session("planning", [self.inside])["session_id"]
        outside = self.fake.add_session("planning", ["/work/elsewhere"])["session_id"]
        self.fake.add_host("studio", ENDPOINT, OTHER_HOST)
        page = self.open("#/new/attach")
        rows = page.eval("[...document.querySelectorAll('main .item')].map((n) => [n.querySelector('strong').textContent, n.querySelector('.meta').textContent])")
        self.assertEqual(rows, [["planning", f"demo-laptop · {inside[8:16]}"], ["planning", f"demo-laptop · {outside[8:16]}"]])
        self.press(page, f"Attach: planning, {outside[8:16]}", "main")
        page.wait_for("document.querySelector('dialog #question') !== null")
        self.press(page, "Cancel", "dialog")
        page.wait_for("document.querySelector('dialog #question') === null")
        self.assertEqual(self.store.all(), [])
        self.press(page, f"Attach: planning, {outside[8:16]}", "main")
        page.wait_for("document.querySelector('dialog #question') !== null")
        self.press(page, "Use it all the same", "dialog")
        self.wait_session(page)
        self.assertEqual([b["session_id"] for b in self.store.all()], [outside])
        self.go(page, "#/new/attach")
        self.assertIn("In Studio already", self.text(page))
        self.press(page, f"Attach: planning, {inside[8:16]}", "main")
        self.wait_session(page)
        self.assertEqual(self.store.all()[0]["session_id"], inside)

    def test_n3_the_sessions_of_another_host(self):
        self.fake.add_host("studio", ENDPOINT, OTHER_HOST)
        far = self.fake.add_session("far away", endpoint=ENDPOINT)["session_id"]
        page = self.open("#/new/attach", "document.querySelectorAll('main option').length === 3")
        page.eval(f"""(() => {{ const s = document.querySelectorAll('main select')[1]; s.value = '{OTHER_HOST}';
                      s.dispatchEvent(new Event('change')); }})()""")
        self.wait_text(page, f"studio · {far[8:16]}")

    def test_n3_without_rex_the_screen_says_why(self):
        self.fake.server(running=False)
        page = self.open("#/new/attach", "document.querySelector('main .result').textContent.includes('server')")
        self.assertIn("No Rex server is running there", self.text(page))


class WaitingTests(SessionPageCase):
    def watch(self):
        """Look for new nebulas as Studio's server does, until the test ends."""
        stopping = threading.Event()
        watching = threading.Thread(target=self.linker.watch, args=(stopping,), daemon=True)
        watching.start()
        self.addCleanup(lambda: (stopping.set(), watching.join()))

    def test_n4_the_page_moves_to_the_plan_within_five_seconds(self):
        self.watch()
        bound = self.launch()
        page = self.open_session(bound)
        self.assertIn("Describe the work in the terminal. The plan will appear here.", self.text(page))
        self.assertNotIn("/quasar:nebula", self.text(page))
        self.planned("retry-uploads", bound["session_id"])
        page.wait_for(f"location.hash === {json.dumps(self.nebula_address(name='retry-uploads'))}", limit=5)
        self.wait_text(page, "Rex / retry-uploads", ".session")
        self.planned("second", bound["session_id"])
        page.eval("history.back()")
        self.wait_text(page, "second", "main .items")   # no longer waiting, so the page stays
        self.assertEqual(self.titles(page), ["retry-uploads", "second"])
        self.assertEqual(page.eval("location.hash"), f"#/sessions/{bound['id']}")

    def test_n4_an_attached_session_says_what_to_run(self):
        own = self.fake.add_session("by-hand", [self.inside])
        page = self.open_session(self.attach(own["session_id"]))
        self.assertIn("run /quasar:nebula in Claude Code or $quasar:nebula in Codex", self.text(page))
        self.assertIn("Agent\nNot known", self.text(page, ".session"))

    def test_n4_a_nebula_without_a_record_is_offered(self):
        bound = self.launch()
        page = self.open_session(bound)
        self.planned("unrecorded")
        self.linker.link_new()
        self.wait_text(page, "New in this project")
        self.assertEqual(self.get_session(bound)["nebulas"], [])
        self.press(page, "Link: unrecorded", "main")
        page.wait_for(f"location.hash === {json.dumps(self.nebula_address(name='unrecorded'))}")

    def test_n4_a_nebulas_unbound_session_is_offered_there(self):
        own = self.fake.add_session("by-hand", ["/work/elsewhere"])
        self.planned("by-hand", own["session_id"])
        page = self.open(self.nebula_address(name="by-hand"))
        self.wait_text(page, "was planned in the Rex session by-hand", ".session")
        self.assertEqual(self.store.all(), [])
        self.press(page, "Attach this session", ".session")
        page.wait_for("document.querySelector('dialog #question') !== null")
        self.press(page, "Use it all the same", "dialog")
        self.wait_text(page, "Rex / by-hand", ".session")
        self.assertEqual(self.store.all()[0]["nebulas"], ["by-hand"])

    def test_n4_the_person_moves_a_nebula_by_hand(self):
        first, second = self.launch("r-1", label="first"), self.launch("r-2", label="second")
        self.planned("moved", first["session_id"])
        self.linker.link_new()
        page = self.open(self.nebula_address(name="moved"))
        self.wait_text(page, "Rex / first", ".session")
        self.press(page, "Move the nebula to another session", ".session")
        self.wait_text(page, "second · ", ".session .choice")
        self.press(page, "second", ".session .choice")
        self.wait_text(page, "Rex / second", ".session")
        self.linker.link_new()
        self.assertEqual(self.get_session(second)["nebulas"], ["moved"])


class PanelTests(SessionPageCase):
    def test_n5_each_state_in_words_with_its_time(self):
        self.fake.add_host("studio", ENDPOINT, OTHER_HOST)
        far = self.attach(self.fake.add_session("far", endpoint=ENDPOINT)["session_id"], host=OTHER_HOST, confirm_outside=True)
        near = self.launch()
        page = self.open_session(near)

        def shows(badge, words=""):
            self.wait_text(page, badge, ".session .badge")
            self.wait_text(page, words, ".session")
            self.assertRegex(self.text(page, ".session"), r"Checked at .*\d\d.\d\d")
        shows("Live", "demo-laptop")
        kept = self.fake.server()["sessions"]
        self.fake.server(sessions=[])
        shows("No longer exists", "Link another session")
        self.fake.server(sessions=kept)
        shows("Live")
        self.fake.fault("session inspect", stdout="nonsense")
        shows("Can't be read")
        self.fake.fault("session inspect")
        self.fake.server(running=False)
        shows("Rex isn't answering", "Studio keeps asking")
        self.fake.server(running=True)
        self.go(page, f"#/sessions/{far['id']}", "document.querySelector('.session dl').children.length > 0")
        shows("Live", "studio")
        self.fake.server(ENDPOINT, running=False)
        shows("Host offline", "may well be running")
        Path(self.fake.program).unlink()
        shows("Rex isn't installed")
        self.assertEqual(len(self.store.all()), 2)

    def test_n5_a_session_whose_host_is_not_known_is_not_called_gone(self):
        with mock.patch.object(self.server.services.rex, "status", return_value={
                "state": "unreadable", "version": None, "host_id": None, "reason": "no answer"}):
            bound = self.launch()
            self.assertIsNone(bound["host_id"])
            self.fake.server(sessions=[])
            page = self.open_session(bound)
            self.assertIn("Not confirmed", self.text(page, ".session"))
            self.assertIn("Rex hasn't said which host this session is on", self.text(page, ".session"))
            self.assertNotIn("no such session", self.text(page, ".session"))

    def test_n5_the_one_time_link_step(self):
        bound = self.launch()
        page = self.open_session(bound)
        for words in ("Set up Open in Rex, once", "open this session's menu", "Copy Session Link", "Paste it here"):
            self.assertIn(words, self.text(page, ".session"))
        self.assertEqual(self.rex_links(page), [])
        self.type_into(page, "#session-link", "https://example.com")
        self.press(page, "Save link", ".session")
        self.wait_text(page, "That is not a session link copied from Rex", ".link-step")
        page.eval("document.querySelector('#session-link').select()")
        self.type_into(page, "#session-link", "rex://session/opaque-token")
        self.press(page, "Save link", ".session")
        self.wait_text(page, "Studio couldn't check that this link leads to this session", ".session")
        self.assertEqual(self.rex_links(page), ["rex://session/opaque-token"])
        self.assertEqual(page.eval("document.querySelector('#session-link').value"), "")
        self.press(page, "Replace the link", ".session")
        link = "rex://session/" + bound["session_id"][8:]
        self.type_into(page, "#session-link", link)
        self.press(page, "Save link", ".session")
        page.wait_for("document.querySelector('.unchecked') === null")
        self.assertEqual(self.rex_links(page), [link])
        self.assertNotRegex(self.text(page).lower(), r"\b(opened|is open|now open)\b")

    def test_n5_relink_when_the_session_is_gone(self):
        bound = self.launch()
        page = self.open_session(bound)
        other = self.fake.add_session("the other", [self.inside])["session_id"]
        self.fake.server(sessions=[s for s in self.fake.server()["sessions"] if s["session_id"] == other])
        self.wait_text(page, "Link another session", ".session")
        self.press(page, "Link another session", ".session")
        page.wait_for("location.hash.endsWith('/relink') && document.querySelector('main .item') !== null")
        self.press(page, "Link: the other", "main")
        self.wait_text(page, "Rex / the other", ".session")
        self.assertEqual([(b["id"], b["session_id"]) for b in self.store.all()], [(bound["id"], other)])

    def test_n5_show_in_rex_gives_its_message(self):
        self.fake.server(clients=[{"client_id": "client:1", "connection_state": "connected", "info": {"kind": "app"}}])
        self.fake.fault("session.select", exit=1, stderr="Error: Remote Control is off in this app")
        self.fake.add_host("studio", ENDPOINT, OTHER_HOST)
        far = self.attach(self.fake.add_session("far", endpoint=ENDPOINT)["session_id"], host=OTHER_HOST, confirm_outside=True)
        page = self.open_session(self.launch())
        self.press(page, "Show in Rex on this Mac", ".session")
        self.wait_text(page, "Rex didn't show it: Remote Control is off in this app", ".session")
        self.fake.fault("session.select")
        self.press(page, "Show in Rex on this Mac", ".session")
        self.wait_text(page, "Rex took the request", ".session")
        self.go(page, f"#/sessions/{far['id']}", "document.querySelector('.session dl').children.length > 0")
        self.assertNotIn("Show in Rex", self.text(page))

    def test_n5_a_binding_goes_only_when_the_person_says_so(self):
        bound = self.launch()
        page = self.open_session(bound)
        self.press(page, "Remove from Studio", "main")
        page.wait_for("document.querySelector('dialog #question') !== null")
        self.assertIn("The session and its nebulas stay as they are", self.text(page, "dialog:has(#question)"))
        self.press(page, "Cancel", "dialog")
        self.assertEqual(len(self.store.all()), 1)
        self.press(page, "Remove from Studio", "main")
        page.wait_for("document.querySelector('dialog #question') !== null")
        self.press(page, "Remove", "dialog")
        self.wait_text(page, "No sessions yet")
        self.assertEqual((self.store.all(), len(self.fake.server()["sessions"])), ([], 1))

    def test_n5_a_rex_that_hangs_holds_up_nothing_else(self):
        self.store.link_nebula(self.launch()["id"], test_studio_server.NAME)
        page = self.open(self.nebula_address())
        self.wait_text(page, "Live", ".session")
        asked, answer = threading.Event(), threading.Event()
        self.addCleanup(answer.set)
        self.store.state = lambda id: asked.set() or answer.wait() and None
        self.assertTrue(asked.wait(20))
        self.edit("nebula.md", "title: Retry failed uploads", "title: Retry them all")
        page.wait_for("document.querySelector('h1').textContent === 'Retry them all'", limit=10)   # less than a question may take

    def rex_links(self, page):
        return page.eval("[...document.querySelectorAll('[href], [src]')].map((n) => n.getAttribute('href') ?? n.getAttribute('src'))"
                         ".filter((address) => /^\\s*rex:/i.test(address))")

    def test_n6_the_saved_link_is_the_only_one_and_labels_are_text(self):
        bound = self.launch(label=EVIL)
        self.launch("r-2", label="without a link")
        self.store.link_nebula(bound["id"], test_studio_server.NAME)
        link = "rex://session/" + bound["session_id"][8:]
        self.store.save_link(bound["id"], link)
        page = self.open("#/sessions")
        for address, links in (("#/sessions", [link]), (f"#/sessions/{bound['id']}", [link]), (self.nebula_address(), [link]),
                               ("#/new/attach", []), ("#/new", []), ("#/inbox", []), ("#/nebulas", [])):
            with self.subTest(address=address):
                self.go(page, address)
                if links or address == "#/new/attach":
                    self.wait_text(page, EVIL)
                self.assertEqual(sorted(set(self.rex_links(page))), links)
                self.assertEqual(page.eval("[document.querySelectorAll('main img').length, window.hacked ?? null]"), [0, None])


class PlaceTests(SessionPageCase):
    def test_n8_leaving_and_returning_keeps_the_place(self):
        bound = self.launch()
        self.store.link_nebula(bound["id"], test_studio_server.NAME)
        page = self.open(self.nebula_address(), width=390)
        self.wait_text(page, "Set up Open in Rex, once", ".session")
        self.press(page, "Rex / ", ".beside")   # the panel is behind this control on a phone
        self.type_into(page, "#session-link", "rex://session/half-pas")
        page.wait_for("document.querySelectorAll('.phase').length === 3")
        page.eval("window.dispatchEvent(new Event('wheel')); window.scrollTo(0, 250)")   # as a person scrolls
        self.assertEqual(page.eval("window.scrollY"), 250)
        there = "window.scrollY === 250 && document.querySelector('#session-link').value === 'rex://session/half-pas'"
        self.reload(page, there)
        self.assertEqual(page.eval("location.hash"), self.nebula_address())
        # The browser dropped the page, and all it kept for the tab, and opens the address anew.
        page.eval("window.dispatchEvent(new Event('pagehide')); history.replaceState(null, ''); sessionStorage.clear();"
                  "window.addEventListener('pagehide', () => sessionStorage.clear())")
        self.reload(page, there)
        self.go(page, "#/new")
        self.go(page, self.nebula_address(), "document.querySelector('#session-link') !== null")
        self.assertEqual(page.eval("document.querySelector('#session-link').value"), "rex://session/half-pas")

    def test_n8_a_person_who_scrolls_is_not_moved(self):
        page = self.open(self.nebula_address(), width=390)
        got = page.eval("""(async () => {
          const { Router } = await import('/router.js');
          const { keepScroll } = await import('/places.js');
          keepScroll(location.hash, 100000);
          history.replaceState(null, '');
          const router = new Router(() => {});
          router.arrive(); router.settle(false);
          const waiting = router.waiting;
          window.dispatchEvent(new Event('touchmove'));
          return [waiting, router.waiting];
        })()""")
        self.assertEqual(got, [100000, None])

    def test_n8_what_is_kept_ends_with_signing_out_and_old_places_go_first(self):
        page = self.open()
        got = page.eval("""(async () => {
          const { keepScroll, keptScroll, keepText } = await import('/places.js');
          const field = document.createElement('input');
          const sent = keepText(field, 'note', '#/old');
          field.value = 'unsent'; field.dispatchEvent(new Event('input'));
          for (let n = 0; n < 120; n++) keepScroll(`#/x/${n}`, 5);
          const again = document.createElement('input');
          keepText(again, 'note', '#/old');
          const kept = [keptScroll('#/x/0'), keptScroll('#/x/119'), again.value];
          sent();
          const after = document.createElement('input');
          keepText(after, 'note', '#/old');
          field.value = 'again'; field.dispatchEvent(new Event('input'));
          return [...kept, after.value];
        })()""")
        self.assertEqual(got, [0, 5, "unsent", ""])
        self.press(page, "Sign out", ".side")
        page.wait_for("document.querySelector('.signed-out') !== null")
        self.assertIsNone(page.eval("localStorage.getItem('quasar-studio-places')"))

    def test_n8_the_companion_window_shows_the_same_address(self):
        bound = self.launch()
        page = self.open_session(bound)
        page.eval("document.querySelector('.companion').focus()")
        self.key(page, "Enter")
        opened = self.opened(f"#/sessions/{bound['id']}")
        target = self.chrome.send("Target.attachToTarget", {"targetId": opened["targetId"], "flatten": True})["sessionId"]
        width = self.chrome.send("Runtime.evaluate", {"expression": "innerWidth"}, target)["result"]["value"]
        self.assertAlmostEqual(width, 700, delta=20)
        for address in (f"#/sessions/{bound['id']}", self.nebula_address()):
            self.go(page, address, "document.querySelector('.companion') !== null")
            for size, visible in ((1440, True), (700, False)):
                self.resize(page, size)
                self.assertEqual(page.eval("document.querySelector('.companion').checkVisibility()"), visible)
            self.resize(page, 1440)


class LookTests(SessionPageCase):
    def every_screen(self):
        """The addresses of the screens, with a session in each state behind them."""
        self.fake.add_host("a-host-with-quite-a-long-name.example.net", ENDPOINT, OTHER_HOST)
        long = "a session with a name that is as long as a name may be, Donaudampfschifffahrtsgesellschaft " * 2
        live = self.launch(label=long[:128].strip())
        self.store.link_nebula(live["id"], test_studio_server.NAME)
        self.store.save_link(live["id"], "rex://session/opaque")
        waiting = self.launch("r-w")
        states = [self.failed(), self.unknown(), self.misplaced(), waiting]
        self.planned("unrecorded")
        return [("#/new", test_studio_web.READY), ("#/new/attach", "document.querySelector('main .item') !== null"),
                ("#/sessions", "document.querySelectorAll('main .item').length === 5 && document.querySelector('.hosts li') !== null"),
                (self.nebula_address(), "document.querySelector('.session dl').children.length > 0"),
                (f"#/sessions/{live['id']}/relink", "document.querySelector('main .item') !== null"),
                *((f"#/sessions/{s['id']}", "document.querySelector('.session dl').children.length > 0") for s in [live, *states])]

    def test_n8_n9_every_control_is_usable_at_every_width(self):
        screens = self.every_screen()
        page = self.open()
        used = set()
        for width in test_studio_web.WIDTHS:
            self.resize(page, width)
            for address, ready in screens:
                with self.subTest(width=width, address=address):
                    self.go(page, address, ready)
                    self.assertEqual(self.problems(page, width), [])
                    used |= self.pairs(page)
        self.assert_pairs_listed(used)

    def test_n9_the_keyboard_reaches_every_control(self):
        page = self.open()
        for address, ready in self.every_screen()[:6]:
            with self.subTest(address=address):
                self.go(page, address, ready)
                self.assert_keyboard_reaches_all(page)

    def test_n9_the_panel_is_the_left_pane_on_a_desktop_and_comes_last_on_a_phone(self):
        bound = self.launch()
        page = self.open_session(bound)
        place = ("[document.querySelector('.session'), document.querySelector('.beside-main')]"
                 ".map((n) => n.getBoundingClientRect()).map((b) => [b.left, b.top])")
        (left, top), (main_left, main_top) = page.eval(place)
        self.assertEqual((left < main_left, top), (True, main_top))
        self.resize(page, 390)
        (left, top), (main_left, main_top) = page.eval(place)
        self.assertEqual((left, top > main_top), (main_left, True))


if __name__ == "__main__":
    unittest.main()
