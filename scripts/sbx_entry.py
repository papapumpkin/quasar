"""Quasar CLI and authenticated local IPC for the isolated pilot."""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import platform
import re
import socket
import stat
import sys
from urllib.parse import urlsplit

import quasar
from sbx_broker import Broker, path_scope
from sbx_git import Git
from sbx_runtime import Runtime, BoundaryError, HOST, SHA, bounded, digest, object_json, require, trusted_json


WIRE_LIMIT = 512 * 1024
RPC_TIMEOUT = 1000
SIGNATURES = {
    "status": (),
    "start_phase": ("phase",),
    "resume_phase": ("phase",),
    "verify_candidate": ("phase", "expected"),
    "review_data": ("phase",),
    "review": ("phase", "sha", "record", "verdict"),
    "land": ("phase", "sha"),
    "publish_reviewed_commit": ("sha", "ref"),
    "final_data": (),
    "final_review": ("record", "verdict"),
    "worker_command": ("phase", "command"),
    "submit": ("phase",),
    "request_access": ("phase", "url", "method"),
    "access_details": ("nonce",),
    "approve_access": ("nonce", "scope_digest"),
}
OPERATIONS = {
    "scheduler": {"status", "start_phase", "resume_phase", "verify_candidate", "land", "review_data",
                  "final_data", "publish_reviewed_commit"},
    "worker": {"worker_command", "submit", "request_access"},
    "reviewer": {"review_data", "review", "final_data", "final_review", "verify_candidate"},
    "operator": {"access_details", "approve_access"},
}


def secure_path(value, owner, *, directory=False):
    path = Path(value)
    require(path.is_absolute() and path == path.resolve(), "operator path must be absolute and canonical")
    for parent in reversed(path.parents):
        info = parent.stat()
        require(info.st_uid in (0, owner) and not info.st_mode & 0o022,
                "operator path traverses a writable directory")
    info = path.stat()
    mode = stat.S_ISDIR if directory else stat.S_ISREG
    require(info.st_uid in (0, owner) and not info.st_mode & 0o022 and mode(info.st_mode),
            "operator path is untrusted")
    return path


def operators_profile(path):
    owner = os.geteuid()
    path = secure_path(path, owner)
    profile = trusted_json(path, owner)
    expected = {"repo", "nebula", "base", "https", "qualification_policy", "private_snapshots",
                "remote", "publish_ref", "scheduler_uid", "reviewer_uid", "socket", "sbx"}
    require(set(profile) == expected and type(profile["https"]) is list
            and len(profile["https"]) <= 24 and type(profile["private_snapshots"]) is list
            and len(profile["private_snapshots"]) <= 4, "invalid operator profile schema")
    require(all(type(profile[k]) is int and 0 < profile[k] < 2**31
                for k in ("scheduler_uid", "reviewer_uid"))
            and len({owner, profile["scheduler_uid"], profile["reviewer_uid"]}) == 3
            and owner > 0, "broker, scheduler and reviewer must use separate non-root OS identities")
    require(type(profile["qualification_policy"]) is str
            and re.fullmatch(r"[a-f0-9]{64}", profile["qualification_policy"]),
            "invalid preflight policy identity")
    require(type(profile["nebula"]) is str and quasar.NAME_RE.fullmatch(profile["nebula"])
            and type(profile["base"]) is str and re.fullmatch(r"refs/heads/[a-zA-Z0-9._/-]+", profile["base"])
            and type(profile["publish_ref"]) is str
            and re.fullmatch(r"refs/heads/[a-zA-Z0-9._/-]+", profile["publish_ref"]),
            "invalid operator Git refs")
    remote = urlsplit(profile["remote"])
    require(remote.scheme == "https" and remote.netloc == remote.hostname
            and remote.hostname and HOST.fullmatch(remote.hostname)
            and not (remote.query or remote.fragment) and re.fullmatch(r"/[a-zA-Z0-9._/-]+", remote.path),
            "publication requires an operator-authorized HTTPS repository")
    for host in profile["https"]:
        require(path_scope("https://" + host, "GET")["host"] == host, "invalid approved HTTPS host")
    for entry in profile["private_snapshots"]:
        require(type(entry) is dict and set(entry) == {"archive", "commit", "sha256"}
                and SHA.fullmatch(entry["commit"]) and re.fullmatch(r"[a-f0-9]{64}", entry["sha256"]),
                "invalid pinned private snapshot")
        secure_path(entry["archive"], owner)
    secure_path(profile["repo"], owner, directory=True)
    secure_path(profile["sbx"], owner)
    return profile


