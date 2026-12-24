"""Tests that a git which hangs in one project holds up neither Studio nor another project.

Run: python3 tests/run.py test_studio_git_limits"""

import ast
import concurrent.futures
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_git  # noqa: E402
import studio_accept  # noqa: E402
import studio_accept_tools  # noqa: E402
import studio_fixture  # noqa: E402
import test_quasar  # noqa: E402
import test_studio_server  # noqa: E402
import test_studio_state  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import studio  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import inbox  # noqa: E402
from quasar_core.studio import revisions  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import service  # noqa: E402, F401  registers every route
from quasar_core.studio import store  # noqa: E402
from quasar_core.studio import watching  # noqa: E402

NAME = test_studio_state.NAME
STUDIO = ROOT / "scripts" / "quasar_core" / "studio"


class StuckGitCase(test_studio_server.ServerCase):
    """Two projects with the same nebula, and a git that hangs for the first."""

    def setUp(self):
        super().setUp()
        self.stuck = self.repo.resolve()
        self.healthy = self.stuck.parent / "billing"
        shutil.copytree(self.stuck, self.healthy, symlinks=True)
        other = nebula_store.Nebula(NAME, self.healthy)
        other.dir.mkdir(parents=True)
        self.nebulas = {self.project: self.neb, config.add_project(self.healthy)["id"]: other}
        for neb in self.nebulas.values():
            self.revise(neb, 1)
        self.git = fake_git.install(self.stuck.parent / "fake-git", hangs=self.stuck)
        self.use_git()

    def use_git(self):
        first = self.git.first_on_path()
        first.__enter__()
        self.addCleanup(first.__exit__, None, None, None)

    def revise(self, neb, revision):
        studio_fixture.write_revision(neb.dir, revision)
        self.age(neb.dir)
        return neb.fingerprint()

    def limit(self, seconds):
        shorter = mock.patch.object(studio, "GIT_SECONDS", seconds)
        shorter.start()
        self.addCleanup(shorter.stop)

    def ask_git(self, repo):
        return gitops.git("rev-parse", "HEAD", cwd=repo)


class ReadingTests(StuckGitCase):
    def test_g1_every_reading_serves_both_projects_without_git(self):
        kept, began = self.server.services.revisions, time.monotonic()
        with gitops.deadline(began + 10):   # only so that a reading that does ask git fails instead of hanging
            for revision in studio_fixture.REVISIONS:
                wanted = {project: self.revise(neb, revision) for project, neb in self.nebulas.items()}
                kept.look()
                for project, fingerprint in wanted.items():
                    index = store.read_json("index.json", None, store.studio_home() / "revisions" / project / NAME)
                    self.assertEqual((index["order"][-1], len(index["order"])), (fingerprint, revision))
            for project, fingerprint in wanted.items():
                got = self.snapshots.get(project, NAME)
                self.assertEqual((got["revision"], got["stale"], got["errors"], got["degraded"]), (fingerprint, None, [], []))
                self.assertEqual(list(got["run"]), list(test_studio_state.PHASES))
                self.assertEqual([(r["nebula"], r["stage"]) for r in self.snapshots.list_nebulas(project)], [(NAME, "draft")])
            snapshots, unavailable = inbox.read_all(self.server.services)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(({s["project"]: s["revision"] for s in snapshots}, unavailable), (wanted, []))
        self.assertEqual(self.git.calls(), 0)

    def test_g1_control_the_fake_git_hangs_for_the_first_project_only(self):
        with gitops.deadline(time.monotonic() + 1), self.assertRaises(subprocess.TimeoutExpired):
            self.ask_git(self.stuck)
        with gitops.deadline(time.monotonic() + 20):
            self.assertRegex(self.ask_git(self.healthy), "^[0-9a-f]{40}$")
        self.assertEqual((self.git.calls(self.stuck), self.git.calls(self.healthy)), (1, 1))

    def test_a_damaged_repository_still_has_its_nebulas(self):
        (self.healthy / ".git" / "HEAD").write_text("damaged\n")
        project = list(self.nebulas)[1]
        self.assertEqual(self.snapshots.get(project, NAME)["revision"], self.nebulas[project].fingerprint())

    def test_the_repository_given_is_the_one_git_would_name(self):
        for neb in self.nebulas.values():
            given = nebula_store.Nebula(NAME, "/nowhere", repo=str(neb.repo.resolve()))
            self.assertIsInstance(given.repo, Path)
            self.assertEqual((given.repo, given.dir), (neb.repo.resolve(), neb.dir))
        self.assertEqual(self.git.calls(), 0)


