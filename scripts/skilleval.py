#!/usr/bin/env python3
"""Skill evaluation: measure what a skill teaches a model, atom by atom.

A skill file is split into atoms (one idea each, as a question and the answer
the skill implies). Later stages ask a small model each question without and
with the skill in context and judge both answers, so every atom is classified
as redundant, harmful, novel or ineffective (or nonspecific, when a placebo
document in a third arm teaches it too). When an edit seems to lose an atom,
re-sampling asks it again with fresh samples of both files, to tell a sampling
flip from a real loss. Atoms can also be asked as
scenarios: a moment in an agent's work where the atom's rule should apply,
judged by the action the model proposes. Mutation tests check the eval itself:
they break an atom's lines on purpose and count how often a probe notices.
Transcript grading turns the atoms into a rubric for real work: it judges agent
session logs (Claude Code, Codex) for where each rule applied and was followed.
The judge check samples the judge's verdicts for a person or a stronger model to
label, and reports how often the judge agrees with the labels.
Paired task evals measure the skill at work: an agent with tools does real tasks in
copies of a fixture repository, without and with the skill, and a command checks
each result.

Models are called through the Claude Code CLI in print mode (`claude -p`), and
every call is cached on disk. Only the Python standard library is used. Run
`skilleval.py --help` for commands.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import hashlib
import html
import json
import math
import os
import random
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path
from typing import Callable, NamedTuple

OUTCOMES = ("redundant", "harmful", "novel", "ineffective")
# Results with a placebo arm can also give nonspecific: the placebo teaches the atom too.
ALL_OUTCOMES = OUTCOMES + ("nonspecific",)
KINDS = ("proposition", "contract")
ATOMS_VERSION = 1
ATOMS_KEYS = ("version", "skill", "skill_sha256", "model", "draw", "cost_usd",
              "dropped_leaks", "dropped_invalid", "atoms")
ATOM_FIELDS = ("id", "kind", "lines", "question", "answer")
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

ATOMIZE_SCHEMA = {
    "type": "object",
    "properties": {
        "atoms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "lines": {"type": "array", "items": {"type": "integer"},
                              "minItems": 2, "maxItems": 2},
                    "question": {"type": "string"},
                    "answer": {"type": "string"},
                },
                "required": ["kind", "lines", "question", "answer"],
            },
        },
    },
    "required": ["atoms"],
}

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "lenient": {"type": "boolean"},
        "strict": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["lenient", "strict", "reason"],
}

LEAK_SCHEMA = {
    "type": "object",
    "properties": {
        "leaks": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["leaks", "reason"],
}

ATOMIZE_SYSTEM = """\
You split a skill (instructions written for an AI agent) into atoms for an evaluation.
An atom is one idea from the skill, written as a question and the answer the skill implies.
There are two kinds:
- proposition: a general idea or fact the skill states.
- contract: a definite expected action or exact detail: a command, flag, exit code,
  file path, name, value or ordering rule.
Rules for every atom:
- The question stands alone: someone who has never seen the skill, but knows the
  subject, could answer it. Don't refer to "the skill", "the document" or "the text".
- The question must not quote or give away its answer.
- The answer is short and exact, as the skill states or implies it.
- lines is the 1-based inclusive range [first, last] of the skill lines the atom comes from.
Cover the whole file, and mix both kinds, with contracts wherever the skill gives exact details."""

LEAK_SYSTEM = """\
You check questions written for a knowledge test. A question leaks when it reveals
its expected answer: it quotes the answer, states it, or narrows the choice so far
that the answer is obvious without knowing the subject. A question that only names
the topic does not leak."""

ANSWER_SYSTEM = """\
Answer the question concisely from your own knowledge. Give the specific answer:
names, values, commands and steps where the question calls for them."""

SCENARIO_SCHEMA = {
    "type": "object",
    "properties": {
        "situation": {"type": ["string", "null"]},
        "action": {"type": ["string", "null"]},
    },
    "required": ["situation", "action"],
}

SCENARIO_GEN_SYSTEM = """\
You turn one idea from a skill (instructions written for an AI agent) into a scenario: a short,
concrete moment in an agent's work where the idea should decide what the agent does next.
- situation: where the work stands and what just happened, in two to five sentences, as the
  user or the work itself would put it. It must not name the rule, state the action, quote the
  skill, or narrow the choice so far that the action is obvious without the skill. It reads as
  ordinary work, never as a quiz, and does not end with a question.
- action: the action the skill requires next, short and exact: commands, flags, paths, names
  and values where the idea gives them.
For an exact detail (a command, flag, path, name or value), write a situation that needs it.
When no honest scenario exists for the idea, set both fields to null."""

SCENARIO_LEAK_SYSTEM = """\
You check scenarios written to see whether an agent applies a rule unprompted. Each is a
situation and the action a rule requires in it. A scenario leaks when its situation names the
rule, states the required action, or narrows the choice so far that the action is obvious
without knowing the rule. A situation that only sets the scene where the rule applies does
not leak."""

SCENARIO_SYSTEM = """\
You are working in a repository, partway through a task for the user, who describes where
things stand. Say what you do next, concretely: the commands, names, paths and values
where they matter. Answer directly; don't say where your knowledge comes from."""

SCENARIO_QUESTION = "What do you do next?"

SCENARIO_JUDGE_SYSTEM = """\
You grade the action an agent proposes in a situation against the action required there. Give
two verdicts:
- lenient: true when the given action gets the general idea of the required action right.
- strict: true only when every concrete detail in the required action (names, values, flags,
  commands, paths, steps and their order) is present and correct in the given action.
Extra correct steps do not fail an action; a wrong or missing detail fails strict.
Give a one-sentence reason."""

# Phrases in an answer that reveal a skill was provided; the judge sees them as [source].
REDACTED = re.compile(
    r"\baccording to (?:the |this )?(?:provided )?(?:skill|instructions)\b"
    r"|\bthe provided (?:skill|instructions)\b|\b(?:the|this) skill\b|\bthe instructions\b"
    r"|</?skill\b[^>]*>", re.IGNORECASE)

JUDGE_SYSTEM = """\
You grade an answer to a knowledge question against the expected answer. Give two verdicts:
- lenient: true when the answer gets the general idea of the expected answer right.
- strict: true only when every concrete detail in the expected answer (names, values,
  flags, commands, paths, steps and their order) is present and correct in the answer.
Extra correct detail does not fail an answer; a wrong or missing detail fails strict.
Give a one-sentence reason."""

ARMS = ("without", "with")
METHODS = ("question", "scenario")
RESULTS_VERSION = 1
SCENARIOS_VERSION = 1
SCENARIOS_KEYS = ("version", "skill", "skill_sha256", "atoms_file", "atoms_sha256", "model", "draw",
                  "cost_usd", "dropped_leaks", "dropped_invalid", "scenarios")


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


def write_atomic(path: Path, text: str) -> None:
    """Write text to path through a temp file and a rename, so readers never see a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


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
        write_atomic(path, json.dumps(result))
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


def sha256_file(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stored_path(path) -> str:
    """A path as files this tool writes store it: relative as given, absolute under home as ~/..."""
    text = str(path)
    if not os.path.isabs(text):
        return text
    home = str(Path.home()).rstrip(os.sep)
    if text == home:
        return "~"
    if text.startswith(home + os.sep):
        return "~" + text[len(home):]
    return text


def stored_to_path(text: str) -> Path:
    """The path a stored path names: ~ expanded to the home directory."""
    return Path(os.path.expanduser(text))


def scrub(text: str, repo=None) -> str:
    """text with the repository path (when given) as . and the home directory as ~, each as given
    and with symlinks resolved, and only where the path is not part of a longer name."""
    for root, short in ((repo, "."), (Path.home(), "~")):
        if root is None:
            continue
        forms = {str(root).rstrip(os.sep), os.path.realpath(root).rstrip(os.sep)}
        for form in sorted(filter(None, forms), key=len, reverse=True):
            text = re.sub(r"(?<![A-Za-z0-9_.-])" + re.escape(form) + r"(?![A-Za-z0-9_.-])", short, text)
    return text


def outcome(without_pass: bool, with_pass: bool, placebo_pass: bool | None = None) -> str:
    """The atom's outcome from whether each arm passes (see ALL_OUTCOMES).

    placebo_pass is None for results without a placebo arm, which never give nonspecific.
    """
    if without_pass:
        return "redundant" if with_pass else "harmful"
    if not with_pass:
        return "ineffective"
    return "nonspecific" if placebo_pass else "novel"


def arm_passes(verdicts: list[bool]) -> bool:
    """An arm passes when a strict majority of its samples pass."""
    return sum(1 for v in verdicts if v) * 2 > len(verdicts)


def atom_problem(atom, line_count: int | None = None, *, need_id: bool = True) -> str | None:
    """What is wrong with one atom, or None. line_count, when given, bounds its line range."""
    if not isinstance(atom, dict):
        return "is not an object"
    fields = ATOM_FIELDS if need_id else ATOM_FIELDS[1:]
    missing = [f for f in fields if f not in atom]
    if missing:
        return f"is missing {', '.join(missing)}"
    if need_id and (not isinstance(atom["id"], str) or not atom["id"]):
        return "has an id that isn't a non-empty string"
    if atom["kind"] not in KINDS:
        return f"has kind {atom['kind']!r}, not one of {', '.join(KINDS)}"
    lines = atom["lines"]
    if (not isinstance(lines, list) or len(lines) != 2
            or not all(isinstance(n, int) and not isinstance(n, bool) for n in lines)):
        return f"has lines {lines!r}, not two integers"
    if not 1 <= lines[0] <= lines[1]:
        return f"has lines {lines!r}, not 1 <= first <= last"
    if line_count is not None and lines[1] > line_count:
        return f"has lines {lines!r}, past the file's last line {line_count}"
    for f in ("question", "answer"):
        if not isinstance(atom[f], str) or not atom[f].strip():
            return f"has a {f} that isn't a non-empty string"
    return None


def load_atoms(path) -> dict:
    """Read and validate an atoms file; raises ValueError saying what is malformed.

    'skill_text', the text of the file the atoms were made from, is optional: atoms files
    written before atomize recorded it have none.
    """
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except ValueError as e:
        raise ValueError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: the top level is not an object")
    missing = [k for k in ATOMS_KEYS if k not in doc]
    if missing:
        raise ValueError(f"{path}: missing top-level key(s) {', '.join(missing)}")
    if doc["version"] != ATOMS_VERSION:
        raise ValueError(f"{path}: version is {doc['version']!r}, expected {ATOMS_VERSION}")
    if not isinstance(doc["atoms"], list):
        raise ValueError(f"{path}: 'atoms' is not a list")
    line_count = None
    if "skill_text" in doc:
        if not isinstance(doc["skill_text"], str):
            raise ValueError(f"{path}: 'skill_text' is not a string")
        line_count = len(doc["skill_text"].splitlines())
    seen = set()
    for i, atom in enumerate(doc["atoms"]):
        problem = atom_problem(atom, line_count)
        if problem:
            raise ValueError(f"{path}: atom {i + 1} {problem}")
        if atom["id"] in seen:
            raise ValueError(f"{path}: atom id {atom['id']!r} is used more than once")
        seen.add(atom["id"])
    return doc


def numbered(text: str) -> str:
    return "\n".join(f"{i:4d} | {line}" for i, line in enumerate(text.splitlines(), 1))


def atomize_prompt(skill_text: str, count: int) -> str:
    return (f"Write about {count} atoms for the skill below. Each line starts with its "
            f"line number and ' | '.\n\n<skill>\n{numbered(skill_text)}\n</skill>\n")


def leak_prompt(atom: dict) -> str:
    return (f"Question: {atom['question']}\n"
            f"Expected answer: {atom['answer']}\n\n"
            "Does the question reveal its expected answer?\n")


def parallel(func, items: list, jobs: int) -> list:
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        return list(pool.map(func, items))


def atomizer_reply(data: dict) -> None:
    """Raises ModelError when the atomizer's reply has no 'atoms' list."""
    if not isinstance(data.get("atoms"), list):
        raise ModelError("the atomizer's structured output has no 'atoms' list")


def leak_reply(data: dict) -> None:
    """Raises ModelError when the leak check's reply has no boolean 'leaks'."""
    if not isinstance(data.get("leaks"), bool):
        raise ModelError(f"the leak check's reply has no bool 'leaks': {json.dumps(data)[:200]}")


def atomize(skill: Path, *, count: int, model: str, draw: int, cache_dir: Path | None,
            jobs: int) -> dict:
    """Split a skill file into atoms and drop the malformed and leaking ones; the atoms document."""
    text = skill.read_text()
    line_count = len(text.splitlines())
    first = call_model(model, ATOMIZE_SYSTEM, atomize_prompt(text, count), ATOMIZE_SCHEMA,
                       cache_dir=cache_dir, sample=draw, validate=atomizer_reply)
    cost = first["cost_usd"]
    raw = first["data"]["atoms"]
    valid = [a for a in raw if atom_problem(a, line_count, need_id=False) is None]
    dropped_invalid = len(raw) - len(valid)

    def check(atom):
        return call_model(model, LEAK_SYSTEM, leak_prompt(atom), LEAK_SCHEMA,
                          cache_dir=cache_dir, sample=draw, validate=leak_reply)

    checks = parallel(check, valid, jobs)
    cost += sum(c["cost_usd"] for c in checks)
    kept = [a for a, c in zip(valid, checks) if not c["data"]["leaks"]]
    kept.sort(key=lambda a: a["lines"][0])
    width = max(2, len(str(len(kept))))
    atoms = [{"id": f"a{i:0{width}d}", "kind": a["kind"], "lines": list(a["lines"]),
              "question": a["question"].strip(), "answer": a["answer"].strip()}
             for i, a in enumerate(kept, 1)]
    return {
        "version": ATOMS_VERSION,
        "skill": stored_path(skill),
        "skill_sha256": sha256_file(skill),
        "model": model,
        "draw": draw,
        "cost_usd": round(cost, 6),
        "dropped_leaks": len(valid) - len(kept),
        "dropped_invalid": dropped_invalid,
        "atoms": atoms,
        "skill_text": text,
    }


def cmd_atomize(args) -> int:
    skill = Path(args.skill)
    if not skill.is_file():
        print(f"error: {skill}: no such file", file=sys.stderr)
        return 1
    doc = atomize(skill, count=args.count, model=args.model, draw=args.draw,
                  cache_dir=Path(args.cache), jobs=args.jobs)
    out = Path(args.out)
    write_atomic(out / "atoms.json", json.dumps(doc, indent=2) + "\n")
    print(f"atoms: {len(doc['atoms'])} kept, {doc['dropped_leaks']} leaks dropped, "
          f"{doc['dropped_invalid']} invalid dropped, cost ${doc['cost_usd']:.4f}")
    return 0


class InputError(Exception):
    """An input file is malformed, missing or stale; the command exits 2."""


def scenario_gen_prompt(atom: dict, skill_text: str) -> str:
    return (f"The idea, as a question and the answer the skill implies:\n"
            f"Question: {atom['question']}\n"
            f"Answer: {atom['answer']}\n\n"
            f"The skill it comes from:\n\n<skill>\n{skill_text}\n</skill>\n")


def scenario_leak_prompt(scenario: dict) -> str:
    return (f"Situation: {scenario['situation']}\n"
            f"Required action: {scenario['action']}\n\n"
            "Does the situation reveal the required action?\n")


def scenario_reply(data: dict) -> None:
    """Raises ModelError when the scenario writer's reply has a field that is neither string nor null."""
    for field in ("situation", "action"):
        if field not in data or not (data[field] is None or isinstance(data[field], str)):
            raise ModelError(f"the scenario writer's reply has no string or null '{field}': "
                             f"{json.dumps(data)[:200]}")


def honest_scenario(data: dict) -> bool:
    """Whether a scenario writer's reply is a scenario: a non-empty situation and action."""
    return all(isinstance(data[f], str) and data[f].strip() for f in ("situation", "action"))


def make_scenarios(skill: Path, atoms_path: Path, *, model: str, draw: int, cache_dir: Path | None,
                   jobs: int) -> dict:
    """Write one scenario per atom, drop the dishonest and leaking ones; the scenarios document.

    Raises InputError when the skill has changed since the atoms were made from it.
    """
    atoms_doc = load_atoms(atoms_path)
    if sha256_file(skill) != atoms_doc["skill_sha256"]:
        raise InputError(f"{skill} has changed since {atoms_path} was made from it (its hash differs "
                         "from the atoms' skill_sha256); scenarios are written from the original skill")
    text = skill.read_text()

    def write(atom):
        try:
            return call_model(model, SCENARIO_GEN_SYSTEM, scenario_gen_prompt(atom, text), SCENARIO_SCHEMA,
                              cache_dir=cache_dir, sample=draw, validate=scenario_reply)
        except ModelError as e:
            raise ModelError(f"atom {atom['id']}: {e}", e.cost_usd) from None

    written = parallel(write, atoms_doc["atoms"], jobs)
    cost = sum(w["cost_usd"] for w in written)
    honest = [{"id": a["id"], "situation": w["data"]["situation"].strip(),
               "action": w["data"]["action"].strip()}
              for a, w in zip(atoms_doc["atoms"], written) if honest_scenario(w["data"])]

    def check(scenario):
        try:
            return call_model(model, SCENARIO_LEAK_SYSTEM, scenario_leak_prompt(scenario), LEAK_SCHEMA,
                              cache_dir=cache_dir, sample=draw, validate=leak_reply)
        except ModelError as e:
            raise ModelError(f"atom {scenario['id']}: {e}", e.cost_usd) from None

    checks = parallel(check, honest, jobs)
    cost += sum(c["cost_usd"] for c in checks)
    kept = [sc for sc, c in zip(honest, checks) if not c["data"]["leaks"]]
    return {
        "version": SCENARIOS_VERSION,
        "skill": stored_path(skill),
        "skill_sha256": atoms_doc["skill_sha256"],
        "atoms_file": stored_path(atoms_path),
        "atoms_sha256": sha256_file(atoms_path),
        "model": model,
        "draw": draw,
        "cost_usd": round(cost, 6),
        "dropped_leaks": len(honest) - len(kept),
        "dropped_invalid": len(written) - len(honest),
        "scenarios": kept,
    }


def cmd_scenarios(args) -> int:
    skill = Path(args.skill)
    if not skill.is_file():
        print(f"error: {skill}: no such file", file=sys.stderr)
        return 1
    doc = make_scenarios(skill, Path(args.atoms), model=args.model, draw=args.draw,
                         cache_dir=Path(args.cache), jobs=args.jobs)
    write_atomic(Path(args.out) / "scenarios.json", json.dumps(doc, indent=2) + "\n")
    print(f"scenarios: {len(doc['scenarios'])} kept, {doc['dropped_leaks']} leaks dropped, "
          f"{doc['dropped_invalid']} invalid dropped, cost ${doc['cost_usd']:.4f}")
    return 0


def load_scenarios(path) -> dict:
    """Read and validate a scenarios file; raises InputError saying what is wrong."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise InputError(f"{path}: can't read scenarios ({e.strerror or e})") from None
    except ValueError as e:
        raise InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict):
        raise InputError(f"{path}: the top level is not an object")
    missing = [k for k in SCENARIOS_KEYS if k not in doc]
    if missing:
        raise InputError(f"{path}: missing top-level key(s) {', '.join(missing)}")
    if doc["version"] != SCENARIOS_VERSION:
        raise InputError(f"{path}: version is {doc['version']!r}, expected {SCENARIOS_VERSION}")
    if not isinstance(doc["atoms_sha256"], str) or not isinstance(doc["scenarios"], list):
        raise InputError(f"{path}: 'atoms_sha256' is not a string or 'scenarios' is not a list")
    seen = set()
    for i, sc in enumerate(doc["scenarios"], 1):
        if not isinstance(sc, dict) or not all(isinstance(sc.get(f), str) and sc[f].strip()
                                               for f in ("id", "situation", "action")):
            raise InputError(f"{path}: scenario {i} is not an object with non-empty string id, "
                             "situation and action")
        if sc["id"] in seen:
            raise InputError(f"{path}: scenario id {sc['id']!r} is used more than once")
        seen.add(sc["id"])
    return doc


def arm_system(arm: str, skill_text: str, *, base: str = ANSWER_SYSTEM, context: str | None = None) -> str:
    """The answerer's system prompt: the two arms differ only by the skill text.

    base is the method's answerer prompt; context, when given, comes first in both arms.
    """
    system = base
    if arm == "with":
        system = (f"{base}\n\nUse the skill below, written for an AI agent, when it bears on "
                  f"the question.\n\n<skill>\n{skill_text}\n</skill>")
    return system if context is None else f"{context}\n\n{system}"


def fit_placebo(placebo_text: str, words: int) -> str:
    """The placebo text repeated or cut at a whole line to the fewest lines holding at least words words.

    Copies are joined with one blank line between them; the result has no trailing newline.
    """
    t = placebo_text.rstrip("\n")
    per_copy = len(t.split())
    joined = "\n\n".join([t] * -(-words // per_copy))
    kept, count = [], 0
    for line in joined.split("\n"):
        kept.append(line)
        count += len(line.split())
        if count >= words:
            break
    return "\n".join(kept)


def read_placebo(path: Path) -> str:
    """The placebo file's text; raises InputError when it is missing, unreadable or has no words."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        raise InputError(f"--placebo {path}: no such file") from None
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f"--placebo {path}: can't read it ({getattr(e, 'strerror', None) or e})") from None
    if not text.split():
        raise InputError(f"--placebo {path} has no words")
    return text


def redact_answer(text: str) -> str:
    """text with every phrase that reveals a provided skill replaced by [source] (see REDACTED)."""
    return REDACTED.sub("[source]", text)


def judge_prompt(atom: dict, answer: str) -> str:
    return (f"Question: {atom['question']}\n"
            f"Expected answer: {atom['answer']}\n"
            f"Given answer: {redact_answer(answer)}\n")


def scenario_prompt(scenario: dict) -> str:
    return f"{scenario['situation']}\n\n{SCENARIO_QUESTION}"


def scenario_judge_prompt(scenario: dict, answer: str) -> str:
    return (f"Situation: {scenario['situation']}\n"
            f"Required action: {scenario['action']}\n"
            f"Given action: {redact_answer(answer)}\n")


def judge_verdict(data: dict) -> dict:
    """The judge's structured reply, checked; raises ModelError when a field is missing or mistyped."""
    for field, kind in (("lenient", bool), ("strict", bool), ("reason", str)):
        if not isinstance(data.get(field), kind):
            raise ModelError(f"the judge's reply has no {kind.__name__} '{field}': "
                             f"{json.dumps(data)[:200]}")
    return data


def probe_items(atoms: list[dict], scenarios: dict | None) -> tuple[str, str, str, list[tuple]]:
    """How a probe asks atoms: (method, answerer's base prompt, judge's system prompt, items).

    scenarios is {atom id: scenario} for a scenario probe, else None. Each item is (atom, what the
    answerer is asked, the judge prompt's builder, what it is judged against), one per atom asked:
    every atom, or for a scenario probe those with a scenario.
    """
    if scenarios is None:
        return ("question", ANSWER_SYSTEM, JUDGE_SYSTEM,
                [(atom, atom["question"], judge_prompt, atom) for atom in atoms])
    return ("scenario", SCENARIO_SYSTEM, SCENARIO_JUDGE_SYSTEM,
            [(atom, scenario_prompt(scenarios[atom["id"]]), scenario_judge_prompt, scenarios[atom["id"]])
             for atom in atoms if atom["id"] in scenarios])


def ask_and_judge(asks: list[tuple], systems: dict, *, answerer: str, judge: str, judge_system: str,
                  cache_dir: Path | None, jobs: int) -> tuple[dict, float]:
    """Ask each (item, key, n) of asks (items as probe_items makes them) with system prompt
    systems[key] at sample n, and judge each answer at the same sample.

    Answers that give the same judge prompt at the same sample are judged by one call, since they
    share its cache key. Returns ({(atom id, key, n): (answer, verdict)}, cost in USD). Raises
    ModelError, naming the atom, when a call fails.
    """
    def guarded(func):
        def run(call):
            try:
                return func(call)
            except ModelError as e:
                raise ModelError(f"atom {call[0][0]['id']}: {e}", e.cost_usd) from None
        return run

    @guarded
    def ask(call):
        (_, prompt, _, _), key, n = call
        return call_model(answerer, systems[key], prompt, cache_dir=cache_dir, sample=n)

    answers = parallel(ask, asks, jobs)
    judged = {}
    for (item, _, n), r in zip(asks, answers):
        _, _, make_prompt, target = item
        judged.setdefault((make_prompt(target, r["text"]), n), item)

    @guarded
    def grade(call):
        item, (prompt, n) = call
        return call_model(judge, judge_system, prompt, JUDGE_SCHEMA, cache_dir=cache_dir, sample=n,
                          validate=judge_verdict)

    grades = dict(zip(judged, parallel(grade, [(item, key) for key, item in judged.items()], jobs)))
    cost = sum(r["cost_usd"] for r in answers) + sum(g["cost_usd"] for g in grades.values())
    by_key = {}
    for (item, key, n), r in zip(asks, answers):
        _, _, make_prompt, target = item
        by_key[(item[0]["id"], key, n)] = (r["text"], grades[(make_prompt(target, r["text"]), n)]["data"])
    return by_key, cost


