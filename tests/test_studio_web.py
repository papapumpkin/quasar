"""Tests for Studio's inbox, its preferences and the pages in a browser.

Run: python3 tests/run.py test_studio_web"""

import contextlib
import json
import re
import shutil
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_world  # noqa: E402
import test_quasar  # noqa: E402
import test_studio_server  # noqa: E402
import test_studio_state  # noqa: E402
from quasar_core.studio import auth  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import inbox  # noqa: E402
from quasar_core.studio import prefs  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import store  # noqa: E402

DRAFT = test_studio_state.NAME   # the draft every test starts with
DRAFT_TITLE = "Retry failed uploads"
HOUR = 3600
DAY = 24 * HOUR
CONTROLS = "a, button, input, select, summary, textarea"
WIDTHS = {1440: 900, 700: 900, 390: 844, 320: 640}
READY = "document.querySelector('main .item, main .notice, main form [type=submit]:not(:disabled)') !== null"
# The colours of text and what is behind it, wherever the page shows text, and icons that carry a
# status. A pair the page uses and this list lacks fails test_w8.
PAIRS = [
    ("text", "page"), ("text", "raised"), ("text", "panel"), ("text", "selected"),
    ("muted", "page"), ("muted", "raised"), ("muted", "panel"),
    ("action", "page"), ("action", "panel"), ("on-action", "action-fill"),   # links, lavender buttons
    ("need", "page"), ("need", "raised"), ("need", "panel"), ("on-need", "need-fill"),           # what needs you, yellow badges
    ("live", "page"), ("live", "raised"), ("live", "panel"),
    ("done", "page"), ("done", "panel"), ("on-done", "done"),
    ("pink", "page"), ("pink", "raised"), ("pink", "panel"),
    ("text", "added"), ("text", "removed"), ("action", "raised"), ("done", "raised"),   # changes and comments
]


class WebCase(test_studio_server.ServerCase):
    def nebula(self, name, title, phases, **fields):
        return studio_world.nebula(self.repo, name, title, phases, **fields)

    def inbox(self):
        return self.get_json("/api/inbox")

    def keys(self, group):
        return [item["key"] for item in self.inbox()["groups"][group]]

    def names(self, group):
        return [item["nebula"] for item in self.inbox()["groups"][group]]

    def aside(self, key, aside=True):
        return self.ask("POST", "/api/inbox/set-aside", {"key": key, "aside": aside})

    def every_stage(self):
        """A nebula for every row of the inbox's table; the draft of the fixture is the first."""
        self.nebula("conflict", "Resolve a conflict", {"a": "passed", "b": "spec-defect"},
                    titles={"b": "Compare"}, notes={"b": "Two criteria disagree"})
        self.nebula("talk", "Talk it over", {"a": "running"}, comments=[
            studio_world.comment("c1", "Why?", "Because it is\n\nsafer."),
            studio_world.comment("c2", "And this?"),
            studio_world.comment("c3", "Old?", "Yes.", resolved=True)])
        self.nebula("capped", "Stop at the cap", {"a": "running", "b": "pending"}, capped="a", titles={"a": "Expire"})
        disputed = self.nebula("disputed", "Two records", {"a": "passed", "b": "pending"})
        (disputed.dir / "ledger.jsonl").write_text(json.dumps(studio_world.event("start", "a", 900)) + "\n")
        studio_world.age(disputed.dir, 600)
        self.nebula("moving", "On its way", {"a": "passed", "b": "running", "c": "running"})
        self.nebula("ready", "Ready to go", {"a": "pending"}, approved=True)
        self.nebula("over", "All done", {"a": "passed"})
        for name in ("blank", "broken", "invalid"):
            self.nebula(name, f"A {name} one", {"a": "pending"})
        home = self.neb.dir.parent
        shutil.rmtree(home / "blank")
        (home / "blank").mkdir()
        (home / "broken" / "state.json").write_text("{")
        phase = home / "invalid" / "phases" / "01-a.md"
        phase.write_text(phase.read_text().replace("## Goal", "## Aim"))
        for name in ("broken", "invalid"):
            studio_world.age(home / name, 600)


