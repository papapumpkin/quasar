"""Pinned Docker Sandboxes transport used by the isolated phase broker."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import tempfile
import time
import uuid

from quasar_core.quasar import QuasarError, error_text


VERSION = "0.55.0"
CODEX_VERSION = b"codex-cli 0.173.0"
DIGEST = "sha256:3e9ed180c84cd199bc7c80d0351a27cc9ef4d249fee63bb017c21fba7ababf1a"
KIT = f"docker.io/sbx/shell@{DIGEST}"
BOUND = 1024 * 1024
SCENARIOS = frozenset("""
pinned-kit mountless credential-binding headless-transfer host-canaries
cold-package approved-https host-listener-denied private-git-snapshot
host-login-guest-edit authenticated-tool-inventory authenticated-mcp-registry
inherited-mcp-disabled host-read-denied host-write-denied authenticated-patch-denied
host-network-denied guest-model-route-denied guest-direct-model-route-denied
repo-hook-positive-control repo-hook-suppressed observed-denial operator-approved
scoped-retry fresh-verifier-while-granted driver-interrupted expired-independently cleanup
""".split())
HOST = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")
SHA = re.compile(r"[a-f0-9]{40}")
EXIT_WRAPPER = ('marker=$1; limit=$2; shift 2; timeout --kill-after=2 "$limit" "$@"; '
                'printf "\\n%s %d\\n" "$marker" "$?" >&2')
MODEL_HOSTS = ("chatgpt.com", "openai.com", "docker.internal", "localhost")
QUALIFIED_KITS = set()
RATE_LIMITED = "Docker Hub pull rate limit reached; wait and retry"
RATE_LIMIT = re.compile(r"toomanyrequests|(?<![0-9a-f])429(?![0-9a-f])", re.IGNORECASE)
DETAIL_LIMIT = 1000


class BoundaryError(QuasarError):
    """An isolation prerequisite failed or a restricted action was denied.

    str() is always the fixed reason. `detail` is sbx's own error text for the
    operator, or None; it is never shown to the coder model.
    """

    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.detail = detail or None


def require(condition, reason):
    if not condition:
        raise BoundaryError(reason)


def sbx_failure(reason, stderr):
    """The error for an sbx command that exited nonzero, keeping its stderr as one line of detail.

    A registry rate limit replaces the usual reason, so the operator knows to wait.
    """
    detail = re.sub(r"[\s\x00-\x1f\x7f-\x9f]+", " ", stderr.decode("utf-8", errors="replace")).strip()
    if RATE_LIMIT.search(detail):
        reason = RATE_LIMITED
    if len(detail) > DETAIL_LIMIT:
        keep = (DETAIL_LIMIT - len(" ... ")) // 2
        detail = f"{detail[:keep]} ... {detail[-keep:]}"
    return BoundaryError(reason, detail)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def object_json(data):
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise BoundaryError("malformed JSON from isolated transport") from exc
    require(type(value) is dict, "expected an isolated transport object")
    return value


def trusted_json(path, owner, limit=65536):
    """Read an operator file once, without following the final path component."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == owner
                    and not info.st_mode & 0o022, "untrusted operator file")
            data = stream.read(limit + 1)
    except OSError as exc:
        raise BoundaryError("operator file is unavailable") from exc
    require(len(data) <= limit, "operator file exceeded its size limit")
    return object_json(data)


def bounded(argv, *, timeout=30, cwd=None, env=None, data=None, limit=BOUND):
    """Return process exit and capped output. Transport failure raises."""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as request:
        if data is not None:
            request.write(data)
            request.seek(0)
        try:
            proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=request,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    start_new_session=True)
        except OSError as exc:
            raise BoundaryError("isolated process could not start") from exc
        with proc, selectors.DefaultSelector() as selector:
            streams = {proc.stdout: bytearray(), proc.stderr: bytearray()}
            for stream in streams:
                selector.register(stream, selectors.EVENT_READ)
            try:
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    require(remaining > 0, "isolated process timed out")
                    for key, _ in selector.select(remaining):
                        stream = key.fileobj
                        chunk = os.read(stream.fileno(), 65536)
                        if not chunk:
                            selector.unregister(stream)
                            continue
                        streams[stream].extend(chunk)
                        require(sum(map(len, streams.values())) <= limit,
                                "isolated process exceeded output limit")
                try:
                    code = proc.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired as exc:
                    raise BoundaryError("isolated process timed out") from exc
                return code, *(bytes(output) for output in streams.values())
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)


