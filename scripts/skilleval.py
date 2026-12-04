#!/usr/bin/env python3
"""Skill evaluation: measure what a skill teaches a model, atom by atom.

A skill file is split into atoms (one idea each, as a question and the answer
the skill implies). Later stages ask a small model each question without and
with the skill in context and judge both answers, so every atom is classified
as redundant, harmful, novel or ineffective. Atoms can also be asked as
scenarios: a moment in an agent's work where the atom's rule should apply,
judged by the action the model proposes. Mutation tests check the eval itself:
they break an atom's lines on purpose and count how often a probe notices.

Models are called through the Claude Code CLI in print mode (`claude -p`), and
every call is cached on disk. Only the Python standard library is used. Run
`skilleval.py --help` for commands.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, NamedTuple

OUTCOMES = ("redundant", "harmful", "novel", "ineffective")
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
    fails validation: such a reply is never cached, and a cached one is asked again. That
    ModelError's cost_usd is what the call spent.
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
            e.cost_usd = result["cost_usd"]
            raise
    if path is not None:
        write_atomic(path, json.dumps(result))
    return {**result, "cached": False}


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
    """text with the repository path (when given) as . and the home directory as ~."""
    for root, short in ((repo, "."), (Path.home(), "~")):
        if root is None:
            continue
        root = str(root).rstrip(os.sep)
        if root:
            text = re.sub(re.escape(root) + r"(?![A-Za-z0-9_.-])", short, text)
    return text


def outcome(without_pass: bool, with_pass: bool) -> str:
    """The atom's outcome from whether each arm passes (see OUTCOMES)."""
    if without_pass:
        return "redundant" if with_pass else "harmful"
    return "novel" if with_pass else "ineffective"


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
    """Read and validate an atoms file; raises ValueError saying what is malformed."""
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
    seen = set()
    for i, atom in enumerate(doc["atoms"]):
        problem = atom_problem(atom)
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


def probe(skill: Path, atoms_path: Path, *, answerer: str, judge: str, samples: int,
          cache_dir: Path | None, jobs: int, scenarios_path: Path | None = None,
          context_path: Path | None = None) -> dict:
    """Ask every atom in both arms, judge every answer, and classify each atom; the results document.

    With scenarios_path, only the atoms with a scenario are asked, as their situations, and judged
    against the required action. With context_path, its text opens the answerer's system prompt in
    both arms. Raises InputError when the scenarios were not made from these atoms.
    """
    doc = load_atoms(atoms_path)
    text = skill.read_text()
    atoms_sha256 = sha256_file(atoms_path)
    context = None if context_path is None else context_path.read_text().rstrip()
    if scenarios_path is None:
        method, base_system, judge_system = "question", ANSWER_SYSTEM, JUDGE_SYSTEM
        items = [(atom, atom["question"], judge_prompt, atom) for atom in doc["atoms"]]
    else:
        method, base_system, judge_system = "scenario", SCENARIO_SYSTEM, SCENARIO_JUDGE_SYSTEM
        scenarios = load_scenarios(scenarios_path)
        if scenarios["atoms_sha256"] != atoms_sha256:
            raise InputError(f"{scenarios_path} was not made from {atoms_path} (its atoms_sha256 "
                             "differs from the atoms file's hash)")
        by_id = {sc["id"]: sc for sc in scenarios["scenarios"]}
        unknown = sorted(set(by_id) - {a["id"] for a in doc["atoms"]})
        if unknown:
            raise InputError(f"{scenarios_path}: scenario id(s) {', '.join(unknown)} are not in {atoms_path}")
        items = [(atom, scenario_prompt(by_id[atom["id"]]), scenario_judge_prompt, by_id[atom["id"]])
                 for atom in doc["atoms"] if atom["id"] in by_id]
    systems = {arm: arm_system(arm, text, base=base_system, context=context) for arm in ARMS}
    asks = [(item, arm, n) for item in items for arm in ARMS for n in range(samples)]

    def guarded(func):
        def run(call):
            try:
                return func(call)
            except ModelError as e:
                raise ModelError(f"atom {call[0][0]['id']}: {e}", e.cost_usd) from None
        return run

    @guarded
    def ask(call):
        (_, prompt, _, _), arm, n = call
        return call_model(answerer, systems[arm], prompt, cache_dir=cache_dir, sample=n)

    answers = parallel(ask, asks, jobs)

    @guarded
    def grade(call):
        (_, _, make_prompt, target), n, answer = call
        return call_model(judge, judge_system, make_prompt(target, answer), JUDGE_SCHEMA,
                          cache_dir=cache_dir, sample=n, validate=judge_verdict)

    grades = parallel(grade, [(item, n, r["text"]) for (item, _, n), r in zip(asks, answers)], jobs)
    cost = sum(r["cost_usd"] for r in answers) + sum(g["cost_usd"] for g in grades)

    by_key = {(item[0]["id"], arm, n): (r["text"], g["data"])
              for (item, arm, n), r, g in zip(asks, answers, grades)}
    entries = []
    for atom, *_ in items:
        entry = {"id": atom["id"]}
        for arm in ARMS:
            got = [by_key[(atom["id"], arm, n)] for n in range(samples)]
            entry[arm] = {"answers": [t for t, _ in got],
                          "lenient": [v["lenient"] for _, v in got],
                          "strict": [v["strict"] for _, v in got],
                          "reasons": [v["reason"] for _, v in got]}
        entry["outcome"] = atom_outcomes(entry)
        entries.append(entry)
    return {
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
        "answerer": answerer,
        "judge": judge,
        "samples": samples,
        "cost_usd": round(cost, 6),
        "atoms": entries,
    }


