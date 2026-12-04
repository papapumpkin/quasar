#!/usr/bin/env python3
"""Skill evaluation: measure what a skill teaches a model, atom by atom.

A skill file is split into atoms (one idea each, as a question and the answer
the skill implies). Later stages ask a small model each question without and
with the skill in context and judge both answers, so every atom is classified
as redundant, harmful, novel or ineffective.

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
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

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

JUDGE_SYSTEM = """\
You grade an answer to a knowledge question against the expected answer. Give two verdicts:
- lenient: true when the answer gets the general idea of the expected answer right.
- strict: true only when every concrete detail in the expected answer (names, values,
  flags, commands, paths, steps and their order) is present and correct in the answer.
Extra correct detail does not fail an answer; a wrong or missing detail fails strict.
Give a one-sentence reason."""

ARMS = ("without", "with")
RESULTS_VERSION = 1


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
        "skill": str(skill),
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


def arm_system(arm: str, skill_text: str) -> str:
    """The answerer's system prompt: the two arms differ only by the skill text."""
    if arm == "without":
        return ANSWER_SYSTEM
    return (f"{ANSWER_SYSTEM}\n\nUse the skill below, written for an AI agent, when it bears on "
            f"the question.\n\n<skill>\n{skill_text}\n</skill>")


def judge_prompt(atom: dict, answer: str) -> str:
    return (f"Question: {atom['question']}\n"
            f"Expected answer: {atom['answer']}\n"
            f"Given answer: {answer}\n")


def judge_verdict(data: dict) -> dict:
    """The judge's structured reply, checked; raises ModelError when a field is missing or mistyped."""
    for field, kind in (("lenient", bool), ("strict", bool), ("reason", str)):
        if not isinstance(data.get(field), kind):
            raise ModelError(f"the judge's reply has no {kind.__name__} '{field}': "
                             f"{json.dumps(data)[:200]}")
    return data


def probe(skill: Path, atoms_path: Path, *, answerer: str, judge: str, samples: int,
          cache_dir: Path | None, jobs: int) -> dict:
    """Ask every atom in both arms, judge every answer, and classify each atom; the results document."""
    doc = load_atoms(atoms_path)
    text = skill.read_text()
    atoms = doc["atoms"]
    systems = {arm: arm_system(arm, text) for arm in ARMS}
    asks = [(atom, arm, n) for atom in atoms for arm in ARMS for n in range(samples)]

    def guarded(func):
        def run(item):
            try:
                return func(item)
            except ModelError as e:
                raise ModelError(f"atom {item[0]['id']}: {e}", e.cost_usd) from None
        return run

    @guarded
    def ask(item):
        atom, arm, n = item
        return call_model(answerer, systems[arm], atom["question"], cache_dir=cache_dir, sample=n)

    answers = parallel(ask, asks, jobs)

    @guarded
    def grade(item):
        atom, n, answer = item
        return call_model(judge, JUDGE_SYSTEM, judge_prompt(atom, answer), JUDGE_SCHEMA,
                          cache_dir=cache_dir, sample=n, validate=judge_verdict)

    grades = parallel(grade, [(a, n, r["text"]) for (a, _, n), r in zip(asks, answers)], jobs)
    cost = sum(r["cost_usd"] for r in answers) + sum(g["cost_usd"] for g in grades)

    by_key = {(a["id"], arm, n): (r["text"], g["data"])
              for (a, arm, n), r, g in zip(asks, answers, grades)}
    entries = []
    for atom in atoms:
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
        "skill": str(skill),
        "skill_sha256": sha256_file(skill),
        "skill_words": len(text.split()),
        "atoms_file": str(atoms_path),
        "atoms_sha256": sha256_file(atoms_path),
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
                samples=args.samples, cache_dir=Path(args.cache), jobs=args.jobs)
    write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    counts = {o: 0 for o in OUTCOMES}
    for entry in doc["atoms"]:
        counts[entry["outcome"]["strict"]] += 1
    print(f"probe: {len(doc['atoms'])} atoms, strict: "
          + ", ".join(f"{n} {o}" for o, n in counts.items())
          + f", cost ${doc['cost_usd']:.4f}")
    return 0


class InputError(Exception):
    """An input file is malformed, missing or stale; the command exits 2."""


RESULTS_KEYS = ("version", "skill", "skill_sha256", "skill_words", "atoms_file", "atoms_sha256",
                "answerer", "judge", "samples", "cost_usd", "atoms")
ARM_LISTS = ("answers", "lenient", "strict", "reasons")
URGENCY = ("harmful", "ineffective", "novel", "redundant")
MARKERS = {"harmful": "H", "ineffective": "I", "novel": "N", "redundant": "R", None: "·"}


