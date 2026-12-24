"""What the acceptance run of Studio works with: a Studio started with the real command in a
QUASAR_HOME of its own, pages of a headless Chrome, and one session of Rex that runs `sh`."""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import studio_measure
import studio_run
import test_quasar
from quasar_core import gitops
from quasar_core.studio import rex

JOB = """
echo $$ > job.pid
n=0; while [ $n -lt 1200 ]; do n=$((n + 1)); echo "$n" >> job.log; sleep 0.5; done
"""


def expect(what: str, true) -> None:
    if not true:
        raise AssertionError(f"not so: {what}")


def wait_for(what: str, ready, seconds: float = 30):
    end = time.monotonic() + seconds
    while not (found := ready()):
        if time.monotonic() > end:
            raise AssertionError(f"waited {seconds} seconds for {what}")
        time.sleep(0.1)
    return found


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def end_all(steps: dict) -> list[str]:
    """Take every step, also after one that fails. The names of those that failed, with only the kind
    of error, because its text may be Rex's own."""
    failed = []
    for name, step in steps.items():
        try:
            step()
        except Exception as e:   # whatever it is, the other steps are still to be taken
            failed.append(f"{name} ({type(e).__name__})")
    return failed


def one_terminal(rex_session: dict, folder: Path) -> bool:
    """Whether a session of the fake Rex has one terminal, and that in `folder`."""
    return [block["cwd"] for block in rex_session["blocks"]] == [str(folder)]


def codes(data: bytes) -> str:
    """How Studio's answer names an error. Its sentence may be Rex's own, which can name a host."""
    try:
        answer = json.loads(data)
        return " ".join(filter(None, (answer.get("code"), answer.get("detail_code"))))
    except (ValueError, AttributeError):
        return ""


def ask(port: int, method: str, path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, bytes, dict]:
    """(status, body, headers) of one request, with only the headers given."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        connection.request(method, path, None if body is None else json.dumps(body), headers or {})
        response = connection.getresponse()
        return response.status, response.read(), dict(response.headers)
    finally:
        connection.close()


@contextlib.contextmanager
def other_site():
    """The address of a page that isn't Studio's."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<!doctype html><title>Another site</title>")

        def log_message(self, *args):
            pass
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}/"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def own_address() -> str | None:
    """This machine's address on its network. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
        except OSError:
            return None
        found = s.getsockname()[0]
    return None if found.startswith(("127.", "0.")) else found


class World:
    """A folder with a QUASAR_HOME, repositories, and the Studio that shows them."""

    def __init__(self, folder: Path, programs: Path | None = None, quasar: Path = studio_run.QUASAR):
        self.folder, self.home, self.program = folder, folder / "home", quasar
        folder.mkdir(parents=True)
        self.env = {k: v for k, v in os.environ.items() if k not in rex.INHERITED and k != "QUASAR_HOME"}
        self.env["QUASAR_HOME"] = str(self.home)
        if programs:
            self.env["PATH"] = f"{programs}{os.pathsep}{self.env['PATH']}"
        self.port, self.cookie = 0, ""

    def here(self):
        """This process works in this world meanwhile."""
        return mock.patch.dict(os.environ, self.env, clear=True)

    def repository(self, name: str) -> Path:
        repo = self.folder / name
        repo.mkdir()
        gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True, env=self.env)
        with self.here():
            studio_run.commands(repo)   # its first commit
        return repo

    def quasar(self, *argv: str, cwd: Path, code: int = 0, **env: str) -> str:
        done = subprocess.run([sys.executable, str(self.program), *argv], cwd=cwd, env={**self.env, **env},
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        expect(f"quasar {argv[0]} {argv[1]} exits with {code}: {done.stdout + done.stderr}", done.returncode == code)
        return done.stdout

    def start(self, cwd: Path, port: int = 0) -> str:
        """Start Studio; the sign-in link it prints."""
        out = self.quasar("studio", "start", "--no-open", "--port", str(port), cwd=cwd)
        link = out.rstrip().rpartition(" ")[2]
        self.port = int(link.split(":")[2].partition("/")[0])
        return link

    def stop(self) -> None:
        if self.home.exists():
            self.quasar("studio", "stop", cwd=self.folder)

    def link(self) -> str:
        return self.quasar("studio", "link", cwd=self.folder).split()[0]

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def own_headers(self) -> dict:
        """What Studio's own page sends."""
        return {"Origin": self.origin, "Content-Type": "application/json", "X-Quasar-Studio": "1", "Cookie": self.cookie}

    def sign_in(self) -> None:
        status, _, headers = ask(self.port, "POST", "/api/login", {"code": self.link().partition("=")[2]}, self.own_headers())
        expect("the link signs in", status == 200)
        self.cookie = headers["Set-Cookie"].partition(";")[0]

    def call(self, method: str, path: str, body: dict | None = None, status: int = 200) -> dict:
        """Ask as the signed-in page does."""
        got, data, _ = ask(self.port, method, path, body, self.own_headers())
        expect(f"{method} {path} answers {status}, not {got} {codes(data)}", got == status)
        return json.loads(data)