def cmd_probe(args) -> int:
    skill = Path(args.skill)
    if not skill.is_file():
        print(f"error: {skill}: no such file", file=sys.stderr)
        return 1
    doc = probe(skill, Path(args.atoms), answerer=args.answerer, judge=args.judge,
                samples=args.samples, cache_dir=Path(args.cache), jobs=args.jobs,
                scenarios_path=None if args.scenarios is None else Path(args.scenarios),
                context_path=None if args.context is None else Path(args.context))
    write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    counts = {o: 0 for o in OUTCOMES}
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
URGENCY = ("harmful", "ineffective", "novel", "redundant")
MARKERS = {"harmful": "H", "ineffective": "I", "novel": "N", "redundant": "R", None: "·"}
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
    if not isinstance(doc["atoms"], list):
        return "'atoms' is not a list"
    seen = set()
    for i, atom in enumerate(doc["atoms"], 1):
        if not isinstance(atom, dict) or not isinstance(atom.get("id"), str) or not atom["id"]:
            return f"atom {i} is not an object with a non-empty string id"
        if atom["id"] in seen:
            return f"atom id {atom['id']!r} is used more than once"
        seen.add(atom["id"])
        for arm in ARMS:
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


def atom_outcomes(result_atom: dict) -> dict:
    """{"lenient": outcome, "strict": outcome}, recomputed from the verdict lists."""
    return {mode: outcome(arm_passes(result_atom["without"][mode]), arm_passes(result_atom["with"][mode]))
            for mode in ("lenient", "strict")}


def outcome_counts(results: dict) -> dict:
    counts = {mode: dict.fromkeys(OUTCOMES, 0) for mode in ("lenient", "strict")}
    for a in results["atoms"]:
        for mode, o in atom_outcomes(a).items():
            counts[mode][o] += 1
    return counts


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
    return f"{asked}; {padded}"


def report_markdown(results: dict, atoms_doc: dict, items: dict, view) -> str:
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
    out += [f"| {o} | {counts['lenient'][o]} | {counts['strict'][o]} |" for o in OUTCOMES]
    harmful = [a for a in results["atoms"] if "harmful" in outcomes[a["id"]].values()]
    ineffective = [a for a in results["atoms"]
                   if outcomes[a["id"]]["strict"] == "ineffective" and a not in harmful]
    for heading, chosen in (("## Harmful atoms", harmful), ("## Ineffective atoms", ineffective)):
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
        out.append("Markers by strict outcome: H harmful, I ineffective, N novel, R redundant, · uncovered.")
        out.append("")
        width = len(str(len(text)))
        body = [f"{n:>{width}} {MARKERS[o]} {line}".rstrip() for n, (line, o) in enumerate(zip(text, line_os), 1)]
        fence = fence_for(body)
        out += [fence, *body, fence]
    return "\n".join(out) + "\n"


HTML_COLOURS = {"harmful": "#f8c4c4", "ineffective": "#f8e3b0", "novel": "#c8ecc8",
                "redundant": "#dde3ea", None: "#ffffff"}


