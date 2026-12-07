"""Headless Chrome for the show page's tests and screenshot tool: finding Chrome, and
driving a page over the DevTools pipe (clicks, JavaScript, emulation, screenshots)."""

import json
import os
import select
import shutil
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


class LivePage:
    """A page open in headless Chrome, driven over the DevTools pipe, for tests that
    must click (--dump-dom can't) and for screenshots. Pass `cleanup` (a TestCase's
    addCleanup) to close it with the test; otherwise call close(), or use it in a
    `with` block."""

    def __init__(self, url, cleanup=None):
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
        if cleanup:
            cleanup(self.close)
        self.buffer, self.n, self.session = b"", 0, None
        try:
            target = self.send("Target.createTarget", {"url": url})["targetId"]
            self.session = self.send("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def send(self, method, params=None):
        self.n += 1
        message = {"id": self.n, "method": method, "params": params or {}}
        if self.session:
            message["sessionId"] = self.session
        os.write(self.out, json.dumps(message).encode() + b"\0")
        deadline = time.monotonic() + 30
        while True:
            while b"\0" not in self.buffer:
                if not select.select([self.answers], [], [], max(0, deadline - time.monotonic()))[0]:
                    raise AssertionError(f"Chrome did not answer {method}")
                chunk = os.read(self.answers, 1 << 16)
                if not chunk:
                    raise AssertionError("Chrome closed its DevTools pipe")
                self.buffer += chunk
            raw, self.buffer = self.buffer.split(b"\0", 1)
            reply = json.loads(raw)
            if reply.get("id") == self.n:
                if "error" in reply:
                    raise AssertionError(f"{method}: {reply['error']}")
                return reply["result"]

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

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)
        for fd in (self.out, self.answers):
            try:
                os.close(fd)
            except OSError:
                pass
        shutil.rmtree(self.profile, True)
