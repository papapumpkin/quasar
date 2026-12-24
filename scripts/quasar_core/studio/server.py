"""Studio's web server: who may ask, the table of routes and the page's files.

It listens on 127.0.0.1 only. An HTTPS proxy in front of it is recognised by the origin the
person configured. Data needs a signed-in session. Modules add routes with `route`; those for
signing in and for reading projects and nebulas are at the end of this file."""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import io
import json
import re
import socket
import subprocess
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from quasar_core import ledger
from quasar_core import studio
from quasar_core import view
from quasar_core.studio import StudioError
from quasar_core.studio import store

MAX_BODY = 200_000         # bytes in a request's body
REQUEST_SECONDS = 10       # a request that hasn't arrived whole by then is dropped
SEND_SECONDS = 60          # the longest an answer may take to go out
COOKIE = "quasar_studio"
COOKIE_SECONDS = 400 * 24 * 3600   # the longest browsers keep one; auth.py ends a session sooner
WEB = Path(__file__).with_name("web")
SCRIPTS = ("api", "app", "approve", "attach", "changes", "comments", "components", "compose",
           "decision", "draft", "dream", "dream-parts", "evidence", "filter", "finding", "frame",
           "graph", "inbox", "launch", "lists", "motif", "nebulas", "new", "phases", "placeholder",
           "places", "plan", "poller", "prose", "record", "results", "router", "run", "session-panel",
           "sessions", "shell", "start", "visit")
STATIC = {
    "index.html": "text/html; charset=utf-8",
    "studio.css": "text/css; charset=utf-8",
    **{f"{name}.js": "text/javascript; charset=utf-8" for name in SCRIPTS},
}
PUBLIC = {("POST", "/api/login"), ("GET", "/api/identity")}   # the routes that need no session
STATUS = {"not-found": 404, "invalid": 400, "conflict": 409, "refused": 403, "unavailable": 503,
          "signed-out": 401, "bad-code": 401, "too-large": 413, "slow-down": 429, "internal": 500}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@dataclasses.dataclass
class Reply:
    """A handler's answer when it needs more than data with status 200."""
    data: object
    status: int = 200
    headers: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class Request:
    """What a handler gets. `session` is the browser's valid session token, or None on a public
    route; `https` says whether the request came through the configured origin."""
    params: dict
    query: dict
    body: dict | None
    headers: object
    services: object
    session: str | None
    https: bool


@dataclasses.dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    handler: object

    def match(self, segments: list[str]) -> dict | None:
        """The pattern's parameters when it matches a path's segments, else None."""
        wanted = self.pattern.split("/")
        if len(wanted) != len(segments):
            return None
        params = {}
        for want, got in zip(wanted, segments):
            if want.startswith("<"):
                params[want[1:-1]] = got
            elif want != got:
                return None
        return params


_routes: list[Route] = []


def route(method: str, pattern: str, handler) -> None:
    """Answer `method` requests for `pattern` with `handler(request)`."""
    if method not in ("GET", "POST") or not pattern.startswith("/api/"):
        raise ValueError(f"a route is GET or POST under /api/, not {method} {pattern}")
    if any((r.method, r.pattern) == (method, pattern) for r in _routes):
        raise ValueError(f"{method} {pattern} is registered already")
    _routes.append(Route(method, pattern, handler))


def routes() -> list[Route]:
    return list(_routes)


def identity_proof(secret: str, nonce: str) -> str:
    """What only a holder of the secret in server.json can answer to `nonce`."""
    return hmac.new(secret.encode(), nonce.encode(), hashlib.sha256).hexdigest()


