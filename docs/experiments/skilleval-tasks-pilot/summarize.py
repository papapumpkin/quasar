#!/usr/bin/env python3
"""Compute the tasks pilot's verdict from its committed results.

usage: summarize.py [--results DIR] [--check WRITEUP]
       summarize.py --self-test

The candidates are the single-task files tasks/<subject>/<task>.json beside
this script. The results are `skilleval.py tasks` results files, one task
each, under results/ (or DIR):

  screen/<subject>-<task>.json          arms `without` and `inline`
  mutant/<subject>-<task>-target.json   one arm: the task's own atom deleted
  mutant/<subject>-<task>-control.json  one arm: another atom deleted
  dropped.json                          optional, {task id: reason}

Definitions (fixed before any run; the write-up's Method has them in full):

  C  candidates: every tasks file, whatever happened to it.
  D  discriminating: the screen's `without` arm has pass_at_k false and its
     `inline` arm has pass_hat_k true. No screen file, or a null in either
     place, is not discriminating.
  K  targets caught: of the discriminating tasks, those whose target arm has
     pass_hat_k false. Null or no file is not caught.
  F  control false alarms: of the discriminating tasks, those whose control
     arm has pass_hat_k false. Null or no file is a false alarm.
  A dropped task stays in C. If its screen shows it discriminating it stays in
  D, its target is not caught and its control is a false alarm, whatever
  their files say.
  m  mean cost_usd of every run whose `passed` is not null, over all the
     candidates' screen and mutant files, cached runs included.
  projected cost = m x (ceil(40 x C / D) x 6 + 40 x 4 x 3)

The verdict is go when D >= 4, K/D >= 2/3, F/D <= 1/3 and the projected cost
is at most $200; otherwise no-go. With D = 0 only the first can even be asked,
and the other three are not met; with no costed run the fourth is not met.

Prints the numbers, each condition and the verdict line. With no results
directory it lists the candidates, prints no verdict line and exits 0.
--check WRITEUP exits 0 only when there are results and the verdict line is in
WRITEUP exactly once, with no other line starting `- larger tasks experiment: `.
--self-test computes the verdict of every made-up case under selftest/ and
exits 0 only when each gives the line in its expected.txt.
Makes no model call; standard library only.
"""
import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREFIX = "- larger tasks experiment: "
CONDITIONS = ["at least 4 discriminating", "at least 2/3 of targets caught",
              "at most 1/3 control false alarms", "projected cost at most $200"]


def read_json(path):
    """The JSON in path, or None when there is no such file."""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text())
    except ValueError as e:
        sys.exit(f"summarize: {path} is not JSON: {e}")


def candidates():
    """(subject, task id, atom) of every candidate, in a fixed order."""
    found = []
    for path in sorted((HERE / "tasks").glob("*/*.json")):
        task = read_json(path)["tasks"][0]
        found.append((path.parent.name, task["id"], task["atoms"][0]))
    return found


def arm_of(data, name):
    """The results entry of arm `name` in a screen file, or None."""
    return next((r for r in data["results"] if r["arm"] == name), None)


def only_arm(data, path):
    if len(data["results"]) != 1:
        sys.exit(f"summarize: {path} has {len(data['results'])} results entries, not the one arm of a mutant run")
    return data["results"][0]


def costed(entry):
    """The cost of each run of a results entry that finished (passed is not null)."""
    return [run["cost_usd"] for run in entry["runs"] if run["passed"] is not None]


def passed_of(entry):
    return f"{sum(run['passed'] is True for run in entry['runs'])}/{len(entry['runs'])}"


