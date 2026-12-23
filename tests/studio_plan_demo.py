#!/usr/bin/env python3
"""Show how a plan is reviewed: an edit made as a terminal would, its changes, a comment that keeps
its version, an approval refused because the plan had changed, one that succeeds, and that it
started nothing. A real Studio server runs in a temporary QUASAR_HOME with the fake `rex` of
tests/fake_rex.py."""

from __future__ import annotations

import http.client
import json
import os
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
from quasar_core import ledger  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import auth  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import service  # noqa: E402

NEBULA = "retry-policy"


class Browser:
    """Asks the running server as Studio's page does, and prints what it posts."""

    def __init__(self, port: int, project: str):
        self.port, self.cookie = port, ""
        self.ask("POST", "/api/login", {"code": auth.Auth().new_code()})
        self.nebula = f"/api/nebulas/{project}/{NEBULA}"

    def ask(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        headers = {"Cookie": self.cookie, "Origin": f"http://127.0.0.1:{self.port}",
                   "Content-Type": "application/json", "X-Quasar-Studio": "1"}
        try:
            connection.request(method, path, json.dumps(body or {}) if method == "POST" else None, headers)
            response = connection.getresponse()
            data = json.loads(response.read())
        finally:
            connection.close()
        self.cookie = (response.headers["Set-Cookie"] or self.cookie).partition(";")[0]
        return response.status, data

    def get(self, path: str) -> dict:
        status, data = self.ask("GET", self.nebula + path)
        if status != 200:
            raise SystemExit(f"FAILED: GET {path}: {status} {data}")
        return data

    def post(self, path: str, body: dict) -> dict:
        status, data = self.ask("POST", self.nebula + path, body)
        print(f"  POST {path}: {status}" + (f", {data['error']}" if status != 200 else ""))
        return data


def expect(what: str, true) -> None:
    print(f"  {what}: {'yes' if true else 'NO'}")
    if not true:
        raise SystemExit("FAILED")


def short(revision: str) -> str:
    return revision[:8]


def wait_for_version(home: Path, revision: str) -> None:
    """Until the server's own watcher stored it: nothing here asks the server meanwhile."""
    deadline = time.monotonic() + 30
    while not (home / f"{revision}.json").exists():
        if time.monotonic() > deadline:
            raise SystemExit("FAILED: the version was not stored")
        time.sleep(0.1)


def show(repo: Path, home: Path) -> None:
    project = config.add_project(repo)["id"]
    neb = nebula_store.Nebula(NEBULA, repo)
    neb.dir.mkdir(parents=True)
    kept = home / "studio" / "revisions" / project / NEBULA
    port = service.start(0)["port"]

    print("The plan is written, then edited in the terminal, with no browser open")
    seen = []
    for revision in studio_fixture.REVISIONS:
        studio_fixture.write_revision(neb.dir, revision)
        seen.append(neb.fingerprint())
        wait_for_version(kept, seen[-1])
        print(f"  version {short(seen[-1])} stored by the watcher")

    browser = Browser(port, project)
    print("\nChanges")
    got = browser.get("/changes")
    print(f"  from {short(got['from'])} to {short(got['to'])}, basis {got['basis']}")
    for change in got["changes"]:
        print(f"  {change['path']} ({change['kind']})")
        for line in change["lines"]:
            if line["op"] != " ":
                print(f"    {line['op']} {line['text']}")

    print("\nA comment on the first version, sent twice as after a lost answer")
    body = {"request_id": "demo-1", "body": "Does this count the first attempt?", "section": "Constraints",
            "section_id": "constraints", "quote": "Make three retries after a failed upload.", "revision": seen[0]}
    made = [browser.post("/comments", body) for _ in range(2)]
    comments = view.load_comments(neb)
    expect("there is one comment", len(comments) == 1 and made[0] == made[1])
    print(f"  {comments[0]['id']} on version {short(comments[0]['revision'])}: {comments[0]['thread'][0]['body']}")
    was = browser.get(f"/revisions/{comments[0]['revision']}/sections/constraints")
    expect("its section can still be read as it was", comments[0]["quote"] in was["html"])

    print("\nApproving the version that was read before the edit")
    browser.post("/approve", {"revision": seen[0]})
    expect("nothing was approved", neb.load_state().get("approval") is None)

    print("\nApproving the current version, twice")
    first, again = (browser.post("/approve", {"revision": seen[1]}) for _ in range(2))
    print(f"  approved {short(first['approval']['fingerprint'])}, repeated: {first['repeated']}, then {again['repeated']}")
    expect("the first time stays", first["approval"] == again["approval"] == neb.load_state()["approval"])
    expect("no change is left to review", browser.get("/changes")["changes"] == [])

    print("\nWhat the approval started")
    events = view.take_events(neb)
    print(f"  events for a waiting agent: {events}")
    history = ledger.read_ledger(neb.dir)
    print(f"  ledger: {history}")
    expect("nothing", not events and not history)
    print("  phases: " + ", ".join(f"{pid} {p['status']}" for pid, p in browser.get("")["run"].items()))


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        repo, home = work / "orchestrator", work / "home"
        repo.mkdir()
        fake_rex.install(work / "bin")
        os.environ.update(QUASAR_HOME=str(home), PATH=f"{work / 'bin'}{os.pathsep}{os.environ['PATH']}")
        gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
        try:
            show(repo, home)
        finally:
            service.stop()


if __name__ == "__main__":
    main()
