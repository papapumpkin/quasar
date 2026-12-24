"""Tests for Studio's Rex provider and its session bindings, against tests/fake_rex.py.

Run: python3 tests/run.py test_studio_rex"""

import inspect
import json
import os
import re
import stat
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

import fake_rex  # noqa: E402
from quasar_core.studio import StudioError  # noqa: E402
from quasar_core.studio import rex  # noqa: E402
from quasar_core.studio import sessions  # noqa: E402

GONE = "session:00000000-0000-4000-8000-0000000000ff"
OTHER_HOST = "00000000-0000-4000-8000-000000000099"
ALLOWED = {"version", "whoami", "ls", "hosts", "session inspect", "block inspect", "process",
           "client ls", "session.create", "session.select"}
STUB = {"stub": {"label": "Stub", "argv": ["sh", "$literal it's"]}}
FIELDS = {"id", "request_id", "project", "project_path", "status", "host_id", "endpoint", "session_id",
          "label", "agent", "nebulas", "link", "link_checked", "created_at", "reason"}


class RexFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.fake = fake_rex.install(self.base / "fake")
        self.project = self.new_project("orchestrator")
        self.inside = self.project["path"]
        self.path = self.base / "studio" / "sessions.json"
        self.now = 1_800_000_000.0
        self.restart()

    def new_project(self, name):
        (self.base / name).mkdir()
        return {"id": name, "label": name.title(), "path": str((self.base / name).resolve())}

    def restart(self):
        """Everything Studio holds, built again from what is on disk."""
        self.rex = rex.Rex(self.fake.program, agents=STUB)
        self.sessions = sessions.Sessions(self.rex, self.path, clock=lambda: self.now)

    def launch(self, request_id="r-1", label="Retry uploads", project=None, agent="stub"):
        return self.sessions.launch(request_id, project or self.project, agent, label)

    def created(self):
        return len(self.fake.server()["sessions"])

    def refused(self, detail_code, code, call, *args, **kwargs):
        with self.assertRaises(rex.SessionError) as caught:
            call(*args, **kwargs)
        self.assertEqual((caught.exception.detail_code, caught.exception.code), (detail_code, code))
        self.assertIsInstance(caught.exception, StudioError)
        return str(caught.exception)

    def patch(self, module, **values):
        for name, value in values.items():
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class IdentityTests(RexFixture):
    def test_r1_sessions_with_the_same_label_stay_distinct(self):
        one, two = (self.fake.add_session("planning", [self.inside]) for _ in range(2))
        host = self.fake.add_host("demo-laptop", "tcp://192.0.2.7:7297", OTHER_HOST)
        far = self.fake.add_session("planning", ["/work/elsewhere"], host["endpoint"])
        here = [(s["host_id"], s["session_id"], s["label"]) for s in self.rex.sessions()]
        self.assertEqual(here, [(fake_rex.HOST, s["session_id"], "planning") for s in (one, two)])
        self.assertEqual(self.rex.sessions(host),
                         [{"host_id": OTHER_HOST, "session_id": far["session_id"], "label": "planning"}])
        bound = [self.sessions.attach(self.project, None, s["session_id"]) for s in (one, two)]
        bound.append(self.sessions.attach(self.project, host, far["session_id"], confirm_outside=True))
        self.assertEqual(len({b["id"] for b in bound}), 3)
        self.assertEqual([b["session_id"] for b in self.sessions.all()],
                         [far["session_id"], two["session_id"], one["session_id"]])

    def test_r1_hosts_with_the_same_label_stay_distinct(self):
        self.fake.add_host("demo-laptop", "tcp://192.0.2.7:7297", OTHER_HOST)
        self.fake.add_host("demo-laptop", "tcp://192.0.2.8:7297", "00000000-0000-4000-8000-000000000098")
        self.fake.server("tcp://192.0.2.8:7297", running=False)
        here, one, two = self.rex.hosts()
        self.assertEqual({h["label"] for h in (here, one, two)}, {"demo-laptop"})
        self.assertEqual((here["id"], here["this_machine"], here["online"]), (fake_rex.HOST, True, True))
        self.assertEqual((one["id"], one["endpoint"], one["online"], one["reason"]),
                         (OTHER_HOST, "tcp://192.0.2.7:7297", True, None))
        self.assertEqual((two["id"], two["endpoint"], two["online"]), (None, "tcp://192.0.2.8:7297", False))
        self.assertIn("no Rex server", two["reason"])

    def test_r1_host_entries_are_read_leniently(self):
        self.fake.add_host("studio", "tcp://192.0.2.7:7297", OTHER_HOST)
        self.fake.add_host("this machine again", "tcp://192.0.2.9:7297", fake_rex.HOST)
        with self.fake.changing() as state:
            state["hosts"][0] = {"label": "studio", "endpoints": ["tcp://192.0.2.1:1", "tcp://192.0.2.7:7297"]}
            state["hosts"] += [{"label": "attic"}, "nonsense"]
        found = [(h["label"], h["id"], h["endpoint"], h["online"]) for h in self.rex.hosts()[1:]]
        self.assertEqual(found, [("studio", OTHER_HOST, "tcp://192.0.2.7:7297", True),
                                 ("attic", None, None, False), ("Unnamed host", None, None, False)])
        self.assertIn("no address", self.rex.hosts()[2]["reason"])

    def test_r1_an_offline_bound_host_is_recognised_by_its_endpoint(self):
        host = self.fake.add_host("studio", "tcp://192.0.2.7:7297", OTHER_HOST)
        far = self.fake.add_session(endpoint=host["endpoint"])
        bound = self.sessions.attach(self.project, host, far["session_id"], confirm_outside=True)
        self.assertEqual((bound["host_id"], bound["endpoint"]), (OTHER_HOST, host["endpoint"]))
        self.assertEqual(self.sessions.state(bound["id"])["state"], "live")
        self.fake.server(host["endpoint"], running=False)
        self.restart()
        self.assertEqual(self.sessions.state(bound["id"])["state"], "host-offline")
        self.fake.server(host["endpoint"], running=True, host_id=GONE[8:])
        moved = self.sessions.state(bound["id"])
        self.assertEqual(moved["state"], "host-offline")
        self.assertIn("different machine", moved["reason"])
        self.assertTrue(all("studio" not in c["argv"] for c in self.fake.calls()))

    def test_r1_this_machine_named_as_a_host_is_this_machine(self):
        near = self.fake.add_session(cwds=[self.inside])
        bound = self.sessions.attach(self.project, None, near["session_id"])
        again = self.sessions.attach(self.project, {"id": fake_rex.HOST, "endpoint": "unix:///work/rex/rex.sock"},
                                     near["session_id"])
        self.assertEqual((again["id"], again["endpoint"]), (bound["id"], None))