class InboxTests(WebCase):
    def test_w1_each_condition_gives_its_item(self):
        self.every_stage()
        groups = self.inbox()["groups"]
        self.assertEqual(sorted(groups), ["needs_you", "running", "since", "stopped"])
        got = {(group, i["kind"], i["nebula"], i["phase"], i["href"].removeprefix(f"#/n/{self.project}/{i['nebula']}/"),
                i["detail"]) for group, items in groups.items() for i in items}
        self.assertEqual(got, {
            ("needs_you", "approve", DRAFT, None, "plan", "Read and approve the plan"),
            ("needs_you", "resolve", "conflict", "b", "evidence/b", "Compare: Two criteria disagree"),
            ("needs_you", "reply", "talk", None, "comments/c1", "Because it is safer."),
            ("stopped", "stopped", "capped", "a", "evidence/a", "Expire: it reached the limit of 5 failed reviews"),
            ("stopped", "stopped", "disputed", "a", "evidence/a", "Phase a: its record and its history disagree"),
            ("running", "running", "talk", None, "run", "0 of 1 phases passed"),
            ("running", "running", "moving", None, "run", "1 of 3 phases passed"),
            ("running", "approved", "ready", None, "run", "Approved, not started"),
            ("since", "finished", "over", None, "run", "Finished")})
        every = [i for items in groups.values() for i in items]
        self.assertEqual(len({i["key"] for i in every}), len(every))
        for item in every:
            self.assertEqual(set(item), {"key", "kind", "project", "nebula", "title", "detail", "phase", "at",
                                         "href", "stale"})
        for items in groups.values():
            self.assertEqual([i["at"] for i in items], sorted((i["at"] for i in items), reverse=True))

    def test_w5_an_unreadable_project_is_named_without_its_path(self):
        other = self.repo.parent / "elsewhere"
        shutil.copytree(self.repo, other, symlinks=True)
        gone = config.add_project(other)["id"]
        shutil.rmtree(other)
        got = self.inbox()
        self.assertEqual([u["project"] for u in got["unavailable"]], [gone])
        self.assertNotIn(str(self.repo.parent), json.dumps(got))
        self.assertNotIn(str(self.repo.parent), json.dumps(self.get_json("/api/nebulas")))
        self.assertEqual([i["nebula"] for i in got["groups"]["needs_you"]], [DRAFT])

    def test_w9_a_plan_set_aside_returns_with_a_new_revision(self):
        [key] = self.keys("needs_you")
        self.assertEqual(self.aside(key)[0], 200)
        got = self.inbox()
        self.assertEqual((got["groups"]["needs_you"], [i["key"] for i in got["set_aside"]]), ([], [key]))
        self.write(2)
        got = self.inbox()
        self.assertEqual((len(got["groups"]["needs_you"]), got["set_aside"]), (1, []))
        self.assertEqual(prefs.load()["set_aside"], [])   # the first revision is gone

    def test_w9_restore_brings_an_item_back(self):
        [key] = self.keys("needs_you")
        self.aside(key)
        self.aside(key)
        self.assertEqual(prefs.load()["set_aside"], [key])
        self.assertEqual(self.aside(key, False)[0], 200)
        self.assertEqual((self.keys("needs_you"), self.inbox()["set_aside"]), ([key], []))

    def test_w9_what_makes_each_matter_new(self):
        def conflict(defects):
            self.nebula("conflict", "Resolve it", {"a": "spec-defect"}, defects=defects)

        def talk(*bodies):
            self.nebula("talk", "Talk", {"a": "passed"}, ago=30 * DAY, comments=[studio_world.comment("c1", *bodies)])

        def capped(commit):
            neb = self.nebula("capped", "Stop", {"a": "running"}, capped="a")
            state = neb.load_state()
            state["phases"]["a"]["commit"] = commit
            neb.save_state(state)
            studio_world.age(neb.dir, 600)
        for name, make, old, new in (("conflict", conflict, (1,), (2,)), ("talk", talk, ("Why?", "So."), ("Why?", "So.", "Oh?", "Yes.")),
                                     ("capped", capped, ("a" * 40,), ("b" * 40,))):
            with self.subTest(name=name):
                make(*old)
                group = "stopped" if name == "capped" else "needs_you"
                [key] = [k for k in self.keys(group) if f"/{name}/" in k]
                self.aside(key)
                self.assertNotIn(name, self.names(group))
                make(*old)   # rewritten, but the same matter
                self.assertNotIn(name, self.names(group))
                make(*new)
                self.assertIn(name, self.names(group))

    def test_w9_a_key_is_kept_while_its_matter_cannot_be_judged(self):
        neb = self.nebula("talk", "Talk", {"a": "running"}, comments=[studio_world.comment("c1", "Why?", "So.")])
        [reply] = [k for k in self.keys("needs_you") if "/talk/" in k]
        [plan] = [k for k in self.keys("needs_you") if f"/{DRAFT}/" in k]
        self.aside(reply)
        self.aside(plan)
        comments = (neb.dir / "comments.json").read_text()
        phase = (self.neb.phases_dir / "02-backoff.md").read_text()
        (neb.dir / "comments.json").write_text("{")
        self.put("phases/02-backoff.md", phase[:30])
        self.inbox()
        moved = self.repo.with_name("moved")
        self.repo.rename(moved)
        self.assertEqual(len(self.inbox()["unavailable"]), 1)
        moved.rename(self.repo)
        self.assertEqual(set(prefs.load()["set_aside"]), {reply, plan})
        (neb.dir / "comments.json").write_text(comments)
        self.put("phases/02-backoff.md", phase)
        self.assertEqual(self.inbox()["groups"]["needs_you"], [])
        config.remove_project(self.project)
        self.inbox()
        self.assertEqual(prefs.load()["set_aside"], [])

    def test_w9_only_an_item_that_is_there_can_be_set_aside(self):
        [key] = self.keys("needs_you")
        self.nebula("moving", "On its way", {"a": "running"})
        [running] = self.keys("running")
        for wrong, status in ((None, 400), (7, 400), ("x", 400), ("other/x/approve/1", 404),
                              (f"{self.project}/no-such/approve/1", 404), (key + "0", 409), (running, 409)):
            with self.subTest(key=wrong):
                self.assertEqual(self.aside(wrong)[0], status)
        self.assertEqual(self.aside(key, "yes")[0], 400)
        self.assertEqual(prefs.load()["set_aside"], [])

    def test_w9_since_you_left(self):
        self.nebula("recent", "Recent", {"a": "passed"}, ago=6 * DAY)
        old = self.nebula("old", "Old", {"a": "passed"}, ago=8 * DAY)
        unlogged = self.nebula("unlogged", "No ledger", {"a": "passed"}, ago=2 * DAY)
        (unlogged.dir / "ledger.jsonl").unlink()
        self.assertEqual(self.names("since"), ["unlogged", "recent"])   # a first visit: 7 days
        for name, event in (("undated", {"event": "land", "outcome": "landed", "sha": studio_world.SHA, "phase": "a"}),
                            ("unlanded", studio_world.event("start", "a", DAY))):
            silent = self.nebula(name, "A ledger without the time", {"a": "passed"}, ago=2 * DAY)
            (silent.dir / "ledger.jsonl").write_text(json.dumps(event) + "\n")
        self.assertEqual(self.names("since"), ["unlogged", "recent"])
        # A comment on an old finished nebula is news, but the nebula didn't finish again.
        (old.dir / "comments.json").write_text(json.dumps(
            {"next": 2, "comments": [studio_world.comment("c1", "Why?", "So.", ago=0)]}))
        self.assertEqual(self.names("since"), ["unlogged", "recent"])
        self.assertIn("old", self.names("needs_you"))
        self.assertEqual(self.ask("POST", "/api/inbox/visited", {"at": studio_world.utc(4 * DAY)})[0], 200)
        self.assertEqual(self.names("since"), ["unlogged"])
        self.assertEqual(self.ask("POST", "/api/inbox/visited")[0], 200)
        self.assertEqual(self.names("since"), [])
        latest = prefs.load()["last_visit"]
        self.ask("POST", "/api/inbox/visited", {"at": studio_world.utc(9 * DAY)})
        self.assertEqual(prefs.load()["last_visit"], latest)   # an older visit takes nothing back
        self.assertEqual(self.ask("POST", "/api/inbox/visited", {"at": "yesterday"})[0], 400)

    def test_preferences_are_private_and_damage_counts_as_none(self):
        empty = {"last_visit": None, "set_aside": []}
        self.assertEqual(prefs.load(), empty)
        prefs.set_aside("a/b/approve/1", True)
        path = store.studio_home() / "prefs.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for damage in ("{", "[]", '{"last_visit": 5, "set_aside": "x"}', "[" * 200_000):
            path.write_text(damage)
            self.assertEqual(prefs.load(), empty)
            self.assertEqual(len(self.inbox()["groups"]["needs_you"]), 1)

    def test_items_gives_the_groups_from_snapshots_alone(self):
        self.nebula("over", "All done", {"a": "passed"}, ago=DAY)
        snapshots = [self.get(), self.get(name="over")]
        nothing = {"last_visit": None, "set_aside": []}
        now = time.time()
        self.assertEqual({g: len(i) for g, i in inbox.items(snapshots, nothing, now).items()},
                         {"needs_you": 1, "stopped": 0, "running": 0, "since": 1})
        self.assertEqual(inbox.items(snapshots, nothing, now + 8 * DAY)["since"], [])


@unittest.skipUnless(test_quasar.CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
class PageCase(WebCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.chrome = test_quasar.Chrome()
        cls.addClassCleanup(cls.chrome.close)

    def open(self, address="#/inbox", ready=READY, width=1440):
        """A signed-in page at `address`."""
        page = test_quasar.LivePage(self, "about:blank")
        page.send("Page.enable")
        page.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        page.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": "dark"}]})
        self.resize(page, width)
        page.send("Page.navigate", {"url": auth.link(self.own, self.auth.new_code())})
        page.wait_for(READY)
        self.go(page, address, ready)
        return page

    def go(self, page, address, ready=READY):
        page.eval(f"""if (location.hash !== {json.dumps(address)}) {{
            document.querySelector('.screen').classList.add('old'); location.hash = {json.dumps(address)}; }}""")
        page.wait_for(f"!document.querySelector('.old') && ({ready})")

    def reload(self, page, ready="document.querySelector('main .item') !== null"):
        page.eval("window.before = true; location.reload()")
        page.wait_for(f"window.before === undefined && ({ready})")

    def resize(self, page, width):
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": WIDTHS[width],
                                                        "deviceScaleFactor": 1, "mobile": False})

    def key(self, page, key):
        names = {"Tab": 9, "Enter": 13, "Escape": 27, "/": 191}
        event = {"key": key, "code": key, "windowsVirtualKeyCode": names[key]}
        text = {"Enter": "\r", "/": "/"}.get(key)
        page.send("Input.dispatchKeyEvent", {**event, "type": "keyDown", **({"text": text} if text else {})})
        page.send("Input.dispatchKeyEvent", {**event, "type": "keyUp"})

    def text(self, page, selector="main"):
        return page.eval(f"document.querySelector({json.dumps(selector)}).innerText")

    def titles(self, page, inside="main"):
        return page.eval(f"[...document.querySelectorAll({json.dumps(inside + ' .item')})]"
                         ".filter((n) => n.checkVisibility()).map((n) => n.querySelector('strong').textContent)")

    def press(self, page, name, inside="body"):
        """Click the visible control whose text or label starts with `name`."""
        found = page.eval(f"""(() => {{
            const control = [...document.querySelectorAll({json.dumps(inside)} + ' :is({CONTROLS})')].find((n) =>
              n.checkVisibility() && (n.getAttribute('aria-label') ?? n.textContent).trim().startsWith({json.dumps(name)}));
            control?.click();
            return Boolean(control);
          }})()""")
        self.assertTrue(found, name)

    def problems(self, page, width, inside="body"):
        """What scrolls sideways, and controls that are cut off or too low for a finger."""
        return page.eval(f"""(() => {{
          const found = [];
          if (document.documentElement.scrollWidth > innerWidth) found.push('the page scrolls sideways');
          const controls = [...document.querySelectorAll({json.dumps(inside)} + ' :is({CONTROLS})')].filter((n) =>
            n.checkVisibility() && !n.classList.contains('skip'));
          if (controls.length < 4) found.push('too few controls to judge');
          for (const n of controls) {{
            const box = n.getBoundingClientRect();
            const name = (n.getAttribute('aria-label') ?? n.innerText).slice(0, 40);
            if (box.left < 0 || box.right > innerWidth + 0.5) found.push('outside: ' + name);
            if (n.scrollWidth > n.clientWidth + 1 && n.localName !== 'input') found.push('clipped: ' + name);
            if ({width} < 720 && box.height < 43.9) found.push(`low (${{box.height}}): ` + name);
          }}
          return found;
        }})()""")

    def assert_keyboard_reaches_all(self, page):
        """Tab reaches every control, each shows its focus and has a name."""
        page.eval("document.activeElement.blur(); window.getSelection().removeAllRanges()")
        wanted = page.eval(f"""window.wanted = [...document.querySelectorAll('{CONTROLS}')]
            .filter((n) => n.checkVisibility() && !n.disabled); window.wanted.length""")
        self.assertGreater(wanted, 6)
        page.eval("window.reached = new Set(); window.unseen = []")
        for _ in range(wanted + 3):
            self.key(page, "Tab")
            page.eval("""(() => { const n = document.activeElement; if (n === document.body) return;
                window.reached.add(n); const s = getComputedStyle(n);
                if (s.outlineStyle === 'none' || parseFloat(s.outlineWidth) < 2) window.unseen.push(n.outerHTML.slice(0, 80)); })()""")
        self.assertEqual(page.eval("window.wanted.filter((n) => !window.reached.has(n)).map((n) => n.outerHTML.slice(0, 80))"), [])
        self.assertEqual(page.eval("window.unseen"), [])
        self.assertEqual(self.nameless(page), [])

    def nameless(self, page):
        page.send("Accessibility.enable")
        nodes = page.send("Accessibility.getFullAXTree")["nodes"]
        controls = [n for n in nodes if not n.get("ignored") and n.get("role", {}).get("value") in (
            "button", "link", "searchbox", "textbox", "combobox", "DisclosureTriangle", "dialog", "heading", "navigation")]
        self.assertGreater(len(controls), 5)
        return [n["role"]["value"] for n in controls if not n.get("name", {}).get("value", "").strip()]

    def colours(self, scheme):
        css = (server.WEB / "studio.css").read_text()
        dark, light = re.findall(r":root \{(.*?)\}", css, re.S)
        found = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", dark))
        both = set(found)
        lighter = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", light))
        self.assertEqual(set(lighter), both)
        self.assertNotRegex(css[css.index("* {"):], r"#[0-9a-f]{3,8}\b|rgb|hsl")   # no colour outside the tokens
        return found if scheme == "dark" else lighter

    def pairs(self, page):
        """The colours of every visible text and icon, each with the one behind it."""
        return {tuple(pair) for pair in page.eval("""(() => {
          const hex = (c) => '#' + c.match(/\\d+/g).slice(0, 3).map((n) => Number(n).toString(16).padStart(2, '0')).join('');
          const found = new Map();
          const add = (n) => {
            if (!n.checkVisibility() || n.closest('.motif, .sr-only, .skip')) return;
            let behind = n;
            while (behind && /, 0\\)$/.test(getComputedStyle(behind).backgroundColor)) behind = behind.parentElement;
            const pair = [hex(getComputedStyle(n).color), hex(getComputedStyle(behind ?? document.body).backgroundColor)];
            found.set(pair.join(), pair);
          };
          const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
          while (walk.nextNode()) if (walk.currentNode.data.trim()) add(walk.currentNode.parentElement);
          document.querySelectorAll('svg.icon, input, select, textarea').forEach(add);
          return [...found.values()];
        })()""")}

    def assert_pairs_listed(self, used):
        names = {value: [n for n, v in self.colours("dark").items() if v == value] for value in self.colours("dark").values()}
        for text, behind in used:
            with self.subTest(text=text, behind=behind):
                self.assertTrue(any((a, b) in PAIRS for a in names.get(text, ()) for b in names.get(behind, ())),
                                (names.get(text), names.get(behind)))

    @contextlib.contextmanager
    def stopped(self):
        """Studio's server is down meanwhile, then back on the same port."""
        self.server.shutdown()
        self.server.server_close()
        yield
        self.server = server.make_server(self.server.services, self.port)
        self.server.log = self.log.append
        self.server.daemon_threads = False
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join()))


