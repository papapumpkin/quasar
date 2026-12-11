"""Mutation tests: an atom's lines broken on purpose, and how often a probe notices.

Behind `mutate` and `mutation-test`.
"""

from __future__ import annotations

import json
import random
import sys
import tempfile
from pathlib import Path
from typing import Callable

from quasar_core.skilleval import atomizer
from quasar_core.skilleval import common
from quasar_core.skilleval import modelcall
from quasar_core.skilleval import probe_results
from quasar_core.skilleval import probing
from quasar_core.skilleval import scenario_gen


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
            raise modelcall.ModelError(f"the rewrite has no list of strings 'rewritten': {json.dumps(data)[:200]}")
        if len(new) != len(old) or any("\n" in line or "\r" in line for line in new):
            raise modelcall.ModelError(f"the rewrite has {len(new)} line(s) or a line break inside one, "
                                       f"not {len(old)} line(s)")
        if not any(line.strip() for line in new):
            raise modelcall.ModelError("the rewrite is empty")
        if new == old:
            raise modelcall.ModelError("the rewrite leaves the lines unchanged")

    reply = modelcall.call_model_retry(model, CONTRADICT_SYSTEM, contradict_prompt(text, atom, old), CONTRADICT_SCHEMA,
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
        raise common.InputError(f"unknown mutation kind(s) {', '.join(unknown)} (known: {', '.join(MUTATIONS)})")
    try:
        doc = atomizer.load_atoms(atoms_path)
    except (OSError, ValueError) as e:
        raise common.InputError(str(e)) from None
    if common.sha256_file(skill) != doc["skill_sha256"]:
        raise common.InputError(f"{skill} has changed since {atoms_path} was made from it (its hash differs "
                                "from the atoms' skill_sha256), so the atoms' line numbers don't apply to it")
    text = skill.read_text()
    line_count = len(text.splitlines())
    for atom in doc["atoms"]:
        problem = atomizer.atom_problem(atom, line_count)
        if problem:
            raise common.InputError(f"{atoms_path}: atom {atom['id']} {problem}")
    return doc, text


def make_mutant(text: str, atom: dict, kind: str, *, filler: str | None, model: str,
                cache_dir: Path | None) -> tuple[str, float]:
    try:
        return MUTATIONS[kind](text, atom, filler=filler, model=model, cache_dir=cache_dir)
    except modelcall.ModelError as e:
        raise modelcall.ModelError(f"atom {atom['id']} ({kind}): {e}", e.cost_usd) from None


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
    return (f"The file:\n\n<file>\n{atomizer.numbered(mutant)}\n</file>\n\n"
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
            raise modelcall.ModelError("the reply has no boolean 'restated' and list of line numbers 'lines': "
                                       f"{json.dumps(data)[:200]}")
        missing = sorted({n for n in lines if not 1 <= n <= line_count})
        if missing:
            raise modelcall.ModelError(f"the reply cites line(s) {', '.join(map(str, missing))}, which the mutant "
                                       f"({line_count} line(s)) does not have")
        if restated and not lines:
            raise modelcall.ModelError("the reply says the rule is restated but cites no line")
        if not restated and lines:
            raise modelcall.ModelError("the reply says the rule is not restated but cites lines")

    try:
        reply = modelcall.call_model_retry(model, RESTATED_SYSTEM, restated_prompt(mutant, atom), RESTATED_SCHEMA,
                                           cache_dir=cache_dir, validate=check)
    except modelcall.ModelError as e:
        raise modelcall.ModelError(f"atom {atom['id']} (restated check): {e}", e.cost_usd) from None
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
    common.write_atomic(out, mutant)
    common.write_atomic(Path(f"{out}.mutation.json"), json.dumps(sidecar, indent=2) + "\n")


def mutation_sidecar(skill: Path, atoms_path: Path, atom_id: str, kind: str, filler_path: Path | None,
                     cost: float) -> dict:
    return {
        "version": MUTATION_VERSION,
        "original": common.stored_path(skill),
        "original_sha256": common.sha256_file(skill),
        "atoms_sha256": common.sha256_file(atoms_path),
        "atom": atom_id,
        "kind": kind,
        "filler_sha256": None if filler_path is None else common.sha256_file(filler_path),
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
        raise common.InputError(f"no atom {args.atom!r} in {atoms_path}")
    filler_path = None if args.filler is None else Path(args.filler)
    filler = None if filler_path is None else filler_path.read_text()
    mutant, cost, restated = checked_mutant(text, atom, args.kind, filler=filler, model=args.model,
                                            cache_dir=Path(args.cache), check_restated=args.check_restated)
    out = Path(args.out)
    write_mutant(out, mutant, {**mutation_sidecar(skill, atoms_path, atom["id"], args.kind, filler_path, cost),
                               **restated})
    first, last = atom["lines"]
    same = " (identical to the original)" if mutant == text else ""
    print(f"mutate: {args.kind} {atom['id']} (lines {first}-{last}) -> {common.stored_path(out)}{same}, "
          f"cost ${cost:.4f}")
    if restated:
        cited = ", ".join(map(str, restated["restated_lines"]))
        print(f"restated: yes, on line(s) {cited} of the mutant" if restated["restated"]
              else "restated: no, the mutant no longer states the rule")
    return 0


def with_passes(results: dict) -> dict[str, bool]:
    """Per atom id, whether its with-skill arm passes strict."""
    return {a["id"]: probe_results.arm_passes(a["with"]["strict"]) for a in results["atoms"]}


def mutation_test(skill: Path, atoms_path: Path, *, kinds: list[str], count: int, seed: int,
                  filler_path: Path | None, model: str, keep: Path | None, probe_options: dict,
                  check_restated: bool = False) -> dict:
    """Probe the skill, mutate `count` catchable atoms in every kind, probe each mutant; the summary
    document. With check_restated, each delete mutant is first checked for still stating its rule
    (restated_check). Raises InputError on stale or malformed input."""
    doc, text = mutation_inputs(skill, atoms_path, kinds)
    scenarios_path = probe_options.get("scenarios_path")
    if scenarios_path is not None \
            and scenario_gen.load_scenarios(scenarios_path)["atoms_sha256"] != common.sha256_file(atoms_path):
        raise common.InputError(f"{scenarios_path} was not made from {atoms_path} (its atoms_sha256 differs "
                                "from the atoms file's hash)")
    filler = None if filler_path is None else filler_path.read_text()
    cache_dir = probe_options["cache_dir"]
    by_id = {a["id"]: a for a in doc["atoms"]}
    with tempfile.TemporaryDirectory(prefix="skill-mutants-") as tmp:
        work = keep if keep is not None else Path(tmp)
        work.mkdir(parents=True, exist_ok=True)
        original = probing.probe(skill, atoms_path, **probe_options)
        if keep is not None:
            common.write_atomic(work / "original.results.json", json.dumps(original, indent=2) + "\n")
        cost = original["cost_usd"]
        before = with_passes(original)
        outcomes_before = {a["id"]: probe_results.atom_outcomes(a)["strict"] for a in original["atoms"]}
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
                results = probing.probe(path, atoms_path, **probe_options)
                common.write_atomic(work / f"{atom_id}-{kind}.results.json", json.dumps(results, indent=2) + "\n")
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
                    "outcome_after": next(probe_results.atom_outcomes(a)["strict"] for a in results["atoms"]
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
        "skill": common.stored_path(skill),
        "skill_sha256": common.sha256_file(skill),
        "method": original["method"],
        "context_sha256": original["context_sha256"],
        "filler_sha256": None if filler_path is None else common.sha256_file(filler_path),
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
        raise common.InputError("--kinds names no mutation kind")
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
        print(f"error: no atom passes strict in the with-skill arm of {common.stored_path(skill)}, so no "
              "mutation can be caught", file=sys.stderr)
        return 1
    common.write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    print(f"mutation-test: method {doc['method']}, {doc['catchable']} catchable atom(s), "
          f"{len({m['atom'] for m in doc['mutants']})} mutated, cost ${doc['cost_usd']:.4f}")
    print(mutation_table(doc, kinds))
    return 0