class ActingTests(StuckGitCase):
    def post(self, path, body):
        status, _, data = self.ask("POST", path, body)
        self.assertEqual(status, 200, data)
        return json.loads(data)

    def test_g2_every_reading_and_act_works_in_both_projects_without_git(self):
        self.limit(5)   # only so that an act that does ask git fails sooner
        for project, neb in self.nebulas.items():
            with self.subTest(project=project):
                api, first = f"/api/nebulas/{project}/{NAME}", neb.fingerprint()
                self.assertEqual(self.get_json(f"{api}/plan")["revision"], first)
                comment = {"request_id": "q-1", "body": "Why three?", "section": "Constraints", "section_id": "constraints", "revision": first}
                made = self.post(f"{api}/comments", comment)
                self.assertEqual([(c["id"], c["revision"]) for c in view.load_comments(neb)], [(made["id"], first)])
                for path, body in ((f"{made['id']}/reply", {"request_id": "q-2", "body": "Also the first?"}),
                                   (f"{made['id']}/resolve", {"resolved": True})):
                    self.assertEqual(self.post(f"{api}/comments/{path}", body)["id"], made["id"])
                self.assertEqual(self.post(f"{api}/reviewed", {"revision": first}), {"reviewed": first})
                second = self.revise(neb, 2)
                self.assertEqual([c["section"] for c in self.get_json(f"{api}/changes")["changes"]],
                                 ["constraints", "phase-backoff-done-when", "phase-backoff-checks"])
                self.assertEqual(self.post(f"{api}/approve", {"revision": second})["approval"]["fingerprint"], second)
                self.assertEqual(view.load_events(neb), [])
                self.assertEqual(self.get_json(f"{api}/phases/backoff/evidence")["timeline"]["entries"], [])
                self.assertIsNone(self.get_json(f"{api}/run")["handover"])
                self.assertEqual(self.post(f"{api}/run", {"revision": second})["route"], "command")
                (neb.dir / "listener.json").write_text(json.dumps({"pid": os.getpid()}))   # as an agent that waits
                self.assertEqual(self.post(f"{api}/run", {"revision": second})["route"], "event")
                self.assertEqual([e["kind"] for e in view.load_events(neb)], ["approved"])
        self.assertEqual(len(self.get_json("/api/evidence")["unavailable"]), 0)
        self.assertEqual(self.git.calls(), 0)

    def test_g2_versions_that_comments_name_are_found_without_git(self):
        self.limit(5)
        with mock.patch.object(revisions, "KEPT", 1):
            for project, neb in self.nebulas.items():
                api = f"/api/nebulas/{project}/{NAME}"
                self.get_json(f"{api}/plan")
                named = self.revise(neb, 2)
                self.get_json(f"{api}/plan")
                self.post(f"{api}/comments", {"request_id": "q-1", "body": "Why?", "section": "Goal", "section_id": "goal", "revision": named})
                for title in ("Third", "Fourth"):
                    path = neb.dir / "nebula.md"
                    path.write_text(path.read_text() + f"\n## {title}\nMore.\n")
                    self.age(neb.dir)
                    self.get_json(f"{api}/plan")
                index = store.read_json("index.json", None, store.studio_home() / "revisions" / project / NAME)
                self.assertEqual(index["order"], [index["first"], named, neb.fingerprint()])
        self.assertEqual(self.git.calls(), 0)


