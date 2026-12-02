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
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
LEDGER_FILE = "ledger.jsonl"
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
