"""Headless Chrome for the page tests and the screenshot tool: finding Chrome, one
Chrome driven over its DevTools pipe, and pages open in it (clicks, JavaScript,
emulation, screenshots)."""

import contextlib
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time


def find_chrome():
    """Chrome for the page tests: $QUASAR_CHROME, then one on PATH, then the macOS app."""
    mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    candidates = [os.environ.get("QUASAR_CHROME")] + [shutil.which(name) for name in (
        "google-chrome", "chromium", "chromium-browser")] + [mac]
    return next((c for c in candidates if c and os.access(c, os.X_OK)), None)


CHROME = find_chrome()

# Starts a program with the two pipe ends it was given as fds 3 and 4, where Chrome's
# --remote-debugging-pipe reads commands and writes answers.
PIPE_LAUNCHER = ("import fcntl, os, sys; r, w = (fcntl.fcntl(int(f), fcntl.F_DUPFD, 10) for f in sys.argv[1:3]); "
                 "os.dup2(r, 3); os.dup2(w, 4); os.execv(sys.argv[3], sys.argv[3:])")


class Chrome:
    """Headless Chrome driven over its DevTools pipe. A test class starts one and
    opens each page in a browser context, which starts with no storage, as a fresh
    profile would."""

    def __init__(self):
        commands, self.out = os.pipe()     # we write commands, Chrome reads them
        self.answers, answer_end = os.pipe()
        self.profile = tempfile.mkdtemp()
        self.proc = subprocess.Popen(
            [sys.executable, "-c", PIPE_LAUNCHER, str(commands), str(answer_end), CHROME, "--headless=new",
             "--disable-gpu", "--no-first-run", f"--user-data-dir={self.profile}", "--remote-debugging-pipe",
             "about:blank"],
            pass_fds=(commands, answer_end), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        os.close(commands)
        os.close(answer_end)
        # events someone waits for, by (method, session id): None until it arrives
        self.buffer, self.n, self.expected = b"", 0, {}

    def _read(self, deadline, what):
        """Chrome's next message. An event in self.expected is kept there; others are dropped."""
        while b"\0" not in self.buffer:
            if not select.select([self.answers], [], [], max(0, deadline - time.monotonic()))[0]:
                raise AssertionError(f"Chrome did not answer {what}")
            chunk = os.read(self.answers, 1 << 16)
            if not chunk:
                raise AssertionError("Chrome closed its DevTools pipe")
            self.buffer += chunk
        raw, self.buffer = self.buffer.split(b"\0", 1)
        message = json.loads(raw)
        key = (message.get("method"), message.get("sessionId"))
        if key in self.expected:
            self.expected[key] = message
        return message

    def send(self, method, params=None, session=None):
        self.n += 1
        message = {"id": self.n, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        os.write(self.out, json.dumps(message).encode() + b"\0")
        deadline = time.monotonic() + 30
        while True:
            reply = self._read(deadline, method)
            if reply.get("id") == self.n:
                if "error" in reply:
                    raise AssertionError(f"{method}: {reply['error']}")
                return reply["result"]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def open(self, context=None, url="about:blank"):
        """A new page in `context`, or in the default context: (target id, session id)."""
        params = {"url": url} | ({"browserContextId": context} if context else {})
        target = self.send("Target.createTarget", params)["targetId"]
        return target, self.send("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]

    def dump_dom(self, url, context, budget=4000):
        """The page's DOM once its scripts have run for `budget` ms of virtual time,
        as `chrome --dump-dom --virtual-time-budget=<budget>` prints it."""
        target, session = self.open(context)
        expired = ("Emulation.virtualTimeBudgetExpired", session)
        self.expected[expired] = None
        try:
            self.send("Emulation.setVirtualTimePolicy", {"policy": "pause"}, session)
            self.send("Page.navigate", {"url": url}, session)
            self.send("Emulation.setVirtualTimePolicy", {"policy": "pauseIfNetworkFetchesPending",
                                                         "budget": budget}, session)
            deadline = time.monotonic() + 30
            while self.expected[expired] is None:
                self._read(deadline, expired[0])
            dom = self.send("Runtime.evaluate", {"returnByValue": True, "expression": (
                "(document.doctype ? new XMLSerializer().serializeToString(document.doctype) + '\\n' : '')"
                " + document.documentElement.outerHTML")}, session)["result"]["value"]
        finally:
            del self.expected[expired]
        self.send("Target.closeTarget", {"targetId": target})
        return dom

    def page(self, url, test=None):
        """A LivePage at `url`: in a context of its own for `test`, closed when the
        test ends, or without a test in the default context."""
        return LivePage(self, self.open(self.context(test) if test else None, url)[1])

    def context(self, test):
        """A browser context of its own for `test`, closed when the test ends."""
        context = self.send("Target.createBrowserContext")["browserContextId"]
        test.addCleanup(self.send, "Target.disposeBrowserContext", {"browserContextId": context})
        return context

    def close(self):
        """Ask Chrome to quit, so it stops its own helper processes; kill it if it won't.
        Returns once no process using this Chrome's profile is left."""
        try:
            os.write(self.out, json.dumps({"id": self.n + 1, "method": "Browser.close"}).encode() + b"\0")
            self.proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
            self.proc.wait(timeout=10)
        # On macOS a renderer helper can outlive the browser by a moment. Give the helpers
        # a few seconds to exit on their own, then kill what is left, so none leaks.
        deadline = time.monotonic() + 5
        while (helpers := self.helpers()) and time.monotonic() < deadline:
            time.sleep(0.05)
        for pid in helpers:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 2
        while helpers and (helpers := self.helpers()) and time.monotonic() < deadline:
            time.sleep(0.05)
        for fd in (self.out, self.answers):
            os.close(fd)
        shutil.rmtree(self.profile, ignore_errors=True)

    def helpers(self):
        """The ids of the processes still running with this Chrome's profile."""
        listing = subprocess.run(["ps", "-ww", "-A", "-o", "pid=,command="], capture_output=True, text=True,
                                 check=True, stdin=subprocess.DEVNULL).stdout
        return [int(line.split(None, 1)[0]) for line in listing.splitlines()
                if f"--user-data-dir={self.profile}" in line]


class LivePage:
    """A page open in a Chrome (see Chrome.page), for tests that must click, which a
    DOM dump can't, and for screenshots."""

    def __init__(self, chrome, session):
        self.chrome, self.session = chrome, session

    def send(self, method, params=None):
        return self.chrome.send(method, params, self.session)

    def eval(self, expression):
        result = self.send("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                                "returnByValue": True})
        if "exceptionDetails" in result:
            raise AssertionError(f"{expression}: {result['exceptionDetails']}")
        return result["result"].get("value")

    def wait_for(self, expression, limit=20):
        deadline = time.monotonic() + limit
        while not self.eval(expression):
            if time.monotonic() > deadline:
                raise AssertionError(f"still false after {limit}s: {expression}")
            time.sleep(0.1)


class SharedChrome:
    """Mix into a TestCase: one headless Chrome for the class, in `cls.chrome`, when
    a Chrome is found. Tests open pages with self.chrome.page(url, self)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if CHROME:
            cls.chrome = Chrome()
            cls.addClassCleanup(cls.chrome.close)
