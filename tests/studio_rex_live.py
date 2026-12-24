#!/usr/bin/env python3
"""Show, with the real Rex, that a session Studio creates outlives Studio and keeps a shell when
its agent ends. The "agent" is a fixed `sh` script in a temporary repository. The script closes
the one session it creates, and prints nothing about the person's own sessions."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from quasar_core import gitops  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import rex  # noqa: E402
from quasar_core.studio import sessions  # noqa: E402
from quasar_core.studio import store  # noqa: E402

# Notes its process ID, its terminal and the agents found here, then runs until told to end, or for
# a minute.
MARKER = """
echo "$REX_BLOCK" > block
for name in "$@"; do command -v "$name" > /dev/null && echo "$name"; done > found
echo $$ > marker.tmp && mv marker.tmp marker.pid
n=0; while [ ! -e end ] && [ $n -lt 300 ]; do sleep 0.2; n=$((n + 1)); done
"""
PROGRAMS = {name: agent["argv"][0] for name, agent in rex.AGENTS.items()}
AGENTS = {"marker": {"label": "Marker", "argv": ["sh", "-c", MARKER, "marker", *PROGRAMS.values()]}}


def short(rex_id: str) -> str:
    return f"{rex_id.partition(':')[0]}:...{rex_id[-6:]}"


def ask(*args: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in rex.INHERITED}
    done = subprocess.run(["rex", "--autostart=false", *args], env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=15, check=True)
    return json.loads(done.stdout or "{}")


def wait_for(what: str, ready):
    end = time.monotonic() + 20
    while not (found := ready()):
        if time.monotonic() > end:
            raise SystemExit(f"FAILED: waited 20 seconds for {what}")
        time.sleep(0.1)
    return found


def expect(what: str, true) -> None:
    print(f"  {what}: {'yes' if true else 'NO'}")
    if not true:
        raise SystemExit("FAILED")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def studio() -> tuple[rex.Rex, sessions.Sessions]:
    """What Studio holds after a start: nothing but what is on disk."""
    provider = rex.Rex(agents=AGENTS)
    return provider, sessions.Sessions(provider, store.studio_home() / "sessions.json")


def show(project: dict, request_id: str) -> None:
    folder = Path(project["path"])
    provider, store = studio()
    bound = store.launch(request_id, project, "marker", "quasar live check")
    print(f"created {short(bound['session_id'] or 'none')}, status {bound['status']}")
    expect("bound without a reservation", bound["status"] == "bound" and bound["reason"] is None)
    expect("the same request gives the same binding", store.launch(request_id, project, "marker", "") == bound)
    wait_for("the marker process", (folder / "marker.pid").exists)
    pid = int((folder / "marker.pid").read_text())
    expect("the marker process runs in it", alive(pid))
    found = (folder / "found").read_text().split()
    for agent in rex.Rex().agents():
        if agent["installed"]:
            expect(f"{agent['label']} is found inside that terminal", PROGRAMS[agent["id"]] in found)
        else:
            print(f"  {agent['label']}: Studio calls it {'not installed' if agent['installed'] is False else 'unknown'}")

    provider, store = studio()
    (again,) = store.all()
    state = store.state(again["id"])
    print(f"Studio restarted: {short(again['session_id'])}, state {state['state']}")
    expect("the same session ID", again["session_id"] == bound["session_id"])
    expect("still live, in the project's folder", state["state"] == "live" and state["cwds"] == [project["path"]])
    expect("the marker has the same process ID and still runs",
           alive(pid) and int((folder / "marker.pid").read_text()) == pid)

    (block,) = [b for w in ask("session", "inspect", again["session_id"], "--json")["windows"]
                for layer in w["layers"] for b in layer["blocks"]]
    block_id = block["block_id"]
    expect("Rex set REX_BLOCK to this terminal", (folder / "block").read_text().strip() == block_id)
    expect("block inspect names the session at its top level, and Studio finds it by the block",
           ask("block", "inspect", block_id, "--json")["session_id"] == again["session_id"]
           == provider.session_of_block(block_id))

    (folder / "end").touch()
    wait_for("the marker to end", lambda: not alive(pid))
    shell = Path(os.environ.get("SHELL") or "/bin/sh").name

    def shell_left():
        child = ask("block", "call", "-b", block_id, "process")["child"]
        return child if child and child["name"] == shell else None
    child = wait_for("a shell in the terminal", shell_left)
    print(f"the agent ended: {short(block_id)}, state {store.state(again['id'])['state']}")
    expect("the same terminal has a live shell", alive(child["pid"]) and child["pid"] != pid)


def close(project: dict, request_id: str) -> None:
    """End the session this script created, and no other. When the call that created it wasn't
    answered, the same request says which one it is."""
    _, store = studio()
    for made in store.all():
        if made["request_id"] != request_id:
            continue
        if made["status"] == "creating":
            made = store.launch(request_id, project, "marker", "")
        if made["session_id"] is None:
            print(f"no session to close is known: {made['status']}")
            continue
        ask("api", "call", "session.destroy", json.dumps({"session_id": made["session_id"]}))
        print(f"closed {short(made['session_id'])}, state {store.state(made['id'])['state']}")


def main() -> None:
    status = rex.Rex().status()
    if status["state"] != "ready":
        print(f"skipped: Rex is {status['state']}")
        return
    print(f"Rex {status['version']}")
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve() / "orchestrator"
        repo.mkdir()
        os.environ["QUASAR_HOME"] = str(repo.parent / "home")
        gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
        request_id = f"live-{uuid.uuid4()}"
        project = config.add_project(repo)
        try:
            show(project, request_id)
        finally:
            close(project, request_id)


if __name__ == "__main__":
    main()
