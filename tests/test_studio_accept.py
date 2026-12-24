"""Tests for the acceptance run of Studio, for the commands docs/studio.md shows, and for how every
screen can be used at every window size.

Run: python3 tests/run.py test_studio_accept"""

import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_rex  # noqa: E402
import studio_fixture  # noqa: E402
import studio_measure  # noqa: E402
import studio_shots  # noqa: E402
import test_quasar  # noqa: E402
from quasar_core import cli  # noqa: E402
from quasar_core.studio import auth  # noqa: E402
from studio_accept_tools import Terminal, World  # noqa: E402

GUIDE = ROOT / "docs" / "studio.md"
# F1: the status of each line about a part, in order, when tests/fake_rex.py stands in for Rex.
EXPECTED = {
    "A1": ["simulated", "simulated"], "A2": ["simulated", "pass"], "A3": ["simulated", "pass"], "A4": ["simulated", "pass"],
    "A5": ["pass", "simulated"], "A6": ["simulated"], "A7": ["simulated", "simulated", "blocked"], "A8": ["pass"],
    "A9": ["pass", "pass", "pass"], "A10": ["simulated"], "F2": ["simulated"], "F3": ["pass"], "F5": ["pass"],
}


class AcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.asked = Path(tmp) / "asked"
            program = Path(tmp) / "rex"   # what the run would find if it looked for the real one
            program.write_text(f"#!/bin/sh\necho \"$@\" >> {shlex.quote(str(cls.asked))}\nexit 4\n")
            program.chmod(0o755)
            done = subprocess.run([sys.executable, str(ROOT / "tests" / "studio_accept.py"), "--fake-rex"], capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=600, env={**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"})
            cls.real_calls = cls.asked.read_text() if cls.asked.exists() else ""
        cls.code, cls.out = done.returncode, done.stdout + done.stderr
        cls.lines = re.findall(r"^([AF][0-9]+) (pass|fail|blocked|simulated) (.+)$", cls.out, re.M)

    def test_f1_every_scenario_has_its_lines_and_no_stand_in_passes(self):
        found = {}
        for name, status, _ in self.lines:
            found.setdefault(name, []).append(status)
        self.assertIn(found.pop("F6", None), (["pass"], ["blocked"]), self.out)   # blocked: without any network
        self.assertEqual(found, EXPECTED, self.out)
        self.assertEqual(self.code, 0)

    def test_f1_what_names_a_stand_in_is_simulated(self):
        named = {(name, status) for name, status, words in self.lines if re.search("fake|script", words)}
        # F3 is about quasar's commands, which are real; it says that the commits and reviews they get are scripted.
        self.assertIn(("F3", "pass"), named)
        self.assertEqual({status for name, status in named if name != "F3"}, {"simulated"}, self.out)
        self.assertEqual(self.real_calls, "")

    def test_nothing_private_is_printed(self):
        for private in (str(Path.home()), tempfile.gettempdir(), str(ROOT)):
            self.assertNotIn(private, self.out)
        self.assertNotRegex(self.out, r"[0-9a-f]{8}-[0-9a-f]{4}-|login=")

    def test_the_head_says_what_was_tested(self):
        for start in ("commit: ", "quasar ", "Rex: ", "OS: ", "windows: 1440x900, 390x844, 320x700"):
            self.assertRegex(self.out, f"(?m)^{re.escape(start)}")


class TerminalTests(unittest.TestCase):
    """The acceptance run leaves no session of its own in the real Rex, and closes no other."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name).resolve()
        self.fake = fake_rex.install(work / "bin")
        self.world = World(work / "world", work / "bin")
        self.folder = self.world.folder / "orchestrator"
        self.folder.mkdir()
        self.terminal = Terminal(self.world, self.folder, real=True)
        asked, self.closed = self.terminal.rex, []

        def rex(*argv):   # the fake refuses to end a session, as Studio must never ask for it
            if argv[:3] != ("api", "call", "session.destroy"):
                return asked(*argv)
            self.closed.append(json.loads(argv[3])["session_id"])
            with self.fake.changing() as state:
                sessions = state["servers"][""]["sessions"]
                sessions[:] = [s for s in sessions if s["session_id"] != self.closed[-1]]
            return {}
        self.terminal.rex = rex

    def unanswered(self):
        self.fake.fault("session.create", after=True, exit=1, stderr="Error: the connection was lost")
        with self.assertRaises(AssertionError):
            self.terminal.create()
        self.assertIsNone(self.terminal.session_id)
        return self.fake.server()["sessions"]

    def test_a_session_whose_creation_was_never_answered_is_found_and_closed(self):
        self.fake.add_session("the person's own", [str(self.folder)])
        own, made = self.unanswered()
        self.assertIsNone(self.terminal.close())
        self.assertEqual((self.closed, [s["session_id"] for s in self.fake.server()["sessions"]]), ([made["session_id"]], [own["session_id"]]))

    def test_nothing_is_closed_on_its_label_alone(self):
        self.fake.server(new_cwds=str(self.world.folder))
        self.unanswered()
        self.assertIn(self.terminal.label, self.terminal.close())
        self.fake.server(new_cwds=str(self.folder), sessions=[], keys={})
        self.fake.add_session(self.terminal.label, [str(self.world.folder)])
        self.unanswered()   # two have the label now, one of them in the folder
        self.assertIn(self.terminal.label, self.terminal.close())
        self.assertEqual(self.closed, [])

    def test_a_session_whose_process_was_never_read_is_closed(self):
        (self.folder / "job.log").touch()
        self.fake.fault("process", exit=1)
        with self.assertRaises(AssertionError):
            self.terminal.create()
        self.assertIsNone(self.terminal.pid)
        self.assertIsNone(self.terminal.close())
        self.assertEqual(self.closed, [self.terminal.session_id])

    def test_a_session_that_does_not_end_is_named(self):
        (self.folder / "job.log").touch()
        self.fake.fault("process", exit=1)
        with self.assertRaises(AssertionError):
            self.terminal.create()
        self.fake.server(running=False)
        self.assertIn(self.terminal.label, self.terminal.close())

    def test_nothing_is_named_when_nothing_was_asked(self):
        self.assertIsNone(self.terminal.close())


class GuideTests(unittest.TestCase):
    """The commands docs/studio.md shows, run in the order it shows them."""

    def commands(self):
        blocks = re.findall(r"^```(\w*)\n(.*?)^```$", GUIDE.read_text(), re.M | re.S)
        self.assertEqual({kind for kind, _ in blocks}, {"sh", "text"})
        for kind, block in blocks:
            for line in block.splitlines():
                if kind == "text":
                    self.assertIn("not run here", line)
                    self.assertNotIn("quasar.py", line)
                elif line:
                    self.assertTrue(line.startswith("quasar.py "), line)
                    yield shlex.split(line, comments=True)[1:]

    def test_f7_every_command_works_as_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            fake_rex.install(work / "bin")
            world = World(work / "world", work / "bin")
            repo = world.repository("orchestrator")
            studio_fixture.write_revision(Path(world.quasar("dir", "retry-policy", cwd=repo).strip()), 2)
            filled = {"<project>": "orchestrator", "<name>": "retry-policy", "<origin>": "https://studio.example.net"}
            ran = []
            try:
                for shown in self.commands():
                    argv = [filled.get(word, word) for word in shown]
                    with self.subTest(command=" ".join(shown)):
                        self.assertNotRegex(" ".join(argv), "[<>]")
                        if argv[0] == "view" and "--wait" in argv:
                            cli.build_parser().parse_args(argv)
                            continue
                        self.assertTrue(argv[0] != "view" or "--no-open" in argv)   # the test opens no browser
                        if argv[:2] == ["studio", "start"]:
                            argv += ["--no-open", "--port", "0"]
                        ran.append(argv)
                        out = world.quasar(*argv, cwd=repo, code=int(argv == ["studio", "uninstall"]))
                        self.assertTrue(out.strip())
            finally:
                with contextlib.suppress(AssertionError):   # it isn't open when its own command failed
                    world.quasar("view", "retry-policy", "--stop", cwd=repo)
                world.stop()
            self.assertEqual({argv[1] for argv in ran if argv[0] == "studio"},
                             {"start", "add", "projects", "status", "origin", "link", "sign-out", "stop", "remove", "uninstall"})
            self.assertFalse((world.home / "studio").exists())

    def test_f8_the_readme_leads_to_the_guide(self):
        self.assertIn("(docs/studio.md)", (ROOT / "README.md").read_text())


@unittest.skipUnless(test_quasar.CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
class ScreenTests(unittest.TestCase):
    """F4: every screen of `studio_shots.py all`, at the sizes of a desktop, a companion window, a
    phone and a small phone."""

    @classmethod
    def setUpClass(cls):
        world = studio_shots.studio()
        cls.origin, cls.signing, cls.made = world.__enter__()
        cls.addClassCleanup(world.__exit__, None, None, None)
        cls.chrome = test_quasar.Chrome()
        cls.addClassCleanup(cls.chrome.close)

    def measure(self, width, height):
        page = test_quasar.LivePage(self, "about:blank")
        page.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        studio_measure.still(page)
        page.send("Page.navigate", {"url": auth.link(self.origin, self.signing.new_code())})
        page.wait_for("document.querySelector('main h1') !== null")
        for name in studio_shots.SCREENS:
            with self.subTest(screen=name):
                studio_shots.show(page, name, self.made, width, height)
                found, controls = studio_measure.problems(page)
                self.assertEqual(found, [])
                self.assertGreater(controls, 5)

    def test_f4_desktop(self):
        self.measure(1440, 900)

    def test_f4_companion_window(self):
        self.measure(700, 900)

    def test_f4_phone(self):
        self.measure(390, 844)

    def test_f4_small_phone(self):
        self.measure(320, 700)


if __name__ == "__main__":
    unittest.main()