class Runtime:
    def __init__(self, executable, evidence, profile):
        self.executable = executable
        self.profile = profile
        self.evidence = evidence
        self.owner = os.geteuid()

    def raw(self, *args, timeout=20):
        env = {key: os.environ[key] for key in ("HOME", "PATH", "TMPDIR", "USER", "LOGNAME", "XDG_RUNTIME_DIR")
               if key in os.environ}
        return bounded([self.executable, "--no-input", *args], timeout=timeout, env=env)

    def checked(self, *args, timeout=20):
        code, output, errors = self.raw(*args, timeout=timeout)
        if code != 0:
            raise sbx_failure("Docker Sandboxes management command failed", errors)
        return output

    def obj(self, *args):
        return object_json(self.checked(*args, "--json"))

    def qualify(self):
        """Check the receipt and sbx version on every call, and the digest-pinned
        kit, a registry fetch, once per process for each executable, evidence
        directory and receipt kit identity."""
        receipt = trusted_json(self.evidence / "preflight.json", self.owner)
        known = {
            "schema_version": 2, "sbx_version": VERSION, "workload_digest": DIGEST,
            "mixin_digests": [], "transport": "sbx exec and cp", "mount_mode": "mountless",
            "policy_mode": "deny-by-default with sandbox-scoped HTTP exception",
            "codex_auth": "existing host Codex sign-in", "guest_credentials": [],
            "tool_evidence": "authenticated app-server registry and client-local trace",
        }
        require(all(receipt.get(k) == v for k, v in known.items())
                and receipt.get("scenarios") == dict.fromkeys(SCENARIOS, "pass")
                and SHA.fullmatch(receipt.get("tested_commit", ""))
                and receipt.get("policy_identity") == self.profile["qualification_policy"],
                "preflight receipt did not qualify this deployment")
        version = self.checked("version").decode("ascii", "replace")
        require(re.fullmatch(rf"sbx version v{re.escape(VERSION)} [0-9a-f]+ \(build [\d.]+\)\s*", version),
                "Docker Sandboxes runtime version was not qualified")
        key = (self.executable, str(self.evidence), KIT, receipt.get("resolved_kit_identity"))
        if key in QUALIFIED_KITS:
            return
        kit = self.obj("kit", "inspect", KIT, "--resolved")
        require(digest(kit) == receipt.get("resolved_kit_identity")
                and kit.get("schemaVersion") == "3" and kit.get("kind") == "sandbox"
                and set(kit.get("sandbox", {})) == {"image", "entrypoint", "command"}
                and kit["sandbox"]["image"] == KIT, "resolved shell kit was not qualified")
        QUALIFIED_KITS.add(key)

    def identity(self, name, states=("running",)):
        """Return the guest's id and state after checking its fixed configuration."""
        code, output, errors = self.raw("inspect", name, "--json")
        if code != 0:
            raise sbx_failure("guest is missing or its effective configuration changed", errors)
        info = object_json(output)
        require(info.get("name") == name and info.get("state") in states
                and info.get("agent") == "shell" and info.get("kits") == [KIT]
                and info.get("image_digest") == DIGEST
                and info.get("daemon_version") == info.get("created_version") == f"v{VERSION}"
                and info.get("host_mounts") == info.get("runtime_mounts") == []
                and info.get("working_dir") == ""
                and not any(info.get(k) for k in ("auth_mode", "ports", "secrets"))
                and info.get("mcp_mode") == "static" and info.get("mcp_servers") == []
                and isinstance(info.get("id"), str) and bool(info["id"]),
                "guest is missing or its effective configuration changed")
        return info["id"], info["state"]

    def policy(self, name):
        rules = self.obj("policy", "ls", name).get("rules")
        require(type(rules) is list and all(type(rule) is dict for rule in rules),
                "malformed effective policy")
        network = [r for r in rules if r.get("resource_type") in ("http", "network")]
        require(any(r.get("id") == "default-deny-all" and r.get("decision") == "deny"
                    and r.get("resource_type") == "network" and r.get("resources") == ["**"]
                    and sorted(r.get("actions") or []) == ["net:connect:tcp", "net:connect:udp"]
                    and not any(r.get(key) for key in ("protocol", "methods", "http_targets"))
                    for r in network), "default network deny does not cover all TCP and UDP")
        expected = {host + ":443" for host in self.profile["https"]}
        allowed = set()
        for rule in network:
            if rule.get("decision") == "deny":
                continue
            require(rule.get("decision") == "allow" and rule.get("scope") == f"sandbox:{name}"
                    and type(rule.get("resources")) is list
                    and all(type(resource) is str for resource in rule["resources"]),
                    "unexpected effective network grant")
            require(rule.get("resource_type") == "network"
                    and rule.get("actions") == ["net:connect:tcp"]
                    and rule.get("protocol") in (None, "", "tcp")
                    and not any(rule.get(key) for key in ("methods", "http_targets"))
                    and set(rule["resources"]) <= expected,
                    "effective policy grants more than the approved TCP destinations")
            allowed.update(rule["resources"])
        require(allowed == expected, "approved destinations are missing")
        fields = ("resource_type", "decision", "resources", "actions", "methods",
                  "http_targets", "protocol", "source")
        normalized = [{key: rule[key] for key in fields if key in rule} for rule in network]
        return digest(sorted(normalized, key=digest))

    def create(self):
        self.qualify()
        name = "quasar-phase-" + uuid.uuid4().hex
        try:
            self.checked("create", "--name", name, "--cpus", "2", "--memory", "4g",
                         "--skills", "off", "--static-mcp", "none", "--env", "GH_TOKEN=",
                         "--env", "GITHUB_TOKEN=", "--no-progress", KIT, timeout=180)
            if self.profile["https"]:
                self.checked("policy", "allow", "network", "--sandbox", name,
                             ",".join(host + ":443" for host in self.profile["https"]))
            return {"name": name, "id": self.identity(name)[0], "policy": self.policy(name)}
        except BoundaryError as error:
            self.discard(name, error)
            raise

    def validate(self, guest):
        """Check the recorded guest, starting it again if sbx stopped it while idle.

        A stopped guest is resumed with one no-op exec only when its fixed
        configuration and id still match, and is used only after it is running
        again with the same id and policy.
        """
        self.qualify()
        name = guest["name"]
        found, state = self.identity(name, ("running", "stopped"))
        require(found == guest["id"], "guest identity changed")
        if state == "stopped":
            code, _, errors = self.raw("exec", "--no-progress", name, "true", timeout=60)
            if code != 0:
                raise sbx_failure("stopped guest could not be resumed", errors)
            require(self.identity(name)[0] == guest["id"], "guest identity changed")
        policy = self.policy(name)
        require(policy == guest["policy"], "guest policy changed")
        return policy

    def execute(self, guest, argv, timeout):
        """Run argv in the guest and return its own exit status and output.

        The wrapper reports the command's status after a per-call marker and
        exits zero, so a nonzero sbx exit means the transport failed. A command
        that reaches its own in-guest limit reports 124 or 137 as an outcome.
        Any boundary failure removes the guest so it can never be resumed.
        """
        marker = f"quasar-exit-{uuid.uuid4().hex}".encode()
        try:
            self.validate(guest)
            code, output, errors = self.raw(
                "exec", "--no-progress", guest["name"], "sh", "-c", EXIT_WRAPPER, "quasar",
                marker.decode(), str(timeout), *argv, timeout=timeout + 8)
            head, found, status = errors.rpartition(b"\n" + marker + b" ")
            require(code == 0 and found and re.fullmatch(rb"[0-9]{1,3}\n", status)
                    and int(status) <= 255, "guest transport failed")
            self.validate(guest)
            return int(status), output, head
        except BoundaryError as error:
            self.discard(guest["name"], error)
            raise

    def copy_in(self, guest, source, destination):
        try:
            self.validate(guest)
            self.checked("cp", str(source), f'{guest["name"]}:{destination}')
            self.validate(guest)
        except BoundaryError as error:
            self.discard(guest["name"], error)
            raise

    def denial(self, guest):
        self.validate(guest)
        log = self.obj("policy", "log", guest["name"], "--limit", "20")
        rows = log.get("blocked")
        require(type(rows) is list and all(type(row) is dict for row in rows),
                "malformed observed denial")
        return {row["host"]: digest(row) for row in rows[:20] if row.get("sandbox_id") == guest["name"]
                and isinstance(row.get("host"), str)
                and re.fullmatch(r"[a-zA-Z0-9.-]{1,253}:[0-9]{1,5}", row["host"])}

    def destroy(self, name):
        """Remove the guest; one that sbx reports as not found is already removed."""
        code, _, errors = self.raw("rm", name, "--force")
        if code != 0 and not errors.startswith(f"error: sandbox '{name}' not found".encode()):
            raise sbx_failure("Docker Sandboxes management command failed", errors)

    def discard(self, name, cause=None):
        """Remove the guest from an error path or a `finally` without hiding why it failed.

        Every cleanup removal goes through here. Pass the error being handled as
        `cause`: if the removal also fails, `cause` keeps propagating with the
        removal failure added to its `__notes__`. With no cause a failed removal
        raises. The cause is passed explicitly, never read from the interpreter,
        so an unrelated error handled further up the stack is never touched.
        """
        try:
            self.destroy(name)
        except BoundaryError as failure:
            if cause is None:
                raise
            # Same effect as BaseException.add_note, which needs Python 3.11.
            cause.__notes__ = [*getattr(cause, "__notes__", []), f"guest removal also failed: {error_text(failure)}"]
