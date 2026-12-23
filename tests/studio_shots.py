#!/usr/bin/env python3
"""Pictures of Studio's screens at a desktop's and a phone's size, for a person or reviewer to
judge.

    python3 tests/studio_shots.py --out DIR SCREEN...

It builds invented nebulas in a temporary QUASAR_HOME, opens each screen in headless Chrome,
saves <screen>-<size>.png in DIR and prints what each picture shows. A screen registers with
`screen(name, address)`."""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_world  # noqa: E402
import test_quasar  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core.studio import auth  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import service  # noqa: E402, F401  registers every route
from quasar_core.studio import state  # noqa: E402

SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
HOUR = 3600
SCREENS: dict[str, tuple[str, str]] = {}


def screen(name: str, address: str, ready: str = "document.querySelector('main .item') !== null") -> None:
    """Offer the screen at `address` as `name`. Its picture is taken once the script `ready` is true."""
    SCREENS[name] = address, ready


screen("inbox", "#/inbox")
screen("nebulas", "#/nebulas")


def build_nebulas(quasar: Path, orchestrator: Path) -> None:
    """One nebula or more for every group of the inbox, in two projects."""
    make = studio_world.nebula
    make(quasar, "spec-conflict", "Resolve a spec conflict", {"collect": "passed", "compare": "spec-defect"},
         ago=480, titles={"compare": "Compare the results"}, notes={"compare": "Two criteria contradict each other"})
    make(orchestrator, "retry-limit", "Choose a retry limit", {"classify": "pending", "backoff": "pending"}, ago=1260)
    make(orchestrator, "job-handoff", "Hand over jobs between workers", {"lease": "passed", "handover": "running"},
         ago=2 * HOUR, comments=[studio_world.comment(
             "c1", "Is one lease enough?", "Yes: a worker renews its lease while it works.", ago=2 * HOUR)])
    make(quasar, "lease-expiry", "Expire leases on time", {"expiry": "running", "recovery": "pending"},
         ago=3 * HOUR, capped="expiry", titles={"expiry": "Reject an expired lease"})
    make(quasar, "challenger-replay", "Challenger replay",
         {"collect": "passed", "generalist": "passed", "challenger": "running", "compare": "pending"}, ago=240)
    make(orchestrator, "worker-retry", "Retry a lost worker", {"detect": "pending"}, ago=5 * HOUR, approved=True)
    make(orchestrator, "cluster-rollout", "Cluster rollout", {"build": "passed", "ship": "passed"}, ago=26 * HOUR)


@contextlib.contextmanager
def studio(build=build_nebulas):
    """The address and sign-in of a Studio server in this process that shows invented nebulas."""
    before = os.environ.get("QUASAR_HOME")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        os.environ["QUASAR_HOME"] = str(work / "home")
        try:
            repos = [work / name for name in ("quasar", "orchestrator")]
            for repo in repos:
                repo.mkdir()
                gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
                config.add_project(repo)
            build(*repos)
            signing = auth.Auth()
            httpd = server.make_server(types.SimpleNamespace(
                config=config, auth=signing, snapshots=state.Snapshots(), secret="unused here"))
            httpd.log = lambda line: None
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{httpd.server_port}", signing
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join()
        finally:
            if before is None:
                del os.environ["QUASAR_HOME"]
            else:
                os.environ["QUASAR_HOME"] = before


def take(page: test_quasar.LivePage, name: str, out: Path) -> None:
    address, ready = SCREENS[name]
    for size, (width, height) in SIZES.items():
        page.send("Emulation.setDeviceMetricsOverride",
                  {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
        page.eval(f"""if (location.hash !== {address!r}) {{
            document.querySelector('.screen').classList.add('old'); location.hash = {address!r}; }}""")
        page.wait_for(f"!document.querySelector('.old') && ({ready})")
        page.eval("window.scrollTo(0, 0); document.activeElement.blur()")
        data = base64.b64decode(page.send("Page.captureScreenshot", {"format": "png"})["data"])
        (out / f"{name}-{size}.png").write_bytes(data)
        heading = page.eval("document.querySelector('h1').innerText")
        items = page.eval("[...document.querySelectorAll('main .item')].filter((n) => n.checkVisibility()).length")
        content = page.eval("document.documentElement.scrollWidth")
        print(f"{name}-{size}.png  {width}x{height}  sha256 {hashlib.sha256(data).hexdigest()}\n"
              f"  heading: {heading}   items: {items}   content width: {content} of {width}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="the folder for the pictures")
    parser.add_argument("screens", nargs="+", choices=sorted(SCREENS), metavar="SCREEN",
                        help=f"one of {', '.join(sorted(SCREENS))}")
    parser.add_argument("--light", action="store_true", help="the light scheme instead of the dark one")
    args = parser.parse_args(argv)
    if not test_quasar.CHROME:
        sys.exit("no Chrome or Chromium found; set QUASAR_CHROME")
    args.out.mkdir(parents=True, exist_ok=True)
    browser = test_quasar.Chrome()
    case = unittest.TestCase()   # LivePage leaves its cleanup to a test
    case.chrome = browser
    try:
        with studio() as (origin, signing):
            page = test_quasar.LivePage(case, auth.link(origin, signing.new_code()))
            page.send("Emulation.setEmulatedMedia", {"features": [
                {"name": "prefers-color-scheme", "value": "light" if args.light else "dark"}]})
            page.wait_for("document.querySelector('main h1') !== null")
            for name in args.screens:
                take(page, name, args.out)
            case.doCleanups()
    finally:
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