class BackstopTests(StuckGitCase):
    def test_the_limit_is_20_seconds(self):
        self.assertEqual(studio.GIT_SECONDS, 20)
        with studio.git_limit(), mock.patch.object(subprocess, "run") as run:
            gitops.run_git("version", cwd=self.healthy)
        self.assertTrue(19 < run.call_args.kwargs["timeout"] <= 20)

    def route(self, method):
        routes = mock.patch.object(server, "_routes", server.routes())
        routes.start()
        self.addCleanup(routes.stop)
        server.route(method, "/api/test/git/<project>", lambda request: {"head": self.ask_git(self.nebulas[request.params["project"]].repo)})

    def test_g3_a_route_that_runs_git_is_answered_503_and_holds_up_no_other(self):
        self.limit(3)
        stuck, healthy = self.nebulas
        for method in ("GET", "POST"):
            with self.subTest(method=method), concurrent.futures.ThreadPoolExecutor(1) as pool:
                self.route(method)
                before = self.git.calls(self.stuck)
                waiting = pool.submit(self.ask, method, f"/api/test/git/{stuck}")
                end = time.monotonic() + 20
                while self.git.calls(self.stuck) == before and time.monotonic() < end:
                    time.sleep(0.02)
                self.assertEqual(self.get_json(f"/api/nebulas/{healthy}/{NAME}/plan")["revision"], self.nebulas[healthy].fingerprint())
                self.assertFalse(waiting.done())
                words = self.assertRefused(waiting.result(timeout=20), 503, "unavailable")
                self.assertIn("Git took too long", words)
                for private in ("/", "rev-parse", "git ", "Command"):
                    self.assertNotIn(private, words)
        self.assertEqual(self.ask("POST", f"/api/test/git/{healthy}")[0], 200)

    def test_g3_a_round_that_runs_git_ends_and_the_next_one_runs(self):
        self.limit(1)
        rounds, logged, stopping = [], [], threading.Event()

        def look():
            rounds.append(len(rounds))
            if len(rounds) == 1:
                self.ask_git(self.stuck)
            self.ask_git(self.healthy)
            stopping.set()
        loop = threading.Thread(target=watching.watch, args=(look, stopping, 0.01, logged.append), daemon=True)
        loop.start()
        loop.join(timeout=20)
        self.assertFalse(loop.is_alive())
        self.assertEqual((rounds, len(logged)), ([0, 1], 1))
        self.assertRegex(logged[0], "failed: TimeoutExpired$")

    def test_g4_a_deadline_inside_another_never_extends_it(self):
        def left():
            with mock.patch.object(subprocess, "run") as run:
                gitops.run_git("version", cwd=self.healthy)
            return run.call_args.kwargs.get("timeout")
        now = time.monotonic()
        with gitops.deadline(now + 100):
            with gitops.deadline(now + 1000):
                self.assertTrue(50 < left() <= 100)
            with gitops.deadline(now + 40):
                self.assertTrue(left() <= 40)
                with gitops.deadline(now + 70):
                    self.assertTrue(left() <= 40)
            self.assertTrue(50 < left() <= 100)
        self.assertIsNone(left())

    def test_g5_adding_a_project_gives_up_on_git(self):
        self.limit(1)
        config.remove_project(self.project)
        before = config.projects()
        inside = self.stuck / "src"
        inside.mkdir()
        for argv, cwd in (([], inside), ([str(self.stuck)], self.healthy)):
            calls = self.git.calls(self.stuck)
            with self.subTest(argv=argv):
                os.chdir(cwd)   # the fixture goes back
                code, out = self.run_cli("studio", "add", *argv)
                self.assertNotEqual(code, 0)
                self.assertIn("Git didn't answer within 1 seconds, so no project was added", out)
                self.assertNotIn("Traceback", out)
                self.assertEqual((config.projects(), self.git.calls(self.stuck)), (before, calls + 1))


def without_repository(sources: dict[str, str]) -> list[str]:
    """Where these modules use the class Nebula, or a subclass they define, other than to build one
    with its `repo`, name it in an annotation or derive from it."""
    trees = {name: ast.parse(text) for name, text in sources.items()}
    # The place of `repo` among the arguments of a call, by class.
    places = {"Nebula": list(inspect.signature(nebula_store.Nebula).parameters).index("repo")}

    def named(node):
        name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None
        return name if name in places else None

    def gives(call, place):
        given = [k.value for k in call.keywords if k.arg == "repo"]
        if not given and len(call.args) > place and not any(isinstance(a, ast.Starred) for a in call.args[:place + 1]):
            given = [call.args[place]]
        return bool(given) and not (isinstance(given[0], ast.Constant) and given[0].value is None)

    classes = [node for tree in trees.values() for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    problems, known = [], 0
    while known != len(places):   # a subclass may be written before the class it derives from
        known = len(places)
        for node in classes:
            base = next(filter(None, map(named, node.bases)), None)
            if base and node.name not in places:
                own = next((f for f in node.body if isinstance(f, ast.FunctionDef) and f.name == "__init__"), None)
                names = [a.arg for a in own.args.args[1:]] if own else []
                places[node.name] = (names.index("repo") if "repo" in names else 10**6) if own else places[base]
    for name, tree in trees.items():
        allowed = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                allowed |= {id(base) for base in node.bases}
                base = next(filter(None, map(named, node.bases)), None)
                for call in ast.walk(node) if base else ():
                    if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "__init__"
                            and not gives(call, places[base])):
                        problems.append(f"{name}:{call.lineno}")
            elif isinstance(node, ast.Call) and named(node.func) and gives(node, places[named(node.func)]):
                allowed.add(id(node.func))
            for field in ("annotation", "returns"):
                if note := getattr(node, field, None):
                    allowed |= {id(part) for part in ast.walk(note)}
            if isinstance(node, ast.ImportFrom) and any(a.name in places and a.asname for a in node.names):
                problems.append(f"{name}:{node.lineno}")
        problems += [f"{name}:{node.lineno}" for node in ast.walk(tree) if named(node) and id(node) not in allowed]
    return problems