class LaunchTests(RexFixture):
    def test_r2_the_binding_is_saved_as_creating_before_rex_is_called(self):
        seen = []
        create = self.rex.create
        self.rex.create = lambda *a: seen.append(json.loads(self.path.read_text())["bindings"]) or create(*a)
        done = self.launch()
        self.assertEqual([(b["status"], b["request_id"], b["session_id"]) for b in seen[0]], [("creating", "r-1", None)])
        self.assertEqual(set(done), FIELDS)
        self.assertEqual((done["status"], done["reason"], done["agent"], done["label"], done["host_id"]),
                         ("bound", None, "stub", "Retry uploads", fake_rex.HOST))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)

    def test_r2_the_same_request_twice_in_a_row_creates_one_session(self):
        self.fake.server(key_life=-1)
        first = self.launch()
        self.assertEqual(self.launch(), first)
        self.restart()
        self.assertEqual(self.launch(label="another name"), first)
        self.assertEqual((self.created(), len(self.fake.calls("session.create"))), (1, 1))

    def test_r2_the_same_request_from_two_threads_creates_one_session(self):
        self.fake.server(key_life=-1)
        self.fake.fault("session.create", after=True, sleep=0.3)
        got = []
        stores = [self.sessions, sessions.Sessions(self.rex, self.path, clock=lambda: self.now)]
        threads = [threading.Thread(target=lambda s=s: got.append(s.launch("r-1", self.project, "stub", "")))
                   for s in stores]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(got[0], got[1])
        self.assertEqual((self.created(), len(self.sessions.all())), (1, 1))

    def timed_out(self, after=True):
        self.patch(rex, CREATE_SECONDS=1)
        self.fake.fault("session.create", after=after, sleep=30)
        waiting = self.launch()
        self.assertEqual((waiting["status"], waiting["session_id"]), ("creating", None))
        self.assertIn("didn't answer", waiting["reason"])
        self.fake.fault("session.create")
        return waiting

    def test_r2_a_timeout_is_retried_with_the_same_key_within_30_seconds(self):
        waiting = self.timed_out()
        self.now += 29
        self.restart()
        self.assertEqual(self.sessions.all(), [waiting])
        self.assertEqual(len(self.fake.calls("session.create")), 1)   # only launch tries again
        done = self.launch()
        self.assertEqual((done["id"], done["status"]), (waiting["id"], "bound"))
        requests = [json.loads(c["argv"][-1]) for c in self.fake.calls("session.create")]
        self.assertEqual(requests[0], requests[1])
        self.assertEqual(self.created(), 1)

    def test_r2_later_the_outcome_is_unknown_and_create_is_never_called_again(self):
        self.fake.server(key_life=-1)   # a server that has forgotten the key would make a second session
        for number, reads in enumerate((lambda b: self.sessions.all(), lambda b: self.sessions.state(b["id"]),
                                        lambda b: self.launch(b["request_id"]))):
            with self.subTest(number):
                self.fake.fault("session.create", after=True, exit=1, stdout="", stderr="Error: EOF\n")
                waiting = self.launch(f"r-{number}")
                self.assertEqual(waiting["status"], "creating")
                self.fake.fault("session.create")
                calls = len(self.fake.calls("session.create"))
                self.now += 31
                self.restart()
                reads(waiting)
                saved = json.loads(self.path.read_text())["bindings"][-1]
                self.assertEqual((saved["id"], saved["status"]), (waiting["id"], "unknown"))
                self.assertIn("attach it", saved["reason"])
                self.assertEqual(self.launch(f"r-{number}"), saved)
                self.assertEqual(self.sessions.state(waiting["id"])["state"], "none")
                self.assertEqual(len(self.fake.calls("session.create")), calls)
        self.assertEqual(self.created(), 3)

    def test_r2_a_definite_refusal_gives_failed(self):
        refusals = {
            "body": {"exit": 1, "stderr": "Error: " + "x" * 400 + " (status=409 code=conflict)\n"},
            "exit-4": {"exit": 4, "stderr": "Error: connecting to Rex server timed out\n"},
        }
        for request_id, fault in refusals.items():
            with self.subTest(request_id):
                self.fake.fault("session.create", stdout="", **fault)
                failed = self.launch(request_id)
                self.assertEqual((failed["status"], failed["session_id"]), ("failed", None))
                self.assertTrue(failed["reason"])
                self.fake.fault("session.create")
                self.assertEqual(self.launch(request_id), failed)
        self.assertEqual(self.launch("another")["status"], "bound")
        self.assertEqual(self.created(), 1)
        self.rex.program = str(self.base / "no-rex")
        self.assertEqual(self.launch("missing")["status"], "failed")

    def test_r2_a_refused_retry_does_not_claim_that_there_is_no_session(self):
        self.timed_out()
        self.fake.fault("session.create", exit=4, stdout="", stderr="Error: gone\n")
        self.assertEqual(self.launch()["status"], "creating")
        self.now += 31
        self.assertEqual(self.launch()["status"], "unknown")

    def test_r2_an_unreadable_answer_is_not_a_refusal(self):
        self.fake.fault("session.create", after=True, stdout="{}")
        self.assertEqual(self.launch()["status"], "creating")

    def launched_without_host(self, request_id="r-1"):
        self.fake.fault("whoami", exit=1, stdout="", stderr="Error: EOF\n")
        bound = self.launch(request_id)
        self.assertEqual((bound["status"], bound["host_id"], bound["reason"]), ("bound", None, sessions.NO_HOST))
        self.assertEqual(self.sessions.all()[0], bound)
        self.assertNotEqual(self.sessions.state(bound["id"])["state"], "live")
        self.fake.fault("whoami")
        self.restart()
        return bound

    def test_a_host_id_missing_at_the_launch_is_filled_in_on_the_next_contact(self):
        contacts = {
            "attach": lambda b: self.sessions.attach(self.project, None, b["session_id"]),
            "launch": lambda b: self.launch(b["request_id"]),
            "state": lambda b: self.sessions.state(b["id"]),
            "link": lambda b: self.sessions.save_link(b["id"], "rex://session/" + b["session_id"][8:]),
        }
        for number, (name, contact) in enumerate(contacts.items(), 1):
            with self.subTest(name):
                bound = self.launched_without_host(name)
                answer = contact(bound)
                self.assertEqual(answer.get("id", bound["id"]), bound["id"])
                saved = self.sessions.all()[0]
                self.assertEqual((saved["id"], saved["host_id"], saved["reason"]), (bound["id"], fake_rex.HOST, None))
                self.assertEqual(self.sessions.attach(self.project, None, bound["session_id"])["id"], bound["id"])
                self.assertEqual((len(self.sessions.all()), self.created()), (number, number))
        self.fake.server(host_id=OTHER_HOST)
        self.assertEqual(self.sessions.state(saved["id"])["state"], "host-offline")

    def test_a_missing_host_id_is_asked_for_again_during_the_launch(self):
        look = self.rex.terminal_cwd
        self.fake.fault("whoami", exit=1, stdout="")
        self.rex.terminal_cwd = lambda *a: self.fake.fault("whoami") or look(*a)
        done = self.launch()
        self.assertEqual((done["host_id"], done["reason"]), (fake_rex.HOST, None))

    def test_a_missing_host_id_is_not_taken_from_a_host_without_the_session(self):
        bound = self.launched_without_host()
        self.fake.server(host_id=OTHER_HOST, sessions=[])
        self.assertEqual(self.sessions.state(bound["id"])["state"], "gone")
        self.assertEqual(self.sessions.all(), [bound])

    def test_a_missing_host_id_leaves_the_other_reason_in_place(self):
        self.patch(sessions, CWD_SECONDS=0.5)
        self.fake.server(new_cwds="/")
        self.fake.fault("whoami", exit=1, stdout="")
        placed = self.launch()
        self.assertEqual(placed["status"], "misplaced")
        self.assertTrue(placed["reason"].endswith("folder; " + sessions.NO_HOST))
        self.fake.fault("whoami")
        placed = self.launch()
        self.assertEqual((placed["status"], placed["host_id"]), ("misplaced", fake_rex.HOST))
        self.assertTrue(placed["reason"].endswith("instead of the project's folder"))

    def test_r3_the_project_folder_must_exist_before_rex_is_called(self):
        project = {**self.project, "path": str(self.base / "removed")}
        self.refused("no-project-folder", "invalid", self.launch, project=project)
        self.assertEqual((self.fake.calls(), self.sessions.all()), ([], []))

    def test_r3_the_session_is_saved_before_its_folder_is_compared(self):
        saved = []
        look = self.rex.terminal_cwd
        self.rex.terminal_cwd = lambda *a: saved.append(self.sessions.all()[0]) or look(*a)
        done = self.launch()
        self.assertEqual((saved[0]["session_id"], saved[0]["status"]), (done["session_id"], "bound"))
        self.assertIn("hasn't checked", saved[0]["reason"])

    def test_r3_paths_are_compared_resolved(self):
        (self.base / "link").symlink_to(self.inside)
        done = self.launch(project={**self.project, "path": str(self.base / "link")})
        self.assertEqual((done["status"], done["reason"]), ("bound", None))

    def test_r3_startup_files_may_pass_through_other_folders(self):
        self.fake.server(new_cwds=["/", self.inside])
        self.assertEqual(self.launch()["status"], "bound")

    def test_r3_a_real_mismatch_is_misplaced_and_stays_open(self):
        self.patch(sessions, CWD_SECONDS=0.5)
        self.fake.server(new_cwds="/")
        placed = self.launch()
        self.assertEqual(placed["status"], "misplaced")
        self.assertIn(placed["session_id"], placed["reason"])
        self.assertEqual(self.launch(), placed)
        self.assertEqual(self.sessions.state(placed["id"])["state"], "live")
        self.assertEqual(self.created(), 1)

    def test_r3_an_unreadable_folder_leaves_it_bound_with_a_reason_after_3_seconds(self):
        self.fake.fault("process", sleep=30)
        started = time.monotonic()
        done = self.launch()
        self.assertLess(time.monotonic() - started, 8)
        self.assertEqual(sessions.CWD_SECONDS, 3)
        self.assertEqual(done["status"], "bound")
        self.assertIn("didn't say", done["reason"])

    def test_names_are_checked(self):
        for request_id in ("", "a" * 65, "a b", "a/b", "a\n", None):
            self.refused("bad-id", "invalid", self.launch, request_id)
        for label in ("a" * 129, "two\nlines", "\x1b[0m", None):
            self.refused("bad-label", "invalid", self.launch, label=label)
        self.refused("agent-missing", "invalid", self.launch, agent="nobody")
        self.assertEqual(self.launch(label="")["label"], "Orchestrator planning")


