"""Tests for Studio's routes about Rex and its sessions, and for linking nebulas to them, against
tests/fake_rex.py. The screens are in test_studio_sessions_web.py.

Run: python3 tests/run.py test_studio_sessions"""

import concurrent.futures
import json
import os
import re
import subprocess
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
import studio_world  # noqa: E402
import test_studio_server  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import linker  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import sessions  # noqa: E402
from quasar_core.studio import state  # noqa: E402

OTHER_HOST = "00000000-0000-4000-8000-000000000099"
GONE = "session:00000000-0000-4000-8000-0000000000ff"
ENDPOINT = "tcp://192.0.2.7:7297"


class SessionsCase:
    """What the tests of sessions share, for a ServerCase with a fake Rex."""

    def setUp(self):
        super().setUp()
        self.store = self.server.services.sessions
        self.inside = config.project(self.project)["path"]
        self.now_linking = 0.0
        self.linker = self.new_linker()
        self.date(self.neb.dir, 3600)   # older than any session of a test

    def new_linker(self):
        services = self.server.services
        return linker.Linker(services.rex, services.sessions, clock=lambda: self.now_linking)

    def post(self, path, body=None, status=200, **headers):
        got, _, data = self.ask("POST", path, body, **headers)
        self.assertEqual(got, status, data)
        return json.loads(data)

    def launch(self, request_id="r-1", status=200, **fields):
        body = {"request_id": request_id, "project": self.project, "agent": "claude-code", "label": "retry-uploads", **fields}
        got = self.post("/api/sessions/launch", body, status)
        return got["session"] if status == 200 else got

    def attach(self, session_id, status=200, **fields):
        body = {"project": self.project, "host": fake_rex.HOST, "session_id": session_id, "confirm_outside": False, **fields}
        got = self.post("/api/sessions/attach", body, status)
        return got["session"] if status == 200 else got

    def get_session(self, binding):
        return self.get_json(f"/api/sessions/{binding['id']}")["session"]

    def block_of(self, session_id):
        (session,) = [s for s in self.fake.server()["sessions"] if s["session_id"] == session_id]
        return session["blocks"][0]["block_id"]

    def planned(self, name, session_id=None, *, repo=None, made=0):
        """A new nebula, planned in a terminal of the session. `made` is how many seconds ago."""
        neb = studio_world.nebula(repo or self.repo, name, f"The plan of {name}", {"a": "pending"})
        if session_id:
            (neb.dir / "origin.json").write_text(json.dumps({"rex_block": self.block_of(session_id), "at": studio_world.utc(0)}))
        self.date(neb.dir, made)
        return neb

    def date(self, folder, ago):
        """Make a nebula's folder look made `ago` seconds before now, with all that is in it."""
        for path in (*folder.rglob("*"), folder):
            os.utime(path, (time.time() - ago,) * 2)

    def session_of(self, nebula, project=None):
        return self.get_json(f"/api/nebulas/{project or self.project}/{nebula}/session")