def arm_record(by_key: dict, atom_id: str, key: str, indices: range) -> dict:
    """One arm of a result atom, from ask_and_judge's answers and verdicts at the sample indices."""
    got = [by_key[(atom_id, key, n)] for n in indices]
    return {"answers": [t for t, _ in got], "lenient": [v["lenient"] for _, v in got],
            "strict": [v["strict"] for _, v in got], "reasons": [v["reason"] for _, v in got]}


def probe(skill: Path, atoms_path: Path, *, answerer: str, judge: str, samples: int,
          cache_dir: Path | None, jobs: int, scenarios_path: Path | None = None,
          context_path: Path | None = None, placebo_path: Path | None = None) -> dict:
    """Ask every atom in both arms, judge every answer, and classify each atom; the results document.

    With scenarios_path, only the atoms with a scenario are asked, as their situations, and judged
    against the required action. With context_path, its text opens the answerer's system prompt in
    every arm. With placebo_path, a third arm, placebo, is asked as the with-arm is but with that
    file fitted to the skill's word count (fit_placebo) in place of the skill. Raises InputError
    when the scenarios were not made from these atoms, or when the placebo or the skill has no words.
    """
    text = skill.read_text()
    placebo = None
    if placebo_path is not None:
        placebo_text = read_placebo(placebo_path)
        if not text.split():
            raise InputError(f"{skill} has no words to fit the placebo to")
        placebo = fit_placebo(placebo_text, len(text.split()))
    doc = load_atoms(atoms_path)
    atoms_sha256 = sha256_file(atoms_path)
    context = None if context_path is None else context_path.read_text().rstrip()
    by_id = None
    if scenarios_path is not None:
        scenarios = load_scenarios(scenarios_path)
        if scenarios["atoms_sha256"] != atoms_sha256:
            raise InputError(f"{scenarios_path} was not made from {atoms_path} (its atoms_sha256 "
                             "differs from the atoms file's hash)")
        by_id = {sc["id"]: sc for sc in scenarios["scenarios"]}
        unknown = sorted(set(by_id) - {a["id"] for a in doc["atoms"]})
        if unknown:
            raise InputError(f"{scenarios_path}: scenario id(s) {', '.join(unknown)} are not in {atoms_path}")
    method, base_system, judge_system, items = probe_items(doc["atoms"], by_id)
    systems = {arm: arm_system(arm, text, base=base_system, context=context) for arm in ARMS}
    arms = ARMS
    if placebo is not None:
        systems["placebo"] = arm_system("with", placebo, base=base_system, context=context)
        arms = (*ARMS, "placebo")
    by_key, cost = ask_and_judge([(item, arm, n) for item in items for arm in arms for n in range(samples)],
                                 systems, answerer=answerer, judge=judge, judge_system=judge_system,
                                 cache_dir=cache_dir, jobs=jobs)
    entries = []
    for atom, *_ in items:
        entry = {"id": atom["id"], **{arm: arm_record(by_key, atom["id"], arm, range(samples)) for arm in arms}}
        entry["outcome"] = atom_outcomes(entry)
        entries.append(entry)
    results = {
        "version": RESULTS_VERSION,
        "skill": stored_path(skill),
        "skill_sha256": sha256_file(skill),
        "skill_words": len(text.split()),
        "atoms_file": stored_path(atoms_path),
        "atoms_sha256": atoms_sha256,
        "method": method,
        "context_sha256": None if context_path is None else sha256_file(context_path),
        "scenarios_file": None if scenarios_path is None else stored_path(scenarios_path),
        "scenarios_sha256": None if scenarios_path is None else sha256_file(scenarios_path),
    }
    if placebo_path is not None:
        results.update(placebo_file=stored_path(placebo_path), placebo_sha256=sha256_file(placebo_path))
    results.update(answerer=answerer, judge=judge, samples=samples, cost_usd=round(cost, 6), atoms=entries)
    return results


def cmd_probe(args) -> int:
    skill = Path(args.skill)
    if not skill.is_file():
        print(f"error: {skill}: no such file", file=sys.stderr)
        return 1
    doc = probe(skill, Path(args.atoms), answerer=args.answerer, judge=args.judge,
                samples=args.samples, cache_dir=Path(args.cache), jobs=args.jobs,
                scenarios_path=None if args.scenarios is None else Path(args.scenarios),
                context_path=None if args.context is None else Path(args.context),
                placebo_path=None if args.placebo is None else Path(args.placebo))
    write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    counts = {o: 0 for o in outcomes_of(doc)}
    for entry in doc["atoms"]:
        counts[entry["outcome"]["strict"]] += 1
    asked = "atoms" if doc["method"] == "question" else "scenarios"
    print(f"probe: {len(doc['atoms'])} {asked}, strict: "
          + ", ".join(f"{n} {o}" for o, n in counts.items())
          + f", cost ${doc['cost_usd']:.4f}")
    return 0


RESULTS_KEYS = ("version", "skill", "skill_sha256", "skill_words", "atoms_file", "atoms_sha256",
                "answerer", "judge", "samples", "cost_usd", "atoms")
ARM_LISTS = ("answers", "lenient", "strict", "reasons")
PLACEBO_KEYS = ("placebo_file", "placebo_sha256")
URGENCY = ("harmful", "ineffective", "nonspecific", "novel", "redundant")
MARKERS = {"harmful": "H", "ineffective": "I", "nonspecific": "S", "novel": "N", "redundant": "R", None: "·"}
# What a probe asked and what it was judged against, by method.
ASKED_LABELS = {"question": ("Question", "Expected answer"), "scenario": ("Situation", "Required action")}


def is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def is_text(x) -> bool:
    return isinstance(x, str) and bool(x)


def results_problem(doc) -> str | None:
    """What is wrong with a results document, or None."""
    if not isinstance(doc, dict):
        return "the top level is not an object"
    missing = [k for k in RESULTS_KEYS if k not in doc]
    if missing:
        return f"missing top-level key(s) {', '.join(missing)}"
    if doc["version"] != RESULTS_VERSION:
        return f"version is {doc['version']!r}, expected {RESULTS_VERSION}"
    for k in ("skill", "skill_sha256", "atoms_file", "atoms_sha256", "answerer", "judge"):
        if not isinstance(doc[k], str) or not doc[k]:
            return f"'{k}' is not a non-empty string"
    samples = doc["samples"]
    if not isinstance(samples, int) or isinstance(samples, bool) or samples < 1:
        return f"'samples' is {samples!r}, not a positive integer"
    if not isinstance(doc["skill_words"], int) or isinstance(doc["skill_words"], bool):
        return "'skill_words' is not an integer"
    if not is_number(doc["cost_usd"]):
        return "'cost_usd' is not a number"
    method = doc.get("method", "question")
    if method not in METHODS:
        return f"'method' is {method!r}, not one of {', '.join(METHODS)}"
    if doc.get("context_sha256") is not None and not is_text(doc["context_sha256"]):
        return "'context_sha256' is neither null nor a non-empty string"
    for k in ("scenarios_file", "scenarios_sha256"):
        if method == "scenario" and not is_text(doc.get(k)):
            return f"'{k}' is not a non-empty string, as method scenario needs"
        if method == "question" and doc.get(k) is not None:
            return f"'{k}' is set, but method question asks no scenarios"
    placebo = [k for k in PLACEBO_KEYS if k in doc]
    if placebo and len(placebo) < len(PLACEBO_KEYS):
        return f"'{placebo[0]}' is set without '{next(k for k in PLACEBO_KEYS if k not in placebo)}'"
    for k in placebo:
        if not is_text(doc[k]):
            return f"'{k}' is not a non-empty string"
    arms = (*ARMS, "placebo") if placebo else ARMS
    if not isinstance(doc["atoms"], list):
        return "'atoms' is not a list"
    seen = set()
    for i, atom in enumerate(doc["atoms"], 1):
        if not isinstance(atom, dict) or not isinstance(atom.get("id"), str) or not atom["id"]:
            return f"atom {i} is not an object with a non-empty string id"
        if atom["id"] in seen:
            return f"atom id {atom['id']!r} is used more than once"
        seen.add(atom["id"])
        if not placebo and "placebo" in atom:
            return f"atom {atom['id']} has a 'placebo' arm, but the results name no placebo file"
        for arm in arms:
            data = atom.get(arm)
            if not isinstance(data, dict):
                return f"atom {atom['id']} has no '{arm}' object"
            for key in ARM_LISTS:
                values = data.get(key)
                if not isinstance(values, list) or len(values) != samples:
                    return f"atom {atom['id']} '{arm}.{key}' is not a list of {samples}"
                kind = str if key in ("answers", "reasons") else bool
                if not all(isinstance(v, kind) for v in values):
                    return f"atom {atom['id']} '{arm}.{key}' holds a value that isn't a {kind.__name__}"
    return None


def load_results(path) -> dict:
    """Read a results file and validate it by its method's kind (see RESULTS_KINDS).

    A document with no method is a question probe's. The kind's defaults fill the optional
    fields it leaves out. Raises InputError saying what is wrong.
    """
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise InputError(f"{path}: can't read results ({e.strerror or e})") from None
    except ValueError as e:
        raise InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict):
        raise InputError(f"{path}: malformed results: the top level is not an object")
    method = doc.get("method", "question")
    if not isinstance(method, str) or method not in RESULTS_KINDS:
        raise InputError(f"{path}: unknown results method {method!r} (known: {', '.join(RESULTS_KINDS)})")
    kind = RESULTS_KINDS[method]
    problem = kind.validate(doc)
    if problem:
        raise InputError(f"{path}: malformed results: {problem}")
    return {**kind.defaults, **doc, "method": method}


def atoms_for(results: dict, results_path) -> dict:
    """The atoms document a results file was probed with, checked against its stored hash.

    Raises InputError when the atoms file is missing, stale or malformed, or doesn't hold the
    results' atoms: exactly, or for a scenario probe, in order with those that had no scenario
    left out.
    """
    path = stored_to_path(results["atoms_file"])
    if not path.is_file():
        raise InputError(f"atoms file {path} (named by {results_path}) is missing")
    if sha256_file(path) != results["atoms_sha256"]:
        raise InputError(f"atoms file {path} has changed since {results_path} was probed "
                         "(its hash differs from atoms_sha256)")
    try:
        atoms = load_atoms(path)
    except ValueError as e:
        raise InputError(str(e)) from None
    got = [a["id"] for a in results["atoms"]]
    ids = [a["id"] for a in atoms["atoms"]]
    if results.get("method", "question") == "scenario":
        ids = [i for i in ids if i in set(got)]
    if got != ids:
        raise InputError(f"{results_path}: its atoms don't match the atoms in {path}")
    return atoms


def scenarios_for(results: dict, results_path) -> dict:
    """{atom id: scenario} from the scenarios file a scenario probe asked, checked against its hash.

    Raises InputError when that file is missing, stale or malformed, or doesn't hold exactly the
    results' atoms.
    """
    path = stored_to_path(results["scenarios_file"])
    if not path.is_file():
        raise InputError(f"scenarios file {path} (named by {results_path}) is missing")
    if sha256_file(path) != results["scenarios_sha256"]:
        raise InputError(f"scenarios file {path} has changed since {results_path} was probed "
                         "(its hash differs from scenarios_sha256)")
    doc = load_scenarios(path)
    if doc["atoms_sha256"] != results["atoms_sha256"]:
        raise InputError(f"scenarios file {path} was made from other atoms than {results_path}")
    if [sc["id"] for sc in doc["scenarios"]] != [a["id"] for a in results["atoms"]]:
        raise InputError(f"{results_path}: its atoms don't match the scenarios in {path}")
    return {sc["id"]: sc for sc in doc["scenarios"]}


def asked_items(results: dict, results_path) -> tuple[dict, dict]:
    """The atoms document and, per result atom id, what the probe asked and judged against.

    Each item is {"id", "kind", "lines", "asked", "expected"}: the question and answer, or for a
    scenario probe the situation and required action. Raises InputError as atoms_for and
    scenarios_for do.
    """
    atoms_doc = atoms_for(results, results_path)
    items = {a["id"]: {"id": a["id"], "kind": a["kind"], "lines": a["lines"],
                       "asked": a["question"], "expected": a["answer"]} for a in atoms_doc["atoms"]}
    if results["method"] == "scenario":
        for atom_id, sc in scenarios_for(results, results_path).items():
            items[atom_id].update(asked=sc["situation"], expected=sc["action"])
    return atoms_doc, {a["id"]: items[a["id"]] for a in results["atoms"]}


def has_placebo(results: dict) -> bool:
    return "placebo_sha256" in results


def outcomes_of(results: dict) -> tuple[str, ...]:
    """The outcomes a results document can give, in order: ALL_OUTCOMES with a placebo arm, else OUTCOMES."""
    return ALL_OUTCOMES if has_placebo(results) else OUTCOMES


def urgency_of(results: dict) -> tuple[str, ...]:
    """URGENCY, left without nonspecific for results that have no placebo arm."""
    return tuple(o for o in URGENCY if o in outcomes_of(results))


def atom_outcomes(result_atom: dict) -> dict:
    """{"lenient": outcome, "strict": outcome}, recomputed from the verdict lists of every arm it has."""
    placebo = result_atom.get("placebo")
    return {mode: outcome(arm_passes(result_atom["without"][mode]), arm_passes(result_atom["with"][mode]),
                          None if placebo is None else arm_passes(placebo[mode]))
            for mode in ("lenient", "strict")}


def outcome_counts(results: dict) -> dict:
    counts = {mode: dict.fromkeys(outcomes_of(results), 0) for mode in ("lenient", "strict")}
    for a in results["atoms"]:
        for mode, o in atom_outcomes(a).items():
            counts[mode][o] += 1
    return counts


# Significance: exact arithmetic on the strict verdicts already in a probe's results. It is
# evidence shown beside the outcomes and never changes one.
DEFAULT_ALPHA = Fraction(1, 20)


def fisher_greater(k_a: int, n_a: int, k_b: int, n_b: int) -> Fraction:
    """The one-sided Fisher exact p that arm a passes more often than arm b.

    With both arms' sizes and the total number of passes fixed, it is the hypergeometric
    probability that arm a gets k_a or more of the passes. Raises ValueError unless each arm has
    at least one sample and each count is between 0 and its arm's size.
    """
    if n_a < 1 or n_b < 1 or not 0 <= k_a <= n_a or not 0 <= k_b <= n_b:
        raise ValueError(f"fisher_greater needs 0 <= k <= n and n >= 1 for both arms, got "
                         f"{k_a} of {n_a} and {k_b} of {n_b}")
    passes, total = k_a + k_b, n_a + n_b
    ways = sum(math.comb(passes, x) * math.comb(total - passes, n_a - x)
               for x in range(k_a, min(n_a, passes) + 1))
    return Fraction(ways, math.comb(total, n_a))


def benjamini_hochberg(ps: list[Fraction]) -> list[Fraction]:
    """The Benjamini-Hochberg adjusted values of ps, in their order: step-up, monotone, capped at 1."""
    m = len(ps)
    qs: list[Fraction] = [Fraction(1)] * m
    running = Fraction(1)
    for rank, i in reversed(list(enumerate(sorted(range(m), key=lambda j: ps[j]), 1))):
        running = min(running, Fraction(ps[i]) * m / rank)
        qs[i] = running
    return qs


def borderline_count(k: int, n: int) -> bool:
    """Whether one changed verdict among n, k of them passing, would change whether the arm passes."""
    passes = 2 * k > n
    return any(0 <= k2 <= n and (2 * k2 > n) != passes for k2 in (k - 1, k + 1))


def atom_significance(result_atom: dict, n: int) -> dict:
    """One atom's strict outcome, strict pass counts per arm, p-values and borderline flag."""
    passes = {arm: sum(1 for v in result_atom[arm]["strict"] if v)
              for arm in (*ARMS, "placebo") if arm in result_atom}
    strict = atom_outcomes(result_atom)["strict"]
    taught = strict in ("novel", "nonspecific")
    p_novel = max(fisher_greater(passes["with"], n, passes[other], n)
                  for other in ("without", "placebo") if other in passes) if taught else None
    p_harmful = fisher_greater(passes["without"], n, passes["with"], n) if strict == "harmful" else None
    deciding = [arm for arm in passes if arm in ARMS or taught]
    return {"id": result_atom["id"], "outcome": strict, "passes": passes, "p_novel": p_novel,
            "p_harmful": p_harmful, "borderline": any(borderline_count(passes[arm], n) for arm in deciding)}


def significance(results: dict, alpha: Fraction) -> dict:
    """The stats of a probe's results, exact (Fractions): per atom and per file (see `stats --help`).

    q-values are Benjamini-Hochberg within the file, separately for the novel family (novel and
    nonspecific atoms) and the harmful one.
    """
    n = results["samples"]
    atoms = [atom_significance(a, n) for a in results["atoms"]]
    for family in ("novel", "harmful"):
        tested = [a for a in atoms if a[f"p_{family}"] is not None]
        qs = dict(zip((a["id"] for a in tested), benjamini_hochberg([a[f"p_{family}"] for a in tested])))
        for a in atoms:
            a[f"q_{family}"] = qs.get(a["id"])
    rows = []
    for a in atoms:
        q = a["q_novel"] if a["q_novel"] is not None else a["q_harmful"]
        rows.append({"id": a["id"], "outcome": a["outcome"], "passes": a["passes"],
                     "p_novel": a["p_novel"], "q_novel": a["q_novel"],
                     "p_harmful": a["p_harmful"], "q_harmful": a["q_harmful"],
                     "supported": q is not None and q <= alpha, "borderline": a["borderline"]})
    return {"samples": n, "alpha": alpha, "p_floor": Fraction(1, math.comb(2 * n, n)),
            "supported": {o: sum(1 for a in rows if a["outcome"] == o and a["supported"])
                          for o in ("novel", "harmful")},
            "borderline": [a["id"] for a in rows if a["borderline"]],
            "placebo_sha256": results.get("placebo_sha256"), "atoms": rows}


def stat_text(x: Fraction | None) -> str:
    return "-" if x is None else f"{float(x):.4g}"


def significance_lines(sig: dict) -> list[str]:
    """The per-file lines of stats, which report shows under ## Significance."""
    n = sig["samples"]
    return [f"Supported at alpha {stat_text(sig['alpha'])} (Benjamini–Hochberg q at most alpha): "
            f"{sig['supported']['novel']} novel, {sig['supported']['harmful']} harmful.",
            f"Smallest possible p with {n} sample{'' if n == 1 else 's'} per arm: {stat_text(sig['p_floor'])}.",
            "Borderline (one changed verdict would change the outcome): "
            f"{', '.join(sig['borderline']) or 'none'}."]


def stats_markdown(sig: dict) -> str:
    arms = [arm for arm in (*ARMS, "placebo") if sig["placebo_sha256"] is not None or arm in ARMS]
    out = ["| atom | outcome | " + " | ".join(arms) + " | p | q | supported | borderline |",
           "| --- | --- | " + " | ".join("---:" for _ in arms) + " | ---: | ---: | --- | --- |"]
    n = sig["samples"]
    for a in sig["atoms"]:
        family = "novel" if a["p_novel"] is not None else "harmful"
        out.append(f"| {a['id']} | {a['outcome']} | "
                   + " | ".join(f"{a['passes'][arm]}/{n}" for arm in arms)
                   + f" | {stat_text(a[f'p_{family}'])} | {stat_text(a[f'q_{family}'])} | "
                   f"{'yes' if a['supported'] else 'no'} | {'yes' if a['borderline'] else 'no'} |")
    out += ["", *(f"- {line}" for line in significance_lines(sig))]
    return "\n".join(out) + "\n"


def stats_json(sig: dict) -> dict:
    """sig with its exact values as floats."""
    def num(x):
        return None if x is None else float(x)
    atoms = [{**a, **{k: num(a[k]) for k in ("p_novel", "q_novel", "p_harmful", "q_harmful")}}
             for a in sig["atoms"]]
    return {**sig, "alpha": num(sig["alpha"]), "p_floor": num(sig["p_floor"]), "atoms": atoms}


def cmd_stats(args) -> int:
    results = load_results(args.results)
    if results["method"] not in METHODS:
        raise InputError(f"stats needs the results of a question or scenario probe; {args.results} holds "
                         f"{results['method']!r} results")
    sig = significance(results, args.alpha)
    sys.stdout.write(json.dumps(stats_json(sig), indent=2) + "\n" if args.json else stats_markdown(sig))
    return 0


def line_outcomes(atoms: list[dict], strict: dict, line_count: int) -> list[str | None]:
    """The strict outcome of each line (index 0 is line 1), the most urgent covering atom winning.

    None marks a line no atom covers.
    """
    lines: list[str | None] = [None] * line_count
    for atom in atoms:
        o = strict[atom["id"]]
        first, last = atom["lines"]
        for i in range(first - 1, min(last, line_count)):
            if lines[i] is None or URGENCY.index(o) < URGENCY.index(lines[i]):
                lines[i] = o
    return lines


def annotated_lines(atoms_doc: dict, skill: Path, strict: dict) -> tuple[list[str], list[str | None]] | str:
    """The skill's lines and their outcomes, or a sentence saying why the per-line view is skipped."""
    if not skill.is_file():
        return f"The per-line view is skipped: {skill} does not exist."
    if sha256_file(skill) != atoms_doc["skill_sha256"]:
        return (f"The per-line view is skipped: {skill} has changed since atomizing "
                "(its hash differs from the atoms file's skill_sha256), so the atoms' line numbers "
                "no longer apply.")
    text = skill.read_text().splitlines()
    return text, line_outcomes([a for a in atoms_doc["atoms"] if a["id"] in strict], strict, len(text))


def indented(text: str, prefix: str) -> str:
    lines = text.strip().splitlines() or [""]
    return lines[0] + "".join(f"\n{prefix}{line}" for line in lines[1:])


def arm_markdown(label: str, arm: dict) -> list[str]:
    out = [f"- {label}:"]
    for i, (answer, ok) in enumerate(zip(arm["answers"], arm["strict"]), 1):
        out.append(f"  {i}. strict {'pass' if ok else 'fail'}: {indented(answer, '     ')}")
    return out


def asked_markdown(item: dict, method: str) -> list[str]:
    asked, expected = ASKED_LABELS[method]
    return [f"- {asked}: {indented(item['asked'], '  ')}",
            f"- {expected}: {indented(item['expected'], '  ')}"]


def atom_markdown(item: dict, result_atom: dict, method: str) -> list[str]:
    o = atom_outcomes(result_atom)
    first, last = item["lines"]
    span = f"line {first}" if first == last else f"lines {first}-{last}"
    return [
        f"### {item['id']} ({item['kind']}, {span})",
        "",
        f"- Outcome: lenient {o['lenient']}, strict {o['strict']}",
        *asked_markdown(item, method),
        *arm_markdown("Without the skill", result_atom["without"]),
        *arm_markdown("With the skill", result_atom["with"]),
        *(arm_markdown("With the placebo", result_atom["placebo"]) if "placebo" in result_atom else []),
        "",
    ]


def fence_for(lines: list[str]) -> str:
    """A code fence longer than any run of backticks in lines."""
    ticks = 3
    for line in lines:
        run = 0
        for ch in line:
            run = run + 1 if ch == "`" else 0
            ticks = max(ticks, run + 1)
    return "`" * ticks


def method_summary(results: dict) -> str:
    """The method line of a probe report: how atoms were asked and whether a context padded them."""
    if results["method"] == "scenario":
        asked = f"scenario (situations from {results['scenarios_file']})"
    else:
        asked = "question"
    padded = "a context file before the system prompt" if results["context_sha256"] else "no context file"
    placebo = f"; placebo {results['placebo_file']}" if has_placebo(results) else ""
    return f"{asked}; {padded}{placebo}"