class AttachTests(RexFixture):
    def test_r4_malformed_ids_are_refused_before_rex_is_asked(self):
        for bad in ("", "retry-uploads", GONE + "\n", GONE.upper(), "--help", None, 7):
            self.refused("bad-id", "invalid", self.sessions.attach, self.project, None, bad)
            self.refused("bad-id", "invalid", self.rex.inspect, None, bad)
        self.assertEqual(self.fake.calls(), [])

    def test_r4_a_session_that_does_not_exist_is_refused(self):
        self.refused("not-found", "not-found", self.sessions.attach, self.project, None, GONE, confirm_outside=True)
        self.assertEqual(self.sessions.all(), [])

    def test_r4_a_session_outside_the_project_needs_confirmation(self):
        beside = self.new_project("orchestrator-old")["path"]
        for cwds in ([beside, "/"], [None], []):
            session = self.fake.add_session(cwds=cwds)
            self.refused("outside-project", "conflict", self.sessions.attach, self.project, None, session["session_id"])
            bound = self.sessions.attach(self.project, None, session["session_id"], confirm_outside=True)
            self.assertEqual(bound["status"], "bound")
        Path(self.inside, "docs").mkdir()
        session = self.fake.add_session(cwds=["/", str(Path(self.inside, "docs"))])
        bound = self.sessions.attach(self.project, None, session["session_id"])
        self.assertEqual((set(bound), bound["agent"], bound["label"]), (FIELDS, None, "retry-uploads"))

    def test_r4_a_session_on_another_host_needs_confirmation(self):
        host = self.fake.add_host("studio", "tcp://192.0.2.7:7297", OTHER_HOST)
        far = self.fake.add_session(cwds=[self.inside], endpoint=host["endpoint"])
        self.refused("outside-project", "conflict", self.sessions.attach, self.project, host, far["session_id"])
        self.assertEqual(self.sessions.attach(self.project, host, far["session_id"], True)["host_id"], OTHER_HOST)

    def test_attaching_again_returns_the_binding_of_that_project(self):
        session = self.fake.add_session(cwds=[self.inside])
        bound = self.sessions.attach(self.project, None, session["session_id"])
        self.assertEqual(self.sessions.attach(self.project, None, session["session_id"]), bound)
        other = self.sessions.attach(self.new_project("billing"), None, session["session_id"], True)
        self.assertNotEqual(other["id"], bound["id"])

    def test_attaching_without_rex_is_refused(self):
        self.fake.server(running=False)
        self.refused("rex", "unavailable", self.sessions.attach, self.project, None, GONE)


