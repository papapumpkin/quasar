"""Probe results: the results file's format and checks, the items a probe asked, and each atom's outcome."""

from __future__ import annotations

from quasar_core.skilleval import atomizer
from quasar_core.skilleval import common
from quasar_core.skilleval import scenario_gen


OUTCOMES = ("redundant", "harmful", "novel", "ineffective")
# Results with a placebo arm can also give nonspecific: the placebo teaches the atom too.
ALL_OUTCOMES = OUTCOMES + ("nonspecific",)

ARMS = ("without", "with")
METHODS = ("question", "scenario")
RESULTS_VERSION = 1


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


RESULTS_KEYS = ("version", "skill", "skill_sha256", "skill_words", "atoms_file", "atoms_sha256",
                "answerer", "judge", "samples", "cost_usd", "atoms")
ARM_LISTS = ("answers", "lenient", "strict", "reasons")
PLACEBO_KEYS = ("placebo_file", "placebo_sha256")
URGENCY = ("harmful", "ineffective", "nonspecific", "novel", "redundant")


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
    if not common.is_number(doc["cost_usd"]):
        return "'cost_usd' is not a number"
    method = doc.get("method", "question")
    if method not in METHODS:
        return f"'method' is {method!r}, not one of {', '.join(METHODS)}"
    if doc.get("context_sha256") is not None and not common.is_text(doc["context_sha256"]):
        return "'context_sha256' is neither null nor a non-empty string"
    for k in ("scenarios_file", "scenarios_sha256"):
        if method == "scenario" and not common.is_text(doc.get(k)):
            return f"'{k}' is not a non-empty string, as method scenario needs"
        if method == "question" and doc.get(k) is not None:
            return f"'{k}' is set, but method question asks no scenarios"
    placebo = [k for k in PLACEBO_KEYS if k in doc]
    if placebo and len(placebo) < len(PLACEBO_KEYS):
        return f"'{placebo[0]}' is set without '{next(k for k in PLACEBO_KEYS if k not in placebo)}'"
    for k in placebo:
        if not common.is_text(doc[k]):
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


def atoms_for(results: dict, results_path) -> dict:
    """The atoms document a results file was probed with, checked against its stored hash.

    Raises InputError when the atoms file is missing, stale or malformed, or doesn't hold the
    results' atoms: exactly, or for a scenario probe, in order with those that had no scenario
    left out.
    """
    path = common.stored_to_path(results["atoms_file"])
    if not path.is_file():
        raise common.InputError(f"atoms file {path} (named by {results_path}) is missing")
    if common.sha256_file(path) != results["atoms_sha256"]:
        raise common.InputError(f"atoms file {path} has changed since {results_path} was probed "
                                "(its hash differs from atoms_sha256)")
    try:
        atoms = atomizer.load_atoms(path)
    except ValueError as e:
        raise common.InputError(str(e)) from None
    got = [a["id"] for a in results["atoms"]]
    ids = [a["id"] for a in atoms["atoms"]]
    if results.get("method", "question") == "scenario":
        ids = [i for i in ids if i in set(got)]
    if got != ids:
        raise common.InputError(f"{results_path}: its atoms don't match the atoms in {path}")
    return atoms


def scenarios_for(results: dict, results_path) -> dict:
    """{atom id: scenario} from the scenarios file a scenario probe asked, checked against its hash.

    Raises InputError when that file is missing, stale or malformed, or doesn't hold exactly the
    results' atoms.
    """
    path = common.stored_to_path(results["scenarios_file"])
    if not path.is_file():
        raise common.InputError(f"scenarios file {path} (named by {results_path}) is missing")
    if common.sha256_file(path) != results["scenarios_sha256"]:
        raise common.InputError(f"scenarios file {path} has changed since {results_path} was probed "
                                "(its hash differs from scenarios_sha256)")
    doc = scenario_gen.load_scenarios(path)
    if doc["atoms_sha256"] != results["atoms_sha256"]:
        raise common.InputError(f"scenarios file {path} was made from other atoms than {results_path}")
    if [sc["id"] for sc in doc["scenarios"]] != [a["id"] for a in results["atoms"]]:
        raise common.InputError(f"{results_path}: its atoms don't match the scenarios in {path}")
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
