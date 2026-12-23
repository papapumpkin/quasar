"""Tests for Studio's server, its sign-in and the `studio` command.

Run: python3 tests/run.py test_studio_server"""

import concurrent.futures
import contextlib
import hashlib
import http.client
import http.server
import io
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_rex  # noqa: E402
import test_quasar  # noqa: E402
import test_studio_state  # noqa: E402
from quasar_core import cli  # noqa: E402
from quasar_core import core  # noqa: E402
from quasar_core.studio import StudioError  # noqa: E402
from quasar_core.studio import auth  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import revisions  # noqa: E402
from quasar_core.studio import rex  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import service  # noqa: E402
from quasar_core.studio import sessions  # noqa: E402
from quasar_core.studio import state  # noqa: E402
from quasar_core.studio import store  # noqa: E402

NAME = test_studio_state.NAME
ORIGIN = "https://studio.example.net"
NONCE = "0123456789abcdef"
DEEP = "[" * 200_000
DAY = 24 * 3600
AGENTS = {"claude-code": {"label": "Claude Code", "argv": ["sh", "/quasar:nebula"]},
          "codex": {"label": "Codex", "argv": ["sh", "$quasar:nebula"]}}


class ServerCase(test_studio_state.StudioFixture):
    """The retry-policy nebula behind a Studio server in this process, at a clock the test sets,
    with a fake Rex."""

    def setUp(self):
        super().setUp()
        self.now = 1_800_000_000.0
        self.auth = auth.Auth(clock=lambda: self.now)
        self.fake = fake_rex.install(self.repo.parent / "fake-rex")
        self.server = self.serve()
        self.cookie = "quasar_studio=" + self.auth.sign_in(self.auth.new_code())

    def serve(self):
        provider = rex.Rex(self.fake.program, agents=AGENTS)
        services = types.SimpleNamespace(
            config=config, auth=self.auth, snapshots=self.snapshots, rex=provider,
            sessions=sessions.Sessions(provider, store.studio_home() / "sessions.json"),
            revisions=revisions.Revisions(self.snapshots),
            secret="the secret of this test")
        made = server.make_server(services)
        self.log = []
        made.log = self.log.append
        made.daemon_threads = False   # closing it waits for the answers under way, which use the test's files
        thread = threading.Thread(target=made.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (made.shutdown(), made.server_close(), thread.join()))
        self.port = made.server_port
        self.own = f"http://127.0.0.1:{self.port}"
        return made

    def ask(self, method, path, body=None, cookie=True, **headers):
        """One request as Studio's page sends it: (status, headers, body). A header given as
        None is left out; underscores stand for hyphens."""
        sent = {"Host": f"127.0.0.1:{self.port}"}
        if cookie:
            sent["Cookie"] = self.cookie if cookie is True else cookie
        if method == "POST":
            sent |= {"Origin": self.own, "Content-Type": "application/json", "X-Quasar-Studio": "1"}
            body = body if isinstance(body, bytes) else json.dumps({} if body is None else body).encode()
            sent["Content-Length"] = str(len(body))
        sent |= {name.replace("_", "-"): value for name, value in headers.items()}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        with contextlib.closing(connection):
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in sent.items():
                if value is not None:
                    connection.putheader(name, value)
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, response.headers, response.read()

    def raw(self, data):
        """What the server answers to these bytes, until it closes the connection."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            return b"".join(iter(lambda: s.recv(65536), b""))

    def assertRefused(self, answer, status, code):
        got, headers, body = answer
        data = json.loads(body)
        self.assertEqual((got, data["code"], sorted(data)), (status, code, ["code", "error"]), data)
        self.assertEqual(headers["Cache-Control"], "no-store")
        return data["error"]

    def get_json(self, path, **kwargs):
        status, _, body = self.ask("GET", path, **kwargs)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def login(self, code, **headers):
        return self.ask("POST", "/api/login", {"code": code}, cookie=False, **headers)


class RequestTests(ServerCase):
    def test_s1_binds_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        with self.assertRaises(TypeError):
            server.make_server(self.server.services, 0, "0.0.0.0")
        _, out = self.parse("studio", "start", "--help")
        self.assertEqual(sorted(set(re.findall(r"--[a-z-]+", out))),
                         ["--foreground", "--help", "--no-open", "--port"])
        for option in ("--host", "--bind", "--address"):
            self.assertEqual(self.parse("studio", "start", option, "0.0.0.0")[0], 2)

    def parse(self, *argv):
        """How the command line ends the program on these arguments: (status, output)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            with self.assertRaises(SystemExit) as caught:
                cli.build_parser().parse_args(argv)
        return caught.exception.code, out.getvalue()

    def test_s2_every_route_but_login_and_identity_needs_a_session(self):
        table = server.routes()
        self.assertGreaterEqual(len(table), 6)
        asked = 0
        for r in table:
            if (r.method, r.pattern) in (("POST", "/api/login"), ("GET", "/api/identity")):
                continue
            path = r.pattern.replace("<project>", self.project).replace("<name>", NAME)
            path = re.sub(r"<[^>]*>", "x", path)
            for cookie in (False, "quasar_studio=wrong", "quasar_studio=", "other=1"):
                with self.subTest(route=f"{r.method} {r.pattern}", cookie=cookie):
                    answer = self.ask(r.method, path, cookie=cookie)
                    self.assertRefused(answer, 401, "signed-out")
                    for secret in (self.project, NAME, str(self.repo)):
                        self.assertNotIn(secret, answer[2].decode())
            asked += 1
        self.assertEqual(asked, len(table) - 2)
        self.assertRefused(self.ask("GET", "/api/nothing", cookie=False), 401, "signed-out")
        self.assertEqual(self.get_json(f"/api/identity?nonce={NONCE}", cookie=False)["proof"],
                         server.identity_proof("the secret of this test", NONCE))

    def test_s2_cookie_flags_and_both_ways_of_signing_in(self):
        config.set_origin(ORIGIN)
        status, headers, _ = self.login(self.auth.new_code())
        self.assertEqual(status, 200)
        plain = headers["Set-Cookie"].split("; ")
        status, headers, _ = self.login(self.auth.new_code(), Host="studio.example.net", Origin=ORIGIN)
        self.assertEqual(status, 200)
        secure = headers["Set-Cookie"].split("; ")
        for parts in (plain, secure):
            for flag in ("HttpOnly", "SameSite=Strict", "Path=/"):
                self.assertIn(flag, parts)
        self.assertNotIn("Secure", plain)
        self.assertIn("Secure", secure)
        self.assertEqual(len(self.get_json("/api/projects", cookie=plain[0])["projects"]), 1)
        got = self.get_json("/api/projects", cookie=secure[0], Host="studio.example.net")
        self.assertEqual(len(got["projects"]), 1)
        # A cookie of the same name set by another local server doesn't hide ours.
        self.get_json("/api/projects", cookie=f"quasar_studio=theirs; {plain[0]}")

    def test_s2_the_origin_decides_when_the_proxy_shares_the_loopback_name(self):
        config.set_origin(f"https://localhost:{self.port}")
        host = f"localhost:{self.port}"
        for origin, secure in ((f"https://{host}", True), (f"http://{host}", False)):
            _, headers, _ = self.login(self.auth.new_code(), Host=host, Origin=origin)
            self.assertEqual("; Secure" in headers["Set-Cookie"], secure, origin)

    def test_s4_foreign_hosts_are_refused(self):
        for host in ("evil.example", "127.0.0.1", f"127.0.0.1:{self.port + 1}", "studio.example.net",
                     f"evil.example:{self.port}", "", None):
            with self.subTest(host=host):
                for path in ("/", "/api/projects", f"/api/identity?nonce={NONCE}"):
                    self.assertRefused(self.ask("GET", path, Host=host), 403, "refused")
        self.get_json("/api/projects", Host=f"localhost:{self.port}")
        config.set_origin(ORIGIN + ":8443")
        self.assertRefused(self.ask("GET", "/", Host="studio.example.net"), 403, "refused")
        self.get_json("/api/projects", Host="studio.example.net:8443")
        twice = f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nHost: evil.example\r\n\r\n"
        self.assertIn(b" 403 ", self.raw(twice.encode()).split(b"\r\n")[0])

    def test_s4_a_post_needs_origin_json_and_the_studio_header(self):
        config.set_origin(ORIGIN)
        wrong = [{"Origin": None}, {"Origin": "http://evil.example"}, {"Origin": "null"}, {"Origin": ORIGIN},
                 {"Origin": f"http://localhost:{self.port}"}, {"Host": "studio.example.net"},
                 {"Content_Type": None}, {"Content_Type": "text/plain"}, {"Content_Type": "application/jsonx"},
                 {"X_Quasar_Studio": None}, {"X_Quasar_Studio": "2"}]
        for headers in wrong:
            with self.subTest(headers=headers):
                self.assertRefused(self.ask("POST", "/api/logout", **headers), 403, "refused")
                code = self.auth.new_code()
                self.assertRefused(self.login(code, **headers), 403, "refused")
        self.assertRefused(self.ask("GET", "/api/projects", Origin="http://evil.example"), 403, "refused")
        self.get_json("/api/projects")   # still signed in: no refused logout took effect
        self.assertEqual(self.ask("POST", "/api/logout", Content_Type="application/json; charset=utf-8")[0], 200)

    def test_s5_an_ended_session_is_refused_at_once(self):
        def refused():
            self.assertRefused(self.ask("GET", "/api/projects"), 401, "signed-out")
            self.assertRefused(self.ask("POST", "/api/logout"), 401, "signed-out")
        self.get_json("/api/projects")
        status, headers, _ = self.ask("POST", "/api/logout")
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        refused()
        self.cookie = "quasar_studio=" + self.auth.sign_in(self.auth.new_code())
        self.get_json("/api/projects")
        self.now += 30 * DAY
        refused()

    def test_s6_unknown_projects_paths_and_names(self):
        inside = store.studio_home() / "config.json"
        self.assertTrue(inside.exists())
        for path in ("/api/nebulas?project=other", "/api/nebulas?project=", f"/api/nebulas/other/{NAME}",
                     f"/api/nebulas/{self.project}/no-such", f"/api/nebulas/..%2F{self.project}/{NAME}",
                     "/api/nothing", "/api", "/nothing.js", "/index.htm", "/web/app.js",
                     "/../server.py", "/%2e%2e/server.py", "/..%2fserver.py", "/..%5cserver.py", "/app.js%00",
                     "/%61pp.js", "/app.js/", "/./app.js", "//app.js/../server.py", "/api/%ff",
                     "/api/projects/../../server.py", "http://127.0.0.1/app.js"):
            with self.subTest(path=path):
                self.assertRefused(self.ask("GET", path), 404, "not-found")
        for name in ("..%2F..%2Fetc", "%2e%2e", "Upper", "a%00b", "audits", "a%0a", ".hidden"):
            with self.subTest(name=name):
                self.assertRefused(self.ask("GET", f"/api/nebulas/{self.project}/{name}"), 400, "invalid")
        self.assertEqual(sorted(server.STATIC), sorted(p.name for p in server.WEB.iterdir()))

    def test_s7_every_response_has_the_security_headers(self):
        answers = [self.ask("GET", "/" + name, cookie=False) for name in ("", *server.STATIC)]
        self.assertEqual([a[0] for a in answers], [200] * len(answers))
        data = [self.ask("GET", "/api/projects"), self.ask("GET", "/api/projects", cookie=False),
                self.ask("GET", "/nothing"), self.ask("GET", "/", Host="evil.example"),
                self.ask("PUT", "/api/projects"), self.ask("HEAD", "/"), self.login("wrong"),
                self.ask("POST", "/api/logout", b"x" * 200_001)]
        nebula = f"/api/nebulas/{self.project}/{NAME}"
        whole = self.ask("GET", nebula)
        data += [whole, self.ask("GET", nebula, If_None_Match=whole[1]["ETag"])]
        self.assertEqual([a[0] for a in data], [200, 401, 404, 403, 400, 400, 401, 413, 200, 304])
        for _, headers, _ in answers + data:
            policy = dict(part.split(" ", 1) for part in headers["Content-Security-Policy"].split("; "))
            self.assertEqual(policy, {
                "default-src": "'none'", "script-src": "'self'", "style-src": "'self'", "img-src": "'self'",
                "connect-src": "'self'", "base-uri": "'none'", "form-action": "'none'",
                "frame-ancestors": "'none'"})
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertEqual({headers["Cache-Control"] for _, headers, _ in data}, {"no-store"})
        for broken in (b"GET /\r\n", b"NONSENSE\r\n\r\n", b"GET / HTTP/x\r\n\r\n", b"GET / HTTP/3.0\r\n\r\n",
                       b"GET /" + b"a" * 70_000 + b" HTTP/1.1\r\n\r\n"):
            with self.subTest(request=broken[:20]):
                answer = self.raw(broken)
                self.assertTrue(answer.startswith(b"HTTP/1.0 400 "), answer[:80])
                self.assertIn(b"\r\nContent-Security-Policy: default-src 'none'", answer)

    def test_s8_body_limits(self):
        fits = b'{"code": "' + b"x" * (200_000 - 12) + b'"}'
        self.assertEqual(len(fits), 200_000)
        self.assertRefused(self.ask("POST", "/api/login", fits), 401, "bad-code")
        self.assertRefused(self.ask("POST", "/api/login", fits + b" "), 413, "too-large")
        # The answer arrives although the server never wanted this body.
        self.assertRefused(self.ask("POST", "/api/login", b" " * 5_000_000), 413, "too-large")
        self.assertRefused(self.ask("POST", "/api/login", b" " * 5_000_000, Host="evil.example"), 403, "refused")
        for length, status, code in ((None, 400, "invalid"), ("-1", 400, "invalid"), ("ten", 400, "invalid"),
                                     ("+2", 400, "invalid"), ("1_0", 400, "invalid"), ("", 400, "invalid"),
                                     ("200001", 413, "too-large"), ("9" * 5000, 413, "too-large")):
            with self.subTest(length=length and length[:8]):
                self.assertRefused(self.ask("POST", "/api/login", b"{}", Content_Length=length), status, code)
        self.assertRefused(self.ask("POST", "/api/login", b"{}", Transfer_Encoding="chunked"), 400, "invalid")
        for body in (b"{", b"[1]", b"\xff", b"7"):
            with self.subTest(body=body):
                self.assertRefused(self.ask("POST", "/api/login", body), 400, "invalid")
        self.assertRefused(self.ask("POST", "/api/login", {"code": 5}), 400, "invalid")
        self.assertRefused(self.ask("POST", "/api/login", {"code": "\ud800"}), 401, "bad-code")

    def test_s8_a_slow_request_is_dropped_and_blocks_no_other(self):
        self.assertEqual(self.server.request_seconds, 10)
        self.server.request_seconds = 1.5
        head = (f"POST /api/login HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nOrigin: {self.own}\r\n"
                "Content-Type: application/json\r\nX-Quasar-Studio: 1\r\nContent-Length: 1000\r\n\r\n").encode()
        for start in (b"", b"GET / HT", head):
            with self.subTest(sent=start[:8]), socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:
                began = time.monotonic()
                s.sendall(start)
                self.get_json("/api/projects")
                self.assertLess(time.monotonic() - began, 1.5, "the other request had to wait")
                # A byte now and then doesn't buy more time.
                answer = None
                s.settimeout(0.2)
                while answer is None and time.monotonic() - began < 20:
                    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                        s.sendall(b"x")
                    try:
                        answer = s.recv(100)
                    except TimeoutError:
                        pass
                    except ConnectionResetError:
                        answer = b""
                self.assertEqual(answer, b"")
                self.assertGreater(time.monotonic() - began, 1.2)

    def test_s9_log_lines_hold_only_method_pattern_and_status(self):
        self.login(self.auth.new_code())
        self.login("wrong-code-xyz")
        self.ask("GET", f"/api/nebulas/{self.project}/{NAME}?q=private")
        self.ask("GET", "/private-path?private=1")
        self.ask("GET", "/app.js?private=1")
        self.ask("PRIVATE", "/")
        self.raw(b"private nonsense\r\n\r\n")
        with mock.patch.object(config, "projects", side_effect=RuntimeError("private")):
            self.assertRefused(self.ask("GET", "/api/projects"), 500, "internal")
        # A line is written before its answer is sent, so all are here by now.
        self.assertEqual(self.log, [
            "POST /api/login 200", "POST /api/login 401", "GET /api/nebulas/<project>/<name> 200", "GET - 404",
            "GET /app.js 200", "- - 400", "- - 400", "GET /api/projects 500"])

    def test_s9_a_broken_connection_prints_nothing(self):
        printed = io.StringIO()
        with contextlib.redirect_stderr(printed):
            try:
                raise RuntimeError("private")
            except RuntimeError:
                self.server.handle_error(None, ("127.0.0.1", 1))
        self.assertEqual(printed.getvalue(), "")

    def test_s14_etag_follows_the_nebula_and_the_server(self):
        path = f"/api/nebulas/{self.project}/{NAME}"
        status, headers, body = self.ask("GET", path)
        tag, got = headers["ETag"], json.loads(body)
        self.assertEqual((status, tag, got["nebula"]), (200, f'"{got["boot"]}-{got["seq"]}"', NAME))
        for known in (tag, f"W/{tag}", f'"other", {tag}'):
            status, headers, body = self.ask("GET", path, If_None_Match=known)
            self.assertEqual((status, headers["ETag"], body), (304, tag, b""))
        self.edit("nebula.md", "Make three", "Make two")
        status, headers, _ = self.ask("GET", path, If_None_Match=tag)
        edited = headers["ETag"]
        self.assertEqual((status, edited != tag), (200, True))
        with mock.patch.object(state, "BOOT", "another-boot"):   # a restarted server
            self.snapshots = state.Snapshots()
            self.serve()
            status, headers, _ = self.ask("GET", path, If_None_Match=edited)
        self.assertEqual((status, headers["ETag"] != edited), (200, True))

    def test_s14_each_code_has_its_status_and_body(self):
        expected = {"not-found": 404, "invalid": 400, "conflict": 409, "refused": 403, "unavailable": 503}
        for code, status in expected.items():
            with mock.patch.object(config, "projects", side_effect=StudioError(code, f"why {code}")):
                self.assertEqual(self.assertRefused(self.ask("GET", "/api/projects"), status, code), f"why {code}")
        with mock.patch.object(config, "projects", side_effect=core.QuasarError("private /work/x")):
            self.assertNotIn("private", self.assertRefused(self.ask("GET", "/api/projects"), 500, "internal"))

    def test_s14_a_missing_repository_hides_no_other(self):
        other = self.repo.parent / "other"
        shutil.copytree(self.repo, other, symlinks=True)
        gone = config.add_project(other)["id"]
        shutil.rmtree(other)
        got = self.get_json("/api/nebulas")
        self.assertEqual([row["nebula"] for row in got["nebulas"]], [NAME])
        self.assertEqual([u["project"] for u in got["unavailable"]], [gone])
        self.assertIn("other", got["unavailable"][0]["reason"])
        self.assertEqual(self.get_json(f"/api/nebulas?project={gone}")["nebulas"], [])
        self.assertEqual(self.get_json(f"/api/nebulas?project={self.project}")["unavailable"], [])
        self.assertRefused(self.ask("GET", f"/api/nebulas/{gone}/{NAME}"), 503, "unavailable")
        self.assertEqual(self.get_json("/api/projects")["projects"],
                         [{"id": self.project, "label": "repo"}, {"id": gone, "label": "other"}])

    def test_s15_extremely_nested_json_is_damage(self):
        path = f"/api/nebulas/{self.project}/{NAME}"
        # Python's parser gives up on the first; the second parses, and copying it would fail.
        for deep in (DEEP, "[" * 3000 + "]" * 3000):
            self.put("comments.json", '{"comments": ' + deep)
            self.put("ledger.jsonl", deep + "\n")
            parts = {d["part"] for d in self.get_json(path)["degraded"]}
            self.assertEqual(parts, {"comments", "ledger"})
            self.assertEqual(len(self.get_json("/api/nebulas")["nebulas"]), 1)
            saved = self.put("state.json", deep)
            self.assertIn("state.json", self.get_json(path)["stale"]["reason"])
            self.assertEqual(len(self.get_json("/api/nebulas")["nebulas"]), 1)
            saved.unlink()
            self.get_json(path)
        self.assertRefused(self.ask("POST", "/api/login", DEEP[:199_000].encode()), 400, "invalid")
        self.assertRefused(self.ask("POST", "/api/login", b'{"code": ' + b"[" * 3000 + b"]" * 3000 + b"}"),
                           400, "invalid")

    def test_routes_are_registered_once_and_under_api(self):
        for method, pattern in (("GET", "/api/projects"), ("GET", "/other"), ("PUT", "/api/new")):
            with self.assertRaises(ValueError):
                server.route(method, pattern, lambda request: None)


