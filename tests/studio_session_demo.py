#!/usr/bin/env python3
"""Show how a planning conversation keeps its session: one launch sent twice, the nebula its agent
creates, and a restart of Studio. A real Studio server runs in a temporary QUASAR_HOME with the
fake `rex` of tests/fake_rex.py, so no terminal and no agent is started."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_rex  # noqa: E402
import studio_fixture  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core.studio import auth  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import service  # noqa: E402

NEBULA = "retry-policy"


class Browser:
    """Asks the running server as Studio's page does."""

    def __init__(self, port: int):
        self.port, self.cookie = port, ""
        code = auth.Auth().new_code()
        self.ask("POST", "/api/login", {"code": code})

    def ask(self, method: str, path: str, body: dict | None = None) -> dict:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        headers = {"Cookie": self.cookie, "Origin": f"http://127.0.0.1:{self.port}",
                   "Content-Type": "application/json", "X-Quasar-Studio": "1"}
        try:
            connection.request(method, path, json.dumps(body or {}) if method == "POST" else None, headers)
            response = connection.getresponse()
            data = json.loads(response.read())
        finally:
            connection.close()
        if response.status != 200:
            raise SystemExit(f"FAILED: {method} {path}: {response.status} {data}")
        self.cookie = (response.headers["Set-Cookie"] or self.cookie).partition(";")[0]
        return data


def expect(what: str, true) -> None:
    print(f"  {what}: {'yes' if true else 'NO'}")
    if not true:
        raise SystemExit("FAILED")


def tell(session: dict) -> None:
    print(f"  {session['session_id']}\n  status {session['status']}, state {session['state']['state']}, "
          f"label {session['label']!r}, nebulas {session['nebulas']}")


def show(repo: Path, fake: fake_rex.FakeRex) -> None:
    project = config.add_project(repo)["id"]
    browser = Browser(service.start(0)["port"])
    request = {"request_id": "demo-1", "project": project, "agent": "claude-code", "label": "retry-uploads"}
    print("One launch, sent twice")
    first, second = (browser.ask("POST", "/api/sessions/launch", request)["session"] for _ in range(2))
    tell(first)
    expect("both answers name the same session", (first["id"], first["session_id"]) == (second["id"], second["session_id"]))
    (made,) = fake.server()["sessions"]
    expect("Rex holds one session, and it is this one", made["session_id"] == first["session_id"])

    print(f"\nThe agent in that terminal runs `quasar.py dir {NEBULA}`")
    began = time.monotonic()
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "quasar.py"), "dir", NEBULA], cwd=repo, check=True,
                          env={**os.environ, "REX_BLOCK": made["blocks"][0]["block_id"]}, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=60)
    folder = Path(done.stdout.strip())
    studio_fixture.write_revision(folder, 1)
    print(f"  origin.json: {sorted(json.loads((folder / 'origin.json').read_text()))}")
    address = f"/api/nebulas/{project}/{NEBULA}/session"
    while (linked := browser.ask("GET", address)["session"]) is None and time.monotonic() - began < 30:
        time.sleep(0.1)
    expect("the nebula is linked to the session", linked and linked["session_id"] == first["session_id"])
    expect("within five seconds", time.monotonic() - began < 5)
    tell(linked)

    print("\nStudio stops and starts again")
    before = service.recorded()["pid"]
    service.stop()
    expect("the session is still in Rex", [s["session_id"] for s in fake.server()["sessions"]] == [first["session_id"]])
    browser = Browser(service.start(0)["port"])
    expect("another server process answers", service.recorded()["pid"] != before)
    again = browser.ask("GET", address)["session"]
    tell(again)
    expect("the same session ID", again["session_id"] == first["session_id"])
    expect("Rex was asked to create a session once", len(fake.calls("session.create")) == 1)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        repo = work / "orchestrator"
        repo.mkdir()
        fake = fake_rex.install(work / "bin")
        agent = work / "bin" / "claude"   # Studio only looks whether it is there
        agent.write_text("#!/bin/sh\n")
        agent.chmod(0o755)
        os.environ.update(QUASAR_HOME=str(work / "home"), PATH=f"{work / 'bin'}{os.pathsep}{os.environ['PATH']}")
        gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
        try:
            show(repo, fake)
        finally:
            service.stop()


if __name__ == "__main__":
    main()