class NavigationTests(PageCase):
    def test_w1_every_item_opens_its_address(self):
        self.every_stage()
        page = self.open()
        items = [i for group in self.inbox()["groups"].values() for i in group]
        self.assertEqual(sorted(self.titles(page)), sorted(i["title"] for i in items))
        for item in items:
            with self.subTest(key=item["key"]):
                self.go(page, "#/inbox")
                page.eval(f"document.querySelector('main a[href=\"{item['href']}\"]').click()")
                page.wait_for(f"document.querySelector('h1').textContent === {json.dumps(item['title'])}")
                self.assertEqual(page.eval("location.hash"), item["href"])
                if item["phase"]:
                    page.wait_for("/^Phase \\d: /m.test(document.querySelector('.pane').innerText)")

    def test_w1_the_list_holds_every_nebula_and_opens_the_right_tab(self):
        self.every_stage()
        page = self.open("#/nebulas")
        rows = page.eval("Object.fromEntries([...document.querySelectorAll('main .item')].map((n) => "
                         "[n.querySelector('a').hash.split('/')[3], [n.querySelector('a').hash.split('/')[4], "
                         "n.querySelector('.badge').textContent, n.querySelector('.item-detail').textContent]]))")
        self.assertEqual(rows, {
            DRAFT: ["plan", "Draft", "0 of 3 phases passed"], "conflict": ["run", "Needs a decision", "1 of 2 phases passed"],
            "talk": ["run", "Running", "0 of 1 phases passed"], "capped": ["run", "Needs a decision", "0 of 2 phases passed"],
            "disputed": ["run", "Needs a decision", "1 of 2 phases passed"], "moving": ["run", "Running", "1 of 3 phases passed"],
            "ready": ["plan", "Approved, not started", "0 of 1 phases passed"], "over": ["run", "Finished", "1 of 1 phases passed"],
            "blank": ["plan", "No plan yet", "No phases yet"], "broken": ["plan", "Can't be read", "No phases yet"],
            "invalid": ["plan", "Draft", "0 of 1 phases passed"]})
        self.assertEqual(self.titles(page, "main section:last-child"), ["All done"])
        self.assertIn("Not current since", self.text(page, "main a[href*='/broken/']"))

    def test_every_address_survives_a_reload(self):
        page = self.open()
        nebula = f"#/n/{self.project}/{DRAFT}"
        for address, heading in (("#/inbox", "Inbox"), ("#/nebulas", "Nebulas"), ("#/sessions", "Sessions"),
                                 ("#/sessions/b1", "No such session"), ("#/new", "New nebula"), ("#/evidence", "Evidence"),
                                 ("#/dream/some/part", "Dream"), (f"{nebula}/plan", DRAFT_TITLE),
                                 (f"{nebula}/changes", DRAFT_TITLE), (f"{nebula}/comments", DRAFT_TITLE),
                                 (f"{nebula}/comments/c1", DRAFT_TITLE), (f"{nebula}/run", DRAFT_TITLE),
                                 (f"{nebula}/evidence/backoff", DRAFT_TITLE), (f"{nebula}/evidence/backoff/2", DRAFT_TITLE),
                                 ("#/nonsense", "Nothing here"), (f"{nebula}/other", "Nothing here"), ("#/n/%ff/x/plan", "Nothing here")):
            with self.subTest(address=address):
                self.go(page, address, "true")
                self.reload(page, f"document.querySelector('main h1')?.innerText === {json.dumps(heading)}")
                self.assertEqual(page.eval("location.hash"), address)
                if "/evidence/" in address:
                    page.wait_for("document.querySelector('.pane').innerText.includes('Phase 2: Limit the attempts')")
        self.go(page, f"#/n/{self.project}/gone/plan", "document.querySelector('.facts p') !== null")
        self.assertIn("can't be shown", self.text(page))

    def test_w5_filter_search_and_back_keep_the_place(self):
        other = self.repo.parent / "billing"
        shutil.copytree(self.repo, other, symlinks=True)
        config.add_project(other)
        studio_world.nebula(other, "invoices", "Send invoices", {"a": "running"})
        for n in range(30):
            self.nebula(f"job-{n}", f"Job number {n}", {"a": "running"}, ago=600 + n)
        page = self.open("#/nebulas")
        self.press(page, "billing", ".projects")
        self.assertEqual(self.titles(page), ["Send invoices"])
        self.press(page, "repo", ".projects")
        self.assertEqual(len(self.titles(page)), 31)
        page.eval("document.querySelector('#search').focus()")
        page.send("Input.insertText", {"text": "NUMBER"})
        self.assertEqual(len(self.titles(page)), 30)
        page.eval("window.scrollTo(0, 900)")
        page.eval("document.querySelector('main a[href*=\"/job-9/\"]').click()")
        page.wait_for("document.querySelector('h1').textContent === 'Job number 9'")
        self.assertEqual(page.eval("window.scrollY"), 0)
        page.eval("history.back()")
        page.wait_for("location.hash === '#/nebulas' && window.scrollY === 900")
        self.assertEqual((len(self.titles(page)), page.eval("document.querySelector('#search').value")), (30, "NUMBER"))
        self.reload(page)
        page.wait_for("window.scrollY === 900")
        self.assertEqual(len(self.titles(page)), 30)
        self.go(page, "#/inbox")
        self.assertEqual(len(self.titles(page)), 30)   # the inbox is narrowed the same way
        self.press(page, "Show everything")
        self.assertEqual(len(self.titles(page)), 32)
        page.eval("document.querySelector('#search').focus()")
        page.send("Input.insertText", {"text": "zebra"})
        self.assertIn("Nothing matches", self.text(page))

    def test_w5_a_missing_repository_is_named(self):
        other = self.repo.parent / "billing"
        shutil.copytree(self.repo, other, symlinks=True)
        config.add_project(other)
        shutil.rmtree(other)
        page = self.open()
        for address in ("#/inbox", "#/nebulas"):
            self.go(page, address)
            page.wait_for("document.querySelector('.unread li') !== null")
            self.assertIn("billing can't be read", self.text(page, ".unread"))
            self.assertNotIn(str(other), self.text(page))
            self.assertEqual(self.titles(page), [DRAFT_TITLE])

    def test_w4_nothing_to_show_says_what_to_do(self):
        shutil.rmtree(self.neb.dir)
        page = self.open()
        self.assertIn("Nothing needs you", self.text(page))
        self.assertIn("/quasar:nebula", self.text(page))
        self.go(page, "#/nebulas", "document.querySelector('main .notice')?.innerText.includes('No nebulas yet')")
        config.remove_project(self.project)
        for address in ("#/nebulas", "#/inbox"):
            self.go(page, address, "document.querySelector('main .notice')?.innerText.includes('no projects yet')")
            self.assertIn("quasar.py studio add", self.text(page))