class SignInTests(ServerCase):
    def test_s3_a_code_works_once(self):
        code = self.auth.new_code()
        self.assertGreaterEqual(len(code) * 6, 128)
        self.assertEqual(self.login(code)[0], 200)
        self.assertRefused(self.login(code), 401, "bad-code")

    def test_s3_two_requests_at_once_get_one_session(self):
        for _ in range(5):
            code = self.auth.new_code()
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                statuses = sorted(a[0] for a in pool.map(lambda _: self.login(code), range(4)))
            self.assertEqual(statuses.count(200), 1, statuses)
            self.now += 60   # past the limit on wrong codes

    def test_s3_a_code_expires_after_ten_minutes(self):
        early, late = self.auth.new_code(), self.auth.new_code()
        self.now += 599
        self.assertEqual(self.login(early)[0], 200)
        self.now += 1
        self.assertRefused(self.login(late), 401, "bad-code")

    def test_s3_many_wrong_codes_slow_down_but_a_valid_one_works(self):
        for _ in range(10):
            self.assertRefused(self.login("wrong"), 401, "bad-code")
        self.assertRefused(self.login("wrong"), 429, "slow-down")
        self.assertEqual(self.login(self.auth.new_code())[0], 200)
        self.assertRefused(self.login("wrong"), 429, "slow-down")
        self.now += 60
        self.assertRefused(self.login("wrong"), 401, "bad-code")

    def test_only_hashes_are_stored_privately(self):
        code = self.auth.new_code()
        path = store.studio_home() / "auth.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        text = path.read_text()
        token = self.cookie.partition("=")[2]
        for secret in (code, token):
            self.assertNotIn(secret, text)
            self.assertIn(hashlib.sha256(secret.encode()).hexdigest(), text)

    def test_a_session_lasts_while_used_and_is_written_hourly(self):
        path = store.studio_home() / "auth.json"
        token = self.cookie.partition("=")[2]
        before = path.stat().st_ino
        self.now += 3599
        self.assertTrue(self.auth.signed_in(token))
        self.assertEqual(path.stat().st_ino, before)
        self.now += 1
        self.assertTrue(self.auth.signed_in(token))
        self.assertNotEqual(path.stat().st_ino, before)
        for _ in range(3):
            self.now += 29 * DAY
            self.assertTrue(self.auth.signed_in(token))
        self.now += 30 * DAY
        self.assertFalse(self.auth.signed_in(token))

    def test_damaged_sign_in_data_admits_nobody(self):
        path = store.studio_home() / "auth.json"
        for text in ("{", "[]", '{"codes": {}}', '{"codes": {}, "sessions": {"a": "b"}}', DEEP):
            path.write_text(text)
            self.assertRefused(self.ask("GET", "/api/projects"), 503, "unavailable")
        self.auth.sign_out_all()
        self.assertRefused(self.ask("GET", "/api/projects"), 401, "signed-out")


