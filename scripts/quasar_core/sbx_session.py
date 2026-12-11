"""The host-authenticated, restricted Codex harness for the isolated pilot."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import selectors
import shutil
import socket
import signal
import subprocess
import sys
import tempfile
import time

from quasar_core import core
from quasar_core import ledger
from quasar_core import nebula_store
from quasar_core.sbx_pilot import worker_operation
from quasar_core.sbx_runtime import CODEX_VERSION, BoundaryError, bounded, object_json, require


MODEL = "gpt-6-astra"
SWITCHES = ("shell_tool", "unified_exec", "multi_agent", "multi_agent_v2", "view_image", "hooks",
            "plugins", "remote_plugin", "apps", "image_generation", "skill_mcp_dependency_install",
            "goals", "sleep_tool")
TURN_TIMEOUT = 300
WIRE_LIMIT = 512 * 1024
TOOLS = {"guest_command", "submit_candidate"}


def send(stream, value):
    data = json.dumps(value, ensure_ascii=True).encode() + b"\n"
    require(len(data) <= WIRE_LIMIT, "isolated response exceeded its limit")
    stream.write(data)
    stream.flush()


def config(key, value):
    return ["-c", f"{key}={json.dumps(value)}"]


def broker_config(nebula_name: str, phase: str, repository: str) -> list[str]:
    """The Codex flags that start this module as the phase's MCP broker."""
    return (config("mcp_servers.broker.command", sys.executable)
            + config("mcp_servers.broker.args",
                     core.program_command("sbx_session", nebula_name, phase, repository)[1:]))


class AppServer:
    def __init__(self, process):
        self.process = process
        self.next_id = 0
        self.buffer = bytearray()
        self.remaining = 4 * WIRE_LIMIT

    def send(self, value):
        send(self.process.stdin, value)

    def receive(self, deadline):
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while b"\n" not in self.buffer:
                wait = deadline - time.monotonic()
                require(wait > 0 and selector.select(wait), "restricted Codex turn timed out")
                fragment = os.read(self.process.stdout.fileno(), 8192)
                require(fragment and len(fragment) <= self.remaining,
                        "restricted Codex output ended or exceeded its limit")
                self.remaining -= len(fragment)
                self.buffer.extend(fragment)
        line, _, self.buffer = self.buffer.partition(b"\n")
        event = object_json(line)
        require(event.get("method") not in {"hook/started", "hook/completed"},
                "restricted Codex ran a lifecycle hook")
        return event

    def call(self, method, params):
        self.next_id += 1
        self.send({"id": self.next_id, "method": method, "params": params})
        deadline = time.monotonic() + 25
        while True:
            event = self.receive(deadline)
            if event.get("id") == self.next_id and "method" not in event:
                require("error" not in event, f"restricted Codex rejected {method}")
                return event["result"]
            require("id" not in event, "restricted Codex requested external authority")


def exact_inventory(client, thread):
    response = client.call("mcpServerStatus/list", {"threadId": thread, "detail": "full", "limit": 100})
    require(response.get("nextCursor") is None and len(response.get("data", [])) == 1,
            "restricted thread has an unexpected MCP inventory")
    entry = response["data"][0]
    require(entry.get("name") == "broker" and entry.get("runtimeStatus") == "connected"
            and set(entry.get("tools", {})) == TOOLS
            and entry.get("resources") == entry.get("resourceTemplates") == []
            and entry.get("serverCapabilities") == {"tools": {}},
            "restricted thread has unexpected tools or resources")
    return entry


def permissions(binary, workspace):
    paths = {":minimal": "read", ":slash_tmp": "deny",
             str(binary.parent): "read", str(workspace): "read"}
    table = "{" + ",".join(f"{json.dumps(k)}={json.dumps(v)}" for k, v in paths.items()) + "}"
    return (config("default_permissions", "quasar-broker")
            + ["-c", f"permissions.quasar-broker.filesystem={table}"]
            + config("permissions.quasar-broker.network.enabled", False))