def param_values(operation, arguments):
    require(operation in SIGNATURES and type(arguments) is dict
            and set(arguments) == set(SIGNATURES[operation]), "invalid broker operation arguments")
    for key, value in arguments.items():
        if key == "expected" and value is None:
            continue
        require(type(value) is str and len(value) <= (16384 if key == "command" else 512),
                "invalid broker argument")
        if key == "phase":
            require(quasar.NAME_RE.fullmatch(value), "invalid phase")
        if key in ("sha", "expected"):
            require(SHA.fullmatch(value), "expected a pinned commit")
    return [arguments[key] for key in SIGNATURES[operation]]


def dispatch(broker, role, operation, arguments):
    require(role in OPERATIONS and operation in OPERATIONS[role], "broker operation denied")
    args = param_values(operation, arguments)
    with broker.nebula.lock():
        if operation == "status":
            return status(broker)
        names = {"publish_reviewed_commit": "publication", "resume_phase": "start_phase",
                 "access_details": "access_for_operator"}
        return getattr(broker, names.get(operation, operation))(*args)


def status(broker):
    _, phases, state = broker.state()
    scheduler = quasar._sibling("scheduler")
    events = quasar._ledger().read_ledger(broker.nebula.dir)
    actions = scheduler.next_actions(scheduler.specs_of(phases), events)
    return {"mode": "sbx", "actions": [{"action": a["action"], "phase": a["phase"], "sha": a["sha"]}
                                        for a in actions], "publish_ref": broker.profile["publish_ref"]}


def peer_uid(sock):
    uid, group = ctypes.c_uint(), ctypes.c_uint()
    library = ctypes.CDLL(None)
    require(library.getpeereid(sock.fileno(), ctypes.byref(uid), ctypes.byref(group)) == 0,
            "cannot authenticate isolated local peer")
    return uid.value


def receive(stream):
    raw = stream.readline(WIRE_LIMIT + 1)
    require(raw.endswith(b"\n") and len(raw) <= WIRE_LIMIT, "isolated transport frame is invalid")
    return object_json(raw)


def send(stream, value):
    raw = json.dumps(value, ensure_ascii=True).encode() + b"\n"
    require(len(raw) <= WIRE_LIMIT, "isolated response exceeded its limit")
    stream.write(raw)
    stream.flush()


def serve(profile_file):
    require(platform.system() == "Darwin" and platform.machine() == "arm64",
            "local isolated mode requires Apple silicon")
    profile = operators_profile(profile_file)
    owner = os.geteuid()
    root = secure_path(quasar.quasar_home(), owner, directory=True)
    require(root.stat().st_uid == owner and not root.stat().st_mode & 0o077,
            "broker state directory must deny access to other OS identities")
    evidence = secure_path(os.environ.get("QUASAR_SBX_EVIDENCE", ""), owner, directory=True)
    runtime = Runtime(profile["sbx"], evidence, profile)
    runtime.qualify()
    nebula = quasar.Nebula(profile["nebula"], cwd=profile["repo"])
    require(nebula.dir.is_dir(), "operator must install the approved nebula plan")
    state = nebula.load_state()
    require(state.get("coder_runtime", "sbx") == "sbx", "run already uses trusted mode")
    git = Git(nebula.repo, profile["remote"], profile["publish_ref"])
    broker = Broker(nebula, runtime, git, profile)
    location = Path(profile["socket"])
    secure_path(location.parent, owner, directory=True)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(location))
        try:
            location.chmod(0o666)
            listener.listen(8)
            while True:
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(3)
                    try:
                        uid = peer_uid(connection)
                        with connection.makefile("rwb") as stream:
                            request = receive(stream)
                            role = request.get("role")
                            authorized = {
                                owner: "operator", profile["reviewer_uid"]: "reviewer",
                                profile["scheduler_uid"]: "scheduler",
                            }.get(uid)
                            require(authorized is not None and
                                    (authorized == role or authorized == "scheduler" and role == "worker"),
                                    "isolated local peer lacks that capability")
                            require(request.get("nebula") == nebula.name,
                                    "transport request belongs to another run")
                            try:
                                result = dispatch(broker, role, request.get("operation"), request.get("arguments"))
                                send(stream, {"result": result})
                            except (BoundaryError, quasar.QuasarError) as exc:
                                send(stream, {"error": str(exc)})
                    except (OSError, ValueError, BoundaryError):
                        continue
        finally:
            location.unlink()


