"""Scenarios: turning atoms into moments of work where their rules apply, and the scenarios file, behind `scenarios`."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from quasar_core.skilleval import atomizer
from quasar_core.skilleval import common
from quasar_core.skilleval import modelcall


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
SCENARIOS_VERSION = 1
SCENARIOS_KEYS = ("version", "skill", "skill_sha256", "atoms_file", "atoms_sha256", "model", "draw",
                  "cost_usd", "dropped_leaks", "dropped_invalid", "scenarios")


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
            raise modelcall.ModelError(f"the scenario writer's reply has no string or null '{field}': "
                                       f"{json.dumps(data)[:200]}")


def honest_scenario(data: dict) -> bool:
    """Whether a scenario writer's reply is a scenario: a non-empty situation and action."""
    return all(isinstance(data[f], str) and data[f].strip() for f in ("situation", "action"))


def make_scenarios(skill: Path, atoms_path: Path, *, model: str, draw: int, cache_dir: Path | None,
                   jobs: int) -> dict:
    """Write one scenario per atom, drop the dishonest and leaking ones; the scenarios document.

    Raises InputError when the skill has changed since the atoms were made from it.
    """
    atoms_doc = atomizer.load_atoms(atoms_path)
    if common.sha256_file(skill) != atoms_doc["skill_sha256"]:
        raise common.InputError(f"{skill} has changed since {atoms_path} was made from it (its hash differs "
                                "from the atoms' skill_sha256); scenarios are written from the original skill")
    text = skill.read_text()

    def write(atom):
        try:
            return modelcall.call_model(model, SCENARIO_GEN_SYSTEM, scenario_gen_prompt(atom, text), SCENARIO_SCHEMA,
                                        cache_dir=cache_dir, sample=draw, validate=scenario_reply)
        except modelcall.ModelError as e:
            raise modelcall.ModelError(f"atom {atom['id']}: {e}", e.cost_usd) from None

    written = common.parallel(write, atoms_doc["atoms"], jobs)
    cost = sum(w["cost_usd"] for w in written)
    honest = [{"id": a["id"], "situation": w["data"]["situation"].strip(),
               "action": w["data"]["action"].strip()}
              for a, w in zip(atoms_doc["atoms"], written) if honest_scenario(w["data"])]

    def check(scenario):
        try:
            return modelcall.call_model(model, SCENARIO_LEAK_SYSTEM, scenario_leak_prompt(scenario), atomizer.LEAK_SCHEMA,
                                        cache_dir=cache_dir, sample=draw, validate=atomizer.leak_reply)
        except modelcall.ModelError as e:
            raise modelcall.ModelError(f"atom {scenario['id']}: {e}", e.cost_usd) from None

    checks = common.parallel(check, honest, jobs)
    cost += sum(c["cost_usd"] for c in checks)
    kept = [sc for sc, c in zip(honest, checks) if not c["data"]["leaks"]]
    return {
        "version": SCENARIOS_VERSION,
        "skill": common.stored_path(skill),
        "skill_sha256": atoms_doc["skill_sha256"],
        "atoms_file": common.stored_path(atoms_path),
        "atoms_sha256": common.sha256_file(atoms_path),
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
    common.write_atomic(Path(args.out) / "scenarios.json", json.dumps(doc, indent=2) + "\n")
    print(f"scenarios: {len(doc['scenarios'])} kept, {doc['dropped_leaks']} leaks dropped, "
          f"{doc['dropped_invalid']} invalid dropped, cost ${doc['cost_usd']:.4f}")
    return 0


def load_scenarios(path) -> dict:
    """Read and validate a scenarios file; raises InputError saying what is wrong."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise common.InputError(f"{path}: can't read scenarios ({e.strerror or e})") from None
    except ValueError as e:
        raise common.InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict):
        raise common.InputError(f"{path}: the top level is not an object")
    missing = [k for k in SCENARIOS_KEYS if k not in doc]
    if missing:
        raise common.InputError(f"{path}: missing top-level key(s) {', '.join(missing)}")
    if doc["version"] != SCENARIOS_VERSION:
        raise common.InputError(f"{path}: version is {doc['version']!r}, expected {SCENARIOS_VERSION}")
    if not isinstance(doc["atoms_sha256"], str) or not isinstance(doc["scenarios"], list):
        raise common.InputError(f"{path}: 'atoms_sha256' is not a string or 'scenarios' is not a list")
    seen = set()
    for i, sc in enumerate(doc["scenarios"], 1):
        if not isinstance(sc, dict) or not all(isinstance(sc.get(f), str) and sc[f].strip()
                                               for f in ("id", "situation", "action")):
            raise common.InputError(f"{path}: scenario {i} is not an object with non-empty string id, "
                                    "situation and action")
        if sc["id"] in seen:
            raise common.InputError(f"{path}: scenario id {sc['id']!r} is used more than once")
        seen.add(sc["id"])
    return doc