class RouteTests(SessionsCase, test_studio_server.ServerCase):
    def test_n1_rex_its_hosts_and_agents(self):
        self.fake.add_host("studio", ENDPOINT, OTHER_HOST)
        got = self.get_json("/api/rex")
        self.assertEqual(sorted(got), ["agents", "hosts", "status"])
        self.assertEqual((got["status"]["state"], [h["id"] for h in got["hosts"]]), ("ready", [fake_rex.HOST, OTHER_HOST]))
        self.assertEqual(got["agents"][0], {"id": "claude-code", "label": "Claude Code", "installed": True})

    def test_n1_the_routes_answer_while_rex_does_not(self):
        bound = self.launch()
        self.fake.fault("hosts", exit=1, stderr="Error: broken")
        self.assertEqual(self.get_json("/api/rex")["hosts"], [])
        self.fake.server(running=False)
        self.assertEqual(self.get_json("/api/rex")["status"]["state"], "unreachable")
        self.assertEqual(self.get_session(bound)["state"]["state"], "unreachable")
        self.assertEqual(self.get_json("/api/sessions")["sessions"][0]["session_id"], bound["session_id"])
        self.planned("orphan").dir.joinpath("origin.json").write_text(
            json.dumps({"rex_block": "block:00000000-0000-4000-8000-000000000001"}))
        self.assertEqual(self.session_of("orphan"), {"session": None, "origin": None})
        answer = self.ask("GET", f"/api/rex/sessions?host={fake_rex.HOST}")
        self.assertEqual((answer[0], json.loads(answer[2])["detail_code"]), (503, "rex"))
        Path(self.fake.program).unlink()
        got = self.get_json("/api/rex")
        self.assertEqual((got["status"]["state"], got["hosts"]), ("missing", []))
        self.assertEqual(self.get_session(bound)["state"]["state"], "rex-missing")

    def test_n1_a_host_is_named_by_its_id(self):
        host = self.fake.add_host("studio", ENDPOINT, OTHER_HOST)
        far = self.fake.add_session("far", endpoint=ENDPOINT)
        near = self.fake.add_session("near", [self.inside])
        bound = self.attach(near["session_id"])
        self.assertIsNone(bound["endpoint"])
        self.assertEqual(self.get_json(f"/api/rex/sessions?host={fake_rex.HOST}")["sessions"], [
            {"host_id": fake_rex.HOST, "session_id": near["session_id"], "label": "near", "bound": bound["id"]}])
        self.assertEqual(self.get_json(f"/api/rex/sessions?host={OTHER_HOST}")["sessions"], [
            {"host_id": OTHER_HOST, "session_id": far["session_id"], "label": "far", "bound": None}])
        self.assertEqual(self.attach(far["session_id"], host=OTHER_HOST, confirm_outside=True)["endpoint"], host["endpoint"])
        for wrong, status, detail in (("", 400, "bad-id"), (GONE[8:], 404, "not-found"), (ENDPOINT, 404, "not-found")):
            answer = self.ask("GET", f"/api/rex/sessions?host={wrong}")
            self.assertEqual((answer[0], json.loads(answer[2])["detail_code"]), (status, detail))
        self.assertEqual(self.attach(near["session_id"], 400, host=None)["detail_code"], "bad-id")

    def test_n2_a_repeated_launch_gives_one_session(self):
        first = self.launch()
        self.assertEqual((first["status"], first["state"]["state"], first["offered"], first["nebulas"]), ("bound", "live", [], []))
        with concurrent.futures.ThreadPoolExecutor() as pool:
            again = list(pool.map(lambda _: self.launch(), range(3)))
        self.assertEqual({(s["id"], s["session_id"]) for s in again}, {(first["id"], first["session_id"])})
        self.assertEqual(len(self.fake.server()["sessions"]), 1)
        self.assertEqual(len(self.get_json("/api/sessions")["sessions"]), 1)

    def test_n2_a_launch_is_refused_with_its_reason(self):
        self.assertEqual(self.launch(status=404, project="other")["code"], "not-found")
        for fields, detail in (({"agent": "sh -c x"}, "agent-missing"), ({"agent": None}, "agent-missing"),
                               ({"label": "two\nlines"}, "bad-label"), ({"label": 5}, "bad-label"), ({"request_id": None}, "bad-id")):
            with self.subTest(fields=fields):
                self.assertEqual(self.launch(status=400, **fields)["detail_code"], detail)
        self.assertEqual(self.fake.calls("session.create"), [])

    def test_n3_a_session_outside_the_project_needs_confirmation(self):
        outside = self.fake.add_session("planning", ["/work/elsewhere"])["session_id"]
        refused = self.attach(outside, 409)
        self.assertEqual((refused["code"], refused["detail_code"]), ("conflict", "outside-project"))
        self.assertEqual(self.attach(outside, 409, confirm_outside="yes")["detail_code"], "outside-project")
        bound = self.attach(outside, confirm_outside=True)
        inside = self.fake.add_session("planning", [self.inside])["session_id"]
        self.post(f"/api/sessions/{bound['id']}/relink", {"host": fake_rex.HOST, "session_id": GONE}, 404)
        moved = self.post(f"/api/sessions/{bound['id']}/relink", {"host": fake_rex.HOST, "session_id": inside})["session"]
        self.assertEqual((moved["id"], moved["session_id"]), (bound["id"], inside))

    def test_n3_another_session_does_not_keep_the_launched_agent(self):
        bound = self.launch()
        inside = self.fake.add_session("planning", [self.inside])["session_id"]
        for session_id, agent in ((bound["session_id"], "claude-code"), (inside, None)):
            got = self.post(f"/api/sessions/{bound['id']}/relink", {"host": fake_rex.HOST, "session_id": session_id,
                                                                   "confirm_outside": True})["session"]
            self.assertEqual(got["agent"], agent)

    def test_n5_show_is_only_for_this_machine(self):
        self.fake.server(clients=[{"client_id": "client:1", "connection_state": "connected", "info": {"kind": "app"}}])
        self.fake.add_host("studio", ENDPOINT, OTHER_HOST)
        far = self.attach(self.fake.add_session(endpoint=ENDPOINT)["session_id"], host=OTHER_HOST, confirm_outside=True)
        near = self.launch()
        show = f"/api/sessions/{near['id']}/show"
        self.assertEqual(self.post(show), {"shown": True, "reason": None})
        config.set_origin(test_studio_server.ORIGIN)
        self.assertEqual(self.post(show, status=403, Host="studio.example.net", Origin=test_studio_server.ORIGIN)["code"], "refused")
        self.post(f"/api/sessions/{far['id']}/show", status=403)
        self.assertEqual(len(self.fake.calls("session.select")), 1)
        self.fake.fault("session.select", exit=1, stderr="Error: Remote Control is off in this app")
        self.assertEqual(self.post(show), {"shown": False, "reason": "Remote Control is off in this app"})

    def test_n5_forgetting_is_explicit_and_leaves_the_session(self):
        bound = self.launch()
        self.fake.server(sessions=[])
        self.assertEqual(self.get_session(bound)["state"]["state"], "gone")
        self.linker.link_new()
        self.assertEqual(len(self.get_json("/api/sessions")["sessions"]), 1)
        self.assertEqual(self.post(f"/api/sessions/{bound['id']}/forget"), {"forgotten": bound["id"]})
        self.assertEqual(self.get_json("/api/sessions"), {"sessions": []})
        self.post(f"/api/sessions/{bound['id']}/forget", status=404)

    def test_n6_only_a_session_link_is_saved(self):
        bound = self.launch()
        for url in ("https://example.com", "javascript:alert(1)", None):
            self.assertEqual(self.post(f"/api/sessions/{bound['id']}/link", {"url": url}, 400)["detail_code"], "bad-link")
        link = "rex://session/" + bound["session_id"][8:]
        got = self.post(f"/api/sessions/{bound['id']}/link", {"url": link})["session"]
        self.assertEqual((got["link"], got["link_checked"]), (link, True))

    def filled(self, pattern):
        """A route's address with something in the place of each parameter."""
        path = pattern.replace("<project>", self.project).replace("<name>", test_studio_server.NAME)
        return re.sub(r"<[^>]*>", "x", path)

    def test_n7_every_post_refuses_other_sites(self):
        posts = [r for r in server.routes() if r.method == "POST"]
        self.assertGreaterEqual(len(posts), 11)
        for r in posts:
            for headers in ({"Origin": "http://evil.example"}, {"Origin": None}, {"X_Quasar_Studio": None}):
                with self.subTest(route=r.pattern, headers=headers):
                    self.assertRefused(self.ask("POST", self.filled(r.pattern), **headers), 403, "refused")
        self.assertEqual(self.fake.calls(), [])
        self.get_json("/api/projects")   # still signed in

    def test_n7_every_route_refuses_an_expired_session(self):
        self.get_json("/api/projects")
        self.now += 31 * test_studio_server.DAY
        table = [r for r in server.routes() if (r.method, r.pattern) not in server.PUBLIC]
        self.assertEqual(len(table), len(server.routes()) - 2)
        self.assertGreaterEqual(len(table), 19)
        for r in table:
            with self.subTest(route=f"{r.method} {r.pattern}"):
                self.assertRefused(self.ask(r.method, self.filled(r.pattern)), 401, "signed-out")
        self.assertEqual(self.fake.calls(), [])