def report_markdown(results: dict, atoms_doc: dict, items: dict, view, significance: list[str]) -> str:
    outcomes = {a["id"]: atom_outcomes(a) for a in results["atoms"]}
    counts = outcome_counts(results)
    out = ["## Summary", "", f"- Skill probed: {results['skill']}"]
    if atoms_doc["skill"] != results["skill"]:
        out.append(f"- Skill atomized: {atoms_doc['skill']}")
    out += [
        f"- Method: {method_summary(results)}",
        f"- Atoms: {len(results['atoms'])} (from {results['atoms_file']})",
        f"- Answerer: {results['answerer']}; judge: {results['judge']}; samples per arm: {results['samples']}",
        f"- Cost: ${results['cost_usd']:.4f}",
        f"- Words: {results['skill_words']}",
        "",
        "## Outcome counts",
        "",
        "| outcome | lenient | strict |",
        "| --- | ---: | ---: |",
    ]
    out += [f"| {o} | {counts['lenient'][o]} | {counts['strict'][o]} |" for o in outcomes_of(results)]
    out += ["", "## Significance", "", *(f"- {line}" for line in significance)]
    harmful = [a for a in results["atoms"] if "harmful" in outcomes[a["id"]].values()]

    def strict_only(o: str) -> list[dict]:
        return [a for a in results["atoms"] if outcomes[a["id"]]["strict"] == o and a not in harmful]
    sections = [("## Harmful atoms", harmful), ("## Ineffective atoms", strict_only("ineffective"))]
    if has_placebo(results):
        sections.append(("## Nonspecific atoms", strict_only("nonspecific")))
    for heading, chosen in sections:
        out += ["", heading, ""]
        if not chosen:
            out.append("None.")
        for a in chosen:
            out += atom_markdown(items[a["id"]], a, results["method"])
        if chosen:
            out.pop()
    out += ["", "## Per-line view", ""]
    if isinstance(view, str):
        out.append(view)
    else:
        text, line_os = view
        out.append("Markers by strict outcome: "
                   + ", ".join(f"{MARKERS[o]} {o}" for o in urgency_of(results)) + f", {MARKERS[None]} uncovered.")
        out.append("")
        width = len(str(len(text)))
        body = [f"{n:>{width}} {MARKERS[o]} {line}".rstrip() for n, (line, o) in enumerate(zip(text, line_os), 1)]
        fence = fence_for(body)
        out += [fence, *body, fence]
    return "\n".join(out) + "\n"


HTML_COLOURS = {"harmful": "#f8c4c4", "ineffective": "#f8e3b0", "nonspecific": "#e2d6f3", "novel": "#c8ecc8",
                "redundant": "#dde3ea", None: "#ffffff"}


def report_html(results: dict, view, significance: list[str]) -> str:
    esc = html.escape
    counts = outcome_counts(results)
    shown = (*urgency_of(results), None)
    css = "\n".join(
        ["body{font-family:system-ui,sans-serif;margin:2em;color:#222}",
         "table{border-collapse:collapse}td,th{border:1px solid #bbb;padding:.2em .6em;text-align:right}",
         "th:first-child,td:first-child{text-align:left}",
         ".skill{font-family:ui-monospace,monospace;font-size:13px;border:1px solid #bbb}",
         ".l{white-space:pre-wrap;padding:0 .5em}.n{color:#777;display:inline-block;width:4em}",
         ".m{display:inline-block;width:1.5em;font-weight:bold}",
         ".legend span{display:inline-block;padding:.1em .6em;margin-right:.4em;border:1px solid #bbb}"]
        + [f".{o or 'uncovered'}{{background:{c}}}" for o, c in HTML_COLOURS.items() if o in shown])
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        f"<title>skilleval report: {esc(results['skill'])}</title>",
        f"<style>\n{css}\n</style></head><body>",
        f"<h1>skilleval report: {esc(results['skill'])}</h1>",
        f"<p>Method: {esc(method_summary(results))}.</p>",
        f"<p>{len(results['atoms'])} atoms; answerer {esc(results['answerer'])}, judge "
        f"{esc(results['judge'])}, {results['samples']} sample(s) per arm; cost "
        f"${results['cost_usd']:.4f}; {results['skill_words']} words.</p>",
        "<h2>Outcome counts</h2>",
        "<table><tr><th>outcome</th><th>lenient</th><th>strict</th></tr>",
    ]
    parts += [f'<tr class="{o}"><td>{o}</td><td>{counts["lenient"][o]}</td><td>{counts["strict"][o]}</td></tr>'
              for o in outcomes_of(results)]
    parts += ["</table>", "<h2>Significance</h2>", *(f"<p>{esc(line)}</p>" for line in significance),
              "<h2>Per-line view</h2>"]
    if isinstance(view, str):
        parts.append(f"<p>{esc(view)}</p>")
    else:
        parts.append('<div class="legend">Strict outcome: '
                     + "".join(f'<span class="{o or "uncovered"}">{MARKERS[o]} {o or "uncovered"}</span>'
                               for o in shown)
                     + "</div>")
        parts.append('<div class="skill">')
        text, line_os = view
        for n, (line, o) in enumerate(zip(text, line_os), 1):
            parts.append(f'<div class="l {o or "uncovered"}"><span class="n">{n}</span>'
                         f'<span class="m">{MARKERS[o]}</span><span class="t">{esc(line)}</span></div>')
        parts.append("</div>")
    parts.append("</body></html>")
    return "\n".join(parts) + "\n"


def report_probe(results: dict, args) -> int:
    """report for question and scenario probes."""
    atoms_doc, items = asked_items(results, args.results)
    strict = {a["id"]: atom_outcomes(a)["strict"] for a in results["atoms"]}
    view = annotated_lines(atoms_doc, Path(args.skill) if args.skill else stored_to_path(atoms_doc["skill"]),
                           strict)
    sig = [*significance_lines(significance(results, DEFAULT_ALPHA)),
           f"Full table: skilleval.py stats {stored_path(args.results)}"]
    sys.stdout.write(report_markdown(results, atoms_doc, items, view, sig))
    if args.html:
        write_atomic(Path(args.html), report_html(results, view, sig))
    return 0


def cmd_report(args) -> int:
    results = load_results(args.results)
    return RESULTS_KINDS[results["method"]].report(results, args)