class RepositoryRuleTests(unittest.TestCase):
    def test_g6_studio_gives_every_nebula_its_repository(self):
        sources = {str(path.relative_to(ROOT)): path.read_text() for path in sorted(STUDIO.rglob("*.py"))}
        self.assertTrue(any("nebula_store.Nebula(" in text for text in sources.values()))
        self.assertEqual(without_repository(sources), [], (
            "Studio's server builds a Nebula here without its repository, so its constructor asks git, and one git that "
            "hangs holds up every project. Fix: give the path Studio stored, Nebula(name, repo=project[\"path\"]), and let "
            "a subclass take `repo` and pass it on."))

    def test_g6_the_rule_finds_what_it_forbids(self):
        held = "class Held(nebula_store.Nebula):\n    def __init__(self, name, repo, more):\n        super().__init__(name, {})\n"
        for good in ("nebula_store.Nebula(n, repo=p)", "Nebula(n, '.', p)", "def f(neb: nebula_store.Nebula) -> Nebula: pass",
                     held.format("repo=repo") + "Held(n, p, m)", "class Plain(Nebula): pass\nPlain(n, repo=p)"):
            self.assertEqual(without_repository({"x.py": good}), [], good)
        for bad in ("nebula_store.Nebula(n, p)", "Nebula(n)", "Nebula(n, repo=None)", "Nebula(n, **more)", "Nebula(*all)", "make = nebula_store.Nebula",
                    "map(Nebula, names)", "from quasar_core.nebula_store import Nebula as N", held.format("repo"),
                    held.format("repo=repo") + "Held(n)", "Plain(n, p)\nclass Plain(Nebula): pass"):
            self.assertEqual(len(without_repository({"x.py": bad})), 1, bad)


class AcceptanceRunTests(unittest.TestCase):
    """The acceptance run ends all it began, says only what it saw, and repeats nothing Rex says."""

    def acceptance(self, browser=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = studio_accept.Acceptance(Path(tmp.name).resolve(), False, browser)
        self.told = []
        run.tell = lambda name, status, words: self.told.append((status, words))
        return run

    def test_g7_everything_is_ended_though_each_part_of_it_fails(self):
        run, ended = self.acceptance(mock.Mock()), []

        def failing(what):
            def end():
                ended.append(what)
                raise subprocess.TimeoutExpired(["rex", "secret-host"], 1)
            return end
        run.part = run.open_terminal = lambda *args: None
        run.browser.close_pages = failing("pages")
        for name in ("terminal", "planning", "sessions"):
            setattr(run, name, mock.MagicMock(**{"close" if name == "terminal" else "stop": failing(name)}))
        with mock.patch("builtins.print") as printed:
            run.run_all()
        self.assertEqual(sorted(ended), ["pages", "planning", "sessions", "terminal"])
        self.assertTrue(run.failed)
        self.assertEqual(printed.call_count, 4)
        self.assertNotIn("secret-host", str(printed.call_args_list))

    @unittest.skipUnless(test_quasar.CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
    def test_g7_a1_fails_unless_each_session_has_its_one_terminal_in_the_project(self):
        browser = studio_accept.Browser()
        self.addCleanup(browser.close)

        def two_terminals(run):
            add = run.fake.add_session
            run.fake.add_session = lambda label, cwds: add(label, cwds * 2)
        for change, seen, words in ((lambda run: None, ["simulated", "simulated"], "attaching"),
                                    (lambda run: run.fake.server(new_cwds="/work/elsewhere"), ["fail"], "in the project's folder"),
                                    (two_terminals, ["simulated", "fail"], "has its one terminal")):
            with self.subTest(words=words):
                run = self.acceptance(browser)
                change(run)
                try:
                    with run.planning.here():
                        run.part("A1", run.a1)
                finally:
                    browser.close_pages()
                    run.planning.stop()
                self.assertEqual([status for status, _ in self.told], seen, self.told)
                self.assertIn(words, self.told[-1][1])

    def test_g7_what_rex_says_of_an_error_is_never_told(self):
        run = self.acceptance()
        run.fake.fault("whoami", exit=4, stderr="Error: secret-host is away")
        run.fake.fault("session.create", exit=1, stderr="Error: secret-host is away")
        run.open_terminal()
        run.part("A7", run.with_terminal(run.a7_session))   # Rex doesn't answer: blocked
        run.fake.fault("whoami")
        run.part("A7", run.with_terminal(run.a7_session))   # it does, and there is no session: fail
        self.assertEqual([status for status, _ in self.told], ["blocked", "fail"])
        with mock.patch.object(studio_accept_tools, "ask", return_value=(503, json.dumps(
                {"error": "secret-host is away", "code": "unavailable", "detail_code": "rex"}).encode(), {})):
            run.part("A7", lambda: iter([run.planning.call("GET", "/api/rex")]))
        self.assertIn("unavailable rex", self.told[-1][1])
        self.assertNotIn("secret-host", str(self.told))


if __name__ == "__main__":
    unittest.main()
