"""Resample files: their format and checks, and the verdicts `compare --resample` gives their atoms."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from quasar_core.skilleval import common
from quasar_core.skilleval import probe_results
from quasar_core.skilleval import pvalues
from quasar_core.skilleval import reporting


# Re-sampling: the atoms compare finds regressed, asked again in the with-skill arm of both files
# with fresh samples, and the verdicts compare --resample gives them (see `resample --help`).
RESAMPLE_VERSION = 1
RESAMPLE_KEYS = ("version", "method", "base", "base_sha256", "new", "new_sha256", "base_skill_sha256",
                 "new_skill_sha256", "answerer", "judge", "samples", "first_sample", "alpha", "cost_usd", "atoms")
RESAMPLED = ("base", "new")
DEFAULT_RESAMPLES = 9


def resample_verdicts(doc: dict) -> dict[str, dict]:
    """{atom id: {"kb", "kn", "p", "q", "verdict"}} for a resample file, exact, in its order.

    p is the one-sided Fisher exact p that BASE passes strict more often than NEW, q is
    Benjamini-Hochberg across the file's atoms. The verdict is loss when q is at most the file's
    alpha, else flip when the samples don't reproduce the regression by compare's rule (NEW passes
    by strict majority, or BASE fails by it), else unresolved.
    """
    n, alpha = doc["samples"], pvalues.alpha_value(doc["alpha"])
    counts = [(a["id"], *(sum(1 for v in a[side]["strict"] if v) for side in RESAMPLED)) for a in doc["atoms"]]
    ps = [pvalues.fisher_greater(kb, n, kn, n) for _, kb, kn in counts]
    verdicts = {}
    for (atom_id, kb, kn), p, q in zip(counts, ps, pvalues.benjamini_hochberg(ps)):
        verdict = "loss" if q <= alpha else "flip" if 2 * kn > n or 2 * kb <= n else "unresolved"
        verdicts[atom_id] = {"kb": kb, "kn": kn, "p": p, "q": q, "verdict": verdict}
    return verdicts


def resample_line(atom: dict, verdict: dict, waived: bool = False) -> str:
    return (f"- {atom['id']}{' (waived)' if waived else ''}: "
            f"base {reporting.verdict_vector('strict', atom['base']['strict'])}, "
            f"new {reporting.verdict_vector('strict', atom['new']['strict'])}, "
            f"p {pvalues.stat_text(verdict['p'])}, q {pvalues.stat_text(verdict['q'])}: {verdict['verdict']}")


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
        if not common.is_text(doc[k]):
            return f"'{k}' is not a non-empty string"
    for k, least in (("samples", 1), ("first_sample", 0)):
        if not isinstance(doc[k], int) or isinstance(doc[k], bool) or doc[k] < least:
            return f"'{k}' is {doc[k]!r}, not an integer of at least {least}"
    if not common.is_number(doc["cost_usd"]):
        return "'cost_usd' is not a number"
    try:
        pvalues.alpha_value(doc["alpha"])
    except argparse.ArgumentTypeError as e:
        return f"'alpha' is not a significance level: {e}"
    if not isinstance(doc["atoms"], list):
        return "'atoms' is not a list"
    seen = set()
    for i, atom in enumerate(doc["atoms"], 1):
        if not isinstance(atom, dict) or not common.is_text(atom.get("id")):
            return f"atom {i} is not an object with a non-empty string id"
        if atom["id"] in seen:
            return f"atom id {atom['id']!r} is used more than once"
        seen.add(atom["id"])
        for side in RESAMPLED:
            if not isinstance(atom.get(side), dict):
                return f"atom {atom['id']} has no '{side}' object"
            for key in probe_results.ARM_LISTS:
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
        raise common.InputError(f"--resample {path}: can't read it ({e.strerror or e})") from None
    except ValueError as e:
        raise common.InputError(f"--resample {path}: not valid JSON ({e})") from None
    problem = resample_problem(doc)
    first = max(base["samples"], new["samples"])
    if problem is None and doc["first_sample"] != first:
        problem = (f"'first_sample' is {doc['first_sample']}, not {first}, the larger of the probes' samples, "
                   "so its samples may be the ones that flagged the atoms")
    if problem:
        raise common.InputError(f"--resample {path}: malformed: {problem}")
    for side, results_path in (("base", base_path), ("new", new_path)):
        if doc[f"{side}_sha256"] != common.sha256_file(results_path):
            raise common.InputError(f"--resample {path} was not made from {results_path} (its {side}_sha256 differs "
                                    "from that file's hash): run resample again")
    ids = [a["id"] for a in doc["atoms"]]
    if ids != regressed:
        raise common.InputError(f"--resample {path} re-sampled {', '.join(ids) or 'no atom'}, but the regressions "
                                f"are {', '.join(regressed) or 'none'}: run resample again")
    return doc
