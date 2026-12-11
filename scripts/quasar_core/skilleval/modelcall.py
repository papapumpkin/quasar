"""Model calls: `claude -p` in print mode, isolated from the caller's context, with an on-disk cache."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from quasar_core.skilleval import common


DEFAULT_TIMEOUT = 300    # seconds allowed for each model call
# How each call is isolated from the caller's context (see run_claude). Part of every cache
# key, so a change to the isolation never reuses answers given under the old one.
CONTEXT = "isolated-1"
DEFAULT_JOBS = 4
# Default models, as explicit Bedrock ids rather than the aliases haiku and sonnet: managed
# settings can remap an alias to another model (they once pinned all three to Opus), and the
# results would then silently measure the wrong model.
HAIKU = "us.anthropic.claude-haiku-5-5"
SONNET = "us.anthropic.claude-sonnet-5-5"


class ModelError(Exception):
    """A model call failed: the executable is missing, failed, timed out or printed bad output.
    cost_usd is what the failed call spent: nonzero when a paid reply failed validation."""

    def __init__(self, message: str, cost_usd: float = 0.0):
        super().__init__(message)
        self.cost_usd = cost_usd


class RejectedReply(ModelError):
    """A model replied and call_model's validate callback rejected the reply."""


def default_cache_dir() -> Path:
    env = os.environ.get("QUASAR_SKILLEVAL_CACHE")
    return Path(env) if env else Path.home() / ".cache" / "quasar-skilleval"


def call_timeout() -> float:
    raw = os.environ.get("QUASAR_SKILLEVAL_TIMEOUT")
    if not raw:
        return DEFAULT_TIMEOUT
    try:
        return float(raw)
    except ValueError:
        raise ModelError(f"QUASAR_SKILLEVAL_TIMEOUT is {raw!r}, not a number of seconds") from None


def cache_key(model: str, system: str, prompt: str, schema: dict | None, sample: int) -> str:
    blob = json.dumps({"context": CONTEXT, "model": model, "system": system, "prompt": prompt,
                       "schema": schema, "sample": sample}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def claude_executable() -> tuple[str, str]:
    """The claude executable as configured and as an absolute path, which a call's cwd can't change."""
    exe = os.environ.get("QUASAR_SKILLEVAL_CLAUDE") or "claude"
    if os.sep in exe or (os.altsep and os.altsep in exe):
        return exe, os.path.abspath(exe)
    found = shutil.which(exe)
    if found is None:
        raise ModelError(f"can't run '{exe}': not found (set QUASAR_SKILLEVAL_CLAUDE to the claude "
                         "executable)")
    return exe, found


def run_claude(model: str, system: str, prompt: str, schema: dict | None) -> dict:
    """Run one claude -p call that sees only system and prompt.

    The call runs in a fresh empty temporary directory, outside any repository, with
    auto-memory disabled, so Claude Code adds no project memory, path or git status.
    """
    exe, path = claude_executable()
    cmd = [path, "-p", "--model", model, "--output-format", "json",
           "--system-prompt", system, "--tools", "", "--setting-sources", "",
           "--strict-mcp-config", "--no-session-persistence"]
    if schema is not None:
        cmd += ["--json-schema", json.dumps(schema)]
    timeout = call_timeout()
    env = {**os.environ, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    call_dir = tempfile.mkdtemp(prefix="skilleval-call-")
    try:
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout,
                              cwd=call_dir, env=env)
    except FileNotFoundError:
        raise ModelError(f"can't run '{exe}': not found (set QUASAR_SKILLEVAL_CLAUDE to the claude "
                         "executable)") from None
    except PermissionError:
        raise ModelError(f"can't run '{exe}': not executable") from None
    except subprocess.TimeoutExpired:
        raise ModelError(f"'{exe}' took longer than {timeout:g}s (QUASAR_SKILLEVAL_TIMEOUT)") from None
    finally:
        shutil.rmtree(call_dir, ignore_errors=True)
    if proc.returncode != 0:
        tail = (proc.stderr.strip() or proc.stdout.strip())[-500:]
        raise ModelError(f"'{exe}' exited {proc.returncode}: {tail}")
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        raise ModelError(f"'{exe}' printed output that isn't JSON: {proc.stdout.strip()[:200]!r}") from None
    if not isinstance(out, dict):
        raise ModelError(f"'{exe}' printed JSON that isn't an object: {proc.stdout.strip()[:200]!r}")
    if out.get("is_error"):
        raise ModelError(f"'{exe}' reported an error: {str(out.get('result', ''))[:500]}")
    data = None
    if schema is not None:
        data = out.get("structured_output")
        if not isinstance(data, dict):
            raise ModelError(f"'{exe}' returned no structured_output for the requested schema")
    cost = out.get("total_cost_usd") or 0.0
    if not isinstance(cost, (int, float)) or isinstance(cost, bool):
        raise ModelError(f"'{exe}' printed a total_cost_usd that isn't a number: {cost!r}")
    return {"text": str(out.get("result") or ""), "data": data, "cost_usd": float(cost)}


def call_model(model: str, system: str, prompt: str, schema: dict | None = None, *,
               cache_dir: Path | None = None, sample: int = 0, validate=None) -> dict:
    """Ask a model once, through the cache when cache_dir is given.

    Returns {"text", "data", "cost_usd", "cached"}; data is the structured output when
    schema is given, else None. A cached call costs 0.0. Raises ModelError on failure.
    validate, when given, is called with data and raises ModelError for a reply that
    fails validation: such a reply is never cached, and a cached one is asked again. The
    rejection is raised as RejectedReply, whose cost_usd is what the call spent.
    """
    path = None
    if cache_dir is not None:
        key = cache_key(model, system, prompt, schema, sample)
        path = Path(cache_dir) / key[:2] / f"{key}.json"
        try:
            stored = json.loads(path.read_text())
        except (OSError, ValueError):
            stored = None
        if isinstance(stored, dict) and "text" in stored and _valid(validate, stored.get("data")):
            return {"text": stored["text"], "data": stored.get("data"), "cost_usd": 0.0, "cached": True}
    result = run_claude(model, system, prompt, schema)
    if validate is not None:
        try:
            validate(result["data"])
        except ModelError as e:
            raise RejectedReply(str(e), result["cost_usd"]) from None
    if path is not None:
        common.write_atomic(path, json.dumps(result))
    return {**result, "cached": False}


def call_model_retry(model: str, system: str, prompt: str, schema: dict | None = None, *,
                     cache_dir: Path | None = None, sample: int = 0, validate, attempts: int = 5) -> dict:
    """call_model, asked again with the identical call while validate rejects the reply, up
    to attempts requests in all.

    Returns call_model's result for the first accepted reply, with cost_usd summed over
    every request made. When every request is rejected, raises the last RejectedReply with
    the summed cost_usd and the number of requests in its message. Any other ModelError is
    not retried and carries the cost of the rejected replies before it.
    """
    spent = 0.0
    for request in range(1, attempts + 1):
        try:
            reply = call_model(model, system, prompt, schema, cache_dir=cache_dir, sample=sample,
                               validate=validate)
        except RejectedReply as e:
            spent += e.cost_usd
            if request == attempts:
                raise RejectedReply(f"{e} ({attempts} request(s) made, every reply rejected)",
                                    spent) from None
        except ModelError as e:
            e.cost_usd += spent
            raise
        else:
            return {**reply, "cost_usd": reply["cost_usd"] + spent}
    raise ValueError(f"attempts is {attempts}, not a positive number")


def _valid(validate, data) -> bool:
    if validate is None:
        return True
    try:
        validate(data)
    except ModelError:
        return False
    return True