def report_html(results: dict, view) -> str:
    esc = html.escape
    counts = outcome_counts(results)
    css = "\n".join(
        ["body{font-family:system-ui,sans-serif;margin:2em;color:#222}",
         "table{border-collapse:collapse}td,th{border:1px solid #bbb;padding:.2em .6em;text-align:right}",
         "th:first-child,td:first-child{text-align:left}",
         ".skill{font-family:ui-monospace,monospace;font-size:13px;border:1px solid #bbb}",
         ".l{white-space:pre-wrap;padding:0 .5em}.n{color:#777;display:inline-block;width:4em}",
         ".m{display:inline-block;width:1.5em;font-weight:bold}",
         ".legend span{display:inline-block;padding:.1em .6em;margin-right:.4em;border:1px solid #bbb}"]
        + [f".{o or 'uncovered'}{{background:{c}}}" for o, c in HTML_COLOURS.items()])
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
              for o in OUTCOMES]
    parts += ["</table>", "<h2>Per-line view</h2>"]
    if isinstance(view, str):
        parts.append(f"<p>{esc(view)}</p>")
    else:
        parts.append('<div class="legend">Strict outcome: '
                     + "".join(f'<span class="{o or "uncovered"}">{MARKERS[o]} {o or "uncovered"}</span>'
                               for o in (*URGENCY, None))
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
    sys.stdout.write(report_markdown(results, atoms_doc, items, view))
    if args.html:
        write_atomic(Path(args.html), report_html(results, view))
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


def compare_probe(base: dict, new: dict, args) -> int:
    """compare for question and scenario probes."""
    if base["atoms_sha256"] != new["atoms_sha256"]:
        raise InputError(f"{args.base} and {args.new} were probed with different atoms "
                         "(their atoms_sha256 differ), so they can't be compared")
    _, items = asked_items(new, args.new)
    if [a["id"] for a in base["atoms"]] != list(items):
        raise InputError(f"{args.base}: its atoms don't match the atoms in {new['atoms_file']}")
    if args.skill is not None:
        if not Path(args.skill).is_file():
            raise InputError(f"--skill {args.skill}: no such file")
        if sha256_file(args.skill) != new["skill_sha256"]:
            raise InputError(f"{args.new} is stale: {args.skill} has changed since it was probed "
                             "(its hash differs from skill_sha256)")
    waivers = load_waivers(args.waivers, set(items))

    base_by_id = {a["id"]: a for a in base["atoms"]}
    regressions = [a for a in new["atoms"]
                   if arm_passes(base_by_id[a["id"]]["with"]["strict"]) and not arm_passes(a["with"]["strict"])]
    harmful = [a for a in new["atoms"] if "harmful" in atom_outcomes(a).values()]
    base_counts, new_counts = outcome_counts(base), outcome_counts(new)

    out = [f"# Compare {args.base} → {args.new}", "",
           f"Words: {base['skill_words']} → {new['skill_words']}", "",
           "## Outcome counts", "",
           "| outcome | base lenient | base strict | new lenient | new strict |",
           "| --- | ---: | ---: | ---: | ---: |"]
    out += [f"| {o} | {base_counts['lenient'][o]} | {base_counts['strict'][o]} | "
            f"{new_counts['lenient'][o]} | {new_counts['strict'][o]} |" for o in OUTCOMES]

    unwaived_regressions = [a for a in regressions if a["id"] not in waivers]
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

    out += ["", "## Waived atoms", ""]
    if not waivers:
        out.append("None.")
    for atom_id, reason in waivers.items():
        notes = [label for label, chosen in (("regression", regressions), ("harmful", harmful))
                 if any(a["id"] == atom_id for a in chosen)]
        status = f" (waived {' and '.join(notes)})" if notes else " (nothing to waive in this run)"
        out.append(f"- {atom_id}{status}: {indented(reason, '  ')}")

    failures = []
    if unwaived_regressions:
        failures.append(f"{len(unwaived_regressions)} regression(s)")
    if args.no_harmful and unwaived_harmful:
        failures.append(f"{len(unwaived_harmful)} harmful atom(s) with --no-harmful")
    out += ["", "## Result", "",
            f"FAIL: {', '.join(failures)}." if failures else "PASS: nothing the base taught was lost."]
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if failures else 0


def cmd_compare(args) -> int:
    base = load_results(args.base)
    new = load_results(args.new)
    for field in ("method", "context_sha256", "scenarios_sha256"):
        if base.get(field) != new.get(field):
            raise InputError(f"{args.base} and {args.new} differ in {field} ({base.get(field)!r} vs "
                             f"{new.get(field)!r}), so they can't be compared")
    compare = RESULTS_KINDS[new["method"]].compare
    if compare is None:
        raise InputError(f"compare does not support results of method {new['method']!r}")
    return compare(base, new, args)


class ResultsKind(NamedTuple):
    """How report and compare handle the results of one method (see RESULTS_KINDS)."""
    validate: Callable[[dict], str | None]          # the document's problem, or None
    report: Callable[[dict, argparse.Namespace], int]
    compare: Callable[[dict, dict, argparse.Namespace], int] | None   # None: compare exits 2
    defaults: dict = {}                             # optional fields' values when absent


PROBE_DEFAULTS = {"context_sha256": None, "scenarios_file": None, "scenarios_sha256": None}

# The one place results documents are told apart: method name to kind. A document with no
# method is a question probe's.
RESULTS_KINDS: dict[str, ResultsKind] = {
    method: ResultsKind(results_problem, report_probe, compare_probe, PROBE_DEFAULTS) for method in METHODS
}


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
    """The skill with only the atom's lines rewritten by a model to state a wrong rule, same count."""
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

    reply = call_model(model, CONTRADICT_SYSTEM, contradict_prompt(text, atom, old), CONTRADICT_SCHEMA,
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
    mutant, cost = make_mutant(text, atom, args.kind, filler=filler, model=args.model,
                               cache_dir=Path(args.cache))
    out = Path(args.out)
    write_mutant(out, mutant, mutation_sidecar(skill, atoms_path, atom["id"], args.kind, filler_path, cost))
    first, last = atom["lines"]
    same = " (identical to the original)" if mutant == text else ""
    print(f"mutate: {args.kind} {atom['id']} (lines {first}-{last}) -> {stored_path(out)}{same}, "
          f"cost ${cost:.4f}")
    return 0


def with_passes(results: dict) -> dict[str, bool]:
    """Per atom id, whether its with-skill arm passes strict."""
    return {a["id"]: arm_passes(a["with"]["strict"]) for a in results["atoms"]}


def mutation_test(skill: Path, atoms_path: Path, *, kinds: list[str], count: int, seed: int,
                  filler_path: Path | None, model: str, keep: Path | None, probe_options: dict) -> dict:
    """Probe the skill, mutate `count` catchable atoms in every kind, probe each mutant; the summary
    document. Raises InputError on stale or malformed input."""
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
                mutant, spent = make_mutant(text, by_id[atom_id], kind, filler=filler, model=model,
                                            cache_dir=cache_dir)
                cost += spent
                if mutant == text:
                    summary[kind]["skipped"] += 1
                    continue
                path = work / f"{atom_id}-{kind}{skill.suffix}"
                write_mutant(path, mutant, mutation_sidecar(skill, atoms_path, atom_id, kind, filler_path, spent))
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
                })
                summary[kind]["total"] += 1
                summary[kind]["caught"] += caught
    summary["all"] = {field: sum(summary[k][field] for k in kinds) for field in ("caught", "total", "skipped")}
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
                        keep=None if args.keep is None else Path(args.keep), probe_options=probe_options)
    if not doc["catchable"]:
        print(f"error: no atom passes strict in the with-skill arm of {stored_path(skill)}, so no "
              "mutation can be caught", file=sys.stderr)
        return 1
    write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    print(f"mutation-test: method {doc['method']}, {doc['catchable']} catchable atom(s), "
          f"{len({m['atom'] for m in doc['mutants']})} mutated, cost ${doc['cost_usd']:.4f}")
    print(mutation_table(doc, kinds))
    return 0