def request(nebula, role, operation, **arguments):
    location = os.environ.get("QUASAR_SBX_SOCKET")
    if not location:
        raise quasar.QuasarError("Isolated mode requires the dedicated broker and QUASAR_SBX_SOCKET.")
    try:
        path = Path(location)
        info = path.lstat()
        require(stat.S_ISSOCK(info.st_mode) and info.st_uid not in (0, os.geteuid())
                or role == "operator" and stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid(),
                "isolated endpoint is not owned by the broker principal")
        secure_path(path.parent, info.st_uid, directory=True)
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(RPC_TIMEOUT)
            connection.connect(location)
            require(peer_uid(connection) == info.st_uid, "isolated server identity changed")
            with connection.makefile("rwb") as stream:
                send(stream, {"role": role, "operation": operation, "nebula": nebula,
                              "arguments": arguments})
                response = receive(stream)
        require(set(response) == {"result"} and type(response["result"]) is dict,
                response.get("error", "broker operation failed"))
        return response["result"]
    except (BoundaryError, OSError, ValueError) as exc:
        raise quasar.QuasarError(f"Isolated mode could not complete {operation}: {exc}") from exc


def cli_start(nebula, meta, phases, state, args):
    if args.base is not None:
        raise quasar.QuasarError("The isolated broker selects the base from the operator profile.")
    print(json.dumps(request(nebula.name, "scheduler", "start_phase", phase=args.phase)))
    return 0


def cli_check(nebula, args):
    result = request(nebula.name, "scheduler", "verify_candidate", phase=args.phase, expected=None)
    print(json.dumps(result))
    return 0 if result["ok"] else quasar.EXIT_FAIL


def cli_review(nebula, args):
    raise quasar.QuasarError("Isolated review must use the independent reviewer capability.")


def cli_land(nebula, args):
    result = request(nebula.name, "scheduler", "land", phase=args.phase, sha=args.sha)
    print(json.dumps(result))
    return 0 if result["landed"] else quasar.EXIT_BEHIND


def serve_cli(profile_file):
    try:
        return serve(profile_file)
    except (BoundaryError, OSError, ValueError, KeyError, TypeError) as exc:
        raise quasar.QuasarError(f"Isolated broker startup blocked: {exc}") from exc


def call_cli(args):
    try:
        arguments = object_json(args.arguments)
        param_values(args.operation, arguments)
        result = request(args.nebula, args.role, args.operation, **arguments)
        if args.operation == "access_details":
            result = {"scope": result, "scope_digest": digest(result)}
        print(json.dumps(result, indent=2))
        return 0
    except (BoundaryError, TypeError) as exc:
        raise quasar.QuasarError(str(exc)) from exc


def routed_cli(args):
    # A socket-bound CLI does not even initialize a host checkout or open state.
    from types import SimpleNamespace
    nebula = SimpleNamespace(name=args.nebula)
    if args.command == "start":
        return cli_start(nebula, None, None, None, args)
    if args.command == "check":
        return cli_check(nebula, args)
    if args.command == "review":
        return cli_review(nebula, args)
    if args.command == "land":
        return cli_land(nebula, args)
    if args.command == "judge":
        return isolated_judge(args)
    print(json.dumps(request(args.nebula, "scheduler", "status"), indent=2))
    return 0



def isolated_judge(args):
    judge = quasar._judge()
    config = judge.load_config(quasar.quasar_home(), os.environ)
    if config is None:
        print("judge: not configured")
        return 0
    data = request(args.nebula, "scheduler", "review_data", phase=args.phase)
    if args.sha != data["candidate"]:
        raise quasar.QuasarError("Candidate changed before the fast judge received its data.")
    phase = {"id": args.phase, "title": data["title"], "body": data["spec"], "checks": data["checks"]}
    proof, sha = data["proof"], data["candidate"]
    facts = judge.phase_facts(data["changes"], proof, sha, sha, phase)
    record = judge.judge_phase(config, phase, quasar.sections(phase["body"]), facts,
                               proof, data["diff"], None, sha)
    print("\n".join(judge.result_lines(record, args.phase)))
    return 0