def measure(results):
    """Every number of the decision rule for the results directory, with one line of detail per candidate."""
    dropped = read_json(results / "dropped.json") or {}
    if not isinstance(dropped, dict):
        sys.exit(f"summarize: {results / 'dropped.json'} is not an object of task id to reason")
    tasks = candidates()
    unknown = sorted(set(dropped) - {task for _, task, _ in tasks})
    if unknown:
        sys.exit(f"summarize: dropped.json names tasks that are not candidates: {unknown}")
    costs, rows, d, k, f = [], [], 0, 0, 0
    for subject, task, atom in tasks:
        name = f"{subject}-{task}"
        screen = read_json(results / "screen" / f"{name}.json")
        mutants = {}
        for kind in ("target", "control"):
            path = results / "mutant" / f"{name}-{kind}.json"
            data = read_json(path)
            mutants[kind] = None if data is None else only_arm(data, path)
        for entry in ([] if screen is None else screen["results"]) + [m for m in mutants.values() if m]:
            costs += costed(entry)
        said = f"dropped ({dropped[task]}); " if task in dropped else ""
        if screen is None:
            rows.append(f"{subject}/{task} ({atom}): {said}unscreened, not discriminating")
            continue
        without, inline = arm_of(screen, "without"), arm_of(screen, "inline")
        discriminating = (without is not None and inline is not None
                          and without["pass_at_k"] is False and inline["pass_hat_k"] is True)
        said += "; ".join(f"{label} {'missing' if arm is None else passed_of(arm)}"
                          for label, arm in (("without", without), ("inline", inline)))
        if not discriminating:
            rows.append(f"{subject}/{task} ({atom}): {said}; not discriminating")
            continue
        d += 1
        target, control = mutants["target"], mutants["control"]
        caught = task not in dropped and target is not None and target["pass_hat_k"] is False
        alarm = task in dropped or control is None or control["pass_hat_k"] is not True
        k += caught
        f += alarm
        said += "; discriminating"
        said += f"; target {'unrun' if target is None else passed_of(target)}, {'caught' if caught else 'not caught'}"
        said += f"; control {'unrun' if control is None else passed_of(control)}, "
        said += "false alarm" if alarm else "no false alarm"
        rows.append(f"{subject}/{task} ({atom}): {said}")
    c = len(tasks)
    m = math.fsum(costs) / len(costs) if costs else None
    runs = -(-40 * c // d) * 6 + 40 * 4 * 3 if d else None
    projected = m * runs if m is not None and runs is not None else None
    met = [d >= 4, d > 0 and 3 * k >= 2 * d, d > 0 and 3 * f <= d, projected is not None and projected <= 200]
    numbers = (f"{d} of {c} candidates discriminating, {k} of {d} targets caught, {f} of {d} control false alarms, "
               + ("no costed run" if m is None else f"${m:.4f} a run") + ", projected cost "
               + ("undefined" if projected is None else f"${projected:.2f}"))
    if all(met):
        verdict = f"{PREFIX}go: {numbers}"
    else:
        missed = ", ".join(f"{i} ({text})" for i, (ok, text) in enumerate(zip(met, CONDITIONS), 1) if not ok)
        verdict = f"{PREFIX}no-go: {numbers}; not met: {missed}"
    return {"c": c, "d": d, "k": k, "f": f, "m": m, "costed": len(costs), "runs": runs, "projected": projected,
            "met": met, "rows": rows, "verdict": verdict}


def report(r):
    print(f"candidates (C): {r['c']}")
    for row in r["rows"]:
        print(f"  {row}")
    print(f"discriminating (D): {r['d']}")
    print(f"yield (D / C): {r['d']} of {r['c']} ({100 * r['d'] / r['c']:.0f}%)")
    print(f"targets caught (K): {r['k']} of {r['d']}")
    print(f"control false alarms (F): {r['f']} of {r['d']}")
    print("mean cost of a finished run (m): "
          + ("undefined, no finished run" if r["m"] is None else f"${r['m']:.4f} over {r['costed']} runs"))
    print("projected cost of the larger experiment: "
          + ("undefined" if r["projected"] is None else
             f"${r['projected']:.2f} = m x (ceil(40 x {r['c']} / {r['d']}) x 6 + 40 x 4 x 3) = m x {r['runs']} runs"))
    for i, (ok, text) in enumerate(zip(r["met"], CONDITIONS), 1):
        print(f"condition {i}, {text}: {'met' if ok else 'not met'}")
    print(r["verdict"])


def self_test():
    cases = sorted(p for p in (HERE / "selftest").iterdir() if p.is_dir())
    bad = 0
    for case in cases:
        expected = (case / "expected.txt").read_text().strip()
        got = measure(case)["verdict"]
        bad += got != expected
        print(f"ok  {case.name}: {got}" if got == expected else
              f"BAD {case.name}:\n  computed {got}\n  expected {expected}")
    print(f"{len(cases) - bad} of {len(cases)} made-up cases give the verdict line worked out for them by hand")
    return 0 if cases and not bad else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--results", metavar="DIR", type=Path, default=HERE / "results",
                        help="read results from DIR instead of results/ beside this script")
    parser.add_argument("--check", metavar="WRITEUP", type=Path,
                        help="exit 0 only when WRITEUP holds the computed verdict line and no other")
    parser.add_argument("--self-test", action="store_true", help="check the made-up cases under selftest/")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if not args.results.is_dir():
        tasks = candidates()
        print(f"candidates (C): {len(tasks)}")
        for subject, task, atom in tasks:
            print(f"  {subject}/{task} ({atom})")
        print(f"no results exist yet ({args.results.name}/ is not there): nothing has been run, so there is no verdict")
        if args.check:
            print(f"--check: no results, so {args.check.name} cannot hold a computed verdict")
            return 1
        return 0
    r = measure(args.results)
    report(r)
    if args.check:
        lines = [line for line in args.check.read_text().splitlines() if line.startswith(PREFIX)]
        if lines != [r["verdict"]]:
            print(f"--check: {args.check.name} has {len(lines)} verdict line(s) and should have exactly the one above")
            return 1
        print(f"--check: {args.check.name} holds this verdict line and no other")
    return 0


if __name__ == "__main__":
    sys.exit(main())