class Page(test_quasar.LivePage):
    """A page of Studio, signed in with a link."""

    def __init__(self, case, link: str, width: int = 1440, height: int = 900):
        super().__init__(case, "about:blank")
        self.send("Page.enable")
        self.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        studio_measure.still(self)
        self.size(width, height)
        self.send("Page.navigate", {"url": link})
        self.wait_for("document.querySelector('main h1') !== null && !location.hash.startsWith('#login')")

    def size(self, width: int, height: int) -> None:
        self.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})

    def go(self, address: str, words: str, inside: str = "main") -> None:
        """Open an address, and wait until these words are there."""
        self.eval(f"""if (location.hash !== {json.dumps(address)}) {{
            document.querySelector('.screen').classList.add('old'); location.hash = {json.dumps(address)}; }}""")
        self.wait_for("!document.querySelector('.old')")
        self.see(words, inside)

    def see(self, words: str, inside: str = "main") -> None:
        self.wait_for(f"[...document.querySelectorAll({json.dumps(inside)})].some((n) => n.innerText.includes({json.dumps(words)}))")

    def text(self, inside: str = "main") -> str:
        return self.eval(f"document.querySelector({json.dumps(inside)}).innerText")

    def address(self) -> str:
        return self.eval("location.hash")

    def press(self, words: str, inside: str = "main", times: int = 1) -> None:
        """Click the control whose text or label starts with these words."""
        expect(f"there is a control {words!r}", self.eval(f"""(() => {{
            const found = [...document.querySelectorAll({json.dumps(inside)} + ' :is(a, button, summary)')].find((n) =>
              n.checkVisibility() && !n.disabled && (n.getAttribute('aria-label') ?? n.textContent).trim().startsWith({json.dumps(words)}));
            for (let n = 0; n < {times}; n++) found?.click();
            return Boolean(found);
        }})()"""))

    def reload(self) -> None:
        self.eval("window.before = true; location.reload()")
        self.wait_for("window.before === undefined && document.querySelector('main h1') !== null")


class Browser:
    """Headless Chrome. `page` opens a page in a profile of its own; `close_pages` closes them all."""

    def __init__(self):
        expect("there is a Chrome or Chromium; set QUASAR_CHROME", test_quasar.CHROME)
        self.chrome = test_quasar.Chrome()
        self.case = unittest.TestCase()   # LivePage leaves its cleanup to a test
        self.case.chrome = self.chrome

    def version(self) -> str:
        return self.chrome.send("Browser.getVersion")["product"].replace("Headless", "").replace("/", " ")

    def page(self, link: str, **size: int) -> Page:
        return Page(self.case, link, **size)

    def close_pages(self) -> None:
        self.case.doCleanups()

    def close(self) -> None:
        self.chrome.close()