def session_cookie(token: str, https: bool) -> str:
    """The Set-Cookie value that keeps `token`, or that forgets it when it is empty."""
    age = COOKIE_SECONDS if token else 0
    return (f"{COOKIE}={token}; Max-Age={age}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if https else ""))


class _TooSlow(TimeoutError):
    """The request didn't arrive in time."""


class _DeadlineReader(io.RawIOBase):
    """A socket's input until a moment that no trickle of bytes moves."""

    def __init__(self, connection: socket.socket, deadline: float):
        self.connection, self.deadline = connection, deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise _TooSlow
        self.connection.settimeout(left)
        try:
            return self.connection.recv_into(buffer)
        except TimeoutError:
            raise _TooSlow from None


class _Handler(BaseHTTPRequestHandler):
    pattern = "-"          # what the log calls the request: never its path
    body_unread = False

    def setup(self) -> None:
        super().setup()
        self.rfile.close()
        deadline = time.monotonic() + self.server.request_seconds
        self.rfile = io.BufferedReader(_DeadlineReader(self.connection, deadline))

    def finish(self) -> None:
        # Closing a connection with input left resets it, and the client may lose the answer.
        if self.body_unread:
            try:
                self.connection.shutdown(socket.SHUT_WR)
                while self.rfile.read1(65536):
                    pass
            except OSError:   # the time is up, or the client is gone
                pass
        super().finish()

    def log_message(self, *args) -> None:
        """The base class's lines hold the request's address; `_send` logs instead."""

    def send_error(self, code, message=None, explain=None) -> None:
        """The base class calls this for a request it can't parse or a method nobody handles."""
        self.body_unread = True
        self._send_error(StudioError("invalid", "this isn't a request Studio answers"))

    def _send_error(self, error: StudioError) -> None:
        data = {"error": str(error), "code": error.code}
        if detail_code := getattr(error, "detail_code", None):
            data["detail_code"] = detail_code
        self._send(STATUS[error.code], json.dumps(data).encode())

    def _send(self, status: int, data: bytes, kind: str = "application/json", headers: dict | None = None,
              cache: str = "no-store") -> None:
        method = self.command if self.command in ("GET", "POST") else "-"
        self.server.log(f"{method} {self.pattern} {status}")
        self.connection.settimeout(SEND_SECONDS)
        self.request_version = "HTTP/1.0"   # the base class sends no headers to an older client
        self.send_response(status)
        if status != 304:
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        for name, value in {**SECURITY_HEADERS, **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        if status != 304 and self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self) -> None:
        with studio.git_limit():
            self._answer()

    do_POST = do_GET

    def _answer(self) -> None:
        if self.request_version == "HTTP/0.9":   # it has no headers, so it names no host
            self.send_error(400)
            return
        self.body_unread = "Content-Length" in self.headers or "Transfer-Encoding" in self.headers
        try:
            https = self._check_source()
            path, _, query = self.path.partition("?")
            if self.command == "GET" and (path == "/" or path[1:] in STATIC):
                self.pattern = path
                name = path[1:] or "index.html"
                answer = {"status": 200, "data": (WEB / name).read_bytes(), "kind": STATIC[name],
                          "cache": "no-cache"}
            else:
                answer = self._data(path, query, https)
        except StudioError as e:
            self._send_error(e)
        except _TooSlow:
            raise   # the base class drops the connection
        except subprocess.TimeoutExpired:   # its text holds the command and paths
            self._send_error(StudioError("unavailable", "Git took too long to answer, so Studio stopped waiting for "
                                                        "it; try again, or look at the repository in a terminal"))
        except Exception:   # its text may hold paths or content, so nobody is shown it
            self._send_error(StudioError("internal", "Studio failed at this; its other pages still work"))
        else:
            self._send(**answer)

    def _data(self, path: str, query: str, https: bool) -> dict:
        """What `_send` needs to answer a request for one of the routes."""
        found, params = self._find(path)
        public = found is not None and (found.method, found.pattern) in PUBLIC
        session = self._session() if path.startswith("/api/") and not public else None
        if found is None:
            raise StudioError("not-found", "there is nothing at this address")
        body = self._body() if self.command == "POST" else None
        reply = found.handler(Request(params, _parse_query(query), body, self.headers, self.server.services,
                                      session, https))
        if not isinstance(reply, Reply):
            reply = Reply(reply)
        return {"status": reply.status, "data": json.dumps(reply.data).encode(), "headers": reply.headers}

    def _check_source(self) -> bool:
        """Refuse other sites and names; whether the request came through the configured origin.
        A browser says in Host which address it used, and in Origin which page sent a POST."""
        hosts, origins = self.headers.get_all("Host", []), self.headers.get_all("Origin", [])
        host = hosts[0].lower() if len(hosts) == 1 else ""
        port = "" if self.server.server_port == 80 else f":{self.server.server_port}"
        own = f"http://{host}" if host in (f"127.0.0.1{port}", f"localhost{port}") else None
        outside = None
        if own is None or origins not in ([], [own]):
            outside = self._configured_origin(host)
        if own is None and outside is None:
            raise StudioError("refused", "Studio only answers its own addresses")
        if origins not in ([own], [outside]) and (origins or self.command == "POST"):
            raise StudioError("refused", "Studio only answers its own pages")
        if self.command == "POST" and (self.headers.get("X-Quasar-Studio") != "1"
                                       or self.headers.get_content_type() != "application/json"):
            raise StudioError("refused", "Studio only takes JSON from its own page")
        return outside is not None and (own is None or origins == [outside])

    def _configured_origin(self, host: str) -> str | None:
        """The configured origin when it is the one of `host`."""
        try:
            origin = self.server.services.config.load()["origin"]
        except StudioError:   # who asks isn't known yet, so they aren't told
            return None
        return origin if origin == f"https://{host}" else None

    def _find(self, path: str) -> tuple[Route | None, dict]:
        """The route for a path. Each segment is decoded by itself, so an encoded slash
        never adds one."""
        try:
            segments = [urllib.parse.unquote(s, errors="strict") for s in path.split("/")]
        except UnicodeDecodeError:
            return None, {}
        for candidate in _routes:
            if candidate.method == self.command and (params := candidate.match(segments)) is not None:
                self.pattern = candidate.pattern
                return candidate, params
        return None, {}

    def _session(self) -> str:
        """The request's valid session token. Every cookie of our name is tried, since another
        local server can set one too."""
        for header in self.headers.get_all("Cookie", []):
            for pair in header.split(";"):
                name, _, token = pair.strip().partition("=")
                if name == COOKIE and token and self.server.services.auth.signed_in(token):
                    return token
        raise StudioError("signed-out", "sign in with a link from `quasar.py studio link`")

    def _body(self) -> dict:
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or "Transfer-Encoding" in self.headers or not re.fullmatch(r"[0-9]+", lengths[0]):
            raise StudioError("invalid", "a request needs one Content-Length, a number of bytes")
        digits = lengths[0].lstrip("0") or "0"
        if len(digits) > len(str(MAX_BODY)) or int(digits) > MAX_BODY:
            raise StudioError("too-large", f"a request's body holds at most {MAX_BODY} bytes")
        data = self.rfile.read(int(digits))
        self.body_unread = False
        if len(data) < int(digits):
            raise StudioError("invalid", "the request's body was cut off")
        try:
            body = store.parse_json(data or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise StudioError("invalid", "send a JSON object")
        return body


def _parse_query(query: str) -> dict:
    """The query's fields, the last value of each."""
    try:
        return dict(urllib.parse.parse_qsl(query, keep_blank_values=True, max_num_fields=50))
    except ValueError:
        raise StudioError("invalid", "the address's query can't be read") from None


class StudioServer(view.LoopbackServer):
    """`services` are what handlers work with, `log` takes each line of the log, and
    `request_seconds` is how long a request may take to arrive."""

    daemon_threads = True
    request_queue_size = 64

    def __init__(self, services, port: int):
        self.services = services
        self.log = lambda line: print(line, file=sys.stderr, flush=True)
        self.request_seconds = REQUEST_SECONDS
        super().__init__(("127.0.0.1", port), _Handler)

    def handle_error(self, request, client_address) -> None:
        """A connection that broke. The base class prints a traceback, which can hold content."""


def make_server(services, port: int = 0) -> StudioServer:
    """A server on 127.0.0.1 for `services`: an object with `config`, `auth`, `snapshots`, `rex`,
    `sessions`, `revisions` and `secret`, the one in server.json."""
    return StudioServer(services, port)


def _login(request: Request) -> Reply:
    code = request.body.get("code")
    if not isinstance(code, str):
        raise StudioError("invalid", "send the code of a sign-in link")
    token = request.services.auth.sign_in(code)
    return Reply({"signed_in": True}, headers={"Set-Cookie": session_cookie(token, request.https)})


def _logout(request: Request) -> Reply:
    request.services.auth.sign_out(request.session)
    return Reply({"signed_in": False}, headers={"Set-Cookie": session_cookie("", request.https)})


def _identity(request: Request) -> dict:
    nonce = request.query.get("nonce", "")
    if not re.fullmatch(r"[0-9a-f]{16,128}", nonce):
        raise StudioError("invalid", "send a nonce of 16 to 128 hexadecimal digits")
    return {"version": ledger.plugin_version(), "proof": identity_proof(request.services.secret, nonce)}


def _projects(request: Request) -> dict:
    return {"projects": [{"id": p["id"], "label": p["label"]} for p in request.services.config.projects()]}


def _nebulas(request: Request) -> dict:
    """The nebulas of one project or of all, newest first. A project that can't be read is
    named and hides no other."""
    config, wanted = request.services.config, request.query.get("project")
    chosen = config.projects() if wanted is None else [config.project(wanted)]
    rows, unavailable = [], []
    for project in chosen:
        try:
            rows += request.services.snapshots.list_nebulas(project["id"])
        except StudioError as e:
            unavailable.append({"project": project["id"], "reason": str(e)})
    rows.sort(key=lambda row: row["updated_at"], reverse=True)
    return {"nebulas": rows, "unavailable": unavailable}


def _nebula(request: Request) -> Reply:
    snapshot = request.services.snapshots.get(request.params["project"], request.params["name"])
    tag = f'"{snapshot["boot"]}-{snapshot["seq"]}"'
    known = [t.strip().removeprefix("W/") for t in request.headers.get("If-None-Match", "").split(",")]
    if tag in known:
        return Reply(None, 304, {"ETag": tag})
    return Reply(snapshot, headers={"ETag": tag})


route("POST", "/api/login", _login)
route("POST", "/api/logout", _logout)
route("GET", "/api/identity", _identity)
route("GET", "/api/projects", _projects)
route("GET", "/api/nebulas", _nebulas)
route("GET", "/api/nebulas/<project>/<name>", _nebula)
