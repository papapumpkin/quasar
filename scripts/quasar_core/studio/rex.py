"""Rex, the terminal multiplexer that owns the person's terminals, asked through its command line.

Studio lists, inspects, creates and shows sessions. It never types into a terminal and never
ends one. Every command is an argument list with a time limit."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import shutil
import signal
import subprocess
from concurrent.futures import ThreadPoolExecutor

from quasar_core import core
from quasar_core.studio import StudioError

AGENTS = {
    "claude-code": {"label": "Claude Code", "argv": ["claude", "/quasar:nebula"]},
    "codex": {"label": "Codex", "argv": ["codex", "$quasar:nebula"]},
}
# Runs its arguments and then leaves the person a shell in the same terminal.
KEEP_SHELL = 'trap : INT; "$@"; trap - INT; exec "${SHELL:-/bin/sh}" -l'

TERMINAL = "com.superlogical.terminal"
# Rex reads these from its environment, and Studio may itself run inside a Rex terminal.
INHERITED = ("REX_SERVER", "REX_SESSION", "REX_BLOCK", "REX_CLIENT")
ASK_SECONDS = 6       # for a question; Rex itself gives up on a connection after REX_SECONDS
REX_SECONDS = 4
CREATE_SECONDS = 15   # for creating a session, which may have to start the server first
SHELL_SECONDS = 5     # for the person's shell to say whether it finds an agent
MAX_REASON = 300

_CODES = {"not-found": "not-found", "outside-project": "conflict", "rex": "unavailable"}
_SESSION = re.compile(rf"session:{core.UUID}")
_BLOCK = re.compile(rf"block:{core.UUID}")


class SessionError(StudioError):
    """A refusal about sessions; `detail_code` says which."""

    def __init__(self, detail_code: str, message: str):
        super().__init__(_CODES.get(detail_code, "invalid"), message)
        self.detail_code = detail_code


class RexFailure(SessionError):
    """Rex gave no usable answer. `kind` is missing, unreachable, offline (another host),
    not-found, refused (a session wasn't created) or unreadable."""

    def __init__(self, kind: str, message: str):
        super().__init__("rex", message)
        self.kind = kind


class OutcomeUnknown(SessionError):
    """A session may or may not have been created."""

    def __init__(self, message: str):
        super().__init__("rex", message)


def valid_session(session_id) -> str:
    if not isinstance(session_id, str) or not _SESSION.fullmatch(session_id):
        raise SessionError("bad-id", "that is not a Rex session ID")
    return session_id


def is_block(block_id) -> bool:
    return isinstance(block_id, str) and _BLOCK.fullmatch(block_id) is not None


def _answered_session(answer: dict) -> str:
    """The session ID in an answer of Rex, which a malformed one makes unreadable."""
    try:
        return valid_session(answer["session_id"])
    except SessionError:
        raise RexFailure("unreadable", "Rex's answer has no usable session ID")


def _environment() -> dict:
    return {k: v for k, v in os.environ.items() if k not in INHERITED}


@functools.lru_cache(maxsize=None)
def _shell_finds(shell: str, program: str) -> bool | None:
    """Whether the person's interactive login shell finds `program`; None when it doesn't say in time."""
    try:   # its own session, so that it can't take over the terminal Studio runs in
        proc = subprocess.Popen([shell, "-lic", f"command -v {program}"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=_environment(), start_new_session=True)
    except OSError:
        return False
    try:
        return proc.wait(SHELL_SECONDS) == 0
    except subprocess.TimeoutExpired:
        # It may have ended just now; macOS answers EPERM for a group whose processes have all ended.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        return None


def _refused(done: subprocess.CompletedProcess) -> bool:
    """Whether Rex's server answered with an error, as opposed to the connection being lost."""
    return re.search(r"\(status=\d+ code=\w+\)", done.stderr) is not None


class Rex:
    """The `rex` program. A `host` is None for this machine or `{"id", "endpoint"}`; an endpoint
    of None also means this machine. The host found there must have that ID to be used."""

    def __init__(self, program: str | None = None, agents: dict = AGENTS):
        self.program = program or "rex"
        self._agents = agents

    # -- asking ---------------------------------------------------------------
    def _run(self, args: list[str], seconds: float) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([self.program, *args], stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, errors="replace", timeout=seconds, env=_environment())
        except (FileNotFoundError, PermissionError):
            raise RexFailure("missing", "Rex isn't installed, or isn't on Studio's PATH")
        except OSError as e:
            raise RexFailure("unreadable", f"Rex can't be run: {e.strerror}")

    def _ask(self, *args: str, **where) -> dict:
        """The JSON object a command prints."""
        return _json_object(self._output(*args, **where))

    def _output(self, *args: str, host: dict | None = None, client: str | None = None,
                seconds: float | None = None) -> str:
        """What a command prints. It never starts a server."""
        seconds = seconds or ASK_SECONDS
        flags = ["--autostart=false", "--timeout", f"{REX_SECONDS}s"]
        if host and host["endpoint"]:
            flags += ["-S", host["endpoint"]]
        if client:
            flags += ["-C", client]
        try:
            done = self._run([*flags, *args], seconds)
        except subprocess.TimeoutExpired:
            raise RexFailure("unreachable", f"Rex didn't answer within {seconds:g} seconds")
        if done.returncode:
            kind = {3: "not-found", 4: "unreachable"}.get(done.returncode, "unreadable")
            raise RexFailure(kind, _message(done))
        return done.stdout

    def _whoami(self, host: dict | None) -> dict:
        """Who answers at `host`, refused when it isn't the machine that `host` names."""
        try:
            answer = self._ask("whoami", "--json", host=host)
            if not isinstance(answer.get("host_id"), str) or not answer["host_id"]:
                raise RexFailure("unreadable", "Rex didn't say which host it is")
        except RexFailure as e:
            if host and host["endpoint"] and e.kind != "missing":
                raise RexFailure("offline", str(e))
            raise
        if host and host["id"] and answer["host_id"] != host["id"]:
            raise RexFailure("offline", "a different machine answers there now")
        return answer

    # -- hosts ----------------------------------------------------------------
    def status(self) -> dict:
        try:
            answer = self._whoami(None)
        except RexFailure as e:
            state = e.kind if e.kind in ("missing", "unreachable") else "unreadable"
            version = None if state == "missing" else self._version()
            return {"state": state, "version": version, "host_id": None, "reason": str(e)}
        return {"state": "ready", "version": answer.get("rex_version"), "host_id": answer["host_id"],
                "reason": None}

    def _version(self) -> str | None:
        try:
            return self._ask("version", "--json").get("rex_version")
        except RexFailure:
            return None

    def hosts(self) -> list[dict]:
        """This machine first, then the person's other hosts. Labels may repeat."""
        listed = self._ask("hosts", "--json")
        home = listed.get("home") if isinstance(listed.get("home"), dict) else {}
        others = listed.get("hosts") if isinstance(listed.get("hosts"), list) else []
        here = home if home.get("this_machine") else {}
        if not here and home:
            others = [home, *others]
        status = self.status()
        rows = [{"id": status["host_id"], "label": _text(here.get("label")) or "This machine",
                 "endpoint": _text(here.get("endpoint")), "this_machine": True,
                 "online": status["state"] == "ready", "reason": status["reason"]}]
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows += pool.map(self._other_host, others)
        # An address that leads back to this machine is not another host.
        return rows[:1] + [r for r in rows[1:] if r["id"] is None or r["id"] != status["host_id"]]

    def _other_host(self, entry) -> dict:
        entry = entry if isinstance(entry, dict) else {}
        listed = entry.get("endpoints") if isinstance(entry.get("endpoints"), list) else []
        endpoints = [e for e in (entry.get("endpoint"), *listed) if _text(e)]
        row = {"id": None, "label": _text(entry.get("label")) or "Unnamed host",
               "endpoint": endpoints[0] if endpoints else None, "this_machine": False, "online": False,
               "reason": "Rex lists no address for this host"}
        for endpoint in endpoints:   # in the order Rex would try them
            try:
                answer = self._whoami({"id": None, "endpoint": endpoint})
            except RexFailure as e:
                row["reason"] = str(e)
            else:
                return {**row, "id": answer["host_id"], "endpoint": endpoint, "online": True, "reason": None}
        return row

    # -- sessions -------------------------------------------------------------
    def sessions(self, host: dict | None = None) -> list[dict]:
        host_id = self._whoami(host)["host_id"]
        with _reading():
            return [{"host_id": host_id, "session_id": _answered_session(s),
                     "label": _text(s.get("label")) or ""}
                    for s in self._ask("ls", "--json", host=host)["sessions"]]

    def inspect(self, host: dict | None, session_id: str) -> dict:
        valid_session(session_id)
        try:
            if host:
                self._whoami(host)
            return self._inspected(host, session_id)
        except RexFailure as e:
            away = "host-offline" if host and host["endpoint"] else "unreachable"
            state = {"missing": "rex-missing", "offline": "host-offline", "unreachable": away,
                     "not-found": "gone"}.get(e.kind, "unreadable")
            reason = "Rex has no such session any more" if state == "gone" else str(e)
            return no_session(state, reason)

    def _inspected(self, host: dict | None, session_id: str) -> dict:
        answer = self._ask("session", "inspect", session_id, "--json", host=host)
        with _reading():
            windows = answer["windows"] or []
            blocks = [b["block_id"] for w in windows for layer in w["layers"] or []
                      for b in layer["blocks"] or [] if b.get("creator_name") == TERMINAL]
            # The `rex` command that asks is attached itself while it does.
            clients = [{"client_id": c["client_id"], "kind": c["info"].get("kind"),
                        "platform": c["info"].get("platform"), "label": c["info"].get("label")}
                       for c in answer.get("clients") or [] if (c.get("info") or {}).get("kind") not in (None, "cli")]
            result = {"state": "live", "label": _text(answer.get("label")) or "",
                      "window_ids": [w["window_id"] for w in windows], "cwds": [], "clients": clients,
                      "reason": None}
        with ThreadPoolExecutor(max_workers=8) as pool:
            cwds = pool.map(lambda block: self._cwd(block, host), blocks)
            result["cwds"] = list(dict.fromkeys(c for c in cwds if c))
        return result

    def _cwd(self, block_id: str, host: dict | None, seconds: float | None = None) -> str | None:
        """The folder the terminal's program works in; None when Rex can't tell."""
        try:
            answer = self._ask("block", "call", "-b", block_id, "process", host=host, seconds=seconds)
        except RexFailure:
            return None
        found = [p.get("cwd") for p in (answer.get("foreground"), answer.get("child")) if isinstance(p, dict)]
        return next(filter(_text, found), None)

    def terminal_cwd(self, block_id: str, seconds: float) -> str | None:
        """`_cwd` of a terminal on this machine, asked for at most `seconds`."""
        return self._cwd(block_id, None, seconds)

    def session_of_block(self, block_id: str) -> str | None:
        if not is_block(block_id):
            raise SessionError("bad-id", "that is not a Rex block ID")
        try:
            answer = self._ask("block", "inspect", block_id, "--json")
        except RexFailure as e:
            if e.kind == "not-found":
                return None
            raise
        with _reading():
            return _answered_session(answer)

    def create(self, key: str, label: str, cwd: str, agent: str) -> dict:
        """Create a session that runs `agent`. Raises OutcomeUnknown when it may exist all the
        same; repeating the call with the same key soon after is then safe. `host_id` is None when
        the session exists but Rex didn't say which host it is on."""
        if agent not in self._agents:
            raise SessionError("agent-missing", f"Studio knows no agent {agent!r}")
        command = ["/bin/sh", "-c", KEEP_SHELL, "quasar-studio", *self._agents[agent]["argv"]]
        options = {"command": command, "cwd": cwd, "interactive": True}
        request = {"idempotency_key": key, "label": label, "initial_windows": [
            {"layout": {"block": {"flavor": f"{TERMINAL}.shell", "options": options}}}]}
        try:
            done = self._run(["api", "call", "session.create", json.dumps(request)], CREATE_SECONDS)
        except subprocess.TimeoutExpired:
            raise OutcomeUnknown(f"Rex didn't answer within {CREATE_SECONDS:g} seconds")
        if done.returncode:
            # 2: the command line was refused; 4: no server was reached. Neither sent the request.
            if done.returncode in (2, 4) or _refused(done):
                raise RexFailure("refused", _message(done))
            raise OutcomeUnknown(_message(done))
        try:
            with _reading():
                answer = _json_object(done.stdout)
                made = {"session_id": _answered_session(answer),
                        "block_id": answer["initial_windows"][0]["block_ids"][0]}
        except RexFailure as e:
            raise OutcomeUnknown(str(e))
        return {"host_id": self.status()["host_id"], **made}

    def show(self, session_id: str) -> dict:
        """Bring a session of this machine to the front in the Rex app, when exactly one is connected."""
        valid_session(session_id)
        try:
            with _reading():
                apps = [c["client_id"] for c in self._ask("client", "ls", "--json")["clients"]
                        if (c.get("info") or {}).get("kind") == "app" and c.get("connection_state") == "connected"]
            if len(apps) != 1:
                return {"shown": False, "reason": "several Rex apps are connected" if apps else
                        "no Rex app is connected"}
            self._output("do", "session.select", f"session_id={session_id}", client=apps[0])
        except RexFailure as e:
            return {"shown": False, "reason": str(e)}
        return {"shown": True, "reason": None}

    # -- agents ---------------------------------------------------------------
    def agents(self) -> list[dict]:
        with ThreadPoolExecutor(max_workers=8) as pool:
            installed = pool.map(self.installed, self._agents)
            return [{"id": name, "label": self._agents[name]["label"], "installed": found}
                    for name, found in zip(self._agents, installed)]

    def installed(self, agent: str) -> bool | None:
        """Whether the agent's program is found; None when the person's shell didn't say in time."""
        if not isinstance(agent, str) or agent not in self._agents:
            return False
        program = self._agents[agent]["argv"][0]
        return shutil.which(program) is not None or _shell_finds(os.environ.get("SHELL") or "/bin/sh", program)


def no_session(state: str, reason: str) -> dict:
    """What `Rex.inspect` gives for a session it has nothing to show of."""
    return {"state": state, "label": None, "window_ids": [], "cwds": [], "clients": [], "reason": reason}


@contextlib.contextmanager
def _reading():
    """Turns an answer without the expected shape into a RexFailure."""
    try:
        yield
    except (KeyError, TypeError, AttributeError, IndexError) as e:
        raise RexFailure("unreadable", "Rex's answer doesn't have the expected form") from e


def _json_object(text: str) -> dict:
    try:
        answer = json.loads(text)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise RexFailure("unreadable", "Rex's answer isn't the expected JSON")
    return answer


def _message(done: subprocess.CompletedProcess) -> str:
    lines = done.stderr.strip().removeprefix("Error: ").splitlines()
    return lines[0][:MAX_REASON] if lines else f"rex ended with exit status {done.returncode}"


def _text(value) -> str | None:
    return value if isinstance(value, str) and value else None