class LinkingTests(SessionsCase, test_studio_server.ServerCase):
    def test_n4_a_nebula_is_linked_by_the_terminal_it_names(self):
        bound = self.launch()
        self.planned("retry-uploads", bound["session_id"])
        self.linker.link_new()
        got = self.session_of("retry-uploads")
        self.assertEqual((got["session"]["id"], got["origin"], got["session"]["nebulas"]), (bound["id"], None, ["retry-uploads"]))
        self.planned("second", bound["session_id"])
        self.linker.link_new()
        self.assertEqual(self.get_session(bound)["nebulas"], ["retry-uploads", "second"])

    def test_n4_without_a_record_a_new_nebula_is_only_offered(self):
        self.planned("older", made=3600)
        bound = self.launch()
        self.planned("newer")
        for name, record in (("damaged", "{"), ("odd", '{"rex_block": "block:x"}'), ("list", "[]")):
            (self.planned(name).dir / "origin.json").write_text(record)
        elsewhere = self.fake.add_session("other", [self.inside])
        self.planned("recorded", elsewhere["session_id"])
        self.linker.link_new()
        got = self.get_session(bound)
        self.assertEqual((got["nebulas"], got["offered"]), ([], ["damaged", "list", "newer", "odd"]))
        self.assertEqual(self.post(f"/api/sessions/{bound['id']}/nebula", {"nebula": "newer"})["session"]["offered"],
                         ["damaged", "list", "odd"])
        for name, status in (("no-such", 404), ("../x", 404), (None, 404)):
            self.post(f"/api/sessions/{bound['id']}/nebula", {"nebula": name}, status)

    def test_n4_an_unbound_origin_is_offered_and_not_attached(self):
        own = self.fake.add_session("by-hand", [self.inside])
        self.planned("by-hand", own["session_id"])
        self.launch()
        self.linker.link_new()
        self.assertEqual(self.session_of("by-hand"), {
            "session": None, "origin": {"session_id": own["session_id"], "label": "by-hand"}})
        self.assertEqual(len(self.store.all()), 1)
        # Attached after its nebula exists, whatever the age of the nebula.
        bound = self.attach(own["session_id"])
        self.linker.link_new()
        self.assertEqual(self.session_of("by-hand")["session"]["id"], bound["id"])

    def test_n4_a_link_the_person_changed_stays(self):
        first, second = self.launch("r-1"), self.launch("r-2")
        self.planned("moved", first["session_id"])
        self.linker.link_new()
        self.post(f"/api/sessions/{second['id']}/nebula", {"nebula": "moved"})
        for linking in (self.linker, self.new_linker()):   # also after a restart of Studio
            linking.link_new()
            self.assertEqual(self.session_of("moved")["session"]["id"], second["id"])
        self.assertEqual(self.get_session(first)["nebulas"], [])
        # The person was faster than a look that had begun.
        self.store.adopt_nebula(first["id"], "moved", first["session_id"])
        self.assertEqual(self.session_of("moved")["session"]["id"], second["id"])

    def test_n4_a_session_that_was_relinked_meanwhile_adopts_nothing(self):
        bound = self.launch()
        other = self.fake.add_session("other", [self.inside])["session_id"]
        self.store.relink(bound["id"], None, other)
        self.store.adopt_nebula(bound["id"], "retry-uploads", bound["session_id"])
        self.assertEqual(self.get_session(bound)["nebulas"], [])

    def test_n4_after_a_restart_new_nebulas_are_still_found(self):
        bound = self.launch()
        self.planned("while-stopped", bound["session_id"])
        restarted = sessions.Sessions(self.server.services.rex, self.store.path)
        linker.Linker(self.server.services.rex, restarted).link_new()
        self.assertEqual(self.get_session(bound)["nebulas"], ["while-stopped"])

    def test_n4_another_projects_nebula_stays_apart(self):
        bound = self.launch()
        repo = self.repo.parent / "billing"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, stdin=subprocess.DEVNULL)
        other = config.add_project(repo)["id"]
        self.planned("invoices", bound["session_id"], repo=repo)
        self.linker.link_new()
        self.assertEqual(self.get_session(bound)["nebulas"], [])
        self.assertEqual(self.session_of("invoices", other)["origin"]["session_id"], bound["session_id"])

    def test_n4_rex_is_asked_about_a_strangers_terminal_only_now_and_then(self):
        self.launch()
        stranger = self.fake.add_session("stranger", [self.inside])["session_id"]
        self.planned("theirs", stranger)
        for _ in range(3):
            self.linker.link_new()
        self.assertEqual(len(self.fake.calls("block inspect")), 1)
        self.now_linking += linker.ASK_AGAIN
        self.linker.link_new()
        self.assertEqual(len(self.fake.calls("block inspect")), 2)

    def test_n4_linking_outlasts_what_cannot_be_read(self):
        bound = self.launch()
        self.planned("later", bound["session_id"])
        self.fake.server(running=False)
        self.linker.link_new()
        self.fake.server(running=True)
        whole = self.store.path.read_text()
        self.store.path.write_text("{")
        self.linker.link_new()
        self.store.path.write_text(whole)
        with mock.patch.object(state, "nebula_folders", side_effect=PermissionError):
            self.linker.link_new()
        self.assertEqual(self.get_session(bound)["nebulas"], [])
        self.linker.link_new()
        self.assertEqual(self.get_session(bound)["nebulas"], ["later"])

    def test_n4_the_watch_looks_until_it_is_stopped(self):
        self.assertEqual(linker.EVERY, 2)
        bound, stopping = self.launch(), threading.Event()
        with mock.patch.object(linker, "EVERY", 0.02):
            watching = threading.Thread(target=self.linker.watch, args=(stopping,), daemon=True)
            watching.start()
            self.planned("watched", bound["session_id"])
            deadline = time.monotonic() + 20
            while not self.get_session(bound)["nebulas"] and time.monotonic() < deadline:
                time.sleep(0.05)
            stopping.set()
            watching.join(timeout=10)
        self.assertFalse(watching.is_alive())
        self.assertEqual(self.get_session(bound)["nebulas"], ["watched"])


class DemoTests(unittest.TestCase):
    def test_the_demo_shows_one_session_through_a_restart(self):
        done = subprocess.run([sys.executable, str(ROOT / "tests" / "studio_session_demo.py")], capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(set(re.findall(r"session:[0-9a-f-]{36}", done.stdout))), 1)
        self.assertNotIn("NO", done.stdout)


if __name__ == "__main__":
    unittest.main()