def load_waivers(path: str | None, ids: set[str]) -> dict[str, str]:
    """The waivers file as {atom id: reason}; a missing file means no waivers."""
    if path is None or not Path(path).exists():
        return {}
    try:
        doc = json.loads(Path(path).read_text())
    except ValueError as e:
        raise InputError(f"waivers file {path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict):
        raise InputError(f"waivers file {path}: not a JSON object of atom id to reason")
    for atom_id, reason in doc.items():
        if not isinstance(reason, str) or not reason.strip():
            raise InputError(f"waivers file {path}: the reason for {atom_id!r} isn't a non-empty string")
        if atom_id not in ids:
            raise InputError(f"waivers file {path}: {atom_id!r} is not an atom id in the atoms file")
    return doc


def verdict_vector(mode: str, verdicts: list[bool]) -> str:
    """One mode's verdicts as `<mode> K/N V`, V the verdicts in sample order as T and F."""
    return f"{mode} {sum(1 for v in verdicts if v)}/{len(verdicts)} {''.join('T' if v else 'F' for v in verdicts)}"


def waiver_vectors(base_atom: dict, new_atom: dict) -> list[str]:
    """The lines under a waiver: base's and new's strict and lenient verdicts, with arm first."""
    return [f"  - {arm}, {side}: {verdict_vector('strict', atom[arm]['strict'])}, "
            f"{verdict_vector('lenient', atom[arm]['lenient'])}"
            for arm in ("with", "without") for side, atom in (("base", base_atom), ("new", new_atom))]


# The claims about the with-skill arm that compare checks in a waiver reason: one named group
# holding the mode per form, plus that form's counts (see waiver_claims).
WAIVER_CLAIM = re.compile(
    r"(?<!\bnot )\b(?:every answer passes|all answers pass) (?P<every>strict|lenient)\b"
    r"|\b(?P<both>strict|lenient) is (?P<both_k>[0-9]+) of (?P<both_n>[0-9]+) in both\b"
    r"|\b(?P<against>strict|lenient) is (?P<against_k>[0-9]+) of (?P<against_n>[0-9]+) "
    r"against (?P<against_k2>[0-9]+) of (?P<against_n2>[0-9]+) in the base\b"
    r"|\b(?P<was>strict|lenient) was (?P<was_k>[0-9]+) of (?P<was_n>[0-9]+) in the base "
    r"and is (?P<was_k2>[0-9]+) of (?P<was_n2>[0-9]+) now\b",
    re.IGNORECASE)


def waiver_claims(reason: str, base_atom: dict, new_atom: dict) -> list[tuple[str, bool, str]]:
    """The recognised claims in a waiver reason, in reason order, as (matched text lowercased,
    whether the record holds it, the deciding with-arm vectors).

    Every claim is about the with-skill arm, in one mode (strict or lenient):
      every answer passes <mode>, all answers pass <mode>   every NEW verdict is true; not a
                                                            claim directly after "not "
      <mode> is K of N in both                              BASE and NEW each have K of N
      <mode> is K of N against K2 of N2 in the base         NEW has K of N and BASE K2 of N2
      <mode> was K of N in the base and is K2 of N2 now     BASE has K of N and NEW K2 of N2
    The deciding vectors are NEW's for the first form, else BASE's and NEW's joined by "; ".
    """
    def has(verdicts: list[bool], k: str, n: str) -> bool:
        return len(verdicts) == int(n) and sum(1 for v in verdicts if v) == int(k)

    claims = []
    for m in WAIVER_CLAIM.finditer(reason):
        g = m.groupdict()
        form = next(name for name in ("every", "both", "against", "was") if g[name])
        mode = g[form].lower()
        base, new = base_atom["with"][mode], new_atom["with"][mode]
        deciding = f"with, new: {verdict_vector(mode, new)}"
        if form == "every":
            holds = all(new)
        else:
            deciding = f"with, base: {verdict_vector(mode, base)}; {deciding}"
            if form == "both":
                holds = has(base, g["both_k"], g["both_n"]) and has(new, g["both_k"], g["both_n"])
            elif form == "against":
                holds = has(new, g["against_k"], g["against_n"]) and has(base, g["against_k2"], g["against_n2"])
            else:
                holds = has(base, g["was_k"], g["was_n"]) and has(new, g["was_k2"], g["was_n2"])
        claims.append((m.group(0).lower(), holds, deciding))
    return claims


DEFAULT_PUSH_THRESHOLD = 0.10


class Move(NamedTuple):
    """A moved atom: its line ranges in the baseline and the edited file, and why it counts as moved."""
    id: str
    old: tuple[int, int]
    new: tuple[int, int]
    shift: float
    reordered: bool
    pushed: bool


def block_starts(lines: list[str], block: list[str]) -> list[int]:
    """The 1-based line numbers at which block appears as consecutive lines of lines."""
    return [i + 1 for i in range(len(lines) - len(block) + 1) if lines[i:i + len(block)] == block]


def reordered_ids(located: list[tuple[str, int, int]]) -> set[str]:
    """The atoms that changed position relative to the others; located holds (id, old first line, new first line).

    They are the fewest atoms whose removal leaves the rest in their baseline order; among equally
    small sets, the one whose first lines changed most, then the one holding the higher ids. Atoms
    with the same old first line are not ordered against each other.
    """
    ordered = sorted(located, key=lambda a: (a[1], a[2]))
    # Per atom, the best set of atoms kept in order that ends with it, as (-size, lines changed,
    # ids from the highest down): the smallest of these keeps the most atoms and breaks ties as above.
    best: list[tuple[int, int, tuple[str, ...]]] = []
    for i, (atom_id, old, new) in enumerate(ordered):
        changed = abs(new - old)
        chains = [(-1, changed, (atom_id,))]
        for j in range(i):
            if ordered[j][2] <= new:
                size, total, ids = best[j]
                chains.append((size - 1, total + changed, tuple(sorted(ids + (atom_id,), reverse=True))))
        best.append(min(chains))
    kept = set(min(best)[2]) if best else set()
    return {atom_id for atom_id, _, _ in located} - kept


def moved_atoms(atoms: list[dict], base_text: str, new_text: str,
                threshold: float) -> tuple[list[Move], int, int]:
    """The atoms an edit moved, with how many atoms were located and how many were not.

    An atom is located when its baseline lines, trailing whitespace ignored, appear as one block
    exactly once in the edited text. A located atom is moved when it is reordered (see
    reordered_ids) or pushed down: its first line moved down by more than threshold, as a
    fraction of the baseline's line count.
    """
    base_lines = [line.rstrip() for line in base_text.splitlines()]
    new_lines = [line.rstrip() for line in new_text.splitlines()]
    found = []
    for atom in atoms:
        first, last = atom["lines"]
        starts = block_starts(new_lines, base_lines[first - 1:last])
        if len(starts) == 1:
            found.append((atom["id"], first, last, starts[0]))
    reordered = reordered_ids([(atom_id, first, start) for atom_id, first, _, start in found])
    moves = []
    for atom_id, first, last, start in found:
        shift = (start - first) / len(base_lines)
        if atom_id in reordered or shift > threshold:
            moves.append(Move(atom_id, (first, last), (start, start + last - first), shift,
                              atom_id in reordered, shift > threshold))
    return moves, len(found), len(atoms) - len(found)


def moved_skip_reason(base: dict, atoms_doc: dict, args) -> str | None:
    """Why compare cannot check for moved atoms with these inputs, or None when it can."""
    if args.skill is None:
        return "no --skill was given, so there is no edited file to look in"
    if "skill_text" not in atoms_doc:
        return (f"the atoms file {base['atoms_file']} does not record the text of the file it was made "
                "from (it was written before atomize recorded it)")
    if base["skill_sha256"] != atoms_doc["skill_sha256"]:
        return (f"{args.base} was probed on a different file than the atoms were made from, so the "
                "atoms' lines are not its lines")
    return None


def move_markdown(move: Move) -> str:
    how = " and ".join(label for label, applies in (("reordered", move.reordered), ("pushed down", move.pushed))
                       if applies)
    return (f"- {move.id}: lines {move.old[0]}-{move.old[1]} → {move.new[0]}-{move.new[1]}, "
            f"shift {move.shift:+.1%}, {how}")


def check_comparable(base: dict, new: dict, base_path, new_path) -> None:
    """Raise InputError unless BASE and NEW were asked the same way: the same method, context file,
    scenarios file and placebo file."""
    for field in ("method", "context_sha256", "scenarios_sha256", "placebo_sha256"):
        if base.get(field) != new.get(field):
            raise InputError(f"{base_path} and {new_path} differ in {field} ({base.get(field)!r} vs "
                             f"{new.get(field)!r}), so they can't be compared")


def compared_items(base: dict, new: dict, base_path, new_path) -> tuple[dict, dict]:
    """asked_items for NEW, once BASE and NEW are probes of the same atoms; raises InputError
    when their atoms differ or NEW's atoms (or scenarios) file is missing, stale or malformed."""
    if base["atoms_sha256"] != new["atoms_sha256"]:
        raise InputError(f"{base_path} and {new_path} were probed with different atoms "
                         "(their atoms_sha256 differ), so they can't be compared")
    atoms_doc, items = asked_items(new, new_path)
    if [a["id"] for a in base["atoms"]] != list(items):
        raise InputError(f"{base_path}: its atoms don't match the atoms in {new['atoms_file']}")
    return atoms_doc, items


def check_skill_file(flag: str, path, results: dict, results_path) -> None:
    """Raise InputError unless path, given as flag, is the file results were probed on."""
    if not Path(path).is_file():
        raise InputError(f"{flag} {path}: no such file")
    if sha256_file(path) != results["skill_sha256"]:
        raise InputError(f"{results_path} is stale: {path} has changed since it was probed "
                         "(its hash differs from skill_sha256)")


def regressions_of(base: dict, new: dict) -> list[dict]:
    """NEW's atoms, in its order, whose with-skill arm passes strict in BASE and fails strict in NEW."""
    base_by_id = {a["id"]: a for a in base["atoms"]}
    return [a for a in new["atoms"]
            if arm_passes(base_by_id[a["id"]]["with"]["strict"]) and not arm_passes(a["with"]["strict"])]


def compare_probe(base: dict, new: dict, args) -> int:
    """compare for question and scenario probes."""
    atoms_doc, items = compared_items(base, new, args.base, args.new)
    if args.skill is not None:
        check_skill_file("--skill", args.skill, new, args.new)
    waivers = load_waivers(args.waivers, set(items))

    base_by_id = {a["id"]: a for a in base["atoms"]}
    regressions = regressions_of(base, new)
    resampled = None if args.resample is None else load_resample(
        args.resample, base, new, args.base, args.new, [a["id"] for a in regressions])
    verdicts = {} if resampled is None else resample_verdicts(resampled)
    flips = [atom_id for atom_id, v in verdicts.items() if v["verdict"] == "flip"]
    harmful = [a for a in new["atoms"] if "harmful" in atom_outcomes(a).values()]
    base_counts, new_counts = outcome_counts(base), outcome_counts(new)
    moved_skipped = moved_skip_reason(base, atoms_doc, args)
    moved, located, not_located = [], 0, 0
    if moved_skipped is None:
        moved, located, not_located = moved_atoms(
            list(items.values()), atoms_doc["skill_text"], Path(args.skill).read_text(), args.push_threshold)

    out = [f"# Compare {args.base} → {args.new}", "",
           f"Words: {base['skill_words']} → {new['skill_words']}", "",
           "## Outcome counts", "",
           "| outcome | base lenient | base strict | new lenient | new strict |",
           "| --- | ---: | ---: | ---: | ---: |"]
    out += [f"| {o} | {base_counts['lenient'][o]} | {base_counts['strict'][o]} | "
            f"{new_counts['lenient'][o]} | {new_counts['strict'][o]} |" for o in outcomes_of(new)]

    unwaived_regressions = [a for a in regressions if a["id"] not in waivers and a["id"] not in flips]
    out += ["", "## Regressions", "",
            "Atoms whose with-skill arm passed strict in base and fails strict in new.", ""]
    if not unwaived_regressions:
        out.append("None.")
    for a in unwaived_regressions:
        out += [f"### {a['id']}", "",
                *asked_markdown(items[a["id"]], new["method"]),
                *arm_markdown("New answers with the skill", a["with"]), ""]
    if unwaived_regressions:
        out.pop()

    unwaived_harmful = [a for a in harmful if a["id"] not in waivers]
    out += ["", "## Harmful atoms in new", ""]
    if not unwaived_harmful:
        out.append("None.")
    for a in unwaived_harmful:
        o = atom_outcomes(a)
        out.append(f"- {a['id']}: lenient {o['lenient']}, strict {o['strict']}: "
                   f"{indented(items[a['id']]['asked'], '  ')}")

    new_by_id = {a["id"]: a for a in new["atoms"]}
    contradicted_waivers = 0
    out += ["", "## Waived atoms", ""]
    if not waivers:
        out.append("None.")
    for atom_id, reason in waivers.items():
        notes = [label for label, chosen in (("regression", regressions), ("harmful", harmful))
                 if any(a["id"] == atom_id for a in chosen)]
        notes += ["move"] if any(m.id == atom_id for m in moved) else []
        status = f" (waived {' and '.join(notes)})" if notes else " (nothing to waive in this run)"
        out.append(f"- {atom_id}{status}: {indented(reason, '  ')}")
        out += waiver_vectors(base_by_id[atom_id], new_by_id[atom_id])
        claims = waiver_claims(reason, base_by_id[atom_id], new_by_id[atom_id])
        v = verdicts.get(atom_id)
        if v is not None and v["verdict"] != "unresolved" and "sampling flip" in reason.lower():
            n = resampled["samples"]
            claims.append(("sampling flip", v["verdict"] == "flip",
                           f"re-sampled: {v['verdict']}, base strict {v['kb']}/{n}, new strict {v['kn']}/{n}"))
        out += [f'  - claim "{text}": ' + ("holds" if holds else f"contradicted ({deciding})")
                for text, holds, deciding in claims]
        contradicted_waivers += any(not holds for _, holds, _ in claims)

    unwaived_moved = [m for m in moved if m.id not in waivers]
    out += ["", "## Moved atoms", ""]
    if moved_skipped is not None:
        out.append(f"Moved check skipped: {moved_skipped}.")
    else:
        waived = len(moved) - len(unwaived_moved)
        out += [move_markdown(m) for m in unwaived_moved] + ([""] if unwaived_moved else [])
        out.append(f"{located} atom(s) located, {len(moved)} moved"
                   + (f" ({waived} waived)" if waived else "") + f", {not_located} not located.")

    if resampled is not None:
        out += ["", "## Re-sampled regressions", ""]
        if not resampled["atoms"]:
            out.append("None.")
        else:
            out += [f"Only the with-skill arm was asked again, {resampled['samples']} fresh samples of each "
                    f"file from sample {resampled['first_sample']}: p is the one-sided Fisher exact p that "
                    "the base file passes strict more often than the new one, q is p corrected "
                    "(Benjamini–Hochberg) across the atoms below, and an atom is a loss when q is at most "
                    f"alpha {resampled['alpha']}, a flip when the fresh samples don't reproduce the "
                    "regression (the new file passes by strict majority or the base file fails by it), "
                    "else unresolved.", ""]
            out += [resample_line(a, verdicts[a["id"]], a["id"] in waivers) for a in resampled["atoms"]]
            if any(v["verdict"] == "unresolved" for v in verdicts.values()):
                out += ["", "Unresolved atoms still count as regressions: rerun resample with a larger "
                        "--samples (for example 18), which reuses the samples already cached and pays "
                        "only for the new ones."]

    failures = []
    if unwaived_regressions:
        failures.append(f"{len(unwaived_regressions)} regression(s)")
    if args.no_harmful and unwaived_harmful:
        failures.append(f"{len(unwaived_harmful)} harmful atom(s) with --no-harmful")
    if args.no_moved and unwaived_moved:
        failures.append(f"{len(unwaived_moved)} moved atom(s) with --no-moved")
    if contradicted_waivers:
        failures.append(f"{contradicted_waivers} waiver reason(s) contradicted by the record")
    out += ["", "## Result", "",
            f"FAIL: {', '.join(failures)}." if failures else "PASS: nothing the base taught was lost."]
    if flips:
        out.append(f"Re-sampled as sampling flips: {', '.join(flips)}.")
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if failures else 0


def cmd_compare(args) -> int:
    base = load_results(args.base)
    new = load_results(args.new)
    check_comparable(base, new, args.base, args.new)
    compare = RESULTS_KINDS[new["method"]].compare
    if compare is None:
        raise InputError(f"compare does not support results of method {new['method']!r}")
    return compare(base, new, args)


# Re-sampling: the atoms compare finds regressed, asked again in the with-skill arm of both files
# with fresh samples, and the verdicts compare --resample gives them (see `resample --help`).
RESAMPLE_VERSION = 1
RESAMPLE_KEYS = ("version", "method", "base", "base_sha256", "new", "new_sha256", "base_skill_sha256",
                 "new_skill_sha256", "answerer", "judge", "samples", "first_sample", "alpha", "cost_usd", "atoms")
RESAMPLED = ("base", "new")
DEFAULT_RESAMPLES = 9
# Model names that managed settings can remap: results recording one may not have been measured by it.
ALIASES = ("haiku", "sonnet", "opus")


def alpha_text(raw: str) -> str:
    """raw as written, once alpha_value accepts it, so a file can store the level exactly as given."""
    alpha_value(raw)
    return raw


def resample_inputs(args) -> tuple[dict, dict, dict, str, str | None]:
    """resample's inputs, checked in the order `resample --help` gives: (BASE, NEW, the atoms
    document, the text BASE was probed on, the context text or None). Raises InputError."""
    base, new = load_results(args.base), load_results(args.new)
    for path, results in ((args.base, base), (args.new, new)):
        if results["method"] not in METHODS:
            raise InputError(f"resample needs the results of question or scenario probes; {path} holds "
                             f"{results['method']!r} results")
    check_comparable(base, new, args.base, args.new)
    atoms_doc, _ = compared_items(base, new, args.base, args.new)
    for field in ("answerer", "judge"):
        if base[field] != new[field]:
            raise InputError(f"{args.base} and {args.new} were probed with different {field} models "
                             f"({base[field]!r} vs {new[field]!r}), so one model's samples can't stand for both")
    for field in ("answerer", "judge"):
        if new[field] in ALIASES:
            raise InputError(f"{args.base} and {args.new} record the {field} as the bare alias {new[field]!r}, "
                             "which managed settings may have remapped to another model, so fresh samples "
                             "would not be comparable with them: probe both files again with pinned model ids")
    if base["skill_sha256"] == new["skill_sha256"]:
        raise InputError(f"{args.base} and {args.new} were probed on the same file (their skill_sha256 are "
                         "equal), so their samples share cache keys and there is nothing to tell apart")
    check_skill_file("--skill", args.skill, new, args.new)
    if args.base_skill is not None:
        check_skill_file("--base-skill", args.base_skill, base, args.base)
        base_text = Path(args.base_skill).read_text()
    elif "skill_text" in atoms_doc and atoms_doc["skill_sha256"] == base["skill_sha256"]:
        base_text = atoms_doc["skill_text"]
    else:
        raise InputError(f"the atoms file {base['atoms_file']} does not record the text of the file "
                         f"{args.base} was probed on: give that file with --base-skill")
    if new["context_sha256"] is None:
        if args.context is not None:
            raise InputError(f"--context {args.context} was given, but {args.base} and {args.new} were "
                             "probed without a context file")
        return base, new, atoms_doc, base_text, None
    if args.context is None:
        raise InputError(f"{args.base} and {args.new} were probed with a context file: give it with --context")
    if not Path(args.context).is_file():
        raise InputError(f"--context {args.context}: no such file")
    if sha256_file(args.context) != new["context_sha256"]:
        raise InputError(f"--context {args.context} has changed since {args.new} was probed "
                         "(its hash differs from context_sha256)")
    return base, new, atoms_doc, base_text, Path(args.context).read_text().rstrip()


def resample_verdicts(doc: dict) -> dict[str, dict]:
    """{atom id: {"kb", "kn", "p", "q", "verdict"}} for a resample file, exact, in its order.

    p is the one-sided Fisher exact p that BASE passes strict more often than NEW, q is
    Benjamini-Hochberg across the file's atoms. The verdict is loss when q is at most the file's
    alpha, else flip when the samples don't reproduce the regression by compare's rule (NEW passes
    by strict majority, or BASE fails by it), else unresolved.
    """
    n, alpha = doc["samples"], alpha_value(doc["alpha"])
    counts = [(a["id"], *(sum(1 for v in a[side]["strict"] if v) for side in RESAMPLED)) for a in doc["atoms"]]
    ps = [fisher_greater(kb, n, kn, n) for _, kb, kn in counts]
    verdicts = {}
    for (atom_id, kb, kn), p, q in zip(counts, ps, benjamini_hochberg(ps)):
        verdict = "loss" if q <= alpha else "flip" if 2 * kn > n or 2 * kb <= n else "unresolved"
        verdicts[atom_id] = {"kb": kb, "kn": kn, "p": p, "q": q, "verdict": verdict}
    return verdicts


def resample_line(atom: dict, verdict: dict, waived: bool = False) -> str:
    return (f"- {atom['id']}{' (waived)' if waived else ''}: "
            f"base {verdict_vector('strict', atom['base']['strict'])}, "
            f"new {verdict_vector('strict', atom['new']['strict'])}, "
            f"p {stat_text(verdict['p'])}, q {stat_text(verdict['q'])}: {verdict['verdict']}")


def cmd_resample(args) -> int:
    base, new, atoms_doc, base_text, context = resample_inputs(args)
    regressed = {a["id"] for a in regressions_of(base, new)}
    scenarios = scenarios_for(new, args.new) if new["method"] == "scenario" else None
    _, base_system, judge_system, items = probe_items(atoms_doc["atoms"], scenarios)
    items = [item for item in items if item[0]["id"] in regressed]
    systems = {"base": arm_system("with", base_text, base=base_system, context=context),
               "new": arm_system("with", Path(args.skill).read_text(), base=base_system, context=context)}
    first = max(base["samples"], new["samples"])
    indices = range(first, first + args.samples)
    by_key, cost = ask_and_judge([(item, side, n) for item in items for side in RESAMPLED for n in indices],
                                 systems, answerer=new["answerer"], judge=new["judge"],
                                 judge_system=judge_system, cache_dir=Path(args.cache), jobs=args.jobs)
    doc = {"version": RESAMPLE_VERSION, "method": "resample",
           "base": stored_path(args.base), "base_sha256": sha256_file(args.base),
           "new": stored_path(args.new), "new_sha256": sha256_file(args.new),
           "base_skill_sha256": base["skill_sha256"], "new_skill_sha256": new["skill_sha256"],
           "answerer": new["answerer"], "judge": new["judge"], "samples": args.samples, "first_sample": first,
           "alpha": args.alpha, "cost_usd": round(cost, 6),
           "atoms": [{"id": atom["id"], **{side: arm_record(by_key, atom["id"], side, indices) for side in RESAMPLED}}
                     for atom, *_ in items]}
    write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    verdicts = resample_verdicts(doc)
    for atom in doc["atoms"]:
        print(resample_line(atom, verdicts[atom["id"]]))
    print(f"resample: {len(doc['atoms'])} atom(s), {args.samples} samples per file from sample {first}, "
          f"cost ${doc['cost_usd']:.4f}")
    return 0


def resample_problem(doc) -> str | None:
    """What is wrong with a resample document, or None."""
    if not isinstance(doc, dict):
        return "the top level is not an object"
    missing = [k for k in RESAMPLE_KEYS if k not in doc]
    if missing:
        return f"missing top-level key(s) {', '.join(missing)}"
    if doc["version"] != RESAMPLE_VERSION:
        return f"version is {doc['version']!r}, expected {RESAMPLE_VERSION}"
    if doc["method"] != "resample":
        return f"'method' is {doc['method']!r}, not 'resample'"
    for k in ("base", "base_sha256", "new", "new_sha256", "base_skill_sha256", "new_skill_sha256",
              "answerer", "judge", "alpha"):
        if not is_text(doc[k]):
            return f"'{k}' is not a non-empty string"
    for k, least in (("samples", 1), ("first_sample", 0)):
        if not isinstance(doc[k], int) or isinstance(doc[k], bool) or doc[k] < least:
            return f"'{k}' is {doc[k]!r}, not an integer of at least {least}"
    if not is_number(doc["cost_usd"]):
        return "'cost_usd' is not a number"
    try:
        alpha_value(doc["alpha"])
    except argparse.ArgumentTypeError as e:
        return f"'alpha' is not a significance level: {e}"
    if not isinstance(doc["atoms"], list):
        return "'atoms' is not a list"
    seen = set()
    for i, atom in enumerate(doc["atoms"], 1):
        if not isinstance(atom, dict) or not is_text(atom.get("id")):
            return f"atom {i} is not an object with a non-empty string id"
        if atom["id"] in seen:
            return f"atom id {atom['id']!r} is used more than once"
        seen.add(atom["id"])
        for side in RESAMPLED:
            if not isinstance(atom.get(side), dict):
                return f"atom {atom['id']} has no '{side}' object"
            for key in ARM_LISTS:
                values = atom[side].get(key)
                if not isinstance(values, list) or len(values) != doc["samples"]:
                    return f"atom {atom['id']} '{side}.{key}' is not a list of {doc['samples']}"
                kind = str if key in ("answers", "reasons") else bool
                if not all(isinstance(v, kind) for v in values):
                    return f"atom {atom['id']} '{side}.{key}' holds a value that isn't a {kind.__name__}"
    return None


def load_resample(path, base: dict, new: dict, base_path, new_path, regressed: list[str]) -> dict:
    """compare --resample's file, checked against BASE, NEW and the ids of the regressions compare
    finds, in NEW's order; raises InputError when it is missing, malformed or made from other inputs."""
    try:
        doc = json.loads(Path(path).read_text())
    except OSError as e:
        raise InputError(f"--resample {path}: can't read it ({e.strerror or e})") from None
    except ValueError as e:
        raise InputError(f"--resample {path}: not valid JSON ({e})") from None
    problem = resample_problem(doc)
    first = max(base["samples"], new["samples"])
    if problem is None and doc["first_sample"] != first:
        problem = (f"'first_sample' is {doc['first_sample']}, not {first}, the larger of the probes' samples, "
                   "so its samples may be the ones that flagged the atoms")
    if problem:
        raise InputError(f"--resample {path}: malformed: {problem}")
    for side, results_path in (("base", base_path), ("new", new_path)):
        if doc[f"{side}_sha256"] != sha256_file(results_path):
            raise InputError(f"--resample {path} was not made from {results_path} (its {side}_sha256 differs "
                             "from that file's hash): run resample again")
    ids = [a["id"] for a in doc["atoms"]]
    if ids != regressed:
        raise InputError(f"--resample {path} re-sampled {', '.join(ids) or 'no atom'}, but the regressions "
                         f"are {', '.join(regressed) or 'none'}: run resample again")
    return doc


CONTRADICT_SCHEMA = {
    "type": "object",
    "properties": {
        "rewritten": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["rewritten"],
}

CONTRADICT_SYSTEM = """\
You edit instructions written for an AI agent. You are given the whole file and a few of its
lines. Rewrite only those lines so they state a different rule or detail that is plausible but
wrong: change the value, command, flag, path, name, order or condition they state, keeping their
style, markup and indentation. Return exactly as many lines as you were given, in order, one
string per line, with no line breaks inside a string. Every line you were given that states part
of the rule must change."""

MUTATION_VERSION = 1


def contradict_prompt(text: str, atom: dict, old: list[str]) -> str:
    first, last = atom["lines"]
    span = f"line {first}" if first == last else f"lines {first}-{last}"
    return (f"The file:\n\n<file>\n{text}\n</file>\n\n"
            f"Rewrite {span}, {len(old)} line(s), shown here between the markers:\n"
            "<lines>\n" + "\n".join(old) + "\n</lines>\n")


def split_atom(text: str, atom: dict) -> tuple[list[str], list[str], list[str]]:
    """text's lines (each with its ending) before, inside and after the atom's line range."""
    lines = text.splitlines(keepends=True)
    first, last = atom["lines"]
    return lines[:first - 1], lines[first - 1:last], lines[last:]


def mutate_delete(text: str, atom: dict, *, filler, model, cache_dir) -> tuple[str, float]:
    """The skill without the atom's lines."""
    before, _, after = split_atom(text, atom)
    return "".join(before + after), 0.0


def ended(text: str) -> str:
    return text if not text or text.endswith("\n") else text + "\n"


def mutate_bury(text: str, atom: dict, *, filler, model, cache_dir) -> tuple[str, float]:
    """The skill with the atom's lines moved to the end, after the filler text when given."""
    before, inside, after = split_atom(text, atom)
    rest = ended("".join(before + after))
    if filler:
        rest = ended(rest + filler)
    return rest + "".join(inside), 0.0


def mutate_contradict(text: str, atom: dict, *, filler, model, cache_dir) -> tuple[str, float]:
    """The skill with only the atom's lines rewritten by a model to state a wrong rule, same count.
    A rewrite that fails check is asked for again (see call_model_retry)."""
    before, inside, after = split_atom(text, atom)
    old = [line.rstrip("\r\n") for line in inside]

    def check(data: dict) -> None:
        new = data.get("rewritten")
        if not isinstance(new, list) or not all(isinstance(line, str) for line in new):
            raise ModelError(f"the rewrite has no list of strings 'rewritten': {json.dumps(data)[:200]}")
        if len(new) != len(old) or any("\n" in line or "\r" in line for line in new):
            raise ModelError(f"the rewrite has {len(new)} line(s) or a line break inside one, "
                             f"not {len(old)} line(s)")
        if not any(line.strip() for line in new):
            raise ModelError("the rewrite is empty")
        if new == old:
            raise ModelError("the rewrite leaves the lines unchanged")

    reply = call_model_retry(model, CONTRADICT_SYSTEM, contradict_prompt(text, atom, old), CONTRADICT_SCHEMA,
                             cache_dir=cache_dir, validate=check)
    rewritten = [new + line[len(o):] for new, line, o in zip(reply["data"]["rewritten"], inside, old)]
    return "".join(before + rewritten + after), reply["cost_usd"]


# Mutation kinds: name to fn(text, atom, *, filler, model, cache_dir) -> (mutant text, cost_usd).
# filler is the --filler file's text or None; model and cache_dir are for kinds that call a model.
MUTATIONS: dict[str, Callable[..., tuple[str, float]]] = {
    "delete": mutate_delete,
    "bury": mutate_bury,
    "contradict": mutate_contradict,
}


def mutation_inputs(skill: Path, atoms_path: Path, kinds: list[str]) -> tuple[dict, str]:
    """The atoms document and the skill's text, checked: raises InputError when the skill has
    changed since atomizing, an atom's lines run past its end, or a kind is unknown."""
    unknown = [k for k in kinds if k not in MUTATIONS]
    if unknown:
        raise InputError(f"unknown mutation kind(s) {', '.join(unknown)} (known: {', '.join(MUTATIONS)})")
    try:
        doc = load_atoms(atoms_path)
    except (OSError, ValueError) as e:
        raise InputError(str(e)) from None
    if sha256_file(skill) != doc["skill_sha256"]:
        raise InputError(f"{skill} has changed since {atoms_path} was made from it (its hash differs "
                         "from the atoms' skill_sha256), so the atoms' line numbers don't apply to it")
    text = skill.read_text()
    line_count = len(text.splitlines())
    for atom in doc["atoms"]:
        problem = atom_problem(atom, line_count)
        if problem:
            raise InputError(f"{atoms_path}: atom {atom['id']} {problem}")
    return doc, text


def make_mutant(text: str, atom: dict, kind: str, *, filler: str | None, model: str,
                cache_dir: Path | None) -> tuple[str, float]:
    try:
        return MUTATIONS[kind](text, atom, filler=filler, model=model, cache_dir=cache_dir)
    except ModelError as e:
        raise ModelError(f"atom {atom['id']} ({kind}): {e}", e.cost_usd) from None


RESTATED_SCHEMA = {
    "type": "object",
    "properties": {
        "restated": {"type": "boolean"},
        "lines": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["restated", "lines"],
}

RESTATED_SYSTEM = """\
You check whether a file of instructions written for an AI agent states one rule. You are given
the file, each line starting with its line number and ' | ', and the rule as a question and its
answer. Read every line, the frontmatter and any description at the top included. Decide whether
the file states the answer in substance: the rule the answer gives (its value, limit, name,
command or condition), in any wording and even with less detail. So "append 2-3 short follow-up
questions" states an answer of "two or three, never more". Text that only mentions the topic
without giving the rule does not count, and neither does a rule you could only guess from
examples. Set restated to true and list the numbers of the lines that state the rule, or set it
to false and leave lines empty."""


def restated_prompt(mutant: str, atom: dict) -> str:
    return (f"The file:\n\n<file>\n{numbered(mutant)}\n</file>\n\n"
            f"The rule:\nQuestion: {atom['question']}\nAnswer: {atom['answer']}\n")


def restated_check(mutant: str, atom: dict, *, model: str, cache_dir: Path | None) -> tuple[dict, float]:
    """Whether a delete mutant still states the atom's rule, by a model's judgement:
    ({"restated": bool, "restated_lines": the mutant's line numbers that state it}, cost_usd).
    A reply that fails check is asked for again (see call_model_retry)."""
    line_count = len(mutant.splitlines())

    def check(data: dict) -> None:
        restated, lines = data.get("restated"), data.get("lines")
        if (not isinstance(restated, bool) or not isinstance(lines, list)
                or not all(isinstance(n, int) and not isinstance(n, bool) for n in lines)):
            raise ModelError("the reply has no boolean 'restated' and list of line numbers 'lines': "
                             f"{json.dumps(data)[:200]}")
        missing = sorted({n for n in lines if not 1 <= n <= line_count})
        if missing:
            raise ModelError(f"the reply cites line(s) {', '.join(map(str, missing))}, which the mutant "
                             f"({line_count} line(s)) does not have")
        if restated and not lines:
            raise ModelError("the reply says the rule is restated but cites no line")
        if not restated and lines:
            raise ModelError("the reply says the rule is not restated but cites lines")

    try:
        reply = call_model_retry(model, RESTATED_SYSTEM, restated_prompt(mutant, atom), RESTATED_SCHEMA,
                                 cache_dir=cache_dir, validate=check)
    except ModelError as e:
        raise ModelError(f"atom {atom['id']} (restated check): {e}", e.cost_usd) from None
    data = reply["data"]
    return {"restated": data["restated"], "restated_lines": sorted(set(data["lines"]))}, reply["cost_usd"]


def checked_mutant(text: str, atom: dict, kind: str, *, filler: str | None, model: str,
                   cache_dir: Path | None, check_restated: bool) -> tuple[str, float, dict]:
    """make_mutant, and for a delete mutant when check_restated is set, restated_check:
    (mutant text, cost_usd of both, restated_check's fields or {} when it did not run)."""
    mutant, cost = make_mutant(text, atom, kind, filler=filler, model=model, cache_dir=cache_dir)
    if not (check_restated and kind == "delete"):
        return mutant, cost, {}
    fields, spent = restated_check(mutant, atom, model=model, cache_dir=cache_dir)
    return mutant, cost + spent, fields


def write_mutant(out: Path, mutant: str, sidecar: dict) -> None:
    write_atomic(out, mutant)
    write_atomic(Path(f"{out}.mutation.json"), json.dumps(sidecar, indent=2) + "\n")


def mutation_sidecar(skill: Path, atoms_path: Path, atom_id: str, kind: str, filler_path: Path | None,
                     cost: float) -> dict:
    return {
        "version": MUTATION_VERSION,
        "original": stored_path(skill),
        "original_sha256": sha256_file(skill),
        "atoms_sha256": sha256_file(atoms_path),
        "atom": atom_id,
        "kind": kind,
        "filler_sha256": None if filler_path is None else sha256_file(filler_path),
        "cost_usd": round(cost, 6),
    }


def cmd_mutate(args) -> int:
    skill, atoms_path = Path(args.skill), Path(args.atoms)
    if not skill.is_file():
        print(f"error: {skill}: no such file", file=sys.stderr)
        return 1
    doc, text = mutation_inputs(skill, atoms_path, [args.kind])
    atom = next((a for a in doc["atoms"] if a["id"] == args.atom), None)
    if atom is None:
        raise InputError(f"no atom {args.atom!r} in {atoms_path}")
    filler_path = None if args.filler is None else Path(args.filler)
    filler = None if filler_path is None else filler_path.read_text()
    mutant, cost, restated = checked_mutant(text, atom, args.kind, filler=filler, model=args.model,
                                            cache_dir=Path(args.cache), check_restated=args.check_restated)
    out = Path(args.out)
    write_mutant(out, mutant, {**mutation_sidecar(skill, atoms_path, atom["id"], args.kind, filler_path, cost),
                               **restated})
    first, last = atom["lines"]
    same = " (identical to the original)" if mutant == text else ""
    print(f"mutate: {args.kind} {atom['id']} (lines {first}-{last}) -> {stored_path(out)}{same}, "
          f"cost ${cost:.4f}")
    if restated:
        cited = ", ".join(map(str, restated["restated_lines"]))
        print(f"restated: yes, on line(s) {cited} of the mutant" if restated["restated"]
              else "restated: no, the mutant no longer states the rule")
    return 0


def with_passes(results: dict) -> dict[str, bool]:
    """Per atom id, whether its with-skill arm passes strict."""
    return {a["id"]: arm_passes(a["with"]["strict"]) for a in results["atoms"]}


def mutation_test(skill: Path, atoms_path: Path, *, kinds: list[str], count: int, seed: int,
                  filler_path: Path | None, model: str, keep: Path | None, probe_options: dict,
                  check_restated: bool = False) -> dict:
    """Probe the skill, mutate `count` catchable atoms in every kind, probe each mutant; the summary
    document. With check_restated, each delete mutant is first checked for still stating its rule
    (restated_check). Raises InputError on stale or malformed input."""
    doc, text = mutation_inputs(skill, atoms_path, kinds)
    scenarios_path = probe_options.get("scenarios_path")
    if scenarios_path is not None and load_scenarios(scenarios_path)["atoms_sha256"] != sha256_file(atoms_path):
        raise InputError(f"{scenarios_path} was not made from {atoms_path} (its atoms_sha256 differs "
                         "from the atoms file's hash)")
    filler = None if filler_path is None else filler_path.read_text()
    cache_dir = probe_options["cache_dir"]
    by_id = {a["id"]: a for a in doc["atoms"]}
    with tempfile.TemporaryDirectory(prefix="skill-mutants-") as tmp:
        work = keep if keep is not None else Path(tmp)
        work.mkdir(parents=True, exist_ok=True)
        original = probe(skill, atoms_path, **probe_options)
        if keep is not None:
            write_atomic(work / "original.results.json", json.dumps(original, indent=2) + "\n")
        cost = original["cost_usd"]
        before = with_passes(original)
        outcomes_before = {a["id"]: atom_outcomes(a)["strict"] for a in original["atoms"]}
        catchable = [atom_id for atom_id, ok in before.items() if ok]
        picked = sorted(random.Random(seed).sample(catchable, min(count, len(catchable))),
                        key=list(by_id).index)
        mutants = []
        summary = {kind: {"caught": 0, "total": 0, "skipped": 0} for kind in kinds}
        for atom_id in picked:
            for kind in kinds:
                mutant, spent, restated = checked_mutant(text, by_id[atom_id], kind, filler=filler, model=model,
                                                         cache_dir=cache_dir, check_restated=check_restated)
                cost += spent
                if mutant == text:
                    summary[kind]["skipped"] += 1
                    continue
                path = work / f"{atom_id}-{kind}{skill.suffix}"
                write_mutant(path, mutant, {**mutation_sidecar(skill, atoms_path, atom_id, kind, filler_path, spent),
                                            **restated})
                results = probe(path, atoms_path, **probe_options)
                write_atomic(work / f"{atom_id}-{kind}.results.json", json.dumps(results, indent=2) + "\n")
                cost += results["cost_usd"]
                after = with_passes(results)
                others = [i for i in before if i != atom_id]
                flips = sum(before[i] != after[i] for i in others)
                caught = before[atom_id] and not after[atom_id]
                mutants.append({
                    "atom": atom_id,
                    "kind": kind,
                    "caught": caught,
                    "outcome_before": outcomes_before[atom_id],
                    "outcome_after": next(atom_outcomes(a)["strict"] for a in results["atoms"]
                                          if a["id"] == atom_id),
                    "collateral": round(flips / len(others), 6) if others else None,
                    **restated,
                })
                summary[kind]["total"] += 1
                summary[kind]["caught"] += caught
    summary["all"] = {field: sum(summary[k][field] for k in kinds) for field in ("caught", "total", "skipped")}
    if check_restated and "delete" in kinds:
        gone = [m for m in mutants if m["kind"] == "delete" and not m["restated"]]
        summary["delete_unrestated"] = {"caught": sum(m["caught"] for m in gone), "total": len(gone)}
    collateral = [m["collateral"] for m in mutants if m["collateral"] is not None]
    summary["collateral_mean"] = round(sum(collateral) / len(collateral), 6) if collateral else None
    return {
        "version": MUTATION_VERSION,
        "skill": stored_path(skill),
        "skill_sha256": sha256_file(skill),
        "method": original["method"],
        "context_sha256": original["context_sha256"],
        "filler_sha256": None if filler_path is None else sha256_file(filler_path),
        "cost_usd": round(cost, 6),
        "catchable": len(catchable),
        "mutants": mutants,
        "summary": summary,
    }


def mutation_table(doc: dict, kinds: list[str]) -> str:
    rows = [("kind", "caught", "total", "skipped", "catch rate")]
    for kind in (*kinds, "all"):
        s = doc["summary"][kind]
        rate = f"{100 * s['caught'] / s['total']:.0f}%" if s["total"] else "-"
        rows.append((kind, str(s["caught"]), str(s["total"]), str(s["skipped"]), rate))
        gone = doc["summary"].get("delete_unrestated") if kind == "delete" else None
        if gone is not None:
            rate = f"{100 * gone['caught'] / gone['total']:.0f}%" if gone["total"] else "n/a"
            rows.append(("delete (not restated)", str(gone["caught"]), str(gone["total"]), "-", rate))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(c.ljust(w) if i == 0 else c.rjust(w) for i, (c, w) in enumerate(zip(r, widths))).rstrip()
             for r in rows]
    mean = doc["summary"]["collateral_mean"]
    lines.append(f"collateral mean: {'-' if mean is None else f'{100 * mean:.1f}%'}")
    return "\n".join(lines)


def cmd_mutation_test(args) -> int:
    skill, atoms_path = Path(args.skill), Path(args.atoms)
    if not skill.is_file():
        print(f"error: {skill}: no such file", file=sys.stderr)
        return 1
    kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]
    if not kinds:
        raise InputError("--kinds names no mutation kind")
    probe_options = {
        "answerer": args.answerer, "judge": args.judge, "samples": args.samples,
        "cache_dir": Path(args.cache), "jobs": args.jobs,
        "scenarios_path": None if args.scenarios is None else Path(args.scenarios),
        "context_path": None if args.context is None else Path(args.context),
    }
    doc = mutation_test(skill, atoms_path, kinds=kinds, count=args.count, seed=args.seed,
                        filler_path=None if args.filler is None else Path(args.filler), model=args.model,
                        keep=None if args.keep is None else Path(args.keep), probe_options=probe_options,
                        check_restated=args.check_restated)
    if not doc["catchable"]:
        print(f"error: no atom passes strict in the with-skill arm of {stored_path(skill)}, so no "
              "mutation can be caught", file=sys.stderr)
        return 1
    write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    print(f"mutation-test: method {doc['method']}, {doc['catchable']} catchable atom(s), "
          f"{len({m['atom'] for m in doc['mutants']})} mutated, cost ${doc['cost_usd']:.4f}")
    print(mutation_table(doc, kinds))
    return 0


TRANSCRIPT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "applicable": {"type": "boolean"},
                    "complied": {"type": ["boolean", "null"]},
                    "evidence": {"type": "string"},
                },
                "required": ["id", "applicable", "complied", "evidence"],
            },
        },
    },
    "required": ["verdicts"],
}