def positive_int(raw: str) -> int:
    n = int(raw)
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {n}")
    return n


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
                      "and counted. Writes DIR/atoms.json.")
    sp.add_argument("skill", metavar="SKILL", help="the skill or prompt file to split")
    sp.add_argument("--out", required=True, metavar="DIR", help="directory to write atoms.json in")
    sp.add_argument("--count", type=positive_int, default=25, help="about how many atoms to ask for (default 25)")
    sp.add_argument("--model", default="sonnet", help="atomizer and leak-check model (default sonnet)")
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
    sp.add_argument("--model", default="sonnet", help="scenario writer and leak-check model (default sonnet)")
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
                      "in both arms. The results store method, context_sha256, scenarios_file and "
                      "scenarios_sha256. Exits 2 if the scenarios were not made from ATOMS_JSON. "
                      "Writes RESULTS_JSON only when every call succeeded.")
    sp.add_argument("skill", metavar="SKILL",
                    help="the skill file to probe (may be an edited version of the atomized one)")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="RESULTS_JSON", help="the results file to write")
    sp.add_argument("--answerer", default="haiku", help="model that answers the questions (default haiku)")
    sp.add_argument("--judge", default="sonnet", help="model that grades the answers (default sonnet)")
    sp.add_argument("--samples", type=positive_int, default=1, metavar="N",
                    help="answers per arm per atom; an arm passes by strict majority (default 1)")
    sp.add_argument("--scenarios", metavar="SCENARIOS_JSON",
                    help="ask the scenarios from this file (written by scenarios) instead of the questions")
    sp.add_argument("--context", metavar="FILE",
                    help="put this file's text before the answerer's system prompt in both arms, so "
                         "the skill has to hold its own among other instructions")
    add_model_options(sp)
    sp.set_defaults(func=cmd_probe)

    sp = sub.add_parser("report", help="show outcomes per atom and per skill line")
    sp.description = ("Print a Markdown report of a probe's results: a summary with the method, "
                      "outcome counts, the harmful and ineffective atoms with what was asked and "
                      "their answers, and the skill's lines marked by strict outcome. Exits 2 if the "
                      "results, their atoms file or their scenarios file are malformed, missing or "
                      "stale, or the results' method is unknown.")
    sp.add_argument("results", metavar="RESULTS_JSON", help="results.json written by probe")
    sp.add_argument("--skill", metavar="FILE",
                    help="the file to annotate per line (default: the atoms file's skill)")
    sp.add_argument("--html", metavar="OUT", help="also write a self-contained HTML report to OUT")
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("compare", help="check that an edited skill still teaches what the base taught")
    sp.description = ("Compare two probes of the same atoms, asked the same way (same method, "
                      "context file and scenarios file). A regression is an atom whose "
                      "with-skill arm passes strict in BASE and fails strict in NEW. Exits 1 on any "
                      "unwaived regression (or, with --no-harmful, any unwaived harmful atom in NEW), "
                      "2 on malformed, mismatched or stale inputs, else 0.")
    sp.add_argument("base", metavar="BASE_JSON", help="results.json of the original skill")
    sp.add_argument("new", metavar="NEW_JSON", help="results.json of the edited skill")
    sp.add_argument("--skill", metavar="FILE",
                    help="the edited skill; exit 2 if it changed since NEW was probed")
    sp.add_argument("--no-harmful", action="store_true",
                    help="also fail when NEW has an unwaived harmful atom (lenient or strict)")
    sp.add_argument("--waivers", metavar="FILE",
                    help="JSON object of atom id to reason; waived atoms don't fail the comparison "
                         "(a missing file means no waivers)")
    sp.set_defaults(func=cmd_compare)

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
              is an error and is not cached.

