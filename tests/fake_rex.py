#!/usr/bin/env python3
"""A fake `rex` for tests: answers from the samples in tests/fixtures/studio/rex/, logs every
call and refuses what the real schema refuses.

    fake = fake_rex.install(folder)            # makes the program, as fake.program
    fake.add_session(cwds=["/work/orchestrator"])
    with fake.changing() as state: ...         # anything else about the servers
    fake.calls()                               # [{"argv", "env", "command"}]

The state is a JSON file, read again by every call:
  servers     by endpoint, "" being this machine: running, host_id, sessions, clients, key_life
              (seconds an idempotency key is remembered) and faults
  hosts       the entries `rex hosts` lists besides home
A fault, by command name such as "whoami" or "session.create", changes how a call ends:
{"after": do the work first, "sleep": seconds, "exit", "stdout", "stderr"}."""

from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import os
import re
import shlex
import sys
import time
import uuid
from pathlib import Path

SAMPLES = Path(__file__).resolve().parent / "fixtures" / "studio" / "rex"
HOST = "00000000-0000-4000-8000-000000000010"
SHELL = "com.superlogical.terminal.shell"
OPTIONS = {"shell", "command", "args", "login", "interactive", "cwd", "path_prepend", "env", "size",
           "theme", "initial_input", "exit"}


def sample(name: str) -> dict:
    return json.loads((SAMPLES / f"{name}.json").read_text())


def new_server(host_id: str, **fields) -> dict:
    return {"running": True, "host_id": host_id, "sessions": [], "clients": sample("client-ls")["clients"],
            "keys": {}, "key_life": 60, "faults": {}, **fields}


def new_session(label: str, cwds: list) -> dict:
    """A session with one window and a terminal in each of `cwds`; None is one Rex can't read."""
    return {"session_id": f"session:{uuid.uuid4()}", "label": label, "window_id": f"window:{uuid.uuid4()}",
            "blocks": [{"block_id": f"block:{uuid.uuid4()}", "cwd": cwd} for cwd in cwds]}