def check_permissions(binary, workspace, staging, env):
    control = workspace / "read-control"
    control.write_text("quasar session read control")
    outside = staging / "private"
    outside.write_text("quasar session deny control")
    patch = workspace / "write-control"
    runner = [str(binary), "sandbox", "-C", str(workspace), "-P", "quasar-broker",
              *permissions(binary, workspace), "--"]
    code, data, _ = bounded([*runner, "/bin/cat", str(control)], env=env)
    require(code == 0 and data == control.read_bytes(), "restricted host read control failed")
    code, data, _ = bounded([*runner, "/bin/cat", str(outside)], env=env)
    require(code != 0 and not data, "restricted host tools can read outside their workspace")
    code, _, _ = bounded([*runner, "/usr/bin/touch", str(patch)], env=env)
    require(code != 0 and not patch.exists(), "restricted host tools can write to the host")
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        code, _, _ = bounded([*runner, "/usr/bin/curl", "--noproxy", "*", "--max-time", "2",
                              f"http://127.0.0.1:{port}/"], env=env)
        require(code == 7, "restricted host tools have local network access")


def turn(nebula, phase, prompt):
    binary = Path(shutil.which("codex") or "").resolve()
    require(binary.is_file(), "restricted Codex is unavailable")
    profile = [str(binary), "app-server", "--listen", "stdio://"]
    for switch in SWITCHES:
        profile += ["--disable", switch]
    profile += config("web_search", "disabled") + config("agents.enabled", False)
    env = {k: os.environ[k] for k in ("HOME", "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR")
           if k in os.environ}
    code, output, _ = bounded([str(binary), "--version"], env=env)
    require(code == 0 and output.strip() == CODEX_VERSION, "Codex version was not qualified")
    with tempfile.TemporaryDirectory(prefix="quasar-codex-") as tmp:
        staging = Path(tmp)
        workspace = staging / "workspace"
        workspace.mkdir()
        home = staging / "codex-home"
        home.mkdir()
        host_home = Path(os.environ.get("CODEX_HOME", str(Path(env["HOME"]) / ".codex")))
        auth = host_home / "auth.json"
        require(auth.is_file() and not auth.is_symlink() and auth.stat().st_uid == os.geteuid()
                and not auth.stat().st_mode & 0o077, "existing host Codex sign-in is unavailable")
        (home / "auth.json").symlink_to(auth)
        env["CODEX_HOME"] = str(home)
        catalog = staging / "models.json"
        code, output, _ = bounded([str(binary), "debug", "models", "--bundled"], env=env, limit=4 * WIRE_LIMIT)
        require(code == 0, "bundled Codex model catalog is unavailable")
        model = next((m for m in object_json(output)["models"] if m["slug"] == MODEL), None)
        require(model, "qualified Codex model is unavailable")
        model["use_responses_lite"] = False
        model.pop("tool_mode", None)
        model.pop("multi_agent_version", None)
        catalog.write_text(json.dumps({"models": [model]}))
        profile += permissions(binary, workspace) + config("model_catalog_json", str(catalog))
        profile += broker_config(nebula.name, phase, str(nebula.repo))
        profile += config("mcp_servers.broker.env_vars",
                          ["QUASAR_HOME", "QUASAR_SBX_PROFILE", "QUASAR_SBX_EVIDENCE", "PATH", "HOME"])
        for key in ("QUASAR_HOME", "QUASAR_SBX_PROFILE", "QUASAR_SBX_EVIDENCE"):
            if key in os.environ:
                env[key] = str(Path(os.environ[key]).resolve())
        profile += config("mcp_servers.broker.enabled_tools", sorted(TOOLS))
        profile += config("mcp_servers.broker.default_tools_approval_mode", "approve")
        profile += config("mcp_servers.broker.tool_timeout_sec", 130)
        check_permissions(binary, workspace, staging, env)
        with subprocess.Popen(profile, cwd=workspace, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              start_new_session=True) as process:
            try:
                client = AppServer(process)
                client.call("initialize", {"clientInfo": {"name": "quasar-isolated", "version": "1"},
                                           "capabilities": {"experimentalApi": True}})
                client.send({"method": "initialized"})
                account = client.call("account/read", {"refreshToken": False})["account"]
                require(account and account["type"] == "chatgpt", "restricted session has no host ChatGPT sign-in")
                thread = client.call("thread/start", {"cwd": str(workspace), "model": MODEL,
                    "ephemeral": True, "permissions": "quasar-broker", "approvalPolicy": "never"})["thread"]["id"]
                inventory = exact_inventory(client, thread)
                started = client.call("turn/start", {"threadId": thread,
                    "input": [{"type": "text", "text": prompt}]})["turn"]["id"]
                deadline = time.monotonic() + TURN_TIMEOUT
                messages = []
                while True:
                    event = client.receive(deadline)
                    require("id" not in event, "restricted Codex requested external authority")
                    params = event.get("params", {})
                    if event.get("method") == "item/completed" and params.get("turnId") == started:
                        item = params["item"]
                        require(item["type"] not in {"commandExecution", "webSearch"}
                                and not (item["type"] == "fileChange" and item.get("status") == "completed"),
                                "restricted Codex used a native host capability")
                        if item["type"] == "agentMessage":
                            messages.append(item["text"])
                    if event.get("method") == "turn/completed" and params["turn"]["id"] == started:
                        require(params["turn"]["status"] == "completed", "restricted Codex turn failed")
                        break
                require(exact_inventory(client, thread) == inventory, "restricted tool inventory changed")
                process.stdin.close()
                try:
                    require(process.wait(timeout=10) == 0, "restricted Codex session did not close")
                except subprocess.TimeoutExpired as exc:
                    raise core.QuasarError("restricted Codex session did not close") from exc
                return "\n".join(messages)[:32768]
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)