class LinkTests(RexFixture):
    def setUp(self):
        super().setUp()
        self.session = self.fake.add_session(cwds=[self.inside])
        self.other = self.fake.add_session(cwds=[self.inside])
        self.bound = self.sessions.attach(self.project, None, self.session["session_id"])

    def save(self, url):
        return self.sessions.save_link(self.bound["id"], url)

    def test_r5_only_a_session_link_is_accepted(self):
        for url in ("https://example.com", "rex://host/x", " rex://session/x", "rex://session/a b",
                    "rex://session/x\n", "rex://session/é", "rex://session/" + "a" * 2048, "", None):
            self.refused("bad-link", "invalid", self.save, url)
        self.assertIsNone(self.sessions.all()[0]["link"])
        longest = "rex://session/".ljust(2048, "a")
        self.assertEqual(self.save(longest)["link"], longest)

    def test_r5_a_link_to_the_session_or_its_window_is_checked(self):
        for rex_id in (self.session["session_id"], self.session["window_id"]):
            link = f"rex://session/open?at={rex_id.partition(':')[2]}&host=x"
            saved = self.save(link)
            self.assertEqual((saved["link"], saved["link_checked"]), (link, True))

    def test_r5_a_link_to_another_session_is_refused(self):
        self.refused("other-session", "invalid", self.save, "rex://session/" + self.other["session_id"][8:])
        self.assertIsNone(self.sessions.all()[0]["link"])

    def test_r5_any_other_link_is_saved_unchecked(self):
        saved = self.save("rex://session/opaque-token")
        self.assertEqual((saved["link"], saved["link_checked"]), ("rex://session/opaque-token", False))
        self.fake.server(running=False)
        saved = self.save("rex://session/" + self.other["session_id"][8:])
        self.assertFalse(saved["link_checked"])

    def test_r5_studio_never_composes_a_link(self):
        self.assertIsNone(self.launch()["link"])
        code = "".join(inspect.getsource(m) for m in (rex, sessions))
        self.assertEqual(re.findall(r"rex:/.*", code), ['rex://session") or len(url) > MAX_LINK'])

    def test_r7_relink_clears_the_saved_link_and_forget_only_drops_the_record(self):
        self.save("rex://session/" + self.session["session_id"][8:])
        self.sessions.link_nebula(self.bound["id"], "retry-policy")
        before = self.fake.server()["sessions"]
        moved = self.sessions.relink(self.bound["id"], None, self.other["session_id"])
        self.assertEqual((moved["session_id"], moved["link"], moved["link_checked"], moved["nebulas"]),
                         (self.other["session_id"], None, False, ["retry-policy"]))
        self.assertIsNone(self.sessions.forget(self.bound["id"]))
        self.assertEqual(self.sessions.all(), [])
        self.assertEqual(self.fake.server()["sessions"], before)
        self.refused("not-found", "not-found", self.sessions.forget, self.bound["id"])

    def test_relink_repairs_a_misplaced_session_and_is_checked_like_attach(self):
        self.patch(sessions, CWD_SECONDS=0.3)
        self.fake.server(new_cwds="/")
        placed = self.launch()
        link = "rex://session/" + placed["session_id"][8:]
        self.sessions.save_link(placed["id"], link)
        self.refused("outside-project", "conflict", self.sessions.relink, placed["id"], None, placed["session_id"])
        self.refused("not-found", "not-found", self.sessions.relink, placed["id"], None, GONE)
        fixed = self.sessions.relink(placed["id"], None, placed["session_id"], confirm_outside=True)
        self.assertEqual((fixed["status"], fixed["reason"]), ("bound", None))
        self.assertEqual((fixed["link"], fixed["link_checked"], fixed["agent"]), (link, True, "stub"))   # the same session

    def test_a_nebula_belongs_to_the_binding_it_was_last_linked_to(self):
        second = self.sessions.attach(self.project, None, self.other["session_id"])
        elsewhere = self.sessions.attach(self.new_project("billing"), None, self.other["session_id"], True)
        self.sessions.link_nebula(elsewhere["id"], "retry-policy")
        self.sessions.link_nebula(self.bound["id"], "retry-policy")
        self.sessions.link_nebula(self.bound["id"], "backoff")
        self.assertEqual(self.sessions.link_nebula(self.bound["id"], "retry-policy")["nebulas"], ["retry-policy", "backoff"])
        self.sessions.link_nebula(second["id"], "retry-policy")
        self.restart()
        self.assertEqual(self.sessions.for_nebula(self.project, "retry-policy")["id"], second["id"])
        self.assertEqual(self.sessions.for_nebula(self.project, "backoff")["nebulas"], ["backoff"])
        self.assertIsNone(self.sessions.for_nebula(self.project, "unknown"))
        self.refused("bad-id", "invalid", self.sessions.link_nebula, second["id"], "../x")