class OriginTests(test_quasar.Fixture):
    def test_only_a_bare_https_origin_is_saved(self):
        for url in ("http://studio.example.net", ORIGIN + "/", ORIGIN + "/x", ORIGIN + "?a", ORIGIN + "#",
                    "https://me@studio.example.net", "https://", "studio.example.net", ORIGIN + ":0",
                    ORIGIN + ":70000", ORIGIN + ":", ORIGIN + "\n", "https://a b", "https://\u017ftudio.example"):
            with self.subTest(url=url), self.assertRaises(StudioError) as caught:
                config.set_origin(url)
            self.assertEqual(caught.exception.code, "invalid")
        self.assertIsNone(config.load()["origin"])
        for url, saved in ((ORIGIN, ORIGIN), ("HTTPS://Studio.Example.net:443", ORIGIN),
                           (ORIGIN + ":8443", ORIGIN + ":8443"), ("https://[::1]:8443", "https://[::1]:8443")):
            self.assertEqual(config.set_origin(url), saved)
            self.assertEqual(config.load()["origin"], saved)
        config.set_origin(None)
        self.assertIsNone(config.load()["origin"])

    def test_damaged_settings_are_reported(self):
        config.set_port(5000)
        path = store.studio_home() / "config.json"
        for change in ({"port": "80"}, {"port": 0}, {"origin": "http://x"}, {"origin": 5}):
            path.write_text(json.dumps(change))
            with self.assertRaises(StudioError) as caught:
                config.load()
            self.assertEqual(caught.exception.code, "unavailable")