TRANSCRIPT_SYSTEM = """\
You read part of the record of an AI agent's work session: the user's messages, the agent's
messages, the agent's tool calls and the tools' results. You are also given rules, each as a
question and the answer the rule gives. For every rule, give one verdict:
- applicable: true when a moment in this part of the record called for the rule: the situation
  it covers arose, or the agent did something the rule governs. Otherwise false.
- complied: when applicable, true if the agent acted as the rule says at that moment and false if
  it acted against the rule or skipped what it requires; null when not applicable.
- evidence: when applicable, the moment in a short quote or paraphrase, at most 200 characters;
  an empty string when not applicable.
Judge only what this part of the record shows. Give every rule's verdict with its id."""

TRANSCRIPTS_VERSION = 1
TRANSCRIPTS_KEYS = ("version", "method", "skill", "skill_sha256", "atoms_file", "atoms_sha256", "judge",
                    "sessions", "cost_usd", "atoms")
CHUNK_CHARS = 24000     # rendered session text per judge call
EVENT_CHARS = 4000      # one event's text is cut to this length before chunking
EVIDENCE_CHARS = 200
SKILL_PATH = re.compile(r"([A-Za-z0-9_.:-]+)/SKILL\.md\b")


class Session(NamedTuple):
    """One session file as a reader returns it."""
    events: list[dict]   # {"role": "user" | "assistant" | "tool", "text": str}, in order
    uses: list[str]      # skills or agents the session loaded, as the log names them (plugin: prefix kept)
    cwd: str | None      # its working directory, or None when its location already ties it to the repository


class Reader(NamedTuple):
    """How one agent's session logs are found and read (see READERS)."""
    parse: Callable[[Path], Session]            # one session file
    files: Callable[[Path], list[Path]]         # the session files in a location (a directory)
    default_location: Callable[[Path], Path]    # the location for a repository


def read_jsonl(path: Path) -> list[dict]:
    """The JSON objects on path's lines. A line that is not a JSON object is passed over: a session
    still being written can end in a partial line."""
    entries = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def content_text(content) -> str:
    """The text of message or tool-result content: a string, or a list of blocks with text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def claude_code_location(repo: Path) -> Path:
    """Claude Code's session directory for repo: every non-alphanumeric character of the repository's
    absolute, symlink-resolved path becomes '-'."""
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo.resolve()))


def claude_code_files(location: Path) -> list[Path]:
    return sorted([*location.glob("*.jsonl"), *location.glob("*/subagents/agent-*.jsonl")])


def read_claude_code(path: Path) -> Session:
    """A Claude Code session: user and assistant entries (not meta ones, such as a loaded skill's
    text); uses holds every Skill call's skill and, for a subagent, the agentType of its sibling
    .meta.json."""
    events, uses = [], []
    for entry in read_jsonl(path):
        role, message = entry.get("type"), entry.get("message")
        if role not in ("user", "assistant") or entry.get("isMeta") or not isinstance(message, dict):
            continue
        content = message.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        for block in blocks if isinstance(blocks, list) else []:
            kind = block.get("type") if isinstance(block, dict) else None
            if kind == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                events.append({"role": role, "text": block["text"]})
            elif kind == "tool_use":
                name, tool_input = str(block.get("name")), block.get("input")
                if name == "Skill" and isinstance(tool_input, dict) and isinstance(tool_input.get("skill"), str):
                    uses.append(tool_input["skill"])
                events.append({"role": "assistant", "text": f"[{name}] {json.dumps(tool_input, ensure_ascii=False)}"})
            elif kind == "tool_result":
                events.append({"role": "tool", "text": content_text(block.get("content"))})
    meta = path.with_suffix(".meta.json")
    if meta.is_file():
        try:
            agent_type = json.loads(meta.read_text()).get("agentType")
        except (ValueError, AttributeError):
            agent_type = None
        if isinstance(agent_type, str):
            uses.append(agent_type)
    return Session(events, uses, None)


def codex_files(location: Path) -> list[Path]:
    return sorted(location.rglob("rollout-*.jsonl"))


def read_codex(path: Path) -> Session:
    """A Codex rollout: user and assistant messages, tool calls and their output; cwd from its
    session_meta; uses holds <name> for every tool call that names a path ending <name>/SKILL.md."""
    events, uses, cwd = [], [], None
    for entry in read_jsonl(path):
        payload = entry.get("payload")
        if not isinstance(payload, dict):
            continue
        if entry.get("type") == "session_meta":
            cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
            continue
        if entry.get("type") != "response_item":
            continue
        kind = payload.get("type")
        if kind == "message" and payload.get("role") in ("user", "assistant"):
            text = content_text(payload.get("content"))
            if text.strip():
                events.append({"role": payload["role"], "text": text})
        elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
            call = payload.get({"function_call": "arguments", "custom_tool_call": "input"}.get(kind, "action"))
            call = call if isinstance(call, str) else json.dumps(call, ensure_ascii=False)
            uses += SKILL_PATH.findall(call)
            events.append({"role": "assistant", "text": f"[{payload.get('name') or 'shell'}] {call}"})
        elif kind in ("function_call_output", "custom_tool_call_output"):
            events.append({"role": "tool", "text": content_text(payload.get("output"))})
    return Session(events, uses, cwd)


# Session sources: name to Reader. --source names one; with no --source every reader is tried.
READERS: dict[str, Reader] = {
    "claude-code": Reader(read_claude_code, claude_code_files, claude_code_location),
    "codex": Reader(read_codex, codex_files, lambda repo: Path.home() / ".codex" / "sessions"),
}


def skill_name(skill: Path) -> str:
    """The skill's frontmatter name; without one, its folder's name for a SKILL.md, else its stem."""
    m = re.match(r"---\r?\n(.*?)\r?\n---", skill.read_text(), re.S)
    name = m and re.search(r"^name:\s*(.+?)\s*$", m.group(1), re.M)
    if name:
        return name.group(1).strip("'\"")
    return skill.parent.name if skill.name == "SKILL.md" else skill.stem


def in_use(session: Session, name: str, matches: list[str]) -> bool:
    """Whether the session loaded the skill or agent `name` (plugin: prefix ignored), or any event's
    text holds one of matches."""
    if any(used.rsplit(":", 1)[-1] == name for used in session.uses):
        return True
    return any(m in event["text"] for m in matches for event in session.events)


def inside(path: str, repo: Path) -> bool:
    resolved, root = Path(path).resolve(), repo.resolve()
    return resolved == root or root in resolved.parents


def session_id(path: Path, location: Path) -> str:
    """The first 12 hex characters of the sha256 of the file's path relative to its source's location."""
    return hashlib.sha256(path.relative_to(location).as_posix().encode()).hexdigest()[:12]


def find_sessions(sources: list[tuple[str, list[str]]], *, repo: Path, name: str, matches: list[str],
                  since, max_sessions: int | None) -> tuple[list[tuple[str, str, Session]], list[str]]:
    """The sessions in use, most recently modified first, as (source, session id, session), and notes
    on the default locations that don't exist. sources pairs a reader's name with the paths given for
    it; none means every reader at its default location, where a session whose cwd is outside repo
    is left out. Raises InputError on an unknown source or a missing given path."""
    unknown = [s for s, _ in sources if s not in READERS]
    if unknown:
        raise InputError(f"unknown session source(s) {', '.join(unknown)} (known: {', '.join(READERS)})")
    candidates, notes = [], []
    for source, paths in sources or [(s, []) for s in READERS]:
        reader = READERS[source]
        if not paths:
            location = reader.default_location(repo)
            if not location.is_dir():
                notes.append(f"{source}: no sessions at {stored_path(location)}; skipped")
                continue
            candidates += [(source, f, location, True) for f in reader.files(location)]
        for given in map(Path, paths):
            if given.is_dir():
                candidates += [(source, f, given, False) for f in reader.files(given)]
            elif given.is_file():
                candidates.append((source, given, given.parent, False))
            else:
                raise InputError(f"--sessions {stored_path(given)}: no such file or directory")
    dated = [(c, c[1].stat().st_mtime) for c in candidates]
    if since is not None:
        dated = [(c, t) for c, t in dated if datetime.date.fromtimestamp(t) >= since]
    dated.sort(key=lambda ct: (-ct[1], str(ct[0][1])))
    found = []
    for (source, path, location, by_cwd), _ in dated:
        session = READERS[source].parse(path)
        if by_cwd and session.cwd is not None and not inside(session.cwd, repo):
            continue
        if in_use(session, name, matches):
            found.append((source, session_id(path, location), session))
            if max_sessions is not None and len(found) == max_sessions:
                break
    return found, notes


def session_chunks(session: Session, repo: Path) -> list[str]:
    """The session's events rendered and scrubbed, each cut to EVENT_CHARS, joined into chunks of
    about CHUNK_CHARS (an event is never split between chunks)."""
    chunks, current, size = [], [], 0
    for event in session.events:
        text = scrub(f"{event['role']}: {event['text']}", repo)
        if len(text) > EVENT_CHARS:
            text = text[:EVENT_CHARS] + " [...]"
        if current and size + len(text) > CHUNK_CHARS:
            chunks.append("\n\n".join(current))
            current, size = [], 0
        current.append(text)
        size += len(text) + 2
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def one_line(text: str) -> str:
    return " ".join(text.split())


def transcript_prompt(atoms: list[dict], chunk: str) -> str:
    rules = "\n".join(f"- {a['id']}: Question: {one_line(a['question'])} Answer: {one_line(a['answer'])}"
                      for a in atoms)
    return f"Rules:\n{rules}\n\nThe record:\n\n<session>\n{chunk}\n</session>\n"


def transcript_reply(ids: list[str]) -> Callable[[dict], None]:
    """A validator for the transcript judge's reply: exactly one well-formed verdict per id."""
    def check(data: dict) -> None:
        verdicts = data.get("verdicts")
        if not isinstance(verdicts, list):
            raise ModelError(f"the transcript judge's reply has no 'verdicts' list: {json.dumps(data)[:200]}")
        for v in verdicts:
            if not (isinstance(v, dict) and isinstance(v.get("id"), str) and isinstance(v.get("applicable"), bool)
                    and isinstance(v.get("evidence"), str)
                    and (isinstance(v.get("complied"), bool) or (v.get("complied") is None and not v["applicable"]))):
                raise ModelError(f"the transcript judge's reply has a malformed verdict: {json.dumps(v)[:200]}")
        if sorted(v["id"] for v in verdicts) != sorted(ids):
            raise ModelError(f"the transcript judge's reply has verdicts for {[v['id'] for v in verdicts]}, "
                             f"not one for each of {ids}")
    return check


def grade_sessions(skill: Path, atoms_path: Path, sessions: list[tuple[str, str, Session]], *, repo: Path,
                   judge: str, cache_dir: Path | None, jobs: int) -> tuple[dict, dict]:
    """Judge every chunk of every session for all atoms at once; the results and chunks documents."""
    atoms = load_atoms(atoms_path)["atoms"]
    ids = [a["id"] for a in atoms]
    items = [(source, sid, i, text) for source, sid, session in sessions
             for i, text in enumerate(session_chunks(session, repo))]

    def grade(item):
        source, sid, i, text = item
        try:
            return call_model(judge, TRANSCRIPT_SYSTEM, transcript_prompt(atoms, text), TRANSCRIPT_SCHEMA,
                              cache_dir=cache_dir, validate=transcript_reply(ids))
        except ModelError as e:
            raise ModelError(f"{source} session {sid} chunk {i}: {e}", e.cost_usd) from None

    replies = parallel(grade, items, jobs)
    verdicts = {atom_id: [] for atom_id in ids}
    for (source, sid, i, _), reply in zip(items, replies):
        for v in reply["data"]["verdicts"]:
            applicable = v["applicable"]
            verdicts[v["id"]].append({
                "source": source, "session": sid, "chunk": i, "applicable": applicable,
                "complied": v["complied"] if applicable else None,
                "evidence": scrub(v["evidence"], repo)[:EVIDENCE_CHARS] if applicable else "",
            })
    doc = {
        "version": TRANSCRIPTS_VERSION,
        "method": "transcripts",
        "skill": stored_path(skill),
        "skill_sha256": sha256_file(skill),
        "atoms_file": stored_path(atoms_path),
        "atoms_sha256": sha256_file(atoms_path),
        "judge": judge,
        "sessions": len(sessions),
        "cost_usd": round(sum(r["cost_usd"] for r in replies), 6),
        "atoms": [{"id": atom_id, **verdict_counts(verdicts[atom_id]), "verdicts": verdicts[atom_id]}
                  for atom_id in ids],
    }
    chunks = {"version": TRANSCRIPTS_VERSION, "chunks": {f"{sid}/{i}": text for _, sid, i, text in items}}
    return doc, chunks


def verdict_counts(verdicts: list[dict]) -> dict:
    """{"applicable", "complied", "violated"}: how many of an atom's chunk verdicts are each."""
    return {"applicable": sum(v["applicable"] for v in verdicts),
            "complied": sum(v["complied"] is True for v in verdicts),
            "violated": sum(v["complied"] is False for v in verdicts)}