class LiveTests(PageCase):
    def test_w2_a_resolved_decision_goes_away_by_itself(self):
        self.nebula("conflict", "Resolve a conflict", {"a": "spec-defect"})
        self.nebula("moving", "On its way", {"a": "running"})
        page = self.open()
        self.assertEqual(self.titles(page, ".needs_you"), ["Resolve a conflict", DRAFT_TITLE])
        page.eval("window.kept = document.querySelector('.running a[href*=\"/moving/\"]')")
        self.nebula("conflict", "Resolve a conflict", {"a": "running"})
        page.wait_for("document.querySelectorAll('.needs_you .item').length === 1", limit=5)
        self.assertEqual(sorted(self.titles(page, ".running")), ["On its way", "Resolve a conflict"])
        self.assertTrue(page.eval("window.kept.isConnected"))
        before = self.titles(page)
        with self.stopped():
            page.wait_for("!document.querySelector('.trouble').hidden")
        page.wait_for("document.querySelector('.trouble').hidden", limit=30)
        self.assertEqual(self.titles(page), before)
        self.assertTrue(page.eval("window.kept.isConnected"))

    def test_w3_the_last_content_stays_while_the_server_is_down(self):
        page = self.open()
        self.assertIn("Server online", self.text(page, ".side .server"))
        with self.stopped():
            page.wait_for("!document.querySelector('.trouble').hidden")
            said = self.text(page, ".trouble")
            self.assertRegex(said, r"Not current\. Studio isn't answering\. This is what it said at .*\d\d.\d\d")
            self.assertEqual(self.titles(page), [DRAFT_TITLE])
            self.assertIn("Not answering", self.text(page, ".side .server"))
            self.go(page, "#/nebulas", "true")   # moving about still works
            self.go(page, "#/inbox")
            self.assertEqual(self.titles(page), [DRAFT_TITLE])
        page.wait_for("document.querySelector('.trouble').hidden", limit=30)
        self.assertIn("Server online", self.text(page, ".side .server"))

    def test_w3_a_stale_snapshot_shows_its_reason(self):
        page = self.open()
        self.put("phases/02-backoff.md", "---\nid: backoff\n")
        page.wait_for("document.querySelector('main .stale') !== null")
        self.assertRegex(self.text(page, "main .stale"), "Not current since .+: .+")
        self.assertEqual(self.titles(page), [DRAFT_TITLE])

    def test_w3_signed_out_is_its_own_state(self):
        page = self.open()
        self.auth.sign_out_all()
        page.wait_for("document.querySelector('.signed-out') !== null")
        self.assertIn("quasar.py studio link", self.text(page, "body"))
        self.assertNotIn(DRAFT_TITLE, page.eval("document.documentElement.innerHTML"))
        self.assertEqual(page.eval("document.activeElement.localName"), "h1")
        asked = len(self.log)
        time.sleep(4.5)
        self.assertEqual(len(self.log), asked)
        # A new link opened in the same tab signs in again.
        link = auth.link(self.own, self.auth.new_code())
        page.eval(f"location.hash = {json.dumps(link.partition('#')[2])}")
        page.wait_for("document.querySelector('main .item') !== null")
        self.assertEqual(page.eval("location.hash"), "#/inbox")
        self.press(page, "Sign out", ".side")
        page.wait_for("document.querySelector('.signed-out') !== null")
        self.assertIn("You are signed out", self.text(page, "body"))

    def test_w3_a_link_is_handled_before_routing(self):
        page = self.open()
        code = self.auth.new_code()
        self.follow(page, code)
        with self.assertRaises(Exception):
            self.auth.sign_in(code)   # it was used
        # A link that no longer works matters only to a browser that isn't signed in.
        self.follow(page, code)
        self.assertNotIn(code, page.eval("JSON.stringify(history.state) + location.href"))

    def follow(self, page, code):
        """Open a sign-in link in a page that shows the inbox, which stays there until Studio has answered."""
        page.eval(f"document.querySelector('.screen').classList.add('old'); location.hash = 'login={code}'")
        page.wait_for("!document.querySelector('.old') && location.hash === '#/inbox' && document.querySelector('main .item') !== null")

    def test_w3_the_poller_drops_old_answers_and_slows_down(self):
        page = self.open()
        got = page.eval("""(async () => {
          const { Poller } = await import('/poller.js');
          const waiting = [];
          const real = window.fetch;
          window.fetch = (path) => path === '/test' ? new Promise((done, fail) => waiting.push({ done, fail })) : real(path);
          const answer = (n, data) => waiting[n].done(new Response(JSON.stringify(data), { status: 200 }));
          const pause = () => new Promise((done) => setTimeout(done, 30));
          const shown = [], delays = [];
          const poller = new Poller({ onStatus() {}, onSignedOut() {} });
          poller.watch('/test', { show: (data) => shown.push(data.name) });
          poller.start(); poller.now(); await pause();
          answer(1, { name: 'second' }); await pause();
          answer(0, { name: 'first' }); await pause();
          poller.now(); poller.refresh(); await pause();
          answer(2, { name: 'before the change' }); await pause();
          answer(3, { name: 'after it', boot: 'b', seq: 7 }); await pause();
          poller.now(); await pause();
          answer(4, { name: 'an earlier number', boot: 'b', seq: 6 }); await pause();
          poller.now(); await pause();
          answer(5, { name: 'another boot', boot: 'c', seq: 1 }); await pause();
          const later = window.setTimeout, due = {};   // by timer, because the page's own poller sets some too
          window.setTimeout = (what, ms) => { const timer = later(what, ms); due[timer] = ms; return timer; };
          const planned = () => delays.push(due[poller.timer]);
          for (let n = 6; n < 11; n++) { poller.now(); await pause(); waiting[n].fail(new TypeError()); await pause(); planned(); }
          poller.now(); await pause(); answer(11, { name: 'back' }); await pause(); planned();
          window.setTimeout = later; window.fetch = real; poller.stop();
          return { shown, delays };
        })()""")
        self.assertEqual(got["shown"], ["second", "after it", "another boot", "back"])
        self.assertEqual(got["delays"], [4000, 8000, 15000, 15000, 15000, 2000])

    def test_w9_a_visit_is_stored_when_the_page_goes_away(self):
        self.nebula("over", "All done", {"a": "passed"})
        page = self.open()
        self.assertEqual(self.titles(page, ".since"), ["All done"])
        page.eval("window.dispatchEvent(new Event('pagehide'))")
        time.sleep(0.5)
        self.assertIsNone(prefs.load()["last_visit"])   # not shown for long enough
        time.sleep(7.5)   # the next poll, and then 5 seconds
        self.assertEqual(self.titles(page, ".since"), ["All done"])   # it stays while it is read
        self.assertIsNone(prefs.load()["last_visit"])
        page.send("Page.close")
        deadline = time.monotonic() + 10
        while prefs.load()["last_visit"] is None and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNotNone(prefs.load()["last_visit"])
        self.assertEqual(self.names("since"), [])

    def test_w9_set_aside_and_restore(self):
        self.nebula("conflict", "Resolve a conflict", {"a": "spec-defect"})
        page = self.open()
        self.press(page, f"Set aside: {DRAFT_TITLE}", ".needs_you")
        page.wait_for("document.querySelectorAll('.needs_you .item').length === 1")
        self.assertEqual(self.text(page, ".aside summary").strip(), "Set aside (1)")
        self.assertEqual(self.text(page, ".side .count").split()[0], "1")
        self.reload(page)
        self.assertEqual(self.titles(page), ["Resolve a conflict"])
        page.eval("document.querySelector('.aside summary').click()")
        self.assertEqual(self.titles(page, ".aside"), [DRAFT_TITLE])
        self.press(page, "Restore", ".aside")
        page.wait_for("document.querySelectorAll('.needs_you .item').length === 2")
        self.press(page, f"Set aside: {DRAFT_TITLE}", ".needs_you")
        page.wait_for("document.querySelectorAll('.needs_you .item').length === 1")
        self.write(2)
        page.wait_for("document.querySelectorAll('.needs_you .item').length === 2")
        self.assertTrue(page.eval("document.querySelector('.aside').hidden"))

    def test_w9_text_from_files_is_never_html(self):
        evil = '<img src=x onerror="window.hacked = 1"><script>window.hacked = 1</script>'
        self.nebula("evil", evil, {"a": "spec-defect", "b": "running"}, titles={"a": evil}, notes={"a": evil},
                    comments=[studio_world.comment("c1", "Why?", evil), studio_world.comment(evil, "Why?", "So.")])
        page = self.open()
        self.assertEqual(self.titles(page, ".needs_you").count(evil), 3)
        self.assertIn(evil, self.text(page, ".needs_you a[href$='evidence/a'] .item-detail"))
        for address in ("#/nebulas", f"#/n/{self.project}/evil/evidence/a", f"#/n/{self.project}/evil/evidence/{evil}".replace(" ", "%20")):
            page.eval(f"location.hash = {json.dumps(address)}")
            page.wait_for(f"document.querySelector('main').innerText.includes({json.dumps(evil)})")
        self.assertEqual(page.eval("[document.querySelectorAll('main img, main script').length, window.hacked ?? null]"), [0, None])