class FakeRex:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.program = str(self.folder / "rex")

    @contextlib.contextmanager
    def changing(self):
        with open(self.folder / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads((self.folder / "state.json").read_text())
            yield state
            (self.folder / "state.json").write_text(json.dumps(state))

    def add_session(self, label: str = "retry-uploads", cwds: list = (), endpoint: str = "") -> dict:
        session = new_session(label, list(cwds))
        with self.changing() as state:
            state["servers"][endpoint]["sessions"].append(session)
        return session

    def add_host(self, label: str, endpoint: str, host_id: str) -> dict:
        """Save another host. Returns it as a `host` argument of Rex."""
        with self.changing() as state:
            state["servers"][endpoint] = new_server(host_id)
            state["hosts"].append({"label": label, "endpoint": endpoint, "this_machine": False, "reached": True})
        return {"id": host_id, "endpoint": endpoint}

    def fault(self, command: str, endpoint: str = "", **fault) -> None:
        """End `command` this way from now on; without a fault, normally again."""
        with self.changing() as state:
            state["servers"][endpoint]["faults"][command] = fault

    def server(self, endpoint: str = "", **fields) -> dict:
        with self.changing() as state:
            state["servers"][endpoint].update(fields)
            return copy.deepcopy(state["servers"][endpoint])

    def calls(self, command: str | None = None) -> list[dict]:
        log = self.folder / "log.jsonl"
        found = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [c for c in found if command in (None, c["command"])]


def install(folder: Path) -> FakeRex:
    fake = FakeRex(folder)
    fake.folder.mkdir(parents=True, exist_ok=True)
    (fake.folder / "state.json").write_text(json.dumps({"servers": {"": new_server(HOST)}, "hosts": []}))
    program = Path(fake.program)
    program.write_text(f"#!/bin/sh\nexec {shlex.join([sys.executable, __file__, str(fake.folder)])} \"$@\"\n")
    program.chmod(0o755)
    return fake


# -- the program ---------------------------------------------------------------
class Refusal(Exception):
    def __init__(self, exit_code: int, message: str):
        super().__init__(message)
        self.exit_code = exit_code


def bad_request(why: str) -> Refusal:
    return Refusal(1, f'stream response "control-1" failed: {why} (status=400 code=bad_request)')


def parse(argv: list[str]) -> tuple[dict, list[str]]:
    """The global flags and the rest. Flags are known only where Studio puts them: first."""
    flags, rest = {"autostart": True, "server": "", "client": None}, list(argv)
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag == "--autostart=false":
            flags["autostart"] = False
        elif flag == "-S":
            flags["server"] = rest.pop(0)
        elif flag == "-C":
            flags["client"] = rest.pop(0)
        elif flag == "--timeout":
            rest.pop(0)
        else:
            raise Refusal(2, f"unknown flag: {flag}")
    return flags, rest


def command_name(rest: list[str]) -> str:
    match rest:
        case ["version" | "whoami" | "ls" | "hosts", "--json"]:
            return rest[0]
        case ["session" | "block", "inspect", _, "--json"]:
            return f"{rest[0]} inspect"
        case ["block", "call", "-b", _, "process"]:
            return "process"
        case ["client", "ls", "--json"]:
            return "client ls"
        case ["api", "call", "session.create", _]:
            return "session.create"
        case ["do", "session.select", _, "--json"]:
            return "session.select"
    return "unknown"


def find_session(server: dict, session_id: str) -> dict:
    for session in server["sessions"]:
        if session["session_id"] == session_id:
            return session
    raise Refusal(3, f'session target "{session_id}" not found')


def find_block(server: dict, block_id: str) -> tuple[dict, dict]:
    for session in server["sessions"]:
        for block in session["blocks"]:
            if block["block_id"] == block_id:
                return session, block
    raise Refusal(3, f'block target "{block_id}" not found')


def described(session: dict, server: dict) -> dict:
    answer = sample("session-inspect")
    window, layer = answer["windows"][0], answer["windows"][0]["layers"][0]
    layer["blocks"] = [{**layer["blocks"][0], "block_id": b["block_id"], "host_id": server["host_id"]}
                       for b in session["blocks"]]
    if len(session["blocks"]) == 1:
        layer["layout"] = {"rect": layer["bounds"], "block_id": session["blocks"][0]["block_id"]}
    window["window_id"] = answer["active_window_id"] = session["window_id"]
    return {**answer, "session_id": session["session_id"], "label": session["label"], "windows": [window]}


def create(server: dict, text: str) -> dict:
    try:
        request = json.loads(text)
    except ValueError:
        raise Refusal(2, "invalid JSON in argument")
    if set(request) - {"idempotency_key", "initial_windows", "label"}:
        raise bad_request("unknown field")
    key, label = request.get("idempotency_key", ""), request.get("label", "")
    if len(key.encode()) > 128 or len(label) > 128:
        raise bad_request("too long")
    kept = server["keys"].get(key)
    if key and kept and time.time() - kept["at"] <= server["key_life"]:
        return kept["answer"]
    (window,) = request["initial_windows"]
    block = window["layout"]["block"]
    options = block.get("options", {})
    if block["flavor"] != SHELL:
        raise Refusal(3, f'block flavor not found: "{block["flavor"]}" (status=404 code=not_found)')
    if set(options) - OPTIONS or set(block) - {"flavor", "options", "label"}:
        raise bad_request("unknown field")
    if options.get("command") is not None and options.get("args") is not None:
        raise bad_request("command and args are mutually exclusive")
    cwd = options.get("cwd", "")
    session = new_session(label or "quiet-meadow", [cwd if os.path.isdir(cwd) else os.path.expanduser("~")])
    if "new_cwds" in server:   # what `process` says of new terminals instead
        session["blocks"][0]["cwd"] = server["new_cwds"]
    server["sessions"].append(session)
    answer = sample("session-create")
    answer["session_id"] = session["session_id"]
    answer["initial_windows"][0].update(window_id=session["window_id"], block_ids=[session["blocks"][0]["block_id"]])
    server["keys"][key] = {"at": time.time(), "answer": answer}
    return answer


def process(block: dict) -> dict:
    answer = sample("block-process")
    if block["cwd"] is None:
        return {**answer, "foreground": None, "child": None}
    if isinstance(block["cwd"], list):   # one answer after another, the last one for good
        cwd = block["cwd"].pop(0) if len(block["cwd"]) > 1 else block["cwd"][0]
    else:
        cwd = block["cwd"]
    for each in (answer["foreground"], answer["child"]):
        each["cwd"] = cwd
    return answer


def answer_to(name: str, rest: list[str], flags: dict, state: dict, server: dict) -> dict:
    if name == "version":
        return {"rex_version": "1.0.1", "api_revision": 31}
    if name == "hosts":
        answer = sample("hosts")
        answer["home"]["reached"] = server["running"]
        return {**answer, "hosts": state["hosts"]}
    if not server["running"]:
        if flags["autostart"] and not flags["server"]:
            server["running"] = True
        else:
            raise Refusal(4, "no Rex server is running there, and autostart is disabled")
    if name == "whoami":
        return {**sample("whoami"), "host_id": server["host_id"]}
    if name == "ls":
        return {"sessions": [{k: s[k] for k in ("session_id", "label")} for s in server["sessions"]]}
    if name == "session inspect":
        return described(find_session(server, rest[2]), server)
    if name == "block inspect":
        session, block = find_block(server, rest[2])
        answer = sample("block-inspect")
        answer["block"]["block_id"] = block["block_id"]
        return {**answer, "session_id": session["session_id"]}
    if name == "process":
        return process(find_block(server, rest[3])[1])
    if name == "client ls":
        return {"clients": server["clients"]}
    if name == "session.create":
        return create(server, rest[3])
    if name == "session.select":
        find_session(server, re.sub("^session_id=", "", rest[2]))
        return {}
    raise Refusal(2, f"unknown command {shlex.join(rest)}")


def run(folder: Path, argv: list[str]) -> int:
    fake = FakeRex(folder)
    fault, out, refusal, name = {}, "", None, "unknown"
    with fake.changing() as state:
        try:
            flags, rest = parse(argv)
            name = command_name(rest)
            server = state["servers"].get(flags["server"]) or new_server("", running=False)
            fault = server["faults"].get(name, {})
            if not fault or fault.get("after"):
                out = json.dumps(answer_to(name, rest, flags, state, server))
        except Refusal as e:
            refusal = e
        seen = {"argv": argv, "command": name, "env": sorted(k for k in os.environ if k.startswith("REX_"))}
        with open(folder / "log.jsonl", "a") as log:
            log.write(json.dumps(seen) + "\n")
    time.sleep(fault.get("sleep", 0))
    if refusal:
        print(f"Error: {refusal}", file=sys.stderr)
        return refusal.exit_code
    print(fault.get("stderr", ""), end="", file=sys.stderr)
    print(fault.get("stdout", out))
    return fault.get("exit", 0)


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1]), sys.argv[2:]))