class StateTests(RexFixture):
    def test_r6_each_state_has_its_own_cause_and_changes_no_binding(self):
        near = self.sessions.attach(self.project, None, self.fake.add_session(cwds=[self.inside])["session_id"])
        host = self.fake.add_host("studio", "tcp://192.0.2.7:7297", OTHER_HOST)
        far = self.sessions.attach(self.project, host, self.fake.add_session(endpoint=host["endpoint"])["session_id"], True)
        before = self.path.read_bytes()

        def state(binding, expected):
            got = self.sessions.state(binding["id"])
            self.assertEqual(got["state"], expected)
            self.assertEqual(set(got), {"state", "label", "window_ids", "cwds", "clients", "reason", "checked_at"})
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(got["reason"] is None, expected == "live")
            return got

        live = state(near, "live")
        self.assertEqual((live["label"], live["cwds"], len(live["window_ids"])), ("retry-uploads", [self.inside], 1))
        self.assertEqual([(c["kind"], c["label"]) for c in live["clients"]], [("app", "demo-laptop")])
        self.assertRegex(live["checked_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        for answer in ("not json", "[]", '{"windows": [{}]}', '{"windows": 3}'):
            self.fake.fault("session inspect", stdout=answer)
            state(near, "unreadable")
        self.fake.fault("session inspect", exit=1, stdout="", stderr="Error: odd (status=500 code=internal)\n")
        state(near, "unreadable")
        self.fake.fault("session inspect")
        self.fake.server(running=False)
        state(near, "unreachable")
        self.fake.server(host["endpoint"], running=False)
        state(far, "host-offline")
        self.fake.server(running=True, sessions=[])
        self.fake.server(host["endpoint"], running=True, sessions=[])
        state(near, "gone")
        state(far, "gone")
        self.fake.server(host_id=OTHER_HOST)   # Studio's files, read on another machine
        state(near, "host-offline")
        self.rex.program = str(self.base / "no-rex")
        self.assertIn("isn't installed", state(near, "rex-missing")["reason"])
        state(far, "rex-missing")

    def test_r6_a_server_that_hangs_is_unreachable(self):
        near = self.sessions.attach(self.project, None, self.fake.add_session(cwds=[self.inside])["session_id"])
        self.patch(rex, ASK_SECONDS=0.5)
        self.fake.fault("whoami", sleep=30)
        self.assertEqual(self.sessions.state(near["id"])["state"], "unreachable")

    def test_status_says_why_rex_is_not_ready(self):
        self.assertEqual(self.rex.status(), {"state": "ready", "version": "1.0.1", "host_id": fake_rex.HOST, "reason": None})
        self.fake.server(running=False)
        down = self.rex.status()
        self.assertEqual((down["state"], down["version"], down["host_id"]), ("unreachable", "1.0.1", None))
        self.assertFalse(self.fake.server()["running"])   # asking started nothing
        self.fake.server(running=True)
        self.fake.fault("whoami", stdout="{}")
        self.assertEqual(self.rex.status()["state"], "unreadable")
        self.rex.program = str(self.base / "no-rex")
        self.assertEqual(self.rex.status()["state"], "missing")
        self.refused("rex", "unavailable", self.rex.sessions)

    def test_a_block_leads_to_its_session(self):
        session = self.fake.add_session(cwds=["/", "/"])
        self.assertEqual(self.rex.session_of_block(session["blocks"][1]["block_id"]), session["session_id"])
        self.assertIsNone(self.rex.session_of_block("block:00000000-0000-4000-8000-0000000000ff"))
        self.refused("bad-id", "invalid", self.rex.session_of_block, "-b")
        self.fake.server(running=False)
        self.refused("rex", "unavailable", self.rex.session_of_block, session["blocks"][1]["block_id"])

    def test_show_uses_the_only_connected_app(self):
        session_id = self.fake.add_session()["session_id"]
        self.assertEqual(self.rex.show(session_id), {"shown": True, "reason": None})
        argv = self.fake.calls("session.select")[0]["argv"]
        self.assertEqual(argv[-5:], ["-C", "client:00000000-0000-4000-8000-000000000040", "do", "session.select",
                                     f"session_id={session_id}"])
        self.fake.fault("session.select", exit=1, stdout="", stderr="Error: turn on Remote Control in the app\n")
        self.assertEqual(self.rex.show(session_id), {"shown": False, "reason": "turn on Remote Control in the app"})
        app, cli = self.fake.server()["clients"]
        self.fake.server(clients=[app, {**app, "client_id": "client:2"}, cli])
        self.assertIn("several", self.rex.show(session_id)["reason"])
        self.fake.server(clients=[{"client_id": "client:3"}, cli])
        self.assertIn("no Rex app", self.rex.show(session_id)["reason"])

    def test_a_damaged_store_is_reported_and_kept(self):
        self.path.parent.mkdir()
        for text in ("{", "[]", '{"bindings": [3]}'):
            self.path.write_text(text)
            with self.assertRaises(StudioError):
                self.launch()
            self.assertEqual(self.path.read_text(), text)

    def test_a_binding_without_a_known_status_is_a_damaged_file(self):
        self.launch()
        whole = json.loads(self.path.read_text())
        for change in ({"status": "asleep"}, {"status": None}, {"status": ["bound"]}, None):
            damaged = json.loads(json.dumps(whole))
            if change:
                damaged["bindings"][0].update(change)
            else:
                del damaged["bindings"][0]["status"]
            self.path.write_text(json.dumps(damaged))
            with self.subTest(change=change), self.assertRaisesRegex(StudioError, "sessions.json doesn't hold") as caught:
                self.sessions.all()
            self.assertEqual(caught.exception.code, "unavailable")

    def test_reading_an_absent_store_creates_nothing(self):
        self.assertEqual(self.sessions.all(), [])
        self.assertFalse(self.path.parent.exists())


class CommandTests(RexFixture):
    def exercise(self, label):
        """Use everything the two classes offer."""
        host = self.fake.add_host("studio", "tcp://192.0.2.7:7297", OTHER_HOST)
        far = self.fake.add_session(endpoint=host["endpoint"])
        bound = self.launch(label=label)
        self.sessions.attach(self.project, host, far["session_id"], True)
        self.sessions.state(bound["id"])
        self.sessions.save_link(bound["id"], "rex://session/$(x)")
        self.sessions.link_nebula(bound["id"], "retry-policy")
        self.sessions.relink(bound["id"], None, bound["session_id"])
        self.rex.status(), self.rex.hosts(), self.rex.sessions(host), self.rex.agents()
        self.rex.show(bound["session_id"])
        self.rex.session_of_block(self.fake.server()["sessions"][0]["blocks"][0]["block_id"])
        self.fake.server(running=False)
        self.rex.status()
        self.sessions.forget(bound["id"])
        return self.fake.calls()

    def test_r7_only_the_allowed_commands_ever_run(self):
        label = "--server=x; $(touch /tmp/x) `id` 'q'"
        calls = self.exercise(label)
        self.assertEqual({c["command"] for c in calls}, ALLOWED)
        for call in calls:
            if call["command"] == "session.create":
                self.assertEqual(call["argv"][:-1], ["api", "call", "session.create"])
                self.assertEqual(json.loads(call["argv"][-1])["label"], label)
            else:
                self.assertEqual(call["argv"][0], "--autostart=false")
                self.assertNotIn(label, " ".join(call["argv"]))
                self.assertNotIn("$(x)", " ".join(call["argv"]))

    def test_r7_the_request_holds_the_fixed_wrapper_and_the_agent(self):
        self.launch()
        request = json.loads(self.fake.calls("session.create")[0]["argv"][-1])
        (window,) = request["initial_windows"]
        self.assertEqual(window["layout"]["block"], {
            "flavor": "com.superlogical.terminal.shell",
            "options": {"command": ["/bin/sh", "-c", rex.KEEP_SHELL, "quasar-studio", "sh", "$literal it's"],
                        "cwd": self.inside, "interactive": True}})
        self.assertEqual(rex.AGENTS["claude-code"]["argv"], ["claude", "/quasar:nebula"])
        self.assertEqual(rex.AGENTS["codex"]["argv"], ["codex", "$quasar:nebula"])

    def test_r8_inherited_rex_variables_are_not_passed_on(self):
        shell = self.base / "shell"
        shell.write_text(f"#!/bin/sh\nenv > {self.base}/env\nexit 1\n")
        shell.chmod(0o755)
        self.rex._agents = {**STUB, "absent": {"label": "Absent", "argv": ["studio-absent-1"]}}
        inherited = {"REX_SERVER": "x", "REX_SESSION": "x", "REX_BLOCK": "x", "REX_CLIENT": "x",
                     "REX_KEPT": "1", "SHELL": str(shell)}
        with mock.patch.dict(os.environ, inherited):
            calls = self.exercise("")
        self.assertEqual({v for c in calls for v in c["env"]} & set(rex.INHERITED), set())
        self.assertTrue(all("REX_KEPT" in c["env"] for c in calls))
        passed = set(re.findall(r"^REX_\w+", (self.base / "env").read_text(), re.M))
        self.assertIn("REX_KEPT", passed)
        self.assertEqual(passed & set(rex.INHERITED), set())


class AgentTests(RexFixture):
    def shell(self, body):
        path = self.base / "shell"
        path.write_text(f"#!/bin/sh\necho \"$@\" >> {self.base}/asked\n{body}\n")
        path.chmod(0o755)
        patcher = mock.patch.dict(os.environ, {"SHELL": str(path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def installed(self, program):
        provider = rex.Rex(self.fake.program, agents={"a": {"label": "A", "argv": [program]}})
        (found,) = provider.agents()
        self.assertEqual((found["id"], found["label"]), ("a", "A"))
        return found["installed"]

    def test_the_path_answers_first_and_the_shell_once(self):
        self.shell("exit 0")
        self.assertIs(self.installed("sh"), True)
        self.assertFalse((self.base / "asked").exists())
        self.assertIs(self.installed("studio-only-in-zshrc"), True)
        self.assertIs(self.installed("studio-only-in-zshrc"), True)
        self.assertEqual((self.base / "asked").read_text(), "-lic command -v studio-only-in-zshrc\n")

    def test_an_agent_nobody_finds_is_refused(self):
        self.shell("exit 1")
        self.assertIs(self.installed("studio-absent-2"), False)
        self.rex._agents = {"stub": {"label": "Stub", "argv": ["studio-absent-2"]}}
        self.refused("agent-missing", "invalid", self.launch)
        self.assertEqual(self.sessions.all(), [])

    def test_a_shell_that_has_just_ended_is_no_failure(self):
        self.patch(rex, SHELL_SECONDS=0)
        self.shell("exit 0")
        for ended in (ProcessLookupError, PermissionError):
            with mock.patch.object(rex.os, "killpg", side_effect=ended):
                self.assertIsNone(self.installed(f"studio-ended-{ended.__name__}"))

    def test_a_shell_that_does_not_answer_leaves_it_open(self):
        self.patch(rex, SHELL_SECONDS=0.3)
        self.shell("sleep 30 & sleep 30")
        started = time.monotonic()
        self.assertIsNone(self.installed("studio-slow"))
        self.assertLess(time.monotonic() - started, 5)
        self.rex._agents = {"stub": {"label": "Stub", "argv": ["studio-slow"]}}
        self.assertEqual(self.launch()["status"], "bound")


if __name__ == "__main__":
    unittest.main()
