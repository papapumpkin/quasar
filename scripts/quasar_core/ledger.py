"""The run ledger: one append-only `ledger.jsonl` per nebula.

The run commands (`start`, `check`, `review`, `land`, `set`) and `agent` append
one event each, so a nebula keeps a record of how its run went: which commands
failed, which review round it was, which agent did the work and where its
transcript is, and which version of quasar's prompts was in use.

Recording is best effort: `record` never raises. This module is imported by
quasar.py, so it doesn't import quasar; it takes what it needs as arguments.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent.parent
LEDGER_FILE = "ledger.jsonl"
TOKEN_KINDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
PROMPT_DIRS = ("agents", "skills")
GUIDANCE_PATHS = ("CLAUDE.md", "AGENTS.md", ".claude/CLAUDE.md", ".claude/skills", ".claude/agents")

_default_config_hash: str | None = None


def plugin_version(root: Path = PLUGIN_ROOT) -> str:
    """The plugin's version from .claude-plugin/plugin.json."""
    return json.loads((root / ".claude-plugin" / "plugin.json").read_text())["version"]


def config_hash(root: Path = PLUGIN_ROOT) -> str:
    """First 12 hex characters of a sha256 over the relative path and bytes of every
    file under the plugin's agents/ and skills/ folders, in sorted path order."""
    global _default_config_hash
    if root == PLUGIN_ROOT and _default_config_hash is not None:
        return _default_config_hash
    files = [p for d in PROMPT_DIRS if (root / d).is_dir() for p in (root / d).rglob("*") if p.is_file()]
    h = hashlib.sha256()
    for path in sorted(files, key=lambda p: p.relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        data = path.read_bytes()
        h.update(f"{rel}\0{len(data)}\0".encode())
        h.update(data)
    digest = h.hexdigest()[:12]
    if root == PLUGIN_ROOT:
        _default_config_hash = digest
    return digest


def guidance_hash(worktree: Path) -> str:
    """First 12 hex characters of a sha256 of the repository's agent guidance files
    as git tracks them in `worktree`, or "" when git can't be run there."""
    try:
        out = subprocess.run(["git", "ls-files", "-s", "--", *GUIDANCE_PATHS], cwd=worktree,
                             stdin=subprocess.DEVNULL, capture_output=True).stdout
    except OSError:
        return ""
    return hashlib.sha256(out).hexdigest()[:12]


def claude_config_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def find_transcript(agent_id: str) -> Path | None:
    """The newest transcript Claude Code wrote for the subagent `agent_id`, if any.
    None too for an id with glob characters, and when the folders can't be read."""
    if any(c in agent_id for c in "*?[]"):
        return None
    try:
        projects = claude_config_dir() / "projects"
        if not projects.is_dir():
            return None
        found = projects.glob(f"*/*/subagents/agent-{agent_id}.jsonl")
        return max(found, key=lambda p: p.stat().st_mtime, default=None)
    except OSError:
        return None


def parse_time(value) -> datetime | None:
    """An ISO 8601 timestamp (`2026-12-03T15:55:03Z`) as an aware datetime, or None."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _transcript_entries(path):
    """(line number, entry) for each line of the transcript at `path` that is a JSON
    object. Opening or reading the file raises OSError as the lines are consumed."""
    with open(path, errors="replace") as f:
        for n, line in enumerate(f):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield n, entry


def _request_usage(entry: dict, n: int) -> tuple | None:
    """(request key, usage) of transcript line `n`, or None when it carries no usage.
    The key is its `requestId` (or `message.id`), else the line itself."""
    message = entry.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
        return None
    key = entry.get("requestId") or message.get("id") or ("line", n)
    return (key if isinstance(key, (str, tuple)) else ("line", n)), message["usage"]


def _tokens(usage: dict, kind: str) -> int:
    value = usage.get(kind)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def transcript_usage(path) -> dict | None:
    """The tokens and time an agent's transcript records, or None when the file can't be
    read or has no usage line. A request's usage is repeated over several lines, so it is
    counted once: per `requestId` (or `message.id`), the last line's usage wins."""
    requests: dict = {}
    model = None
    first = last = None
    try:
        for n, entry in _transcript_entries(path):
            stamp = parse_time(entry.get("timestamp"))
            if stamp is not None:
                if first is None or stamp < first[0]:
                    first = (stamp, entry["timestamp"])
                if last is None or stamp > last[0]:
                    last = (stamp, entry["timestamp"])
            message = entry.get("message")
            if isinstance(message, dict) and isinstance(message.get("model"), str):
                model = message["model"]
            found = _request_usage(entry, n)
            if found:
                requests[found[0]] = found[1]
    except OSError:
        return None
    if not requests:
        return None
    out = {"model": model, "requests": len(requests)}
    out.update({kind: sum(_tokens(u, kind) for u in requests.values()) for kind in TOKEN_KINDS})
    out["started"] = first[1] if first else None
    out["ended"] = last[1] if last else None
    out["active_seconds"] = (last[0] - first[0]).total_seconds() if first else None
    return out


def transcript_last_request(path) -> int | None:
    """The tokens sent with the transcript's last request: its input, cache-creation and
    cache-read tokens, which together are the context it carried. Each request counts
    once, its last line's usage winning, and the last request is the one whose last line
    comes last, so this is the usage on the file's last usage line. None when the file
    can't be read or has no usage line."""
    last = None
    try:
        for n, entry in _transcript_entries(path):
            found = _request_usage(entry, n)
            if found:
                last = found[1]
    except OSError:
        return None
    if last is None:
        return None
    return sum(_tokens(last, kind) for kind in TOKEN_KINDS if kind != "output_tokens")


def _result_text(content) -> tuple[str, int]:
    """A tool result's text and its number of image blocks."""
    if isinstance(content, str):
        return content, 0
    if not isinstance(content, list):
        return "", 0
    texts, images = [], 0
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif block.get("type") == "image":
            images += 1
    return "".join(texts), images


def transcript_context(path) -> dict | None:
    """What an agent's tool results put into its context, by count and size only, or None
    when the file can't be read or has no tool results. Each `tool_use_id` counts once; a
    result repeats an earlier one when its tool's name, input and text are all the same."""
    calls: dict = {}
    results: list = []
    seen_ids: set = set()
    try:
        for _, entry in _transcript_entries(path):
            if not isinstance(entry.get("message"), dict):
                continue
            content = entry["message"].get("content")
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                    calls.setdefault(block["id"], block)
                elif block.get("type") == "tool_result":
                    use_id = block.get("tool_use_id")
                    if not isinstance(use_id, str):
                        use_id = None
                    elif use_id in seen_ids:
                        continue
                    else:
                        seen_ids.add(use_id)
                    results.append((use_id, *_result_text(block.get("content"))))
    except OSError:
        return None
    if not results:
        return None
    out = {"results": len(results), "result_chars": 0, "largest_chars": 0, "largest_tool": "?",
           "repeated": 0, "repeated_chars": 0, "images": 0}
    earlier: set = set()
    for n, (use_id, text, images) in enumerate(results):
        call = calls.get(use_id)
        tool = call.get("name") if call and isinstance(call.get("name"), str) else "?"
        out["result_chars"] += len(text)
        out["images"] += images
        if n == 0 or len(text) > out["largest_chars"]:
            out["largest_chars"], out["largest_tool"] = len(text), tool
        if call is None:
            continue
        key = (tool, json.dumps(call.get("input"), sort_keys=True), text)
        if key in earlier:
            out["repeated"] += 1
            out["repeated_chars"] += len(text)
        earlier.add(key)
    return out


def record(neb_dir: Path, event: dict) -> None:
    """Append `event` to the nebula's ledger with a timestamp and the prompts' version.
    Never raises: on any error, print a warning to stderr and return."""
    try:
        line = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **event,
                           "version": plugin_version(), "config_hash": config_hash()})
        with open(Path(neb_dir) / LEDGER_FILE, "a") as f:
            f.write(line + "\n")
    except Exception as e:   # the ledger must never change how a command ends
        print(f"warning: ledger: {e}", file=sys.stderr)


def read_ledger(neb_dir: Path) -> list[dict]:
    """Every event in file order; lines that aren't JSON objects are skipped."""
    path = Path(neb_dir) / LEDGER_FILE
    if not path.is_file():
        return []
    events = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events