Probe the mutant with the original atoms (`probe MUTANT --atoms ATOMS_JSON`)
and compare it with the original's results. Exits 2 if SKILL's hash differs
from the atoms' skill_sha256 (the line ranges would point at other text), or
on an unknown --atom or --kind. Writes the mutant to FILE and a sidecar
FILE.mutation.json:

  {"version": 1, "original": str, "original_sha256": str, "atoms_sha256": str,
   "atom": str, "kind": str, "filler_sha256": str | null, "cost_usd": float}

Paths are stored as given when relative and as ~/... when under the home
directory."""
    sp.add_argument("skill", metavar="SKILL", help="the skill file the atoms were made from")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--atom", required=True, metavar="ID", help="the id of the atom to break")
    sp.add_argument("--kind", required=True, metavar="KIND", help="delete, bury or contradict")
    sp.add_argument("--filler", metavar="FILE", help="text to bury the atom's lines under (kind bury)")
    sp.add_argument("--model", default="sonnet", help="model that rewrites lines for contradict (default sonnet)")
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
probe noticed. A mutant identical to the original is skipped and counted.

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
the atom's strict outcomes. With --keep DIR, the original's probe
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
    sp.add_argument("--model", default="sonnet", help="model that rewrites lines for contradict (default sonnet)")
    sp.add_argument("--keep", metavar="DIR", help="keep the mutants, their sidecars and all probe results here")
    sp.add_argument("--answerer", default="haiku", help="probe answerer model (default haiku)")
    sp.add_argument("--judge", default="sonnet", help="probe judge model (default sonnet)")
    sp.add_argument("--samples", type=positive_int, default=1, metavar="N",
                    help="answers per arm per atom; an arm passes by strict majority (default 1)")
    sp.add_argument("--scenarios", metavar="SCENARIOS_JSON",
                    help="probe with the scenarios from this file instead of the questions")
    sp.add_argument("--context", metavar="FILE", help="put this file's text before the answerer's system prompt")
    add_model_options(sp)
    sp.set_defaults(func=cmd_mutation_test)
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