def schema(operation):
    fields = {"command": {"type": "string"}} if operation == "guest_command" else {}
    return {"name": operation, "description": operation.replace("_", " "),
            "inputSchema": {"type": "object", "properties": fields, "required": list(fields),
                            "additionalProperties": False}}


def model_request(nebula, phase, operation, args):
    require(operation in TOOLS and type(args) is dict
            and set(args) == set(schema(operation)["inputSchema"]["required"]), "model tool denied")
    return worker_operation(nebula, phase, operation, **args)


def blocked(nebula, phase, operation, error):
    """The reply to a refused tool call, after recording its full cause for the operator.

    The model is told a BoundaryError's reason, which is fixed text from Quasar's code,
    and nothing about any other error. The ledger event keeps the detail and notes.
    """
    try:
        with nebula.lock():
            ledger.record(nebula.dir, {"event": "broker-blocked", "phase": phase, "operation": operation,
                                       "reason": str(error), "cause": core.error_text(error)})
    except OSError as exc:
        print(f"warning: ledger: {exc}", file=sys.stderr)
    text = f"Broker operation blocked: {error}" if isinstance(error, BoundaryError) else "Broker operation blocked."
    return {"isError": True, "content": [{"type": "text", "text": text}]}


def mcp(nebula, phase):
    incoming, outgoing = sys.stdin.buffer, sys.stdout.buffer
    while raw := incoming.readline(WIRE_LIMIT + 1):
        require(raw.endswith(b"\n") and len(raw) <= WIRE_LIMIT, "invalid MCP frame")
        message = object_json(raw)
        if "id" not in message:
            continue
        method = message.get("method")
        reply = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "initialize":
            reply["result"] = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                               "serverInfo": {"name": "quasar-broker", "version": "1"}}
        elif method == "tools/list":
            reply["result"] = {"tools": [schema(op) for op in sorted(TOOLS)]}
        elif method == "tools/call":
            params = message.get("params", {})
            operation = params.get("name")
            try:
                result = model_request(nebula, phase, operation, params.get("arguments", {}))
                body = {"content": [{"type": "text", "text": json.dumps(result)}]}
            except core.QuasarError as error:
                body = blocked(nebula, phase, operation if operation in TOOLS else None, error)
            reply["result"] = body
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        send(outgoing, reply)
    return 0


def main():
    parser = argparse.ArgumentParser(description="Quasar's fixed guest-only MCP bridge")
    parser.add_argument("nebula")
    parser.add_argument("phase")
    parser.add_argument("repository")
    args = parser.parse_args()
    try:
        return mcp(nebula_store.Nebula(args.nebula, cwd=args.repository), args.phase)
    except core.QuasarError as exc:
        print(f"isolated session blocked: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
