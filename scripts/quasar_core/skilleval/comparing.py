"""Compare: the regressions between two probes' results, their waivers and the atoms an edit moved, behind `compare`."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import NamedTuple

from quasar_core.skilleval import common
from quasar_core.skilleval import probe_results
from quasar_core.skilleval import reporting
from quasar_core.skilleval import resampling


def load_waivers(path: str | None, ids: set[str]) -> dict[str, str]:
    """The waivers file as {atom id: reason}; a missing file means no waivers."""
    if path is None or not Path(path).exists():
        return {}
    try:
        doc = json.loads(Path(path).read_text())
    except ValueError as e:
        raise common.InputError(f"waivers file {path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict):
        raise common.InputError(f"waivers file {path}: not a JSON object of atom id to reason")
    for atom_id, reason in doc.items():
        if not isinstance(reason, str) or not reason.strip():
            raise common.InputError(f"waivers file {path}: the reason for {atom_id!r} isn't a non-empty string")
        if atom_id not in ids:
            raise common.InputError(f"waivers file {path}: {atom_id!r} is not an atom id in the atoms file")
    return doc


def waiver_vectors(base_atom: dict, new_atom: dict) -> list[str]:
    """The lines under a waiver: base's and new's strict and lenient verdicts, with arm first."""
    return [f"  - {arm}, {side}: {reporting.verdict_vector('strict', atom[arm]['strict'])}, "
            f"{reporting.verdict_vector('lenient', atom[arm]['lenient'])}"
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
        deciding = f"with, new: {reporting.verdict_vector(mode, new)}"
        if form == "every":
            holds = all(new)
        else:
            deciding = f"with, base: {reporting.verdict_vector(mode, base)}; {deciding}"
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
            raise common.InputError(f"{base_path} and {new_path} differ in {field} ({base.get(field)!r} vs "
                                    f"{new.get(field)!r}), so they can't be compared")


def compared_items(base: dict, new: dict, base_path, new_path) -> tuple[dict, dict]:
    """asked_items for NEW, once BASE and NEW are probes of the same atoms; raises InputError
    when their atoms differ or NEW's atoms (or scenarios) file is missing, stale or malformed."""
    if base["atoms_sha256"] != new["atoms_sha256"]:
        raise common.InputError(f"{base_path} and {new_path} were probed with different atoms "
                                "(their atoms_sha256 differ), so they can't be compared")
    atoms_doc, items = probe_results.asked_items(new, new_path)
    if [a["id"] for a in base["atoms"]] != list(items):
        raise common.InputError(f"{base_path}: its atoms don't match the atoms in {new['atoms_file']}")
    return atoms_doc, items


def check_skill_file(flag: str, path, results: dict, results_path) -> None:
    """Raise InputError unless path, given as flag, is the file results were probed on."""
    if not Path(path).is_file():
        raise common.InputError(f"{flag} {path}: no such file")
    if common.sha256_file(path) != results["skill_sha256"]:
        raise common.InputError(f"{results_path} is stale: {path} has changed since it was probed "
                                "(its hash differs from skill_sha256)")


def regressions_of(base: dict, new: dict) -> list[dict]:
    """NEW's atoms, in its order, whose with-skill arm passes strict in BASE and fails strict in NEW."""
    base_by_id = {a["id"]: a for a in base["atoms"]}
    return [a for a in new["atoms"]
            if probe_results.arm_passes(base_by_id[a["id"]]["with"]["strict"])
            and not probe_results.arm_passes(a["with"]["strict"])]


def compare_probe(base: dict, new: dict, args) -> int:
    """compare for question and scenario probes."""
    atoms_doc, items = compared_items(base, new, args.base, args.new)
    if args.skill is not None:
        check_skill_file("--skill", args.skill, new, args.new)
    waivers = load_waivers(args.waivers, set(items))

    base_by_id = {a["id"]: a for a in base["atoms"]}
    regressions = regressions_of(base, new)
    resampled = None if args.resample is None else resampling.load_resample(
        args.resample, base, new, args.base, args.new, [a["id"] for a in regressions])
    verdicts = {} if resampled is None else resampling.resample_verdicts(resampled)
    flips = [atom_id for atom_id, v in verdicts.items() if v["verdict"] == "flip"]
    harmful = [a for a in new["atoms"] if "harmful" in probe_results.atom_outcomes(a).values()]
    base_counts, new_counts = probe_results.outcome_counts(base), probe_results.outcome_counts(new)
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
            f"{new_counts['lenient'][o]} | {new_counts['strict'][o]} |" for o in probe_results.outcomes_of(new)]

    unwaived_regressions = [a for a in regressions if a["id"] not in waivers and a["id"] not in flips]
    out += ["", "## Regressions", "",
            "Atoms whose with-skill arm passed strict in base and fails strict in new.", ""]
    if not unwaived_regressions:
        out.append("None.")
    for a in unwaived_regressions:
        out += [f"### {a['id']}", "",
                *reporting.asked_markdown(items[a["id"]], new["method"]),
                *reporting.arm_markdown("New answers with the skill", a["with"]), ""]
    if unwaived_regressions:
        out.pop()

    unwaived_harmful = [a for a in harmful if a["id"] not in waivers]
    out += ["", "## Harmful atoms in new", ""]
    if not unwaived_harmful:
        out.append("None.")
    for a in unwaived_harmful:
        o = probe_results.atom_outcomes(a)
        out.append(f"- {a['id']}: lenient {o['lenient']}, strict {o['strict']}: "
                   f"{common.indented(items[a['id']]['asked'], '  ')}")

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
        out.append(f"- {atom_id}{status}: {common.indented(reason, '  ')}")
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
            out += [resampling.resample_line(a, verdicts[a["id"]], a["id"] in waivers) for a in resampled["atoms"]]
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