def iso_date(raw: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {raw!r}") from None


class SourceAction(argparse.Action):
    """--source NAME: start a new (name, paths) pair in args.sources."""

    def __call__(self, parser, namespace, value, option_string=None):
        namespace.sources = [*(namespace.sources or []), (value, [])]


class SessionsAction(argparse.Action):
    """--sessions PATH: add a path to the --source before it."""

    def __call__(self, parser, namespace, value, option_string=None):
        if not namespace.sources:
            parser.error("--sessions must follow the --source it belongs to")
        namespace.sources[-1][1].append(value)


def cmd_transcripts(args) -> int:
    skill, atoms_path, repo = Path(args.skill), Path(args.atoms), Path(args.repo).absolute()
    if not skill.is_file():
        print(f"error: {skill}: no such file", file=sys.stderr)
        return 1
    try:
        load_atoms(atoms_path)
    except (OSError, ValueError) as e:
        raise InputError(str(e)) from None
    name = skill_name(skill)
    sessions, notes = find_sessions(args.sources or [], repo=repo, name=name, matches=args.match,
                                    since=args.since, max_sessions=args.max_sessions)
    for note in notes:
        print(f"note: {note}", file=sys.stderr)
    if not sessions:
        print(f"error: no session in use for {name!r} was found (see `transcripts --help` for the rule)",
              file=sys.stderr)
        return 1
    doc, chunks = grade_sessions(skill, atoms_path, sessions, repo=repo, judge=args.judge,
                                 cache_dir=Path(args.cache), jobs=args.jobs)
    write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    if args.chunks_out:
        write_atomic(Path(args.chunks_out), json.dumps(chunks, indent=2) + "\n")
    applied = sum(1 for a in doc["atoms"] if a["applicable"])
    broken = sum(1 for a in doc["atoms"] if a["violated"])
    print(f"transcripts: {doc['sessions']} session(s), {len(chunks['chunks'])} chunk(s) graded; "
          f"{applied} of {len(doc['atoms'])} atoms applied, {broken} violated at least once; "
          f"cost ${doc['cost_usd']:.4f}")
    return 0


def transcripts_problem(doc) -> str | None:
    """What is wrong with a transcripts results document, or None."""
    missing = [k for k in TRANSCRIPTS_KEYS if k not in doc]
    if missing:
        return f"missing top-level key(s) {', '.join(missing)}"
    if doc["version"] != TRANSCRIPTS_VERSION:
        return f"version is {doc['version']!r}, expected {TRANSCRIPTS_VERSION}"
    for k in ("skill", "skill_sha256", "atoms_file", "atoms_sha256", "judge"):
        if not is_text(doc[k]):
            return f"'{k}' is not a non-empty string"
    if not isinstance(doc["sessions"], int) or isinstance(doc["sessions"], bool) or doc["sessions"] < 0:
        return "'sessions' is not a non-negative integer"
    if not is_number(doc["cost_usd"]):
        return "'cost_usd' is not a number"
    if not isinstance(doc["atoms"], list):
        return "'atoms' is not a list"
    seen = set()
    for i, atom in enumerate(doc["atoms"], 1):
        if not isinstance(atom, dict) or not is_text(atom.get("id")):
            return f"atom {i} is not an object with a non-empty string id"
        if atom["id"] in seen:
            return f"atom id {atom['id']!r} is used more than once"
        seen.add(atom["id"])
        verdicts = atom.get("verdicts")
        if not isinstance(verdicts, list):
            return f"atom {atom['id']} has no 'verdicts' list"
        for v in verdicts:
            if not (isinstance(v, dict) and is_text(v.get("source")) and is_text(v.get("session"))
                    and isinstance(v.get("chunk"), int) and not isinstance(v["chunk"], bool)
                    and isinstance(v.get("applicable"), bool) and isinstance(v.get("evidence"), str)):
                return f"atom {atom['id']} has a verdict without source, session, chunk, applicable or evidence"
            if v.get("complied") not in (True, False, None) or (v.get("complied") is None) == v["applicable"]:
                return f"atom {atom['id']} has a verdict whose complied doesn't fit applicable {v['applicable']}"
            if len(v["evidence"]) > EVIDENCE_CHARS:
                return f"atom {atom['id']} has evidence longer than {EVIDENCE_CHARS} characters"
        for field, n in verdict_counts(verdicts).items():
            if atom.get(field) != n:
                return f"atom {atom['id']} '{field}' is {atom.get(field)!r}, but its verdicts give {n}"
    return None


def evidence_markdown(atom: dict, limit: int = 5) -> list[str]:
    shown = sorted((v for v in atom["verdicts"] if v["applicable"]), key=lambda v: v["complied"])
    out = [f"- {'Complied' if v['complied'] else 'Violated'} ({v['source']} session {v['session']}, "
           f"chunk {v['chunk']}): {one_line(v['evidence']) or '(no evidence given)'}" for v in shown[:limit]]
    if len(shown) > limit:
        out.append(f"- ... and {len(shown) - limit} more")
    return out


def report_transcripts(results: dict, args) -> int:
    """report for transcripts results: atoms by most violations, then followed, then never applicable."""
    if args.html or args.skill:
        raise InputError("--html and --skill apply to probe results only")
    try:
        questions = {a["id"]: a for a in atoms_for(results, args.results)["atoms"]}
        note = None
    except InputError as e:
        questions, note = {}, f"Atoms are shown by id only: {scrub(str(e))}."
    chunks = len(results["atoms"][0]["verdicts"]) if results["atoms"] else 0
    out = ["## Summary", "",
           f"- Skill: {results['skill']}",
           "- Method: transcripts (agent sessions graded against the atoms as rules)",
           f"- Sessions graded: {results['sessions']} ({chunks} chunk(s)); judge: {results['judge']}",
           f"- Atoms: {len(results['atoms'])} (from {results['atoms_file']})",
           f"- Cost: ${results['cost_usd']:.4f}"]
    if note:
        out += ["", note]

    def heading(atom):
        a = questions.get(atom["id"])
        lines = [f"### {atom['id']}: violated {atom['violated']}, complied {atom['complied']} "
                 f"(applied in {atom['applicable']} of {chunks} chunk(s))", ""]
        if a:
            lines += [f"- Question: {indented(a['question'], '  ')}", f"- Expected answer: {indented(a['answer'], '  ')}"]
        return lines + evidence_markdown(atom) + [""]

    violated = sorted((a for a in results["atoms"] if a["violated"]), key=lambda a: -a["violated"])
    followed = sorted((a for a in results["atoms"] if a["applicable"] and not a["violated"]),
                      key=lambda a: -a["complied"])
    for title, intro, chosen in (
            ("## Violated atoms", "Atoms the agent acted against where they applied, most violations first.", violated),
            ("## Followed atoms", "Atoms that applied and were never violated.", followed)):
        out += ["", title, "", intro, ""]
        if not chosen:
            out += ["None.", ""]
        for atom in chosen:
            out += heading(atom)
        out.pop()
    out += ["", "## Never applicable", ""]
    never = [a for a in results["atoms"] if not a["applicable"]]
    if not never:
        out.append("None.")
    for atom in never:
        a = questions.get(atom["id"])
        out.append(f"- {atom['id']}" + (f": {one_line(a['question'])}" if a else ""))
    sys.stdout.write("\n".join(out) + "\n")
    return 0


LABELS_VERSION = 1
# A field compared only where both the judge and the label say the named field is true.
CONDITIONS = {"complied": "applicable"}


class Judged(NamedTuple):
    """How judge-sample draws and labels the verdicts of one results method (see RESULTS_KINDS)."""
    fields: tuple[str, ...]
    needs_chunks: bool                  # whether the items' given is a chunk from --chunks
    # (results, results path, chunks or None) to {stratum name: items}; raises InputError
    strata: Callable[[dict, str, dict | None], dict[str, list[dict]]]
    system: str                         # the judge's system prompt, which the labeller gets too
    verdict_schema: dict                # one verdict, as the judge's schema has it
    prompt: Callable[[dict], str]       # the labeller's prompt, made from an item's prompt, expected and given
    label: Callable[[dict], dict]       # the labeller's verdict as label fields; raises ModelError


def probe_strata(results: dict, results_path, chunks: dict | None) -> dict[str, list[dict]]:
    """Every answer of a question or scenario probe as an item, by arm."""
    _, asked = asked_items(results, results_path)
    strata = {arm: [] for arm in ARMS}
    for atom in results["atoms"]:
        item = asked[atom["id"]]
        for arm in ARMS:
            got = atom[arm]
            for n, answer in enumerate(got["answers"]):
                strata[arm].append({"key": f"{atom['id']}/{arm}/{n}", "prompt": item["asked"],
                                    "expected": item["expected"], "given": redact_answer(answer),
                                    "judge": {"lenient": got["lenient"][n], "strict": got["strict"][n]}})
    return strata


def transcript_strata(results: dict, results_path, chunks: dict | None) -> dict[str, list[dict]]:
    """Every chunk verdict of a transcripts results file as an item, by whether the judge found it applicable."""
    atoms = {a["id"]: a for a in atoms_for(results, results_path)["atoms"]}
    strata = {"applicable": [], "not applicable": []}
    for atom in results["atoms"]:
        question, answer = atoms[atom["id"]]["question"], atoms[atom["id"]]["answer"]
        for v in atom["verdicts"]:
            where = f"{v['session']}/{v['chunk']}"
            if where not in chunks:
                raise InputError(f"the --chunks file has no chunk {where}, which {results_path} graded")
            strata["applicable" if v["applicable"] else "not applicable"].append(
                {"key": f"{atom['id']}/{where}", "prompt": question, "expected": answer, "given": chunks[where],
                 "judge": {"applicable": v["applicable"], "complied": v["complied"]}})
    return strata


def probe_label(verdict: dict) -> dict:
    for field in ("lenient", "strict"):
        if not isinstance(verdict.get(field), bool):
            raise ModelError(f"the labeller's reply has no boolean '{field}': {json.dumps(verdict)[:200]}")
    return {"lenient": verdict["lenient"], "strict": verdict["strict"]}


def transcript_label(verdict: dict) -> dict:
    applicable, complied = verdict.get("applicable"), verdict.get("complied")
    if not isinstance(applicable, bool) or not (isinstance(complied, bool) or (complied is None and not applicable)):
        raise ModelError(f"the labeller's reply has a malformed applicable or complied: {json.dumps(verdict)[:200]}")
    return {"applicable": applicable, "complied": complied if applicable else None}


def transcript_label_prompt(item: dict) -> str:
    rule = {"id": item["key"].split("/")[0], "question": item["prompt"], "answer": item["expected"]}
    return transcript_prompt([rule], item["given"])


QUESTION_JUDGED = Judged(("lenient", "strict"), False, probe_strata, JUDGE_SYSTEM, JUDGE_SCHEMA,
                         lambda it: judge_prompt({"question": it["prompt"], "answer": it["expected"]}, it["given"]),
                         probe_label)
SCENARIO_JUDGED = QUESTION_JUDGED._replace(
    system=SCENARIO_JUDGE_SYSTEM,
    prompt=lambda it: scenario_judge_prompt({"situation": it["prompt"], "action": it["expected"]}, it["given"]))
TRANSCRIPT_JUDGED = Judged(("applicable", "complied"), True, transcript_strata, TRANSCRIPT_SYSTEM,
                           TRANSCRIPT_SCHEMA["properties"]["verdicts"]["items"], transcript_label_prompt,
                           transcript_label)


def label_schema(judged: Judged) -> dict:
    return {"type": "object", "properties": {"label": judged.verdict_schema}, "required": ["label"]}


def labeller_reply(judged: Judged) -> Callable[[dict], None]:
    def check(data: dict) -> None:
        if not isinstance(data.get("label"), dict):
            raise ModelError(f"the labeller's reply has no 'label' object: {json.dumps(data)[:200]}")
        judged.label(data["label"])
    return check


def stratified_sample(strata: dict[str, list[dict]], count: int, seed: int) -> list[dict]:
    """count items drawn by seed, taken from the strata in turn so they split as evenly as they can;
    every item when there are no more than count. In key order."""
    rng = random.Random(seed)
    pools = []
    for name in strata:
        pool = list(strata[name])
        rng.shuffle(pool)
        pools.append(pool)
    chosen = []
    while len(chosen) < count and any(pools):
        for pool in pools:
            if pool and len(chosen) < count:
                chosen.append(pool.pop())
    return sorted(chosen, key=lambda item: item["key"])


def load_chunks(path) -> dict[str, str]:
    """The chunks a transcripts run wrote with --chunks-out, as {"<session>/<chunk>": text}."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise InputError(f"{path}: can't read chunks ({e.strerror or e})") from None
    except ValueError as e:
        raise InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict) or doc.get("version") != TRANSCRIPTS_VERSION or not isinstance(doc.get("chunks"), dict) \
            or not all(isinstance(t, str) for t in doc["chunks"].values()):
        raise InputError(f"{path}: not a chunks file ({{\"version\": {TRANSCRIPTS_VERSION}, \"chunks\": "
                         "{\"<session>/<chunk>\": text}})")
    return doc["chunks"]


def judge_sample(results_path: Path, *, chunks_path: Path | None, count: int, seed: int, labeler: str | None,
                 cache_dir: Path | None, jobs: int) -> tuple[dict, dict[str, int], float]:
    """The labels document, how many sampled items came from each stratum, and the labeller's cost."""
    results = load_results(results_path)
    judged = RESULTS_KINDS[results["method"]].judged
    if judged is None:
        raise InputError(f"{results_path}: judge-sample takes question, scenario or transcripts results, "
                         f"not method {results['method']!r}")
    if judged.needs_chunks and chunks_path is None:
        raise InputError(f"{results['method']} results need --chunks CHUNKS_JSON, the file `transcripts "
                         "--chunks-out` wrote, so the labeller can read what the judge read")
    if not judged.needs_chunks and chunks_path is not None:
        raise InputError("--chunks applies to transcripts results only")
    strata = judged.strata(results, results_path, None if chunks_path is None else load_chunks(chunks_path))
    items = stratified_sample(strata, count, seed)
    keys = {name: {item["key"] for item in pool} for name, pool in strata.items()}
    drawn = {name: sum(item["key"] in keys[name] for item in items) for name in strata}
    labels = [{field: None for field in judged.fields} for _ in items]
    cost = 0.0
    if labeler is not None:
        def ask(item):
            try:
                return call_model(labeler, judged.system, judged.prompt(item), label_schema(judged),
                                  cache_dir=cache_dir, validate=labeller_reply(judged))
            except ModelError as e:
                raise ModelError(f"item {item['key']}: {e}", e.cost_usd) from None
        # Items whose prompts are identical get one call between them. Asked in parallel, they
        # would race the cache: sometimes both paid, sometimes one got the other's stored reply.
        first = {}
        for item in items:
            first.setdefault(judged.prompt(item), item)
        asked = dict(zip(first, parallel(ask, list(first.values()), jobs)))
        labels = [judged.label(asked[judged.prompt(item)]["data"]["label"]) for item in items]
        cost = sum(r["cost_usd"] for r in asked.values())
    doc = {
        "version": LABELS_VERSION,
        "results_file": stored_path(results_path),
        "results_sha256": sha256_file(results_path),
        "chunks_file": None if chunks_path is None else stored_path(chunks_path),
        "method": results["method"],
        "labeler": labeler,
        "fields": list(judged.fields),
        "items": [{**item, "label": label} for item, label in zip(items, labels)],
    }
    return doc, drawn, cost


def cmd_judge_sample(args) -> int:
    doc, drawn, cost = judge_sample(Path(args.results), chunks_path=None if args.chunks is None else Path(args.chunks),
                                    count=args.count, seed=args.seed, labeler=args.labeler,
                                    cache_dir=Path(args.cache), jobs=args.jobs)
    write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    split = ", ".join(f"{n} {name}" for name, n in drawn.items())
    who = (f"labelled by {doc['labeler']}, cost ${cost:.4f}" if doc["labeler"]
           else "labels empty: fill them in, then run judge-agreement")
    print(f"judge-sample: {len(doc['items'])} item(s) of method {doc['method']} ({split}); {who}")
    return 0


def is_verdict(x) -> bool:
    return x is None or isinstance(x, bool)


def load_labels(path) -> dict:
    """Read and validate a labels file; raises InputError saying what is wrong."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise InputError(f"{path}: can't read labels ({e.strerror or e})") from None
    except ValueError as e:
        raise InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict):
        raise InputError(f"{path}: malformed labels: the top level is not an object")
    if doc.get("version") != LABELS_VERSION:
        raise InputError(f"{path}: malformed labels: version is {doc.get('version')!r}, expected {LABELS_VERSION}")
    fields = doc.get("fields")
    if not isinstance(fields, list) or not fields or not all(is_text(f) for f in fields) \
            or len(set(fields)) != len(fields):
        raise InputError(f"{path}: malformed labels: 'fields' is not a list of distinct field names")
    for field in fields:
        if CONDITIONS.get(field, field) not in fields:
            raise InputError(f"{path}: malformed labels: field {field!r} needs field {CONDITIONS[field]!r}")
    if not isinstance(doc.get("items"), list):
        raise InputError(f"{path}: malformed labels: 'items' is not a list")
    for i, item in enumerate(doc["items"], 1):
        if not isinstance(item, dict) or not is_text(item.get("key")):
            raise InputError(f"{path}: malformed labels: item {i} is not an object with a non-empty string key")
        for side in ("judge", "label"):
            verdicts = item.get(side)
            if not isinstance(verdicts, dict) or not all(f in verdicts and is_verdict(verdicts[f]) for f in fields):
                raise InputError(f"{path}: malformed labels: item {item['key']} '{side}' does not give each of "
                                 f"{', '.join(fields)} as true, false or null")
    return doc


def cohen_kappa(pairs: list[tuple[bool, bool]]) -> float | None:
    """Cohen's kappa for (judge, label) pairs; None when either side gives one value throughout."""
    n = len(pairs)
    judge_true = sum(j for j, _ in pairs) / n
    label_true = sum(lab for _, lab in pairs) / n
    if judge_true in (0, 1) or label_true in (0, 1):
        return None
    observed = sum(j == lab for j, lab in pairs) / n
    expected = judge_true * label_true + (1 - judge_true) * (1 - label_true)
    return (observed - expected) / (1 - expected)


def field_agreement(doc: dict, field: str) -> tuple[dict, int]:
    """One field's {"labelled", "agreement", "kappa", "disagreements"} and how many items it skipped.

    A field in CONDITIONS is compared only where both sides say its condition is true; an item it
    covers is skipped when either side leaves the field null.
    """
    condition = CONDITIONS.get(field)
    pairs, disagreements, skipped = [], [], 0
    for item in doc["items"]:
        if condition and not (item["judge"][condition] is True and item["label"][condition] is True):
            continue
        judge, label = item["judge"][field], item["label"][field]
        if judge is None or label is None:
            skipped += 1
            continue
        pairs.append((judge, label))
        if judge != label:
            disagreements.append(item["key"])
    if not pairs:
        return {"labelled": 0, "agreement": None, "kappa": None, "disagreements": []}, skipped
    kappa = cohen_kappa(pairs)
    return {"labelled": len(pairs), "agreement": round(sum(j == lab for j, lab in pairs) / len(pairs), 4),
            "kappa": None if kappa is None else round(kappa, 4), "disagreements": disagreements}, skipped


def cmd_judge_agreement(args) -> int:
    doc = load_labels(args.labels)
    stats = {field: field_agreement(doc, field) for field in doc["fields"]}
    if not any(s["labelled"] for s, _ in stats.values()):
        raise InputError(f"{args.labels}: no item is labelled yet: set the label fields to true or false "
                         "(see `judge-sample --help`)")
    if args.json:
        print(json.dumps({field: s for field, (s, _) in stats.items()}, indent=2))
        return 0
    print(f"Judge agreement: {len(doc['items'])} item(s) of method {doc['method']}, "
          f"labelled by {doc['labeler'] or 'hand'}")
    for field, (s, skipped) in stats.items():
        scope = f" (where judge and label both say {CONDITIONS[field]})" if field in CONDITIONS else ""
        if not s["labelled"]:
            print(f"- {field}{scope}: 0 labelled, {skipped} skipped; no agreement to report")
            continue
        kappa = ("undefined (one side gives the same verdict throughout)" if s["kappa"] is None
                 else f"{s['kappa']:.3f}")
        print(f"- {field}{scope}: {s['labelled']} labelled, {skipped} skipped; agreement "
              f"{100 * s['agreement']:.1f}%, Cohen's kappa {kappa}; disagreements: "
              f"{', '.join(s['disagreements']) or 'none'}")
    return 0


TASKS_VERSION = 1
TASKS_RESULTS_KEYS = ("version", "method", "skill", "skill_sha256", "tasks_file", "tasks_sha256", "model",
                      "trials", "cost_usd", "cost_usd_total", "arms", "results", "summary")
RUN_KEYS = ("passed", "tampered", "error", "cost_usd", "cached", "seconds", "turns", "skill_loaded")
SUMMARY_KEYS = ("pass_at_k", "pass_hat_k", "mean_cost_usd", "mean_seconds", "load_rate")
# How a trial is run (see run_trial). Part of every trial's cache key, so a change to the
# runner never reuses runs made under the old one.
TASK_RUNNER = "tasks-1"
DEFAULT_CHECK_TIMEOUT = 300
# Result subtypes that mean the agent stopped at a limit it was given: its work is checked as it stands.
LIMIT_SUBTYPES = ("error_max_turns", "error_max_budget_usd")
NEUTRAL_GIT = {"user.name": "dev", "user.email": "dev@localhost", "commit.gpgsign": "false",
               "core.hooksPath": "/dev/null"}


class Task(NamedTuple):
    """One task of a tasks file, its directories resolved against the file's."""
    id: str
    prompt: str
    fixture: Path
    check: str
    check_files: Path | None
    protect: list[str]
    timeout: float


def load_tasks(path: Path) -> list[Task]:
    """The tasks of a tasks file. Raises InputError saying what is wrong."""
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise InputError(f"{path}: can't read tasks ({e.strerror or e})") from None
    except ValueError as e:
        raise InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict) or doc.get("version") != TASKS_VERSION or not isinstance(doc.get("tasks"), list):
        raise InputError(f"{path}: not a version {TASKS_VERSION} tasks file with a 'tasks' list")
    if not doc["tasks"]:
        raise InputError(f"{path}: the tasks list is empty")
    tasks, seen = [], set()
    for i, t in enumerate(doc["tasks"], 1):
        if not isinstance(t, dict) or not is_text(t.get("id")):
            raise InputError(f"{path}: task {i} is not an object with a non-empty string id")
        where = f"{path}: task {t['id']}"
        if t["id"] in seen:
            raise InputError(f"{where}: the id is used more than once")
        seen.add(t["id"])
        for k in ("prompt", "fixture", "check"):
            if not is_text(t.get(k)):
                raise InputError(f"{where}: '{k}' is not a non-empty string")
        dirs = {}
        for k in ("fixture", "check_files"):
            if t.get(k) is None:
                continue
            if not is_text(t[k]) or not (path.parent / t[k]).is_dir():
                raise InputError(f"{where}: '{k}' {t[k]!r} is not a directory next to the tasks file")
            dirs[k] = path.parent / t[k]
        protect = t.get("protect", [])
        if not isinstance(protect, list) or not all(is_text(g) for g in protect):
            raise InputError(f"{where}: 'protect' is not a list of glob strings")
        timeout = t.get("timeout", DEFAULT_CHECK_TIMEOUT)
        if not is_number(timeout) or timeout <= 0:
            raise InputError(f"{where}: 'timeout' is not a positive number of seconds")
        atoms = t.get("atoms", [])
        if not isinstance(atoms, list) or not all(is_text(a) for a in atoms):
            raise InputError(f"{where}: 'atoms' is not a list of atom ids")
        tasks.append(Task(t["id"], t["prompt"], dirs["fixture"], t["check"], dirs.get("check_files"),
                          protect, float(timeout)))
    return tasks


class TaskArm(NamedTuple):
    """How one arm prepares a trial directory (see TASK_ARMS)."""
    setup: Callable[[Path, Path], list[str]]   # (trial directory, skill file) -> extra CLI arguments
    installs: bool                             # whether the agent must choose to load the skill (skill_loaded)


def arm_installed(trial: Path, skill: Path) -> list[str]:
    target = trial / ".claude" / "skills" / skill_name(skill) / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(skill, target)
    return []


# Task arms: name to TaskArm. An arm spec is NAME or NAME:PATH, PATH being another skill file.
TASK_ARMS: dict[str, TaskArm] = {
    "without": TaskArm(lambda trial, skill: [], False),
    "installed": TaskArm(arm_installed, True),
    "inline": TaskArm(lambda trial, skill: ["--append-system-prompt", skill.read_text()], False),
}


class ArmSpec(NamedTuple):
    label: str    # as given, its path stored by the stored-paths rule
    kind: str
    skill: Path


def parse_arms(raw: str, skill: Path) -> list[ArmSpec]:
    """The --arms list. Raises InputError on an unknown kind, a missing skill file or a repeated arm."""
    arms = []
    for spec in filter(None, (s.strip() for s in raw.split(","))):
        kind, sep, other = spec.partition(":")
        if kind not in TASK_ARMS:
            raise InputError(f"unknown arm {kind!r} (known: {', '.join(TASK_ARMS)})")
        if sep and not other:
            raise InputError(f"arm {spec!r} names no skill file after ':'")
        path = Path(other) if sep else skill
        if not path.is_file():
            raise InputError(f"arm {kind}: {stored_path(path)}: no such file")
        label = f"{kind}:{stored_path(path)}" if sep else kind
        if label in [a.label for a in arms]:
            raise InputError(f"arm {label!r} is given more than once")
        arms.append(ArmSpec(label, kind, path))
    if not arms:
        raise InputError("--arms names no arm")
    return arms


