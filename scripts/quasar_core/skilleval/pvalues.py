"""Significance per atom: Fisher's exact test, Benjamini-Hochberg q values and borderline counts.

As `stats` and the reports show them.
"""

from __future__ import annotations

import argparse
import math
from fractions import Fraction

from quasar_core.skilleval import probe_results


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
              for arm in (*probe_results.ARMS, "placebo") if arm in result_atom}
    strict = probe_results.atom_outcomes(result_atom)["strict"]
    taught = strict in ("novel", "nonspecific")
    p_novel = max(fisher_greater(passes["with"], n, passes[other], n)
                  for other in ("without", "placebo") if other in passes) if taught else None
    p_harmful = fisher_greater(passes["without"], n, passes["with"], n) if strict == "harmful" else None
    deciding = [arm for arm in passes if arm in probe_results.ARMS or taught]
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
    arms = [arm for arm in (*probe_results.ARMS, "placebo")
            if sig["placebo_sha256"] is not None or arm in probe_results.ARMS]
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
