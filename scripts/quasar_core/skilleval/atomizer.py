"""Atoms: the atoms file's format and checks, and splitting a skill into atoms, behind `atomize`."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from quasar_core.skilleval import common
from quasar_core.skilleval import modelcall


KINDS = ("proposition", "contract")
ATOMS_VERSION = 1
ATOMS_KEYS = ("version", "skill", "skill_sha256", "model", "draw", "cost_usd",
              "dropped_leaks", "dropped_invalid", "atoms")
ATOM_FIELDS = ("id", "kind", "lines", "question", "answer")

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


def atomizer_reply(data: dict) -> None:
    """Raises ModelError when the atomizer's reply has no 'atoms' list."""
    if not isinstance(data.get("atoms"), list):
        raise modelcall.ModelError("the atomizer's structured output has no 'atoms' list")


def leak_reply(data: dict) -> None:
    """Raises ModelError when the leak check's reply has no boolean 'leaks'."""
    if not isinstance(data.get("leaks"), bool):
        raise modelcall.ModelError(f"the leak check's reply has no bool 'leaks': {json.dumps(data)[:200]}")


def atomize(skill: Path, *, count: int, model: str, draw: int, cache_dir: Path | None,
            jobs: int) -> dict:
    """Split a skill file into atoms and drop the malformed and leaking ones; the atoms document."""
    text = skill.read_text()
    line_count = len(text.splitlines())
    first = modelcall.call_model(model, ATOMIZE_SYSTEM, atomize_prompt(text, count), ATOMIZE_SCHEMA,
                                 cache_dir=cache_dir, sample=draw, validate=atomizer_reply)
    cost = first["cost_usd"]
    raw = first["data"]["atoms"]
    valid = [a for a in raw if atom_problem(a, line_count, need_id=False) is None]
    dropped_invalid = len(raw) - len(valid)

    def check(atom):
        return modelcall.call_model(model, LEAK_SYSTEM, leak_prompt(atom), LEAK_SCHEMA,
                                    cache_dir=cache_dir, sample=draw, validate=leak_reply)

    checks = common.parallel(check, valid, jobs)
    cost += sum(c["cost_usd"] for c in checks)
    kept = [a for a, c in zip(valid, checks) if not c["data"]["leaks"]]
    kept.sort(key=lambda a: a["lines"][0])
    width = max(2, len(str(len(kept))))
    atoms = [{"id": f"a{i:0{width}d}", "kind": a["kind"], "lines": list(a["lines"]),
              "question": a["question"].strip(), "answer": a["answer"].strip()}
             for i, a in enumerate(kept, 1)]
    return {
        "version": ATOMS_VERSION,
        "skill": common.stored_path(skill),
        "skill_sha256": common.sha256_file(skill),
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
    common.write_atomic(out / "atoms.json", json.dumps(doc, indent=2) + "\n")
    print(f"atoms: {len(doc['atoms'])} kept, {doc['dropped_leaks']} leaks dropped, "
          f"{doc['dropped_invalid']} invalid dropped, cost ${doc['cost_usd']:.4f}")
    return 0
