#!/usr/bin/env python3
"""Show who Studio's server lets in: a sign-in, an authorized read, and the refusals of a used
code, a foreign origin and an unconfigured project. It works in a temporary repository and
QUASAR_HOME, on a free port. Codes and cookies are used but not printed."""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_fixture  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core.studio import auth  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import state  # noqa: E402


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve() / "orchestrator"
        repo.mkdir()
        os.environ["QUASAR_HOME"] = str(repo.parent / "home")
        gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
        project = config.add_project(repo)["id"]
        neb = nebula_store.Nebula("retry-policy", repo)
        neb.dir.mkdir(parents=True)
        studio_fixture.write_revision(neb.dir, 1)

        signing = auth.Auth()
        httpd = server.make_server(types.SimpleNamespace(
            config=config, auth=signing, snapshots=state.Snapshots(), secret="unused here"))
        httpd.log = lambda line: print(f"  log: {line}")
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        own = f"http://127.0.0.1:{httpd.server_port}"

        def ask(heading: str, method: str, path: str, body=None, cookie="", origin=own):
            print(f"\n{heading}\n  {method} {path}")
            connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=30)
            headers = {"Cookie": cookie}
            if method == "POST":
                headers |= {"Origin": origin, "Content-Type": "application/json", "X-Quasar-Studio": "1"}
            connection.request(method, path, body and json.dumps(body), headers)
            response = connection.getresponse()
            data = json.loads(response.read())
            connection.close()
            print(f"  {response.status}: {json.dumps(data)[:300]}")
            return response.headers

        print("routes")
        for r in server.routes():
            print(f"  {r.method} {r.pattern}")
        code = signing.new_code()
        ask("without signing in", "GET", "/api/projects")
        ask("a foreign origin tries a good code", "POST", "/api/login", {"code": code}, origin="http://evil.example")
        cookie = ask("the sign-in", "POST", "/api/login", {"code": code})["Set-Cookie"]
        print(f"  cookie flags: {cookie.partition('; ')[2]}")
        ask("the code a second time", "POST", "/api/login", {"code": code})
        token = cookie.partition(";")[0]
        ask("an authorized read", "GET", "/api/projects", cookie=token)
        ask("the nebulas", "GET", f"/api/nebulas?project={project}", cookie=token)
        ask("an unconfigured project", "GET", "/api/nebulas?project=billing", cookie=token)
        httpd.shutdown()
        httpd.server_close()
        thread.join()


if __name__ == "__main__":
    main()
