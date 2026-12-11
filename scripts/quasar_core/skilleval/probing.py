"""Probing: asking each atom without and with the skill (and a placebo) and judging the answers, behind `probe`."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from quasar_core.skilleval import atomizer
from quasar_core.skilleval import common
from quasar_core.skilleval import modelcall
from quasar_core.skilleval import probe_results
from quasar_core.skilleval import scenario_gen


JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "lenient": {"type": "boolean"},
        "strict": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["lenient", "strict", "reason"],
}

ANSWER_SYSTEM = """\
Answer the question concisely from your own knowledge. Give the specific answer:
names, values, commands and steps where the question calls for them."""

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
        raise common.InputError(f"--placebo {path}: no such file") from None
    except (OSError, UnicodeDecodeError) as e:
        raise common.InputError(f"--placebo {path}: can't read it ({getattr(e, 'strerror', None) or e})") from None
    if not text.split():
        raise common.InputError(f"--placebo {path} has no words")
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
            raise modelcall.ModelError(f"the judge's reply has no {kind.__name__} '{field}': "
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
            except modelcall.ModelError as e:
                raise modelcall.ModelError(f"atom {call[0][0]['id']}: {e}", e.cost_usd) from None
        return run

    @guarded
    def ask(call):
        (_, prompt, _, _), key, n = call
        return modelcall.call_model(answerer, systems[key], prompt, cache_dir=cache_dir, sample=n)

    answers = common.parallel(ask, asks, jobs)
    judged = {}
    for (item, _, n), r in zip(asks, answers):
        _, _, make_prompt, target = item
        judged.setdefault((make_prompt(target, r["text"]), n), item)

    @guarded
    def grade(call):
        item, (prompt, n) = call
        return modelcall.call_model(judge, judge_system, prompt, JUDGE_SCHEMA, cache_dir=cache_dir, sample=n,
                                    validate=judge_verdict)

    grades = dict(zip(judged, common.parallel(grade, [(item, key) for key, item in judged.items()], jobs)))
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
            raise common.InputError(f"{skill} has no words to fit the placebo to")
        placebo = fit_placebo(placebo_text, len(text.split()))
    doc = atomizer.load_atoms(atoms_path)
    atoms_sha256 = common.sha256_file(atoms_path)
    context = None if context_path is None else context_path.read_text().rstrip()
    by_id = None
    if scenarios_path is not None:
        scenarios = scenario_gen.load_scenarios(scenarios_path)
        if scenarios["atoms_sha256"] != atoms_sha256:
            raise common.InputError(f"{scenarios_path} was not made from {atoms_path} (its atoms_sha256 "
                                    "differs from the atoms file's hash)")
        by_id = {sc["id"]: sc for sc in scenarios["scenarios"]}
        unknown = sorted(set(by_id) - {a["id"] for a in doc["atoms"]})
        if unknown:
            raise common.InputError(f"{scenarios_path}: scenario id(s) {', '.join(unknown)} are not in {atoms_path}")
    method, base_system, judge_system, items = probe_items(doc["atoms"], by_id)
    systems = {arm: arm_system(arm, text, base=base_system, context=context) for arm in probe_results.ARMS}
    arms = probe_results.ARMS
    if placebo is not None:
        systems["placebo"] = arm_system("with", placebo, base=base_system, context=context)
        arms = (*probe_results.ARMS, "placebo")
    by_key, cost = ask_and_judge([(item, arm, n) for item in items for arm in arms for n in range(samples)],
                                 systems, answerer=answerer, judge=judge, judge_system=judge_system,
                                 cache_dir=cache_dir, jobs=jobs)
    entries = []
    for atom, *_ in items:
        entry = {"id": atom["id"], **{arm: arm_record(by_key, atom["id"], arm, range(samples)) for arm in arms}}
        entry["outcome"] = probe_results.atom_outcomes(entry)
        entries.append(entry)
    results = {
        "version": probe_results.RESULTS_VERSION,
        "skill": common.stored_path(skill),
        "skill_sha256": common.sha256_file(skill),
        "skill_words": len(text.split()),
        "atoms_file": common.stored_path(atoms_path),
        "atoms_sha256": atoms_sha256,
        "method": method,
        "context_sha256": None if context_path is None else common.sha256_file(context_path),
        "scenarios_file": None if scenarios_path is None else common.stored_path(scenarios_path),
        "scenarios_sha256": None if scenarios_path is None else common.sha256_file(scenarios_path),
    }
    if placebo_path is not None:
        results.update(placebo_file=common.stored_path(placebo_path), placebo_sha256=common.sha256_file(placebo_path))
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
    common.write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    counts = {o: 0 for o in probe_results.outcomes_of(doc)}
    for entry in doc["atoms"]:
        counts[entry["outcome"]["strict"]] += 1
    asked = "atoms" if doc["method"] == "question" else "scenarios"
    print(f"probe: {len(doc['atoms'])} {asked}, strict: "
          + ", ".join(f"{n} {o}" for o, n in counts.items())
          + f", cost ${doc['cost_usd']:.4f}")
    return 0