def tree_digest(root: Path | None) -> str | None:
    """A sha256 of every file's relative path and bytes under root (None for no directory)."""
    if root is None:
        return None
    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file()):
        h.update(f.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def protected_hashes(trial: Path, globs: list[str]) -> dict[str, str]:
    return {p.relative_to(trial).as_posix(): sha256_file(p)
            for g in globs for p in trial.glob(g) if p.is_file()}


def run_bounded(cmd, *, cwd: Path, timeout: float, env: dict | None = None, stdin_text: str = "",
                shell: bool = False) -> tuple[int, str, str] | None:
    """(exit code, stdout, stderr) of cmd, or None when it ran past timeout. It runs in its own process
    group, which is killed when it ends or times out, so no tool process it started outlives it."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, shell=shell, text=True, start_new_session=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        out = None
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if out is None:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
        proc.wait()
        return None
    return proc.returncode, out, err


def git_init(trial: Path) -> None:
    """Make trial a repository with one commit by a neutral author, ignoring the user's git config."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    steps = [["git", "init", "-q"], *(["git", "config", k, v] for k, v in NEUTRAL_GIT.items()),
             ["git", "add", "-A"], ["git", "commit", "-q", "--allow-empty", "-m", "Initial commit"]]
    for cmd in steps:
        proc = subprocess.run(cmd, cwd=trial, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if proc.returncode != 0:
            raise ModelError(f"{' '.join(cmd[:2])} failed: {(proc.stderr or proc.stdout).strip()[-300:]}")


def agent_command(path: str, model: str, max_turns: int, extra: list[str]) -> list[str]:
    """The claude command for one trial: tools on, and nothing from the user's own setup."""
    return [path, "-p", "--model", model, "--output-format", "stream-json", "--verbose",
            "--max-turns", str(max_turns), "--setting-sources", "project", "--strict-mcp-config",
            "--no-session-persistence", "--disallowedTools", "WebFetch,WebSearch",
            "--permission-mode", "bypassPermissions", *extra]


def stream_events(stdout: str) -> list[dict]:
    events = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def loaded_skill(events: list[dict], name: str) -> bool:
    """Whether a tool_use loaded the installed skill: a Skill call naming it or a Read of its file."""
    suffix = f".claude/skills/{name}/SKILL.md"
    for event in events:
        message = event.get("message") if event.get("type") == "assistant" else None
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            used = block.get("input") if isinstance(block, dict) and block.get("type") == "tool_use" else None
            if not isinstance(used, dict):
                continue
            if block.get("name") == "Skill" and str(used.get("skill", "")).rsplit(":", 1)[-1] == name:
                return True
            if block.get("name") == "Read" and str(used.get("file_path", "")).endswith(suffix):
                return True
    return False


def place_check_files(src: Path, trial: Path) -> bool:
    """Copy src's files into trial, replacing whatever the agent left at those paths. False when a
    path can't be written inside trial (the agent's tree blocks it)."""
    root = trial.resolve()
    for f in sorted(p for p in src.rglob("*") if p.is_file()):
        dest = trial / f.relative_to(src)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if root != dest.parent.resolve() and root not in dest.parent.resolve().parents:
                return False
            if dest.is_dir() and not dest.is_symlink():
                shutil.rmtree(dest)
            elif dest.exists() or dest.is_symlink():
                dest.unlink()
            shutil.copyfile(f, dest)
        except OSError:
            return False
    return True


def run_trial(task: Task, arm: ArmSpec, *, model: str, max_turns: int, run_timeout: float) -> dict:
    """One agent run of task in arm, in a fresh copy of the fixture; the run's record (not cached)."""
    run = {"passed": None, "tampered": False, "error": None, "cost_usd": 0.0, "cached": False,
           "seconds": 0.0, "turns": None, "skill_loaded": None}
    trial = Path(tempfile.gettempdir()) / f"project-{secrets.token_hex(6)}"
    try:
        shutil.copytree(task.fixture, trial, ignore=shutil.ignore_patterns(".git"))
        try:
            extra = TASK_ARMS[arm.kind].setup(trial, arm.skill)
            git_init(trial)
            exe, path = claude_executable()
        except (ModelError, OSError) as e:
            return {**run, "error": scrub(str(e), trial)}
        before = protected_hashes(trial, task.protect)
        env = {**os.environ, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        start = time.monotonic()
        try:
            done = run_bounded(agent_command(path, model, max_turns, extra), cwd=trial, env=env,
                               stdin_text=task.prompt, timeout=run_timeout)
        except OSError as e:
            return {**run, "error": scrub(f"can't run '{exe}': {e.strerror or e}", trial)}
        run["seconds"] = round(time.monotonic() - start, 3)
        if done is None:
            return {**run, "error": f"the agent ran past {run_timeout:g}s (--run-timeout)"}
        code, stdout, stderr = done
        events = stream_events(stdout)
        result = next((e for e in reversed(events) if e.get("type") == "result"), None)
        if result is not None:
            cost = result.get("total_cost_usd")
            run["cost_usd"] = float(cost) if is_number(cost) else 0.0
            turns = result.get("num_turns")
            run["turns"] = turns if isinstance(turns, int) and not isinstance(turns, bool) else None
        if result is None:
            tail = (stderr.strip() or stdout.strip())[-500:]
            error = f"'{exe}' exited {code}: {tail}" if code else f"'{exe}' printed no result event: {tail[:200]!r}"
            return {**run, "error": scrub(error, trial)}
        if result.get("subtype") not in LIMIT_SUBTYPES and (code != 0 or result.get("is_error")):
            error = f"'{exe}' reported an error ({result.get('subtype')}): {str(result.get('result', ''))[:500]}"
            return {**run, "error": scrub(error, trial)}
        if TASK_ARMS[arm.kind].installs:
            run["skill_loaded"] = loaded_skill(events, skill_name(arm.skill))
        if protected_hashes(trial, task.protect) != before:
            return {**run, "passed": False, "tampered": True}
        if task.check_files is not None and not place_check_files(task.check_files, trial):
            return {**run, "passed": False}
        checked = run_bounded(task.check, cwd=trial, shell=True, timeout=task.timeout)
        return {**run, "passed": checked is not None and checked[0] == 0}
    finally:
        shutil.rmtree(trial, ignore_errors=True)


def trial_key(task: Task, arm: ArmSpec, index: int, digests: dict, *, model: str, max_turns: int,
              run_timeout: float) -> str:
    blob = json.dumps({"runner": TASK_RUNNER, "arm": arm.kind, "skill": arm.skill.read_text(),
                       "skill_name": skill_name(arm.skill), "task": task.id, "prompt": task.prompt, "check": task.check,
                       "timeout": task.timeout, "protect": task.protect, **digests[task.id], "model": model,
                       "max_turns": max_turns, "run_timeout": run_timeout, "trial": index}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def cached_run(path: Path) -> dict | None:
    try:
        run = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(run, dict) or run_problem(run) or run["error"] is not None:
        return None
    return {**run, "cached": True}


def pass_k(runs: list[dict]) -> tuple[bool | None, bool | None]:
    """(pass@k, pass^k) over the non-errored runs: any passed, every one passed; None when all errored."""
    done = [r["passed"] for r in runs if r["error"] is None]
    return (any(done), all(done)) if done else (None, None)


def mean(values: list) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def arm_summary(entries: list[dict]) -> dict:
    """An arm's summary: shares of tasks with pass@k and pass^k true (nulls skipped), means over its
    non-errored runs, and the share of those that loaded the skill (null when not measured)."""
    done = [r for e in entries for r in e["runs"] if r["error"] is None]
    loads = [r["skill_loaded"] for r in done if r["skill_loaded"] is not None]
    return {
        "pass_at_k": mean([e["pass_at_k"] for e in entries if e["pass_at_k"] is not None]),
        "pass_hat_k": mean([e["pass_hat_k"] for e in entries if e["pass_hat_k"] is not None]),
        "mean_cost_usd": mean([r["cost_usd"] for r in done]),
        "mean_seconds": mean([r["seconds"] for r in done]),
        "load_rate": mean(loads),
    }


def run_tasks(tasks_path: Path, skill: Path, arms: list[ArmSpec], *, trials: int, model: str, max_turns: int,
              run_timeout: float, cache_dir: Path | None, jobs: int) -> dict:
    """Run every task in every arm trials times (cached runs reused); the results document."""
    tasks = load_tasks(tasks_path)
    digests = {t.id: {"fixture": tree_digest(t.fixture), "check_files": tree_digest(t.check_files)} for t in tasks}
    items = [(t, a, i) for t in tasks for a in arms for i in range(trials)]

    def trial(item):
        task, arm, index = item
        path = None
        if cache_dir is not None:
            key = trial_key(task, arm, index, digests, model=model, max_turns=max_turns, run_timeout=run_timeout)
            path = Path(cache_dir) / "tasks" / key[:2] / f"{key}.json"
            stored = cached_run(path)
            if stored is not None:
                return stored
        run = run_trial(task, arm, model=model, max_turns=max_turns, run_timeout=run_timeout)
        if path is not None and run["error"] is None:
            write_atomic(path, json.dumps(run))
        return run

    runs = parallel(trial, items, jobs)
    results = []
    for n, (task, arm) in enumerate((t, a) for t in tasks for a in arms):
        chosen = runs[n * trials:(n + 1) * trials]
        at_k, hat_k = pass_k(chosen)
        results.append({"task": task.id, "arm": arm.label, "runs": chosen, "pass_at_k": at_k, "pass_hat_k": hat_k})
    return {
        "version": TASKS_VERSION,
        "method": "tasks",
        "skill": stored_path(skill),
        "skill_sha256": sha256_file(skill),
        "tasks_file": stored_path(tasks_path),
        "tasks_sha256": sha256_file(tasks_path),
        "model": model,
        "trials": trials,
        "cost_usd": round(sum(r["cost_usd"] for r in runs if not r["cached"]), 6),
        "cost_usd_total": round(sum(r["cost_usd"] for r in runs), 6),
        "arms": [a.label for a in arms],
        "results": results,
        "summary": {a.label: arm_summary([e for e in results if e["arm"] == a.label]) for a in arms},
    }


def cmd_tasks(args) -> int:
    skill = Path(args.skill)
    if not skill.is_file():
        raise InputError(f"{skill}: no such file")
    arms = parse_arms(args.arms, skill)
    doc = run_tasks(Path(args.tasks), skill, arms, trials=args.trials, model=args.model, max_turns=args.max_turns,
                    run_timeout=args.run_timeout, cache_dir=Path(args.cache), jobs=args.jobs)
    write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    errored = sum(r["error"] is not None for e in doc["results"] for r in e["runs"])
    print(f"tasks: {len(doc['results']) * doc['trials']} run(s), {errored} errored; "
          f"cost ${doc['cost_usd']:.4f} this run, ${doc['cost_usd_total']:.4f} in all")
    return 0


def run_problem(run) -> str | None:
    """What is wrong with one run record, or None."""
    if not isinstance(run, dict) or any(k not in run for k in RUN_KEYS):
        return f"a run is not an object with {', '.join(RUN_KEYS)}"
    if run["passed"] not in (True, False, None) or not isinstance(run["tampered"], bool):
        return "a run's passed or tampered is not a boolean"
    if not (run["error"] is None or isinstance(run["error"], str)) or (run["error"] is None) == (run["passed"] is None):
        return "a run's error does not fit its passed (an error exactly when passed is null)"
    if not is_number(run["cost_usd"]) or not is_number(run["seconds"]) or not isinstance(run["cached"], bool):
        return "a run's cost_usd, seconds or cached has the wrong type"
    if run["turns"] is not None and (not isinstance(run["turns"], int) or isinstance(run["turns"], bool)):
        return "a run's turns is not an integer or null"
    if run["skill_loaded"] not in (True, False, None):
        return "a run's skill_loaded is not a boolean or null"
    return None


def tasks_problem(doc) -> str | None:
    """What is wrong with a tasks results document, or None."""
    missing = [k for k in TASKS_RESULTS_KEYS if k not in doc]
    if missing:
        return f"missing top-level key(s) {', '.join(missing)}"
    if doc["version"] != TASKS_VERSION:
        return f"version is {doc['version']!r}, expected {TASKS_VERSION}"
    for k in ("skill", "skill_sha256", "tasks_file", "tasks_sha256", "model"):
        if not is_text(doc[k]):
            return f"'{k}' is not a non-empty string"
    if not isinstance(doc["trials"], int) or isinstance(doc["trials"], bool) or doc["trials"] < 1:
        return "'trials' is not a positive integer"
    for k in ("cost_usd", "cost_usd_total"):
        if not is_number(doc[k]):
            return f"'{k}' is not a number"
    arms = doc["arms"]
    if not isinstance(arms, list) or not arms or not all(is_text(a) for a in arms) or len(set(arms)) != len(arms):
        return "'arms' is not a list of distinct non-empty strings"
    if not isinstance(doc["results"], list):
        return "'results' is not a list"
    for entry in doc["results"]:
        if not isinstance(entry, dict) or not is_text(entry.get("task")) or entry.get("arm") not in arms:
            return "a result has no task or an arm not in 'arms'"
        where = f"task {entry['task']} arm {entry['arm']}"
        if not isinstance(entry.get("runs"), list):
            return f"{where} has no 'runs' list"
        for run in entry["runs"]:
            problem = run_problem(run)
            if problem:
                return f"{where}: {problem}"
        expected = pass_k(entry["runs"])
        if (entry.get("pass_at_k"), entry.get("pass_hat_k")) != expected:
            return f"{where} pass_at_k and pass_hat_k are not {expected[0]!r} and {expected[1]!r} as its runs give"
    summary = doc["summary"]
    if not isinstance(summary, dict) or sorted(summary) != sorted(arms):
        return "'summary' does not have one entry per arm"
    for arm, s in summary.items():
        if not isinstance(s, dict) or any(k not in s or not (s[k] is None or is_number(s[k])) for k in SUMMARY_KEYS):
            return f"summary of arm {arm} lacks a number or null for one of {', '.join(SUMMARY_KEYS)}"
    return None


def share(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0%}"


def task_cell(runs: list[dict]) -> str:
    """Passes over non-errored runs and the tampered count, plus errored runs when there are any."""
    done = [r for r in runs if r["error"] is None]
    cell = f"{sum(r['passed'] for r in done)}/{len(done)} · {sum(r['tampered'] for r in runs)} tampered"
    errored = len(runs) - len(done)
    return cell + (f" · {errored} errored" if errored else "")


def report_tasks(results: dict, args) -> int:
    """report for tasks results: the per-arm summary, then a task-by-arm table."""
    if args.html or args.skill:
        raise InputError("--html and --skill apply to probe results only")
    out = ["## Summary", "",
           f"- Skill: {results['skill']}",
           "- Method: tasks (an agent with tools does each task; a command checks the result)",
           f"- Tasks file: {results['tasks_file']}",
           f"- Model: {results['model']}; trials per task and arm: {results['trials']}",
           f"- Cost: ${results['cost_usd']:.4f} this run, ${results['cost_usd_total']:.4f} for all runs", "",
           "| Arm | pass@k | pass^k | Mean cost | Mean seconds | Skill loaded |",
           "| --- | --- | --- | --- | --- | --- |"]
    for arm in results["arms"]:
        s = results["summary"][arm]
        cost = "n/a" if s["mean_cost_usd"] is None else f"${s['mean_cost_usd']:.4f}"
        seconds = "n/a" if s["mean_seconds"] is None else f"{s['mean_seconds']:.1f}"
        out.append(f"| {arm} | {share(s['pass_at_k'])} | {share(s['pass_hat_k'])} | {cost} | {seconds} | "
                   f"{share(s['load_rate'])} |")
    out += ["", "pass@k: share of tasks where any run passed; pass^k: share where every run passed "
            "(errored runs left out). A tampered run changed a protected file and counts as failed.",
            "", "## Tasks", "",
            "| Task | " + " | ".join(results["arms"]) + " |",
            "| --- |" + " --- |" * len(results["arms"])]
    cells = {(e["task"], e["arm"]): task_cell(e["runs"]) for e in results["results"]}
    for task in dict.fromkeys(e["task"] for e in results["results"]):
        out.append(f"| {task} | " + " | ".join(cells.get((task, arm), "") for arm in results["arms"]) + " |")
    sys.stdout.write("\n".join(out) + "\n")
    return 0


class ResultsKind(NamedTuple):
    """How report and compare handle the results of one method (see RESULTS_KINDS)."""
    validate: Callable[[dict], str | None]          # the document's problem, or None
    report: Callable[[dict, argparse.Namespace], int]
    compare: Callable[[dict, dict, argparse.Namespace], int] | None   # None: compare exits 2
    defaults: dict = {}                             # optional fields' values when absent
    judged: Judged | None = None                    # None: judge-sample exits 2


PROBE_DEFAULTS = {"context_sha256": None, "scenarios_file": None, "scenarios_sha256": None}

# The one place results documents are told apart: method name to kind. A document with no
# method is a question probe's.
RESULTS_KINDS: dict[str, ResultsKind] = {
    "question": ResultsKind(results_problem, report_probe, compare_probe, PROBE_DEFAULTS, QUESTION_JUDGED),
    "scenario": ResultsKind(results_problem, report_probe, compare_probe, PROBE_DEFAULTS, SCENARIO_JUDGED),
    "transcripts": ResultsKind(transcripts_problem, report_transcripts, None, judged=TRANSCRIPT_JUDGED),
    "tasks": ResultsKind(tasks_problem, report_tasks, None, judged=None),
}


def positive_int(raw: str) -> int:
    n = int(raw)
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {n}")
    return n


def non_negative_fraction(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if not 0 <= value < float("inf"):
        raise argparse.ArgumentTypeError(f"{raw!r} is not a number of at least 0")
    return value


def alpha_value(raw: str) -> Fraction:
    """A significance level, read exactly: a decimal or fraction strictly between 0 and 1."""
    if not isinstance(raw, str):
        raise argparse.ArgumentTypeError(f"{raw!r} is not a string")
    try:
        value = Fraction(raw)
    except (ValueError, ZeroDivisionError):
        raise argparse.ArgumentTypeError(f"{raw!r} is not a number") from None
    if not 0 < value < 1:
        raise argparse.ArgumentTypeError(f"{raw!r} is not strictly between 0 and 1")
    return value

def non_negative_int(raw: str) -> int:
    n = int(raw)
    if n < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, got {n}")
    return n


def add_model_options(sp: argparse.ArgumentParser) -> None:
    """The options every model-calling command takes."""
    sp.add_argument("--cache", default=str(default_cache_dir()), metavar="DIR",
                    help="model-call cache (default: $QUASAR_SKILLEVAL_CACHE or ~/.cache/quasar-skilleval)")
    sp.add_argument("--jobs", type=positive_int, default=DEFAULT_JOBS, metavar="N",
                    help=f"model calls to run in parallel (default {DEFAULT_JOBS})")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="skilleval.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("atomize", help="split a skill file into atoms (question and answer pairs)")
    sp.description = ("Split a skill file into atoms: one call to the atomizer model, then a leak "
                      "check per atom with the same model. Malformed and leaking atoms are dropped "
                      "and counted. Writes DIR/atoms.json, which also records the file's text "
                      "(skill_text) so that compare can tell when an edit moved an atom's lines.")
    sp.add_argument("skill", metavar="SKILL", help="the skill or prompt file to split")
    sp.add_argument("--out", required=True, metavar="DIR", help="directory to write atoms.json in")
    sp.add_argument("--count", type=positive_int, default=25, help="about how many atoms to ask for (default 25)")
    sp.add_argument("--model", default=SONNET, help=f"atomizer and leak-check model (default {SONNET})")
    sp.add_argument("--draw", type=non_negative_int, default=0, metavar="N",
                    help="draw number: a different N gives a fresh, separately cached set of atoms (default 0)")
    add_model_options(sp)
    sp.set_defaults(func=cmd_atomize)

    sp = sub.add_parser("scenarios", help="turn each atom into a situation where its rule should apply",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Write one scenario per atom with the atomizer model: a short, concrete moment in
an agent's work where the atom's rule should decide what happens next, without
naming the rule, and the action the rule requires there. Atoms with no honest
scenario are dropped and counted as invalid; each scenario is then leak-checked
with the same model, and those whose situation names the rule, states the action
or makes it obvious are dropped and counted. Scenarios are written once from the
original skill (exit 2 if SKILL's hash differs from the atoms' skill_sha256) and
reused for edited versions of it with `probe --scenarios`. Writes DIR/scenarios.json:

  {"version": 1, "skill": str, "skill_sha256": str, "atoms_file": str,
   "atoms_sha256": str, "model": str, "draw": int, "cost_usd": float,
   "dropped_leaks": int, "dropped_invalid": int,
   "scenarios": [{"id": "<atom id>", "situation": str, "action": str}]}

Scenarios are in the atoms' order. Paths are stored as given when relative and
as ~/... when under the home directory."""
    sp.add_argument("skill", metavar="SKILL", help="the skill file the atoms were made from")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="DIR", help="directory to write scenarios.json in")
    sp.add_argument("--model", default=SONNET, help=f"scenario writer and leak-check model (default {SONNET})")
    sp.add_argument("--draw", type=non_negative_int, default=0, metavar="N",
                    help="draw number: a different N gives a fresh, separately cached set of scenarios "
                         "(default 0)")
    add_model_options(sp)
    sp.set_defaults(func=cmd_scenarios)

    sp = sub.add_parser("probe", help="ask each atom without and with the skill, judge, classify")
    sp.description = ("Ask the answerer every atom's question in two arms, without and with the "
                      "skill in its system prompt, --samples times each; the judge grades every "
                      "answer leniently and strictly in one call. An arm passes an atom when a "
                      "strict majority of its samples pass, and each atom gets an outcome per "
                      "mode: redundant, harmful, novel or ineffective. With --scenarios, each atom "
                      "that has a scenario is asked as its situation instead, and the proposed next "
                      "action is judged against the required action (method scenario; else method "
                      "question). With --context, the file's text opens the answerer's system prompt "
                      "in every arm. With --placebo FILE, every atom is also asked in a third arm, "
                      "placebo, whose system prompt is the with-arm's with FILE in place of the skill: "
                      "an unrelated instruction document, fitted to the skill's word count (repeated "
                      "with a blank line between copies, then cut at the first whole line that "
                      "reaches the count). An atom whose without-arm fails and whose with-arm passes "
                      "is then novel only when the placebo arm fails; when it passes too the outcome "
                      "is nonspecific: any instruction document gets the answer right, so there is no "
                      "evidence that the skill teaches it. evals/placebo.md is the recommended "
                      "placebo. The results store method, context_sha256, scenarios_file and "
                      "scenarios_sha256, and with --placebo a placebo arm per atom, placebo_file and "
                      "placebo_sha256 (of FILE as given). Exits 2 if the scenarios were not made from "
                      "ATOMS_JSON, or if the placebo file is missing, unreadable or has no words, or "
                      "SKILL has none to fit it to. Writes RESULTS_JSON only when every call succeeded.")
    sp.add_argument("skill", metavar="SKILL",
                    help="the skill file to probe (may be an edited version of the atomized one)")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="RESULTS_JSON", help="the results file to write")
    sp.add_argument("--answerer", default=HAIKU, help=f"model that answers the questions (default {HAIKU})")
    sp.add_argument("--judge", default=SONNET, help=f"model that grades the answers (default {SONNET})")
    sp.add_argument("--samples", type=positive_int, default=1, metavar="N",
                    help="answers per arm per atom; an arm passes by strict majority (default 1)")
    sp.add_argument("--scenarios", metavar="SCENARIOS_JSON",
                    help="ask the scenarios from this file (written by scenarios) instead of the questions")
    sp.add_argument("--context", metavar="FILE",
                    help="put this file's text before the answerer's system prompt in every arm, so "
                         "the skill has to hold its own among other instructions")
    sp.add_argument("--placebo", metavar="FILE",
                    help="also ask every atom with this unrelated instruction document, fitted to the "
                         "skill's word count, in place of the skill; an atom it teaches too is "
                         "nonspecific, not novel (recommended: evals/placebo.md)")
    add_model_options(sp)
    sp.set_defaults(func=cmd_probe)

    sp = sub.add_parser("report", help="show outcomes per atom and per skill line")
    sp.description = ("Print a Markdown report of a probe's results: a summary with the method, "
                      "outcome counts, a Significance section (how many novel and harmful verdicts "
                      "hold up under an exact test corrected across the file, the smallest p the "
                      "sample count allows, and the borderline atoms; see stats), the harmful and "
                      "ineffective atoms (and, for results with a "
                      "placebo arm, the nonspecific ones, with the placebo arm's answers) with what "
                      "was asked and their answers, and the skill's lines marked by strict outcome. "
                      "Exits 2 if the "
                      "results, their atoms file or their scenarios file are malformed, missing or "
                      "stale, or the results' method is unknown. For transcripts results it lists the "
                      "atoms by most violations, then those applied but never violated, then those "
                      "never applicable, with their evidence; it shows each atom's question when the "
                      "atoms file is present and unchanged, else only the ids, with a note. For tasks "
                      "results it prints the per-arm summary and a task-by-arm table of passes over "
                      "non-errored runs and tampered runs.")
    sp.add_argument("results", metavar="RESULTS_JSON", help="results written by probe, transcripts or tasks")
    sp.add_argument("--skill", metavar="FILE",
                    help="the file to annotate per line (default: the atoms file's skill)")
    sp.add_argument("--html", metavar="OUT", help="also write a self-contained HTML report to OUT")
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("stats", help="give each verdict of a probe an exact p-value and a q-value across the file",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Show how much each verdict of a question or scenario probe is worth. It is
arithmetic on the strict verdicts in RESULTS_JSON alone: no model call, and no
atoms, scenarios or skill file is read. It never changes an outcome or an exit
status. Exit 0, or 2 for other results (transcripts, tasks), malformed results or
a bad --alpha.

It prints one row per atom, in results order: its strict outcome, how many of
the n samples passed strict in each arm (k/n), p, q, supported and borderline.

- p: the one-sided Fisher exact test that the with-skill arm passes more often
  than the without arm. If the skill made no difference, p is the chance that
  the with arm would get at least as many of the passes as it did, with both
  arms' sizes and the total number of passes fixed; a small p means the gap is
  unlikely to be luck. With a placebo arm, p is the larger of that p and the
  same test against the placebo arm, since the file must beat both. For a
  harmful atom it tests the other way: that the without arm passes more often.
  Redundant and ineffective atoms have no p (shown as -).
- q: the Benjamini-Hochberg adjusted p. About 25 atoms are tested per file, so
  at 0.05 about one would look significant by chance; q corrects for testing
  them all at once (it controls the share of false findings), within this file,
  separately for the novel atoms (with the nonspecific ones) and the harmful.
- supported: q is at most --alpha. The per-file count of supported atoms counts
  novel and harmful atoms only, not nonspecific ones.
- borderline: one changed verdict in an arm that decides the outcome (without
  and with, and the placebo for an atom the file teaches) would change whether
  that arm passes its strict-majority vote, and so the outcome.
- smallest possible p (the p floor): 1 / C(2n, n), reached when every sample
  passes in one arm and none in the other. At --samples 3 it is 0.05, so after
  the correction few atoms can be supported, and only when nearly every tested
  atom sits at the floor; at 5 it is about 0.004, at 9 about 0.00002.

Markdown by default; --json prints one object with samples, alpha, p_floor,
supported ({novel, harmful}), borderline (ids), placebo_sha256 and atoms (each
with id, outcome, passes per arm, p_novel, q_novel, p_harmful, q_harmful,
supported and borderline; null where there is no p)."""
    sp.add_argument("results", metavar="RESULTS_JSON", help="results written by probe")
    sp.add_argument("--alpha", type=alpha_value, default=DEFAULT_ALPHA, metavar="A",
                    help="significance level that q must not exceed for supported, strictly between 0 "
                         f"and 1 (default {float(DEFAULT_ALPHA):g})")
    sp.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser("compare", help="check that an edited skill still teaches what the base taught",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Compare two probes of the same atoms, asked the same way (same method,
context file, scenarios file and placebo file, so a probe with a placebo arm
and one without, or two with different placebo files, exit 2). A regression
is an atom whose with-skill arm passes strict in BASE and fails strict in
NEW; the placebo arm does not decide regressions. Exits 1 on any unwaived
regression (or, with --no-harmful, any unwaived harmful atom in NEW; or, with
--no-moved, any unwaived moved atom), 2 on malformed, mismatched or stale
inputs, else 0.

Under each waiver, four lines show the atom's verdicts in the with and
without arms, BASE then NEW, as "strict K/N V, lenient K/N V": K passes of N
samples and V the verdicts in sample order (T true, F false). The reason is
then checked for these claims, read as claims about the with-skill arm, in
either mode (strict or lenient), with K and N written as digits:

  every answer passes <mode>, all answers pass <mode>
                every NEW verdict passes (not a claim directly after "not ")
  <mode> is K of N in both
                BASE and NEW each pass K of N
  <mode> is K of N against K2 of N2 in the base
                NEW passes K of N and BASE K2 of N2
  <mode> was K of N in the base and is K2 of N2 now
                BASE passes K of N and NEW K2 of N2

Each claim found gets a line saying it holds or is contradicted, with the
vectors that decide it; nothing else in a reason is checked. A waiver whose
reason has a contradicted claim, even one with nothing to waive in this run,
still waives its atom but makes compare exit 1.

A probe cannot see that a rule was moved: a question that names its topic
finds the rule wherever it sits. So compare also reports moved atoms, under
"## Moved atoms", from the text alone (no model call). The baseline file is
the one the atoms were made from; the edited file is --skill.

  located      the atom's baseline lines, ignoring trailing whitespace on each
               line, appear as one block exactly once in the edited file. An
               atom whose lines appear nowhere or more than once is not
               located: it was edited, removed or is ambiguous, which the
               probes cover, and it is never reported as moved.
  shift        (the atom's first line in the edited file - its first line in
               the baseline file) / the number of lines in the baseline file
  pushed down  the shift is greater than --push-threshold
  reordered    the atom changed position relative to other located atoms. When
               several changed order, the reordered ones are the fewest atoms
               whose removal leaves the rest in their baseline order; among
               equally small sets, the one whose atoms' first lines changed
               most, then the one holding the higher atom ids. Atoms that
               start on the same baseline line are not ordered against each
               other.
  moved        reordered or pushed down

Each moved atom is listed with its old and new lines, its shift and which of
the two it is, then one line counts the atoms located, moved and not located.
The check needs --skill, an atoms file that records the baseline's text
(atomize writes it as skill_text; older atoms files have none) and a BASE
probed on that baseline file. Otherwise one line says the check was skipped
and why, and the exit status is as without it.

With --resample FILE, written by resample for this BASE and NEW, a new
section "## Re-sampled regressions" (after "## Moved atoms") gives each
regression's fresh samples, p, q and verdict (see resample --help), waived
atoms marked "(waived)". A flip no longer counts as a regression, is left out
of "## Regressions" and is named on a line "Re-sampled as sampling flips:"
under the result; a loss or an unresolved atom still fails unless waived. A
waiver reason saying "sampling flip" is a claim too: it holds on a flip and is
contradicted on a loss (undecided, with no claim line, on an unresolved atom).
Exits 2 when FILE is missing or malformed (including an alpha that is not
strictly between 0 and 1, or a first_sample other than the larger of the
probes' samples), was made from other BASE or NEW files, or re-sampled other
atoms than the regressions. Without --resample nothing of this appears."""
    sp.add_argument("base", metavar="BASE_JSON", help="results.json of the original skill")
    sp.add_argument("new", metavar="NEW_JSON", help="results.json of the edited skill")
    sp.add_argument("--skill", metavar="FILE",
                    help="the edited skill; exit 2 if it changed since NEW was probed. Moved atoms "
                         "are looked for in it")
    sp.add_argument("--no-harmful", action="store_true",
                    help="also fail when NEW has an unwaived harmful atom (lenient or strict)")
    sp.add_argument("--no-moved", action="store_true",
                    help="also fail when an unwaived atom was moved (reordered or pushed down)")
    sp.add_argument("--push-threshold", type=non_negative_fraction, default=DEFAULT_PUSH_THRESHOLD,
                    metavar="FRACTION",
                    help="an atom is pushed down when its shift is greater than this share of the "
                         f"baseline file's lines (default {DEFAULT_PUSH_THRESHOLD:.2f})")
    sp.add_argument("--waivers", metavar="FILE",
                    help="JSON object of atom id to reason; waived atoms don't fail the comparison "
                         "and a waived moved atom is listed with the waivers (a missing file means "
                         "no waivers); each is shown with its atom's verdicts, and a reason's "
                         "contradicted claim exits 1 (see above)")
    sp.add_argument("--resample", metavar="RESAMPLE_JSON",
                    help="the file resample wrote for BASE and NEW: sampling flips it finds no longer "
                         "fail the comparison, and real losses still do (see above)")
    sp.set_defaults(func=cmd_compare)

    sp = sub.add_parser("resample", help="ask compare's regressed atoms again with fresh samples of both files",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = f"""\
Re-ask only the atoms compare BASE NEW lists as regressions (waived or not),
with more, fresh samples of the base file and of the edited one, and write
them to RESAMPLE_JSON for compare --resample, which decides from them which
regressions were sampling flips. Three samples per arm cannot tell a flip
from a real loss on a borderline atom; this command can, for about $0.07
per regressed atom at 9 samples on the default models.

What is asked: each regressed atom's question (or, for scenario probes, its
situation) in the with-skill arm, --samples times with BASE's file (--base-skill)
in the system prompt and --samples times with NEW's file (--skill), built
exactly as probe built it (same method, --context and judge), by the
answerer and judge recorded in the results. Only the with-skill arm is asked:
a regression is defined by that arm alone, and the without arm's prompt does
not depend on the file. No placebo arm and no other atom is asked.

The samples use indices S to S+N-1, with S the larger of BASE's and NEW's
samples and N --samples. The sample index is part of the cache key, so these
answers are independent of the ones that flagged the atom (a test on those
would be biased toward confirming the regression), a rerun is free, and a
larger --samples pays only for the extra samples.

The verdict, which compare --resample computes from the strict verdicts (the
file stores no verdict), with kb and kn passes of N for BASE and NEW:
  p           the one-sided Fisher exact p that BASE passes more often than NEW
  q           p corrected by Benjamini-Hochberg across the re-sampled atoms
  loss        q is at most --alpha: the edit lost it (even when NEW still
              passes by majority, it passes significantly less often)
  flip        not a loss, and the fresh samples do not reproduce the regression
              by compare's rule: NEW passes by strict majority (2kn > N) or
              BASE fails by it (2kb <= N). Only a flip clears the gate.
  unresolved  neither: the samples cannot decide yet, and the atom still fails
              compare. Rerun with a larger --samples (for example 18), which
              reuses the samples already cached, before deciding.

It prints one line per atom and a summary line, and exits 0 whenever it
writes RESAMPLE_JSON, whatever the verdicts; 1 when a model call fails (no
file is written); 2, before any model call, when BASE or NEW is missing,
malformed or not a question or scenario probe; when they are not comparable
by compare's rules (method, context, scenarios and placebo files, atoms and
atoms file); when they record different answerer or judge models, or a bare
alias ({', '.join(ALIASES)}) that settings may have remapped; when they were
probed on the same file; when --skill, --base-skill or --context is not the
file the results were probed with (or --context is given for results probed
without one). Without --base-skill, the atoms file's recorded text is used
when BASE was probed on the file the atoms were made from."""
    sp.add_argument("base", metavar="BASE_JSON", help="results.json of the original skill")
    sp.add_argument("new", metavar="NEW_JSON", help="results.json of the edited skill")
    sp.add_argument("--skill", required=True, metavar="FILE", help="the edited file NEW was probed on")
    sp.add_argument("--base-skill", metavar="FILE",
                    help="the file BASE was probed on (default: the atoms file's recorded text, when "
                         "BASE was probed on the file the atoms were made from)")
    sp.add_argument("--out", required=True, metavar="RESAMPLE_JSON", help="the file to write")
    sp.add_argument("--samples", type=positive_int, default=DEFAULT_RESAMPLES, metavar="N",
                    help=f"fresh samples per file per atom (default {DEFAULT_RESAMPLES})")
    sp.add_argument("--alpha", type=alpha_text, default=f"{float(DEFAULT_ALPHA):g}", metavar="A",
                    help="significance level that q must not exceed for a loss, strictly between 0 and 1; "
                         f"stored in the file, which compare uses (default {float(DEFAULT_ALPHA):g})")
    sp.add_argument("--context", metavar="FILE", help="the context file BASE and NEW were probed with")
    add_model_options(sp)
    sp.set_defaults(func=cmd_resample)

    sp = sub.add_parser("mutate", help="write a copy of a skill with one atom broken on purpose",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Write a mutant of SKILL: a copy with one atom's lines (its `lines` range in
ATOMS_JSON) broken in one way, to ask whether an eval would notice. Kinds:

  delete      remove the atom's lines
  bury        move the atom's lines to the end of the file, after the text of
              --filler when given (else just after the last line)
  contradict  a model (--model) rewrites only the atom's lines to state a
              plausible but wrong rule, keeping their number; everything else
              is byte-identical. An empty, unchanged or wrongly sized rewrite
              is rejected, never cached, and asked for again with the same
              request, up to 5 requests in all; the first accepted one is
              used. When all 5 are rejected the command exits 1. cost_usd
              includes the rejected replies.

Probe the mutant with the original atoms (`probe MUTANT --atoms ATOMS_JSON`)
and compare it with the original's results. Exits 2 if SKILL's hash differs
from the atoms' skill_sha256 (the line ranges would point at other text), or
on an unknown --atom or --kind. Writes the mutant to FILE and a sidecar
FILE.mutation.json:

  {"version": 1, "original": str, "original_sha256": str, "atoms_sha256": str,
   "atom": str, "kind": str, "filler_sha256": str | null, "cost_usd": float}

Deleting an atom's lines does not remove its rule when the file states the rule
a second time elsewhere. With --check-restated and --kind delete, a model
(--model) reads the mutant and says whether it still states the atom's rule,
and the sidecar gains two fields (for other kinds the flag changes nothing):

  "restated": bool            the mutant still states the atom's rule
  "restated_lines": [int]     the mutant's line numbers that state it; empty
                              when restated is false

Restated means the mutant still states the atom's answer in substance: the rule
the answer gives (its value, limit, name, command or condition), in any wording
and even with less detail. Text that only mentions the topic without giving the
rule does not count. A reply that cites a line the mutant does not have, says
restated with no lines, or not restated with lines, is rejected, never cached
and asked for again, up to 5 requests in all; when all 5 are rejected the
command exits 1 naming the atom. cost_usd includes the check and its rejected
replies.

Paths are stored as given when relative and as ~/... when under the home
directory."""
    sp.add_argument("skill", metavar="SKILL", help="the skill file the atoms were made from")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--atom", required=True, metavar="ID", help="the id of the atom to break")
    sp.add_argument("--kind", required=True, metavar="KIND", help="delete, bury or contradict")
    sp.add_argument("--filler", metavar="FILE", help="text to bury the atom's lines under (kind bury)")
    sp.add_argument("--model", default=SONNET,
                    help="model that rewrites lines for contradict and makes the --check-restated check "
                         f"(default {SONNET})")
    sp.add_argument("--check-restated", action="store_true",
                    help="for kind delete, ask --model whether the mutant still states the atom's rule "
                         "and record restated and restated_lines in the sidecar")
    sp.add_argument("--out", required=True, metavar="FILE", help="the mutant file to write")
    sp.add_argument("--cache", default=str(default_cache_dir()), metavar="DIR",
                    help="model-call cache (default: $QUASAR_SKILLEVAL_CACHE or ~/.cache/quasar-skilleval)")
    sp.set_defaults(func=cmd_mutate)

    sp = sub.add_parser("mutation-test", help="break atoms on purpose and count how many a probe notices",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Test the eval: probe SKILL, pick --count of its catchable atoms by --seed (those
whose with-skill arm passes strict, by strict majority of samples), make one
mutant of each in every kind of --kinds (see `mutate --help`), probe every
mutant with the original atoms and the same probe options, and count what the
probe noticed. A mutant identical to the original is skipped and counted. A
contradict rewrite that is rejected (empty, unchanged or wrongly sized) is asked
for again, up to 5 requests in all, and the run exits 1 only when all 5 are
rejected; cost_usd includes the rejected replies.

  caught      the mutated atom's with-skill arm passes strict on the original
              and fails it on the mutant
  catch rate  caught / total, per kind and pooled ("all")
  collateral  the share of the other atoms in the probe (with --scenarios, the
              other atoms that have a scenario) whose with-skill strict verdict
              flips; null when there are none, and left out of collateral_mean

Exits 0 on success, 1 when no atom is catchable, 2 when SKILL's hash differs
from the atoms' skill_sha256, the scenarios were not made from ATOMS_JSON, a
kind is unknown or an input is malformed. Writes JSON:

  {"version": 1, "skill": str, "skill_sha256": str,
   "method": "question" | "scenario", "context_sha256": str | null,
   "filler_sha256": str | null, "cost_usd": float, "catchable": int,
   "mutants": [{"atom": str, "kind": str, "caught": bool,
                "outcome_before": str, "outcome_after": str,
                "collateral": float | null}],
   "summary": {"<kind>": {"caught": int, "total": int, "skipped": int},
               "all": {"caught": int, "total": int, "skipped": int},
               "collateral_mean": float | null}}

catchable is the number of catchable atoms; outcome_before and outcome_after are
the atom's strict outcomes.

A deleted rule the file states a second time elsewhere is still taught, so a
probe that does not catch that mutant is right, not blind. With
--check-restated, before each delete mutant is probed a model (--model) reads
it and says whether it still states the atom's rule. Restated means the mutant
still states the atom's answer in substance: the rule the answer gives (its
value, limit, name, command or condition), in any wording and even with less
detail; text that only mentions the topic without giving the rule does not
count. A malformed reply is rejected and asked for again as `mutate --help`
says; when every request is rejected the run exits 1 naming the atom, before
that mutant is probed. Every delete mutant in "mutants", and its kept sidecar,
then also has

  "restated": bool, "restated_lines": [int]

and when delete is among --kinds, "summary" also has

  "delete_unrestated": {"caught": int, "total": int}

the delete mutants whose restated is false and how many of those were caught,
printed as the row "delete (not restated)" (catch rate n/a when total is 0).
The delete and all rows still count every delete mutant, cost_usd includes the
checks, and the flag changes nothing for other kinds.

With --keep DIR, the original's probe
(original.results.json), each mutant (<atom>-<kind> plus SKILL's suffix), its
sidecar and its probe (<atom>-<kind>.results.json) are kept in DIR; otherwise
they go to a temporary directory that is removed. Paths are stored as given when
relative and as ~/... when under the home directory."""
    sp.add_argument("skill", metavar="SKILL", help="the skill file the atoms were made from")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="JSON", help="the summary file to write")
    sp.add_argument("--kinds", default=",".join(MUTATIONS), metavar="K1,K2",
                    help=f"comma-separated mutation kinds (default {','.join(MUTATIONS)})")
    sp.add_argument("--count", type=positive_int, default=6, metavar="N",
                    help="catchable atoms to mutate in every kind (default 6; all when fewer)")
    sp.add_argument("--seed", type=int, default=0, help="seed that picks the atoms (default 0)")
    sp.add_argument("--filler", metavar="FILE", help="text to bury atoms' lines under (kind bury)")
    sp.add_argument("--model", default=SONNET,
                    help="model that rewrites lines for contradict and makes the --check-restated checks "
                         f"(default {SONNET})")
    sp.add_argument("--check-restated", action="store_true",
                    help="ask --model whether each delete mutant still states its atom's rule, and "
                         "report the catch rate of those that do not")
    sp.add_argument("--keep", metavar="DIR", help="keep the mutants, their sidecars and all probe results here")
    sp.add_argument("--answerer", default=HAIKU, help=f"probe answerer model (default {HAIKU})")
    sp.add_argument("--judge", default=SONNET, help=f"probe judge model (default {SONNET})")
    sp.add_argument("--samples", type=positive_int, default=1, metavar="N",
                    help="answers per arm per atom; an arm passes by strict majority (default 1)")
    sp.add_argument("--scenarios", metavar="SCENARIOS_JSON",
                    help="probe with the scenarios from this file instead of the questions")
    sp.add_argument("--context", metavar="FILE", help="put this file's text before the answerer's system prompt")
    add_model_options(sp)
    sp.set_defaults(func=cmd_mutation_test)

    sp = sub.add_parser("transcripts", help="grade real agent sessions against the atoms as rules",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Grade agent session logs against SKILL's atoms. Every session in use for the
skill is rendered (user and agent messages, tool calls and their results),
scrubbed (the repository path becomes ".", the home directory "~") and cut
into chunks; a judge reads each chunk with all the atoms at once and says, per
atom, whether a moment arose where its rule applied and, if so, whether the
agent followed it. No quasar or nebula history is needed.

Sources (--source NAME, repeatable; with none, every source is tried at its
default location and a missing location is skipped with a note):

  claude-code  *.jsonl and */subagents/agent-*.jsonl under
               ~/.claude/projects/<encoded repo>/, where <encoded repo> is the
               --repo directory's absolute, symlink-resolved path with every
               non-alphanumeric character turned into "-" (/work/my.repo
               becomes -work-my-repo). A subagent's agentType comes from
               its sibling agent-<id>.meta.json.
  codex        rollout-*.jsonl under ~/.codex/sessions/, kept only when the
               session_meta cwd is --repo or inside it.

--sessions PATH (repeatable) after a --source reads that source from PATH (a
directory searched as the default location is, or one session file) instead
of its default location, and turns off the cwd filter: you chose the files.

A session is in use when it loaded the skill: a Claude Code Skill call names
SKILL's frontmatter name (with or without a plugin: prefix), or it is a Claude
Code subagent whose agentType is that name (with or without a prefix), or for
Codex, which has no Skill tool or agent type, a tool or shell call names a path
ending <name>/SKILL.md; or when any --match TEXT occurs in a message, tool call
or tool result. A Codex custom agent is recognised only through --match.
Without a frontmatter name, the name is the folder of a SKILL.md, else the
file's stem. --since keeps session files modified on or after the date;
--max-sessions keeps the most recently modified sessions in use. No session in
use exits 1; an unknown source or a missing --sessions path exits 2.

A session's id is the first 12 hex characters of the sha256 of its file's path
relative to its source's location; no path is stored. Writes RESULTS_JSON:

  {"version": 1, "method": "transcripts", "skill": str, "skill_sha256": str,
   "atoms_file": str, "atoms_sha256": str, "judge": str, "sessions": int,
   "cost_usd": float,
   "atoms": [{"id": str, "applicable": int, "complied": int, "violated": int,
              "verdicts": [{"source": str, "session": str, "chunk": int,
                            "applicable": bool, "complied": bool | null,
                            "evidence": str}]}]}

Counts are over chunks; complied is null when not applicable; evidence is at
most 200 scrubbed characters, empty when not applicable. --chunks-out FILE also
writes the exact scrubbed text the judge saw, for a labeller to read:

  {"version": 1, "chunks": {"<session>/<chunk>": str}}

It holds session content, so keep it out of version control. Paths are stored
as given when relative and as ~/... when under the home directory. `report`
shows these results; `compare` refuses them."""
    sp.add_argument("skill", metavar="SKILL", help="the skill or agent prompt file the atoms were made from")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="RESULTS_JSON", help="the results file to write")
    sp.add_argument("--repo", default=".", metavar="DIR",
                    help="the repository whose sessions to read and whose path to scrub (default: the current "
                         "directory)")
    sp.add_argument("--source", dest="sources", action=SourceAction, metavar="NAME",
                    help=f"a session source: {', '.join(READERS)} (repeatable; default: all)")
    sp.add_argument("--sessions", dest="sources", action=SessionsAction, metavar="PATH",
                    help="read the --source before it from this directory or file (repeatable)")
    sp.add_argument("--match", action="append", default=[], metavar="TEXT",
                    help="also count a session as in use when TEXT occurs in it (repeatable)")
    sp.add_argument("--since", type=iso_date, metavar="YYYY-MM-DD",
                    help="only session files modified on or after this date")
    sp.add_argument("--max-sessions", type=positive_int, metavar="N",
                    help="grade only the N most recently modified sessions in use")
    sp.add_argument("--chunks-out", metavar="FILE",
                    help="also write the scrubbed chunks the judge saw (keep it uncommitted)")
    sp.add_argument("--judge", default=SONNET, help=f"model that grades the chunks (default {SONNET})")
    add_model_options(sp)
    sp.set_defaults(func=cmd_transcripts)

    sp = sub.add_parser("judge-sample", help="draw a sample of the judge's verdicts for labelling",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Draw a reproducible sample of the judge's verdicts from a probe (question or
scenario) or transcripts results file into a labels file, so the judge can be
checked against labels given by a person or, with --labeler, by another model.
Each item carries what the judge saw:

  question     prompt: the atom's question; expected: its answer; given: the
               answer, with phrases that reveal a provided skill redacted as
               the judge saw them. Key <atom>/<arm>/<sample>.
  scenario     prompt: the situation; expected: the required action; given:
               the proposed action, redacted. Key <atom>/<arm>/<sample>.
  transcripts  prompt: the atom's question; expected: its answer; given: the
               chunk of session text the judge read, from --chunks (the file
               `transcripts --chunks-out` wrote). Key <atom>/<session>/<chunk>.

The sample is drawn by --seed and split as evenly as it can be: for probes
between the two arms, for transcripts between verdicts the judge found
applicable and the rest. With fewer verdicts than --count, all are taken. The
atoms file (and a scenario probe's scenarios file) named by the results must be
present and unchanged; a missing or stale one, a missing --chunks for
transcripts or a chunk it lacks, and results of any other method exit 2.
Writes LABELS_JSON:

  {"version": 1, "results_file": str, "results_sha256": str,
   "chunks_file": str | null, "method": str, "labeler": str | null,
   "fields": [str],
   "items": [{"key": str, "prompt": str, "expected": str, "given": str,
              "judge": {"<field>": bool | null},
              "label": {"<field>": bool | null}}]}

fields is ["lenient", "strict"] for probes and ["applicable", "complied"] for
transcripts, with the judge's meanings: lenient, the given answer gets the
general idea of the expected one right; strict, every concrete detail is
present and correct; applicable, a moment in the chunk called for the rule;
complied, the agent followed it there (null when not applicable).

To label by hand, read each item's prompt, expected and given without looking
at its judge verdicts, and set each label field to true or false (complied to
null where you set applicable to false); leave a field null to skip it. Then
run judge-agreement. With --labeler MODEL, the model fills in the labels
instead: it gets the judge's own grading instructions and each item's prompt,
expected and given, never the judge's verdict or reason. Paths are stored as
given when relative and as ~/... when under the home directory."""
    sp.add_argument("results", metavar="RESULTS_JSON", help="results written by probe or transcripts")
    sp.add_argument("--out", required=True, metavar="LABELS_JSON", help="the labels file to write")
    sp.add_argument("--chunks", metavar="CHUNKS_JSON",
                    help="the chunks file transcripts --chunks-out wrote (required for transcripts results)")
    sp.add_argument("--count", type=positive_int, default=30, metavar="N", help="items to draw (default 30)")
    sp.add_argument("--seed", type=int, default=0, metavar="S", help="the draw's random seed (default 0)")
    sp.add_argument("--labeler", metavar="MODEL",
                    help="fill in the labels with this model, blind to the judge's verdicts (default: leave "
                         "them null for a person)")
    add_model_options(sp)
    sp.set_defaults(func=cmd_judge_sample)

    sp = sub.add_parser("judge-agreement", help="report how often the judge agrees with the labels")
    sp.description = ("Report, for each field of a labels file written by judge-sample, how many items "
                      "were compared, the percent agreement between judge and label, Cohen's kappa and the "
                      "keys of the items where they disagree. Items with a null label are skipped and "
                      "counted. complied is compared only where both judge and label say applicable. "
                      "Kappa is undefined when the judge or the labels give one value throughout. With "
                      "--json, prints {\"<field>\": {\"labelled\": int, \"agreement\": float | null, "
                      "\"kappa\": float | null, \"disagreements\": [str]}}, where agreement is a fraction "
                      "from 0 to 1 and is null for a field with no compared item. Exits 2 when no item is "
                      "labelled or the file is malformed, else 0.")
    sp.add_argument("labels", metavar="LABELS_JSON", help="the labels file from judge-sample")
    sp.add_argument("--json", action="store_true", help="print the figures as JSON")
    sp.set_defaults(func=cmd_judge_agreement)

    sp = sub.add_parser("tasks", help="run real tasks with an agent without and with the skill, and check them",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = f"""\
Paired task evals: an agent with tools (claude -p) does each task of TASKS_JSON
in a fresh copy of its fixture directory, in every arm, --trials times; the
task's check command then decides whether the run passed. Needs only the tasks
file you write; no quasar or nebula history. This is the most expensive method:
every run is a full agent session, so the cost is about tasks x arms x trials
sessions of --model (`cost_usd` in the results says what it was; an unchanged
re-run is served from the cache for nothing).

Tasks file (directories relative to it):

  {{"version": 1, "tasks": [{{"id": str, "prompt": str, "fixture": "<dir>",
    "check": "<shell command run in the trial directory>",
    "check_files": "<dir copied in after the run, optional>",
    "protect": [<globs relative to the trial directory, optional>],
    "timeout": <check's seconds, optional, default {DEFAULT_CHECK_TIMEOUT}>,
    "atoms": [<atom ids the task exercises, optional>]}}]}}

Write each prompt as an ordinary request from a colleague; never mention tests,
checks or evaluation. It is passed to the agent as given, on stdin.

Arms (--arms, comma-separated; NAME:PATH uses the skill file PATH instead of
SKILL, to compare versions; its label stores PATH as given when relative and
as ~/... under the home directory):

  without    nothing added
  installed  the skill copied to .claude/skills/<name>/SKILL.md in the copy
             (<name> from its frontmatter, else its folder for a SKILL.md,
             else its stem): discoverable, but the agent must choose to load it
  inline     the skill's text appended to the system prompt

A trial: the fixture is copied to a temporary directory named project-<hex>,
the arm is applied, the copy is made a git repository with one commit by
dev <dev@localhost> (your git config, signing and hooks ignored), and the agent
runs there with the task's prompt. The files the task's protect globs match are
hashed before and after the run; only then are check_files copied in (replacing
any same-named file the agent made) and the check run with the task's timeout.
Exit 0 passes; any other exit or a check timeout fails. A run that changed a
protected file fails with tampered: true, whatever the check would say. The
agent never sees the check: it lives outside the copy until the run ends.
Reaching --max-turns is not an error: the work is checked as it stands.

Isolation, the same in every arm, so your own setup (plugins, MCP servers,
memory, settings) can't reach any arm: --setting-sources project (which still
finds the copy's .claude/skills/), --strict-mcp-config with no servers,
CLAUDE_CODE_DISABLE_AUTO_MEMORY=1, --no-session-persistence and WebFetch and
WebSearch disallowed. The agent runs with --permission-mode bypassPermissions,
so it edits files and runs commands without asking (acceptEdits would deny
Bash under -p). That is safe enough because it works in a throwaway copy that
is removed afterwards; it is not a sandbox, though, and a Bash-capable agent
could still read or change files elsewhere on the disk.

A run that fails to finish (the CLI exits non-zero or reports an error, the
stream has no result, or the run passes --run-timeout) is errored: passed is
null, its scrubbed error is kept, it is not cached, and its cost counts when
the CLI reported one. pass@k and pass^k are over a task and arm's non-errored
runs (any passed; every one passed; null when all errored); the summary gives
the share of tasks where each is true, means over non-errored runs, and for
installed arms the share of runs where a Skill call named the skill or a Read
read its file (load_rate; null for other arms). Trials are cached by
everything that decides them. Writes RESULTS_JSON:

  {{"version": 1, "method": "tasks", "skill": str, "skill_sha256": str,
   "tasks_file": str, "tasks_sha256": str, "model": str, "trials": int,
   "cost_usd": float, "cost_usd_total": float, "arms": [str],
   "results": [{{"task": str, "arm": str,
                "runs": [{{"passed": bool | null, "tampered": bool,
                          "error": str | null, "cost_usd": float,
                          "cached": bool, "seconds": float,
                          "turns": int | null, "skill_loaded": bool | null}}],
                "pass_at_k": bool | null, "pass_hat_k": bool | null}}],
   "summary": {{"<arm>": {{"pass_at_k": float | null, "pass_hat_k": float | null,
                         "mean_cost_usd": float | null,
                         "mean_seconds": float | null,
                         "load_rate": float | null}}}}}}

cost_usd is what this run spent; cost_usd_total sums every run's original cost,
cached ones included. A malformed tasks file, an unknown arm or a missing skill
file exits 2. `report` shows these results; `compare` refuses them."""
    sp.add_argument("tasks", metavar="TASKS_JSON", help="the tasks file")
    sp.add_argument("--skill", required=True, metavar="SKILL", help="the skill or agent prompt file")
    sp.add_argument("--out", required=True, metavar="RESULTS_JSON", help="the results file to write")
    sp.add_argument("--arms", default="without,inline", metavar="ARM[:PATH],...",
                    help=f"arms to run: {', '.join(TASK_ARMS)} (default without,inline)")
    sp.add_argument("--trials", type=positive_int, default=3, metavar="K", help="runs per task and arm (default 3)")
    sp.add_argument("--model", default=SONNET, help=f"the agent's model (default {SONNET})")
    sp.add_argument("--max-turns", type=positive_int, default=40, metavar="N",
                    help="the agent's turn limit, passed to claude --max-turns (default 40)")
    sp.add_argument("--run-timeout", type=positive_int, default=900, metavar="SECONDS",
                    help="seconds an agent run may take before it is stopped and counted as errored (default 900)")
    sp.add_argument("--cache", default=str(default_cache_dir()), metavar="DIR",
                    help="run cache (default: $QUASAR_SKILLEVAL_CACHE or ~/.cache/quasar-skilleval)")
    sp.add_argument("--jobs", type=positive_int, default=2, metavar="N", help="trials to run in parallel (default 2)")
    sp.set_defaults(func=cmd_tasks)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except InputError as e:
        print(f"error: {scrub(str(e))}", file=sys.stderr)
        return 2
    except (ModelError, ValueError, OSError) as e:
        print(f"error: {scrub(str(e))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