class OtherProgram(http.server.BaseHTTPRequestHandler):
    """Another web server on the port, which claims to be Studio."""

    def do_GET(self):
        body = json.dumps({"version": "2.0.0", "proof": "0" * 64}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class CommandTests(test_studio_state.StudioFixture):
    """The command with a real detached server, on a free port."""

    def setUp(self):
        super().setUp()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        if service.running():
            service.stop()   # returns once it has ended, so nothing writes to the folder being removed

    def studio(self, *argv, code=0):
        got, out = self.run_cli("studio", *argv)
        self.assertEqual(got, code, out)
        return out

    def start(self, *argv):
        """Start the server: (its origin, a code of the printed link)."""
        out = self.studio("start", "--no-open", *(argv or ("--port", "0")))
        found = re.search(r"(http://127\.0\.0\.1:\d+)/#login=(\S+)", out)
        self.assertTrue(found, out)
        return found.groups()

    def ask(self, origin, path, body=None, cookie=None, host=None):
        netloc = origin.partition("://")[2]
        connection = http.client.HTTPConnection(netloc, timeout=30)
        headers = {"Cookie": cookie} if cookie else {}
        if host:
            headers["Host"] = host
        if body is not None:
            headers |= {"Content-Type": "application/json", "Origin": origin, "X-Quasar-Studio": "1"}
        with contextlib.closing(connection):
            connection.request("POST" if body is not None else "GET", path,
                               None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            return response.status, response.headers, json.loads(response.read() or b"null")

    def sign_in(self, origin, code):
        status, headers, _ = self.ask(origin, "/api/login", {"code": code})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";")[0]

    def other_program(self, address="127.0.0.1", handler=OtherProgram):
        other = http.server.HTTPServer((address, 0), handler)
        thread = threading.Thread(target=other.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (other.shutdown(), other.server_close(), thread.join()))
        return other.server_port

    def record(self, **changes):
        info = {"pid": os.getpid(), "port": 1, "secret": "s", "started": "2026-12-01T10:00:00Z", **changes}
        store.write_json("server.json", info)

    def test_s9_the_log_is_private_and_holds_no_link(self):
        origin, code = self.start()
        cookie = self.sign_in(origin, code)
        self.ask(origin, "/api/projects?private=1", cookie=cookie)
        self.studio("link")
        log = store.studio_home() / "studio.log"
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
        lines = log.read_text().splitlines()
        self.assertIn("GET /api/projects 200", lines)
        self.assertEqual([x for x in lines if not re.fullmatch(r"(GET|POST) /api/[a-z]+ \d{3}", x)], [])
        self.assertEqual({stat.S_IMODE(f.stat().st_mode) for f in store.studio_home().iterdir()}, {0o600})

    def test_s9_a_log_that_was_readable_is_made_private(self):
        store.made_home()
        log = store.studio_home() / "studio.log"
        log.write_text("old")
        log.chmod(0o644)
        self.start()
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)

    def test_s9_a_long_log_starts_again(self):
        path = self.repo.parent / "log"
        with open(path, "a") as f, contextlib.redirect_stderr(f), mock.patch.object(service, "MAX_LOG", 30):
            for n in range(10):
                service._write_log(f"GET /api/x {n}")
        self.assertLess(path.stat().st_size, 60)
        self.assertTrue(path.read_text().endswith("GET /api/x 9\n"))

    def test_s10_start_twice_keeps_one_server(self):
        origin, _ = self.start()
        pid = service.running()["pid"]
        again, code = self.start("--port", "0")
        self.assertEqual((again, service.running()["pid"]), (origin, pid))
        self.sign_in(origin, code)
        port = int(origin.rpartition(":")[2])
        self.assertIn(f"runs on port {port} already", self.studio("start", "--port", str(port + 1), code=1))
        self.assertEqual(config.load()["port"], 47800)   # neither 0 nor a refused port is saved
        self.assertIn(f"at {origin}/", self.studio("status"))
        self.assertIn("stopped", self.studio("stop"))
        self.assertFalse(service.alive(pid))
        self.assertFalse((store.studio_home() / "server.json").exists())
        self.assertIn("not running", self.studio("stop"))
        self.assertIn("isn't running", self.studio("status", code=1))
        self.assertIn("studio start", self.studio("link", code=1))

    def test_s10_two_starts_at_once_make_one_server(self):
        argv = [sys.executable, str(core.ENTRY_SCRIPT), "studio", "start", "--no-open", "--port", "0"]
        both = [subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True) for _ in range(2)]
        outs = [p.communicate(timeout=120)[0] for p in both]
        self.assertEqual([p.returncode for p in both], [0, 0])
        self.assertEqual(len({out.splitlines()[0] for out in outs}), 1, outs)

    def test_s10_the_chosen_port_is_saved(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        origin, _ = self.start("--port", str(port))
        self.assertEqual((origin, config.load()["port"]), (f"http://127.0.0.1:{port}", port))
        self.studio("stop")
        self.assertEqual(self.start("--no-open")[0], origin)

    def test_s10_a_port_taken_by_another_program(self):
        quiet = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(quiet.close)
        for port in (quiet.getsockname()[1], self.other_program(), self.other_program("0.0.0.0")):
            with self.subTest(port=port):
                out = self.studio("start", "--no-open", "--port", str(port), code=1)
                self.assertIn(f"port {port} is in use by another program", out)
                self.assertNotIn("Traceback", out)
                self.assertEqual(config.load()["port"], 47800)
                self.assertIsNone(service.running())

    def test_s10_stop_leaves_a_process_that_does_not_prove_itself(self):
        sleeper = subprocess.Popen(["sleep", "300"], stdin=subprocess.DEVNULL)
        self.addCleanup(lambda: (sleeper.kill(), sleeper.wait()))
        for port in (self.other_program(), 1):
            self.record(pid=sleeper.pid, port=port)
            self.assertIn("left alone", self.studio("stop", code=1))
            self.assertIn("doesn't prove", self.studio("status", code=1))
            self.assertIn("isn't running", self.studio("link", code=1))
            self.assertIn("left alone", self.studio("uninstall", "--yes", code=1))
            self.assertIsNone(sleeper.poll())
            self.assertTrue((store.studio_home() / "server.json").exists())
        for text in ("{", "[]", '{"pid": -1, "port": 1, "secret": "s", "started": "x"}', DEEP):
            (store.studio_home() / "server.json").write_text(text)
            self.assertIn("not running", self.studio("stop"))

    def test_s11_commands_take_effect_in_a_running_server(self):
        origin, code = self.start()
        cookie = self.sign_in(origin, code)

        def projects():
            return [p["id"] for p in self.ask(origin, "/api/projects", cookie=cookie)[2]["projects"]]
        self.assertEqual(projects(), [self.project])
        other = self.repo.parent / "other"
        shutil.copytree(self.repo, other, symlinks=True)
        self.studio("add", str(other), "--label", "Billing")
        self.assertEqual(projects(), [self.project, "billing"])
        self.assertIn("billing\tBilling\t", self.studio("projects"))
        self.studio("remove", self.project)
        self.assertEqual(projects(), ["billing"])
        self.studio("add")   # the current repository
        self.assertEqual(projects(), ["billing", self.project])
        self.assertEqual(self.ask(origin, "/api/projects", cookie=cookie, host="studio.example.net")[0], 403)
        self.studio("origin", ORIGIN)
        self.assertEqual(self.studio("origin").strip(), ORIGIN)
        self.assertEqual(self.ask(origin, "/api/projects", cookie=cookie, host="studio.example.net")[0], 200)
        links = self.studio("link").split()
        self.assertEqual([x.partition("/#login=")[0] for x in links], [origin, ORIGIN])
        self.sign_in(origin, links[0].partition("=")[2])
        self.studio("origin", "--clear")
        self.assertEqual(self.ask(origin, "/api/projects", cookie=cookie, host="studio.example.net")[0], 403)
        self.assertEqual(len(self.studio("link").split()), 1)
        self.studio("sign-out")
        self.assertEqual(self.ask(origin, "/api/projects", cookie=cookie)[0], 401)
        self.assertEqual(self.ask(origin, "/api/login", {"code": links[1].partition("=")[2]})[0], 401)

    def tree(self, *roots):
        return {str(p): p.read_bytes() for root in roots for p in root.rglob("*") if p.is_file()}

    def test_s12_uninstall_removes_only_studios_folder(self):
        origin, code = self.start()
        self.sign_in(origin, code)
        home = store.studio_home()
        others = [p for p in home.parent.iterdir() if p != home]
        before = self.tree(*others, self.repo)
        self.assertIn(f"{NAME}/nebula.md", "\n".join(before))
        out = self.studio("uninstall", code=1)
        for name in ("auth.json", "config.json", "server.json", "studio.log"):
            self.assertIn(name, out)
            self.assertTrue((home / name).exists())
        pid = service.running()["pid"]
        self.studio("uninstall", "--yes")
        self.assertFalse(home.exists())
        self.assertFalse(service.alive(pid))
        self.assertEqual(sorted(p for p in home.parent.iterdir()), sorted(others))
        self.assertEqual(self.tree(*others, self.repo), before)
        self.assertIn("nothing to remove", self.studio("uninstall"))
        self.studio("uninstall", "--yes")

    def test_s12_uninstall_refuses_a_symlink(self):
        home, elsewhere = store.studio_home(), self.repo.parent / "elsewhere"
        shutil.rmtree(home)
        elsewhere.mkdir()
        (elsewhere / "keep").write_text("x")
        home.symlink_to(elsewhere)
        for argv in ((), ("--yes",)):
            self.assertIn("symlink", self.studio("uninstall", *argv, code=1))
        self.assertTrue((elsewhere / "keep").exists())
        self.assertTrue(home.is_symlink())

    def test_s12_uninstall_refuses_a_server_its_record_does_not_lead_to(self):
        origin, _ = self.start()
        record = store.studio_home() / "server.json"
        saved = record.read_text()
        record.unlink()
        self.assertIn("a Studio server is running", self.studio("uninstall", "--yes", code=1))
        self.assertTrue((store.studio_home() / "config.json").exists())
        record.write_text(saved)   # so that the cleanup finds the server
        self.assertEqual(service.loopback(service.running()["port"]), origin)

    def test_the_browser_gets_the_link_and_the_terminal_only_the_address(self):
        with mock.patch("webbrowser.open", return_value=True) as opened:
            out = self.studio("start", "--port", "0")
            self.studio("start")
        links = [call.args[0] for call in opened.call_args_list]
        self.assertEqual(len(links), 2)
        origin, code = links[1].split("/#login=")
        self.assertIn(f"{origin}/\n", out)
        self.assertNotIn("#login=", out)
        self.sign_in(origin, code)

    def test_foreground_prints_its_link_and_stops_on_a_signal(self):
        proc = subprocess.Popen([sys.executable, str(core.ENTRY_SCRIPT), "studio", "start", "--foreground",
                                 "--port", "0"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        lines = [proc.stdout.readline(), proc.stdout.readline()]
        origin, code = re.search(r"(http://\S+)/#login=(\S+)", lines[1]).groups()
        self.sign_in(origin, code)
        self.assertFalse((store.studio_home() / "studio.log").exists())
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=30)
        self.assertEqual((proc.returncode, out), (0, "ok: Studio stopped\n"), err)
        self.assertNotIn("login=", err)
        self.assertFalse((store.studio_home() / "server.json").exists())


@unittest.skipUnless(test_quasar.CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
class PageTests(ServerCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.chrome = test_quasar.Chrome()
        cls.addClassCleanup(cls.chrome.close)

    def open(self, url):
        """A page that notes every content policy violation from its first moment."""
        page = test_quasar.LivePage(self, "about:blank")
        page.send("Page.enable")
        page.send("Page.addScriptToEvaluateOnNewDocument", {"source": (
            "window.violations = []; document.addEventListener('securitypolicyviolation', "
            "e => window.violations.push(e.violatedDirective));")})
        page.send("Page.navigate", {"url": url})
        return page

    def test_s13_a_sign_in_link_opens_the_inbox(self):
        page = self.open(auth.link(self.own, self.auth.new_code()))
        page.wait_for("document.querySelector('main .item') !== null")
        self.assertEqual(page.eval("location.href"), self.own + "/#/inbox")
        self.assertEqual(page.eval("document.querySelector('main .item strong').textContent"), self.get()["title"])
        self.assertEqual(page.eval("document.cookie"), "")
        self.assertEqual(page.eval("window.violations"), [])
        # The listener does notice: an inline style is refused.
        page.eval("document.body.setAttribute('style', 'color: red')")
        page.wait_for("window.violations.length > 0")

        page.eval("[...document.querySelectorAll('button')].find((b) => b.textContent === 'Sign out').click()")
        page.wait_for("document.querySelector('.signed-out') !== null")
        self.assertIn("quasar.py studio link", page.eval("document.body.textContent"))

    def test_s13_a_used_link_says_what_to_do(self):
        code = self.auth.new_code()
        self.auth.sign_in(code)
        page = self.open(auth.link(self.own, code))
        page.wait_for("document.querySelector('.signed-out') !== null")
        self.assertIn("wrong, used or expired", page.eval("document.body.textContent"))
        self.assertIn("quasar.py studio link", page.eval("document.body.textContent"))
        self.assertNotIn(code, page.eval("location.href"))


if __name__ == "__main__":
    unittest.main()