def is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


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
    """Read and validate a results file; raises InputError saying what is wrong."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise InputError(f"{path}: can't read results ({e.strerror or e})") from None
    except ValueError as e:
        raise InputError(f"{path}: not valid JSON ({e})") from None
    problem = results_problem(doc)
    if problem:
        raise InputError(f"{path}: malformed results: {problem}")
    return doc


def atoms_for(results: dict, results_path) -> dict:
    """The atoms document a results file was probed with, checked against its stored hash.

    Raises InputError when the atoms file is missing, stale or malformed, or doesn't hold
    exactly the results' atoms.
    """
    path = Path(results["atoms_file"])
    if not path.is_file():
        raise InputError(f"atoms file {path} (named by {results_path}) is missing")
    if sha256_file(path) != results["atoms_sha256"]:
        raise InputError(f"atoms file {path} has changed since {results_path} was probed "
                         "(its hash differs from atoms_sha256)")
    try:
        atoms = load_atoms(path)
    except ValueError as e:
        raise InputError(str(e)) from None
    ids = [a["id"] for a in atoms["atoms"]]
    if [a["id"] for a in results["atoms"]] != ids:
        raise InputError(f"{results_path}: its atoms don't match the atoms in {path}")
    return atoms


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
    return text, line_outcomes(atoms_doc["atoms"], strict, len(text))


def indented(text: str, prefix: str) -> str:
    lines = text.strip().splitlines() or [""]
    return lines[0] + "".join(f"\n{prefix}{line}" for line in lines[1:])


def arm_markdown(label: str, arm: dict) -> list[str]:
    out = [f"- {label}:"]
    for i, (answer, ok) in enumerate(zip(arm["answers"], arm["strict"]), 1):
        out.append(f"  {i}. strict {'pass' if ok else 'fail'}: {indented(answer, '     ')}")
    return out


def atom_markdown(atom: dict, result_atom: dict) -> list[str]:
    o = atom_outcomes(result_atom)
    first, last = atom["lines"]
    span = f"line {first}" if first == last else f"lines {first}-{last}"
    return [
        f"### {atom['id']} ({atom['kind']}, {span})",
        "",
        f"- Outcome: lenient {o['lenient']}, strict {o['strict']}",
        f"- Question: {indented(atom['question'], '  ')}",
        f"- Expected answer: {indented(atom['answer'], '  ')}",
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


def report_markdown(results: dict, atoms_doc: dict, view) -> str:
    by_id = {a["id"]: a for a in atoms_doc["atoms"]}
    outcomes = {a["id"]: atom_outcomes(a) for a in results["atoms"]}
    counts = outcome_counts(results)
    out = ["## Summary", "", f"- Skill probed: {results['skill']}"]
    if atoms_doc["skill"] != results["skill"]:
        out.append(f"- Skill atomized: {atoms_doc['skill']}")
    out += [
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
            out += atom_markdown(by_id[a["id"]], a)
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


def report_html(results: dict, atoms_doc: dict, view) -> str:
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


def cmd_report(args) -> int:
    results = load_results(args.results)
    atoms_doc = atoms_for(results, args.results)
    strict = {a["id"]: atom_outcomes(a)["strict"] for a in results["atoms"]}
    view = annotated_lines(atoms_doc, Path(args.skill or atoms_doc["skill"]), strict)
    sys.stdout.write(report_markdown(results, atoms_doc, view))
    if args.html:
        write_atomic(Path(args.html), report_html(results, atoms_doc, view))
    return 0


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


def cmd_compare(args) -> int:
    base = load_results(args.base)
    new = load_results(args.new)
    if base["atoms_sha256"] != new["atoms_sha256"]:
        raise InputError(f"{args.base} and {args.new} were probed with different atoms "
                         "(their atoms_sha256 differ), so they can't be compared")
    atoms_doc = atoms_for(new, args.new)
    if [a["id"] for a in base["atoms"]] != [a["id"] for a in atoms_doc["atoms"]]:
        raise InputError(f"{args.base}: its atoms don't match the atoms in {new['atoms_file']}")
    if args.skill is not None:
        if not Path(args.skill).is_file():
            raise InputError(f"--skill {args.skill}: no such file")
        if sha256_file(args.skill) != new["skill_sha256"]:
            raise InputError(f"{args.new} is stale: {args.skill} has changed since it was probed "
                             "(its hash differs from skill_sha256)")
    by_id = {a["id"]: a for a in atoms_doc["atoms"]}
    waivers = load_waivers(args.waivers, set(by_id))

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
        atom = by_id[a["id"]]
        out += [f"### {a['id']}", "",
                f"- Question: {indented(atom['question'], '  ')}",
                f"- Expected answer: {indented(atom['answer'], '  ')}",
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
                   f"{indented(by_id[a['id']]['question'], '  ')}")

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

    sp = sub.add_parser("probe", help="ask each atom without and with the skill, judge, classify")
    sp.description = ("Ask the answerer every atom's question in two arms, without and with the "
                      "skill in its system prompt, --samples times each; the judge grades every "
                      "answer leniently and strictly in one call. An arm passes an atom when a "
                      "strict majority of its samples pass, and each atom gets an outcome per "
                      "mode: redundant, harmful, novel or ineffective. Writes RESULTS_JSON only "
                      "when every call succeeded.")
    sp.add_argument("skill", metavar="SKILL",
                    help="the skill file to probe (may be an edited version of the atomized one)")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="RESULTS_JSON", help="the results file to write")
    sp.add_argument("--answerer", default="haiku", help="model that answers the questions (default haiku)")
    sp.add_argument("--judge", default="sonnet", help="model that grades the answers (default sonnet)")
    sp.add_argument("--samples", type=positive_int, default=1, metavar="N",
                    help="answers per arm per atom; an arm passes by strict majority (default 1)")
    add_model_options(sp)
    sp.set_defaults(func=cmd_probe)

    sp = sub.add_parser("report", help="show outcomes per atom and per skill line")
    sp.description = ("Print a Markdown report of a probe's results: a summary, outcome counts, the "
                      "harmful and ineffective atoms with their answers, and the skill's lines marked "
                      "by strict outcome. Exits 2 if the results or their atoms file are malformed, "
                      "missing or stale.")
    sp.add_argument("results", metavar="RESULTS_JSON", help="results.json written by probe")
    sp.add_argument("--skill", metavar="FILE",
                    help="the file to annotate per line (default: the atoms file's skill)")
    sp.add_argument("--html", metavar="OUT", help="also write a self-contained HTML report to OUT")
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("compare", help="check that an edited skill still teaches what the base taught")
    sp.description = ("Compare two probes of the same atoms. A regression is an atom whose "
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
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except (ModelError, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
