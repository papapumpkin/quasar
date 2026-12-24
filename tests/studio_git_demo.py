#!/usr/bin/env python3
"""Show that a git which hangs in one project holds up neither Studio nor another project: every
reading and act in both, how often git was asked, and the limits that hold where git is needed.
Everything runs in a temporary QUASAR_HOME, with a fake `git` that hangs for `orchestrator`."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_git  # noqa: E402
import fake_rex  # noqa: E402
import studio_accept_tools  # noqa: E402
import studio_fixture  # noqa: E402
from quasar_core import cli  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import studio  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import auth  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import inbox  # noqa: E402
from quasar_core.studio import revisions  # noqa: E402
from quasar_core.studio import rex  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import service  # noqa: E402, F401  registers every route
from quasar_core.studio import sessions  # noqa: E402
from quasar_core.studio import state  # noqa: E402
from quasar_core.studio import store  # noqa: E402
from quasar_core.studio import watching  # noqa: E402

NEBULA = "retry-policy"
STUCK, HEALTHY = "orchestrator", "billing"


class Demo:
    def __init__(self, work: Path):
        self.repos = {name: work / name for name in (STUCK, HEALTHY)}
        self.nebulas = {}
        for name, repo in self.repos.items():
            repo.mkdir()
            gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
            config.add_project(repo)
            self.nebulas[name] = nebula_store.Nebula(NEBULA, repo)
            self.nebulas[name].dir.mkdir(parents=True)
        self.git = fake_git.install(work / "fake-git", hangs=self.repos[STUCK])
        self.snapshots = state.Snapshots()
        self.revisions = revisions.Revisions(self.snapshots)
        provider = rex.Rex(fake_rex.install(work / "bin").program)
        self.auth = auth.Auth()
        self.services = types.SimpleNamespace(
            config=config, auth=self.auth, snapshots=self.snapshots, rex=provider, revisions=self.revisions, secret="invented",
            sessions=sessions.Sessions(provider, store.studio_home() / "sessions.json"))

    def timed(self, project: str, what: str, act) -> None:
        began = time.monotonic()
        got = act()
        print(f"  {project:<13} {what:<32} {got}, {time.monotonic() - began:.1f} s")

    def count(self) -> None:
        print("  git was started " + ", ".join(f"{self.git.calls(repo)} times in {name}" for name, repo in self.repos.items()))

    def edit(self, project: str, revision: int) -> str:
        studio_fixture.write_revision(self.nebulas[project].dir, revision)
        self.revisions.look()
        fingerprint = self.nebulas[project].fingerprint()
        index = store.read_json("index.json", {"order": []}, store.studio_home() / "revisions" / project / NEBULA)
        return f"version {len(index['order'])} is stored" if index["order"][-1:] == [fingerprint] else "NOT STORED"

    def read_all(self, project: str) -> str:
        found, unavailable = inbox.read_all(self.services)
        return f"{sum(s['project'] == project for s in found)} nebula, {len(unavailable)} projects unavailable"

    def readings(self) -> None:
        for project in self.repos:
            for revision in studio_fixture.REVISIONS:
                self.timed(project, "an edit, then Revisions.look", lambda: self.edit(project, revision))
            self.timed(project, "Snapshots.get", lambda: f"{len(self.snapshots.get(project, NEBULA)['run'])} phases")
            self.timed(project, "Snapshots.list_nebulas", lambda: ", ".join(
                f"{row['nebula']} is a {row['stage']}" for row in self.snapshots.list_nebulas(project)))
            self.timed(project, "inbox.read_all", lambda: self.read_all(project))

    def acts(self, ask) -> None:
        for project, neb in self.nebulas.items():
            home, revision = f"/api/nebulas/{project}/{NEBULA}", neb.fingerprint()
            for what, method, path, body in (
                    ("read the changes", "GET", "changes", None), ("read the evidence", "GET", "phases/backoff/evidence", None),
                    ("comment", "POST", "comments", {"request_id": "demo-1", "body": "Why three?", "section": "Constraints",
                                                     "section_id": "constraints", "revision": revision}),
                    ("mark as reviewed", "POST", "reviewed", {"revision": revision}), ("approve", "POST", "approve", {"revision": revision}),
                    ("start the run", "POST", "run", {"revision": revision})):
                self.timed(project, what, lambda: ask(method, f"{home}/{path}", body)[0])
            print(f"  {project:<13} events queued for an agent by all this: {len(view.load_events(neb))}")

    def control(self) -> None:
        for project, repo in self.repos.items():
            def version() -> str:
                try:
                    with gitops.deadline(time.monotonic() + 2):
                        return "answered " + gitops.git("rev-parse", "--is-inside-work-tree", cwd=repo)
                except subprocess.TimeoutExpired:
                    return "stopped at the deadline of 2 s"
            self.timed(project, "git itself", version)

    def slow_route(self, ask) -> None:
        server.route("GET", "/api/demo/git", lambda request: gitops.git("rev-parse", "HEAD", cwd=self.repos[STUCK]))
        before = self.git.calls()
        with ThreadPoolExecutor(1) as pool:
            began = time.monotonic()
            waiting = pool.submit(ask, "GET", "/api/demo/git")
            while self.git.calls() == before and time.monotonic() - began < 30:
                time.sleep(0.02)
            self.timed(HEALTHY, "read the plan meanwhile", lambda: ask("GET", f"/api/nebulas/{HEALTHY}/{NEBULA}/plan")[0])
            print(f"  the route is still waiting: {'no' if waiting.done() else 'yes'}")
            status, data = waiting.result()
        print(f"  the route: {status} {data['code']}, \"{data['error']}\", {time.monotonic() - began:.1f} s")

    def loop(self) -> None:
        stopping, rounds = threading.Event(), []

        def look() -> None:
            rounds.append(1)
            if len(rounds) == 2:
                print("  round 2 ran")
                stopping.set()
            else:
                gitops.git("rev-parse", "HEAD", cwd=self.repos[STUCK])
        watching.watch(look, stopping, 0.1, lambda line: print(f"  round 1 ended, and the log says: {line.rpartition('.')[2]}"))

    def add(self) -> None:
        config.remove_project(STUCK)
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = cli.main(["studio", "add", str(self.repos[STUCK])])
        print(f"  exit {code}: {said.getvalue().strip()}")
        print(f"  projects: {', '.join(p['id'] for p in config.projects())}")


def show(work: Path) -> None:
    demo = Demo(work)
    httpd = server.make_server(demo.services)
    httpd.log = lambda line: None
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    own = {"Origin": f"http://127.0.0.1:{httpd.server_port}", "Content-Type": "application/json", "X-Quasar-Studio": "1",
           "Cookie": f"{server.COOKIE}={demo.auth.sign_in(demo.auth.new_code())}"}

    def ask(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        status, data, _ = studio_accept_tools.ask(httpd.server_port, method, path, body, own)
        return status, json.loads(data)
    try:
        with demo.git.first_on_path():
            print(f"git hangs in {STUCK} and works in {HEALTHY}")
            demo.readings()
            print("\nThrough the server")
            demo.acts(ask)
            demo.count()
            print("\nControl: the same git, asked directly")
            demo.control()
            demo.count()
            with mock.patch.object(studio, "GIT_SECONDS", 2):
                print(f"\nWhere git is needed, with the limit of 20 s shortened to {studio.GIT_SECONDS} s: a route")
                demo.slow_route(ask)
                print("A background loop")
                demo.loop()
                print("quasar.py studio add")
                demo.add()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        with mock.patch.dict(os.environ, {"QUASAR_HOME": str(work / "home")}):
            show(work)


if __name__ == "__main__":
    main()
