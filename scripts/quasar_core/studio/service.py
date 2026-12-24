"""The Studio server as a process: starting it, finding it, stopping it and removing its folder.

`server.json` records the process, its port and a secret. A process is believed to be Studio
only once it has answered a fresh nonce with that secret. The server holds `server.lock` for as
long as it lives, so there is never a second one. Run as a program, this module is the server
that `start` leaves behind; its output is `studio.log`."""

from __future__ import annotations

import fcntl
import hmac
import http.client
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

from quasar_core import core
from quasar_core import nebula_store
from quasar_core.studio import StudioError
from quasar_core.studio import auth
from quasar_core.studio import config
# A module that registers routes must be imported here: the real server has only the routes of the
# modules this process has loaded.
from quasar_core.studio import comment_routes  # noqa: F401
from quasar_core.studio import dream_routes  # noqa: F401
from quasar_core.studio import inbox  # noqa: F401
from quasar_core.studio import linker
from quasar_core.studio import plan_routes  # noqa: F401
from quasar_core.studio import revisions
from quasar_core.studio import rex
from quasar_core.studio import run_routes  # noqa: F401
from quasar_core.studio import server
from quasar_core.studio import session_routes  # noqa: F401
from quasar_core.studio import sessions
from quasar_core.studio import state
from quasar_core.studio import store
from quasar_core.studio import times

START_SECONDS = 60   # how long `start` waits for its server; slow machines need it
STOP_SECONDS = 15
ANSWER_SECONDS = 5   # how long the server may take to prove its identity
MAX_LOG = 1_000_000  # bytes; a longer log starts again

# Starts the server from a short-lived helper, so it isn't a child of the command that asked
# for it, and prints its process ID. The helper's stderr is the log.
DETACH = ("import subprocess, sys; print(subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, "
          "stdout=sys.stderr, start_new_session=True).pid)")


def loopback(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def recorded() -> dict | None:
    """What server.json says, or None without one that can be read."""
    try:
        info = store.parse_json((store.studio_home() / "server.json").read_bytes())
    except (OSError, ValueError):
        return None
    kinds = {"pid": int, "port": int, "secret": str, "started": str}
    if not isinstance(info, dict) or any(type(info.get(key)) is not kind for key, kind in kinds.items()):
        return None
    return info if info["pid"] > 0 and 0 < info["port"] < 65536 else None


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        pass
    return True


def running() -> dict | None:
    """The recorded server with its `version`, if it answers and proves it is the one."""
    info = recorded()
    if info is None or not alive(info["pid"]):
        return None
    nonce = secrets.token_hex(16)
    connection = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=ANSWER_SECONDS)
    try:
        connection.request("GET", f"/api/identity?nonce={nonce}")
        answer = store.parse_json(connection.getresponse().read(10_000))
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        connection.close()
    if not isinstance(answer, dict):
        return None
    proof = server.identity_proof(info["secret"], nonce)
    if not hmac.compare_digest(str(answer.get("proof")).encode("utf-8", "replace"), proof.encode()):
        return None
    return {**info, "version": str(answer.get("version"))}


def unproven() -> int | None:
    """The recorded process when it is alive, for a caller that `running` told nothing."""
    info = recorded()
    return info["pid"] if info and alive(info["pid"]) else None


def _lock_server() -> int | None:
    """The server's lock, or None while a server holds it."""
    fd = store.open_lock("server")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def _bind(services, port: int) -> server.StudioServer:
    taken = StudioError("conflict", f"port {port} is in use by another program; "
                                    "choose one with `quasar.py studio start --port N`")
    if port:
        # Where the other program listens on every address, macOS would let us have this one too.
        with socket.socket() as probe:
            probe.settimeout(ANSWER_SECONDS)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise taken
    try:
        return server.make_server(services, port)
    except PermissionError:
        raise StudioError("refused", f"port {port} needs administrator rights; choose one above 1023")
    except OSError:
        raise taken