class Terminal:
    """The session this run makes in Rex: `sh` with a job that counts. `real` is False for the
    stand-in, which runs no job."""

    def __init__(self, world: World, folder: Path, real: bool):
        self.world, self.folder, self.real = world, folder, real
        self.key = f"quasar-accept-{uuid.uuid4()}"
        self.label = f"quasar acceptance run {self.key[-12:]}"
        self.session_id = self.block_id = self.pid = None
        self.asked = False   # whether Rex may have made the session
        self.seen: list[str] = []

    def rex(self, *argv: str) -> dict:
        done = subprocess.run(["rex", *argv], env=self.world.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
                              cwd=self.folder)
        # Rex's own text can name a host, so it isn't repeated.
        expect(f"rex {argv[0]} {argv[1]} exits with 0, not {done.returncode}", done.returncode == 0)
        return json.loads(done.stdout or "{}")

    def create(self) -> None:
        options = {"command": ["sh", "-c", JOB], "cwd": str(self.folder)}
        request = json.dumps({"idempotency_key": self.key, "label": self.label, "initial_windows": [
            {"layout": {"block": {"flavor": "com.superlogical.terminal.shell", "options": options}}}]})
        self.asked = True
        try:
            made = self.rex("api", "call", "session.create", request)
        except (AssertionError, subprocess.TimeoutExpired):
            made = self.rex("api", "call", "session.create", request)   # the same key never makes a second one
        self.session_id = made["session_id"]
        self.block_id = made["initial_windows"][0]["block_ids"][0]
        if self.real:
            wait_for("the job in the session", (self.folder / "job.log").exists)
        self.pid = self.process()
        if self.real:
            expect("Rex's process is the job", self.pid == int((self.folder / "job.pid").read_text()))

    def process(self) -> int:
        return self.program_of(self.block_id)["pid"]

    def program_of(self, block_id: str) -> dict:
        return self.rex("--autostart=false", "block", "call", "-b", block_id, "process")["child"]

    def blocks_of(self, session_id: str) -> list[str]:
        now = self.rex("--autostart=false", "session", "inspect", session_id, "--json")
        return [b["block_id"] for w in now["windows"] for layer in w["layers"] for b in layer["blocks"]]

    def listed(self) -> list[dict]:
        return self.rex("--autostart=false", "ls", "--json")["sessions"]

    def find(self) -> str | None:
        """The session this run asked for, when Rex never told its ID: the only one with this run's
        label whose one terminal is in this run's folder. A label alone proves nothing."""
        named = [s["session_id"] for s in self.listed() if s["label"] == self.label]
        mine = []
        for session_id in named:
            blocks = self.blocks_of(session_id)
            if len(blocks) == 1 and os.path.samefile(self.program_of(blocks[0])["cwd"], self.folder):
                mine.append(session_id)
        return mine[0] if len(named) == len(mine) == 1 else None

    def lines(self) -> int:
        return len((self.folder / "job.log").read_text().splitlines()) if self.real else 0

    def check(self, after: str) -> None:
        """The session still has its one terminal, with the same process, which goes on."""
        expect(f"the session has its one terminal after {after}", self.blocks_of(self.session_id) == [self.block_id])
        expect(f"the process ID is the same after {after}", self.process() == self.pid)
        if self.real:
            expect(f"the process runs after {after}", alive(self.pid))
            before = self.lines()
            wait_for(f"the job to go on after {after}", lambda: self.lines() > before)
        self.seen.append(after)

    def close(self) -> str | None:
        """End this session, and no other. Returns what the person has to look for when it isn't
        certain that it ended. The stand-in's goes with its folder."""
        if not self.real or not self.asked:
            return None
        try:
            self.session_id = self.session_id or self.find()
            if self.session_id:
                self.rex("api", "call", "session.destroy", json.dumps({"session_id": self.session_id}))
                wait_for("the session to end", lambda: all(s["session_id"] != self.session_id for s in self.listed()))
                return None
        except Exception:   # whatever it is, the session may still be there
            pass
        return f"a session of this run may still be in Rex; look for the label \"{self.label}\" there and close it"