class LookTests(PageCase):
    ADDRESSES = ("#/inbox", "#/nebulas", "#/sessions", "#/new", "#/evidence", "#/dream", "#/nonsense")

    def test_w6_nothing_is_cut_off_at_any_width(self):
        long = ("A nebula with a very long title that says everything about what it does "
                "and Donaudampfschifffahrtsgesellschaftskapitaen " * 2)[:119] + "."
        self.assertEqual(len(long), 120)
        stages = [{"a": "pending"}, {"a": "passed", "b": "spec-defect"}, {"a": "running"}, {"a": "passed"}]
        for n in range(39):
            self.nebula(f"long-{n}", long, stages[n % 4], titles={"b": long}, notes={"b": "x" * 200}, ago=600 + n)
        other = self.repo.parent / "other"
        shutil.copytree(self.repo, other, symlinks=True)
        config.add_project(other, "A label as long as they get " * 3)
        page = self.open()
        for width in WIDTHS:
            self.resize(page, width)
            for address in ("#/inbox", "#/nebulas", f"#/n/{self.project}/long-1/evidence/b", "#/new"):
                with self.subTest(width=width, address=address):
                    self.go(page, address)
                    if "/n/" in address:
                        page.wait_for(f"document.querySelector('h1').textContent === {json.dumps(long)}")
                    self.assertEqual(self.problems(page, width), [])
            if width == 1440:
                self.go(page, "#/nebulas")
                self.assertEqual(len(self.titles(page)), 40)
            else:
                self.press(page, "More", ".tabs")
                self.assertEqual(self.problems(page, width, "dialog"), [])
                page.eval("document.querySelector('dialog').close()")
                self.press(page, "Search", ".top")
                self.assertEqual(self.problems(page, width), [])
                self.press(page, "Search", ".top")

    def test_w6_a_scroll_bar_that_takes_up_space_cuts_nothing_off(self):
        # Macs lay theirs over the page, so without this only other systems would show it.
        page = self.open(width=390)
        page.eval("""(() => {
            const bar = new CSSStyleSheet();
            bar.replaceSync('::-webkit-scrollbar { width: 15px } html { overflow-y: scroll }');
            document.adoptedStyleSheets = [bar];
          })()""")
        self.resize(page, 320)   # after the style, because a scroll bar already there may keep its look
        page.wait_for("document.documentElement.clientWidth === 305")
        for address in ("#/inbox", "#/nebulas", "#/new", "#/dream"):
            with self.subTest(address=address):
                self.go(page, address)
                self.assertEqual(self.problems(page, 320), [])

    def test_w6_what_an_empty_studio_says_fits_a_phone(self):
        shutil.rmtree(self.neb.dir)
        page = self.open(width=320)
        for address in ("#/inbox", "#/nebulas", "#/nonsense"):
            self.go(page, address)
            page.wait_for("document.querySelector('main .notice a') !== null")
            self.assertEqual(self.problems(page, 320), [])

    def test_w7_the_keyboard_reaches_and_shows_every_control(self):
        self.nebula("conflict", "Resolve a conflict", {"a": "spec-defect"})
        page = self.open()
        self.aside(self.keys("needs_you")[0])
        page.wait_for("!document.querySelector('.aside').hidden")
        for width, address in ((1440, "#/inbox"), (1440, "#/nebulas"), (1440, "#/new"), (390, "#/inbox"), (390, "#/nebulas")):
            with self.subTest(width=width, address=address):
                self.resize(page, width)
                self.go(page, address)
                self.assert_keyboard_reaches_all(page)

    def test_w7_focus_goes_to_the_heading_of_the_new_screen(self):
        page = self.open()
        focused = "document.activeElement.localName + ':' + document.activeElement.innerText"
        page.eval("document.querySelector('.side nav a[href=\"#/nebulas\"]').focus()")
        self.key(page, "Enter")
        page.wait_for(f"({focused}) === 'h1:Nebulas' && document.querySelector('main .item') !== null")
        page.eval("document.querySelector('main .item a').focus()")
        self.key(page, "Enter")
        page.wait_for(f"({focused}) === 'h1:{DRAFT_TITLE}'")
        page.eval("history.back()")
        page.wait_for(f"({focused}) === 'h1:Nebulas'")
        self.key(page, "/")
        self.assertEqual(page.eval("[document.activeElement.id, document.activeElement.value]"), ["search", ""])
        self.key(page, "/")   # in a field it is a character
        self.assertEqual(page.eval("document.activeElement.value"), "/")

    def test_w7_the_phones_menu_works_from_the_keyboard(self):
        page = self.open(width=390)
        page.eval("document.querySelector('.tabs button').focus()")
        self.key(page, "Enter")
        page.wait_for("document.querySelector('dialog').open")
        self.assertEqual(self.nameless(page), [])
        for words in ("Evidence", "Dream", "All projects", "Sign out"):
            self.assertIn(words, self.text(page, "dialog"))
        self.key(page, "Escape")
        page.wait_for("!document.querySelector('dialog').open")
        self.key(page, "Enter")
        page.wait_for("document.querySelector('dialog').open")
        self.press(page, "Dream", "dialog")
        page.wait_for("document.activeElement.innerText === 'Dream' && !document.querySelector('dialog').open")

    def test_w7_polling_keeps_the_focus(self):
        self.nebula("conflict", "Resolve a conflict", {"a": "spec-defect"}, ago=300)
        page = self.open()
        page.eval("document.querySelector('.needs_you .item:last-child button').focus()")
        self.nebula("conflict", "Resolve a conflict", {"a": "running"})
        page.wait_for("document.querySelectorAll('.needs_you .item').length === 1")
        self.assertIn(DRAFT_TITLE, page.eval("document.activeElement.innerText"))
        # The element with the focus goes away with its item: the focus goes to what is left.
        self.key(page, "Enter")
        page.wait_for("document.querySelector('.needs_you').hidden")
        page.wait_for("document.activeElement.localName === 'h1'")

    def test_w8_every_pair_is_readable_in_both_schemes(self):
        def light(colour):
            parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            red, green, blue = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
            return 0.2126 * red + 0.7152 * green + 0.0722 * blue
        for scheme in ("dark", "light"):
            colours = self.colours(scheme)
            for text, behind in PAIRS:
                dim, bright = sorted((light(colours[text]), light(colours[behind])))
                with self.subTest(scheme=scheme, text=text, behind=behind):
                    self.assertGreaterEqual((bright + 0.05) / (dim + 0.05), 4.5)

    def test_w8_the_list_of_pairs_is_whole(self):
        self.every_stage()
        page = self.open()
        self.aside(self.keys("needs_you")[0])
        self.nebula("gone", "Gone", {"a": "running"})
        other = self.repo.parent / "billing"
        shutil.copytree(self.repo, other, symlinks=True)
        config.add_project(other)
        shutil.rmtree(other)
        page.wait_for("document.querySelector('.unread li') !== null && !document.querySelector('.aside').hidden")
        used = set()
        for width in (1440, 390):
            self.resize(page, width)
            for address in self.ADDRESSES + (f"#/n/{self.project}/broken/evidence/a",):
                self.go(page, address)
                page.eval("document.querySelector('.aside summary')?.click()")
                used |= self.pairs(page)
        self.press(page, "More", ".tabs")
        used |= self.pairs(page)
        page.eval("document.querySelector('dialog').close()")
        with self.stopped():
            page.wait_for("!document.querySelector('.trouble').hidden")
            used |= self.pairs(page)
        self.auth.sign_out_all()
        page.wait_for("document.querySelector('.signed-out') !== null", limit=30)
        used |= self.pairs(page)
        self.assert_pairs_listed(used)
        self.assertGreater(len(used), 12)

    def test_w8_a_status_is_never_colour_alone(self):
        self.every_stage()
        page = self.open()
        self.assertEqual(page.eval("""[...document.querySelectorAll('main .item')].filter((n) =>
            !n.querySelector('.icon') || !n.querySelector('.item-detail').textContent.trim()).length"""), 0)
        self.go(page, "#/nebulas")
        self.assertEqual(page.eval("""[...document.querySelectorAll('.badge')].filter((n) =>
            !n.querySelector('.icon') || !n.textContent.trim()).length"""), 0)
        self.assertEqual(page.eval("[...document.querySelectorAll('.motif')].every((n) => n.getAttribute('aria-hidden') === 'true')"), True)

    def test_w8_reduced_motion_stops_every_animation(self):
        self.nebula("moving", "On its way", {"a": "running"})
        page = self.open()
        # Said outright, because the machine's own setting counts otherwise, and CI's Macs reduce motion.
        page.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]})
        page.wait_for("document.getAnimations().length > 0")
        page.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        page.wait_for("document.getAnimations().length === 0")

    def test_w10_the_parts_of_the_design_are_there(self):
        page = self.open()
        shown = "[...document.querySelectorAll({!r})].filter((n) => n.checkVisibility()).map((n) => n.innerText.trim().split('\\n')[0])"
        self.assertEqual(page.eval(shown.format(".side nav a")), ["Inbox", "Nebulas", "Sessions", "Evidence", "Dream"])
        self.assertEqual(page.eval(shown.format(".tabs > *")), [])
        self.assertEqual(self.text(page, ".crumbs").split("\n"), ["All projects", "/", "Inbox"])
        self.assertEqual(page.eval("getComputedStyle(document.body).backgroundColor"), "rgb(22, 22, 39)")
        self.resize(page, 390)
        self.assertEqual([t for t in page.eval(shown.format(".tabs > *")) if not t.isdigit()][-3:], ["Runs", "Sessions", "More"])
        self.assertEqual(page.eval(shown.format(".side nav a")), [])
        self.assertIn("Server online", self.text(page, ".phone-brand"))
        self.assertGreater(page.eval("document.querySelectorAll('.screen-head .motif .dots').length"), 3)


if __name__ == "__main__":
    unittest.main()