def serve(port: int, started=lambda info: None, log=None) -> None:
    """Serve from this process until it is stopped. `started` is called with what server.json
    records once the server is reachable."""
    # Never closed: the lock must last until the process, with every thread of it, has ended.
    if _lock_server() is None:
        raise StudioError("conflict", "another Studio server is running already")
    provider = rex.Rex()
    bindings = sessions.Sessions(provider, store.studio_home() / "sessions.json")
    snapshots = state.Snapshots()
    services = types.SimpleNamespace(config=config, auth=auth.Auth(), snapshots=snapshots, rex=provider,
                                     sessions=bindings, revisions=revisions.Revisions(snapshots),
                                     secret=secrets.token_hex(32))
    httpd = _bind(services, port)
    if log:
        httpd.log = log
    info = {"pid": os.getpid(), "port": httpd.server_port, "secret": services.secret,
            "started": times.utc(time.time())}
    stopping = threading.Event()
    watchers = [threading.Thread(target=watcher.watch, args=(stopping, httpd.log), daemon=True)
                for watcher in (linker.Linker(provider, bindings), services.revisions)]
    try:
        store.write_json("server.json", info)
        for watcher in watchers:
            watcher.start()
        started(info)
        httpd.serve_forever()
    finally:
        stopping.set()
        httpd.server_close()
        (store.studio_home() / "server.json").unlink(missing_ok=True)


def start(port: int | None) -> dict:
    """The running server, started now in the background unless there is one."""
    with store.locked("start"):
        live = running()
        if live is None:
            live = _start_detached(config.load()["port"] if port is None else port)
        elif port and port != live["port"]:
            raise StudioError("conflict", f"Studio runs on port {live['port']} already; run "
                                          "`quasar.py studio stop` first to change the port")
    if port:
        config.set_port(port)
    return live


def _start_detached(port: int) -> dict:
    log = store.made_home() / "studio.log"
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(fd, 0o600)
        helper = subprocess.run(
            [sys.executable, "-W", "ignore", "-c", DETACH, *core.program_command("studio.service", str(port))],
            cwd="/", env={**os.environ, "QUASAR_HOME": str(nebula_store.quasar_home())},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=f, text=True, check=True,
            timeout=START_SECONDS)
    pid = int(helper.stdout)
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        ended = not alive(pid)
        if live := running():
            return live
        if ended:
            raise StudioError("unavailable", "Studio did not start: "
                              + (log.read_text(errors="replace").strip() or "its server ended at once"))
        time.sleep(0.1)
    os.kill(pid, signal.SIGTERM)
    raise StudioError("unavailable", f"Studio did not start within {START_SECONDS} seconds")


def stop() -> bool:
    """Stop the server; whether there was one. Only a process that proves it is Studio is
    stopped."""
    live = running()
    if live is None:
        if pid := unproven():
            raise StudioError("refused", f"process {pid} is recorded as Studio's server but doesn't prove "
                                         "that it is, so it was left alone")
        return False
    os.kill(live["pid"], signal.SIGTERM)
    deadline = time.monotonic() + STOP_SECONDS
    while (lock := _lock_server()) is None:
        if time.monotonic() > deadline:
            raise StudioError("unavailable", f"Studio's server, process {live['pid']}, did not stop within "
                                             f"{STOP_SECONDS} seconds")
        time.sleep(0.05)
    os.close(lock)
    return True


def held_files() -> list[Path]:
    """What Studio's folder holds, for a person who thinks of removing it."""
    home = store.studio_home()
    if home.is_symlink():
        raise StudioError("refused", f"{home} is a symlink, not Studio's own folder; remove it yourself")
    return sorted(home.iterdir()) if home.is_dir() else []


def uninstall() -> None:
    """Stop the server and delete Studio's folder, and nothing else."""
    held_files()   # refuses a symlink
    home = store.studio_home()
    if not home.is_dir():
        return
    stop()
    lock = _lock_server()
    if lock is None:
        raise StudioError("refused", "a Studio server is running that server.json doesn't lead to; "
                                     "stop it first")
    try:
        shutil.rmtree(home)
    finally:
        os.close(lock)


def _write_log(line: str) -> None:
    """A line in studio.log, which is this process's stderr."""
    if os.fstat(sys.stderr.fileno()).st_size > MAX_LOG:
        os.ftruncate(sys.stderr.fileno(), 0)
    print(line, file=sys.stderr, flush=True)


def _main(port: int) -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        serve(port, log=_write_log)
    except core.QuasarError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    _main(int(sys.argv[1]))
