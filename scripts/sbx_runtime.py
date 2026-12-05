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


VERSION = "0.55.0"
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
MODEL_HOSTS = ("chatgpt.com", "openai.com", "docker.internal", "localhost")


class BoundaryError(Exception):
    """An isolation prerequisite failed or a restricted action was denied."""


def require(condition, reason):
    if not condition:
        raise BoundaryError(reason)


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
        code, output, _ = self.raw(*args, timeout=timeout)
        require(code == 0, "Docker Sandboxes management command failed")
        return output

    def obj(self, *args):
        return object_json(self.checked(*args, "--json"))

    def qualify(self):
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
        kit = self.obj("kit", "inspect", KIT, "--resolved")
        require(digest(kit) == receipt.get("resolved_kit_identity")
                and kit.get("schemaVersion") == "3" and kit.get("kind") == "sandbox"
                and set(kit.get("sandbox", {})) == {"image", "entrypoint", "command"}
                and kit["sandbox"]["image"] == KIT, "resolved shell kit was not qualified")

    def identity(self, name):
        info = self.obj("inspect", name)
        require(info.get("name") == name and info.get("state") == "running"
                and info.get("agent") == "shell" and info.get("kits") == [KIT]
                and info.get("image_digest") == DIGEST
                and info.get("daemon_version") == info.get("created_version") == f"v{VERSION}"
                and info.get("host_mounts") == info.get("runtime_mounts") == []
                and info.get("working_dir") == ""
                and not any(info.get(k) for k in ("auth_mode", "ports", "secrets"))
                and info.get("mcp_mode") == "static" and info.get("mcp_servers") == []
                and isinstance(info.get("id"), str) and bool(info["id"]),
                "guest is missing or its effective configuration changed")
        return info["id"]

    def policy(self, name, lease=None):
        rules = self.obj("policy", "ls", name).get("rules")
        require(type(rules) is list and all(type(rule) is dict for rule in rules),
                "malformed effective policy")
        network = [r for r in rules if r.get("resource_type") in ("http", "network")]
        require(any(r.get("id") == "default-deny-all" and r.get("decision") == "deny" for r in network),
                "default network deny is missing")
        expected = {host + ":443" for host in self.profile["https"]}
        allowed = set()
        leased = False
        for rule in network:
            if rule.get("decision") == "deny":
                continue
            require(rule.get("decision") == "allow" and rule.get("scope") == f"sandbox:{name}"
                    and type(rule.get("resources")) is list
                    and all(type(resource) is str for resource in rule["resources"]),
                    "unexpected effective network grant")
            if lease and rule["resources"] == [lease["host"] + ":443"]:
                require(rule.get("methods") == [lease["method"]]
                        and rule.get("http_targets") == [{"host": lease["host"] + ":443", "path": lease["path"]}],
                        "effective HTTP exception exceeds its scope")
                require(not leased, "duplicate effective grant")
                leased = True
                continue
            require(not rule.get("methods") and set(rule["resources"]) <= expected,
                    "effective policy grants an unapproved destination")
            allowed.update(rule["resources"])
        require(allowed == expected and leased == bool(lease), "approved destinations are missing")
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
            return {"name": name, "id": self.identity(name), "policy": self.policy(name)}
        except BoundaryError:
            self.destroy(name)
            raise

    def validate(self, guest, lease=None):
        self.qualify()
        name = guest["name"]
        require(self.identity(name) == guest["id"], "guest identity changed")
        policy = self.policy(name, lease)
        require(lease is not None or policy == guest["policy"], "guest policy changed")
        return policy

    def execute(self, guest, argv, timeout, lease=None):
        self.validate(guest, lease)
        try:
            result = self.raw("exec", "--no-progress", guest["name"], "timeout",
                              "--kill-after=2", str(timeout), *argv, timeout=timeout + 8)
            require(0 <= result[0] < 124, "guest command timed out or transport failed")
            self.validate(guest, lease)
            return result
        except BoundaryError:
            self.stop(guest["name"])
            raise

    def copy_in(self, guest, source, destination):
        self.validate(guest)
        self.checked("cp", str(source), f'{guest["name"]}:{destination}')
        self.validate(guest)

    def denial(self, guest):
        self.validate(guest)
        log = self.obj("policy", "log", guest["name"], "--limit", "20")
        raw = self.checked("policy", "approval", "ls", "--json")
        approvals = object_json(b'{"approvals":' + raw.strip() + b'}').get("approvals")
        rows = log.get("blocked")
        require(type(approvals) is list and all(type(entry) is dict for entry in approvals)
                and type(rows) is list and all(type(row) is dict for row in rows),
                "malformed observed denial")
        observed = {row["host"] for row in rows if row.get("sandbox_id") == guest["name"]
                    and type(row.get("host")) is str}
        return [entry for entry in approvals if entry.get("sandbox_name") == guest["name"]
                and entry.get("title") in observed]

    def confirm_denial(self, guest, scope):
        url = "https://" + scope["host"] + scope["path"]
        code, output, _ = self.raw("policy", "check", "http", "--sandbox", guest["name"],
                                   "--method", scope["method"], "--json", url)
        result = object_json(output)
        require(code == 1 and result.get("allowed") is False
                and result.get("context") == f'sandbox:{guest["name"]}',
                "runtime did not confirm the scoped denial")

    def grant(self, guest, scope, deadline):
        self.validate(guest)
        require(time.monotonic() + 6 < deadline, "grant expired before policy update")
        try:
            self.checked("policy", "allow", "network", "--sandbox", guest["name"],
                         scope["host"] + ":443", "--method", scope["method"],
                         "--path", scope["path"], timeout=5)
            self.validate(guest, scope)
        except BoundaryError:
            self.stop(guest["name"])
            raise

    def revoke(self, guest, scope):
        name = guest["name"]
        try:
            rules = self.obj("policy", "ls", name)["rules"]
            for rule in rules:
                if rule.get("scope") == f"sandbox:{name}" and rule.get("resources") == [scope["host"] + ":443"]:
                    self.checked("policy", "rm", "network", "--force", "--sandbox", name, "--id", rule["id"])
            self.validate(guest)
        except (BoundaryError, KeyError, TypeError):
            self.stop(name)
            raise BoundaryError("grant revocation could not be confirmed")

    def stop(self, name):
        self.checked("stop", name, timeout=10)

    def destroy(self, name):
        self.checked("rm", name, "--force")

    def retry_read(self, guest, scope, seconds):
        """Apply a narrow lease for a fixed in-guest read. A separate process revokes it."""
        completion, signal_done = os.pipe()
        deadline = time.monotonic() + seconds
        child = os.fork()
        if child == 0:
            os.close(signal_done)
            with selectors.DefaultSelector() as wait:
                wait.register(completion, selectors.EVENT_READ)
                timely = wait.select(max(0, deadline - time.monotonic()))
                if timely and os.read(completion, 1) != b"1":
                    # EOF means the driver died. A management subprocess could
                    # still be applying the grant, so wait for its absolute expiry.
                    wait.unregister(completion)
                    wait.select(max(0, deadline - time.monotonic()))
            os.close(completion)
            try:
                self.revoke(guest, scope)
            except BoundaryError:
                os._exit(1)
            os._exit(0)
        os.close(completion)
        try:
            self.grant(guest, scope, deadline)
            remain = int(deadline - time.monotonic()) - 2
            require(remain > 0, "grant expired before retry")
            url = "https://" + scope["host"] + scope["path"]
            code, _, _ = self.execute(guest, [
                "curl", "--silent", "--fail", "--max-time", str(remain),
                "--max-filesize", "4194304", "--request", scope["method"],
                "--output", "/tmp/quasar-access-response", "--", url
            ], remain, scope)
        finally:
            try:
                os.write(signal_done, b"1")
            except BrokenPipeError:
                pass
            finally:
                os.close(signal_done)
                _, status = os.waitpid(child, 0)
            require(status == 0, "grant could not be revoked")
        return {"retry": "passed" if code == 0 else "failed"}
