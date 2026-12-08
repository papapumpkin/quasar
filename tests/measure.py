#!/usr/bin/env python3
"""Measure how long the test suite takes, as the median of several runs.

    python3 tests/measure.py                      # the whole suite, three runs
    python3 tests/measure.py --runs 1 test_ledger # a subset, once
    python3 tests/measure.py --save before.txt    # keep the result to compare with later
    python3 tests/measure.py --before before.txt --target 10 --floor-ratio 2

Each run is `python3 tests/run.py -j J --nice 10 [names]` from the checkout's
root, so it measures what developers run. The final line is
`suite_seconds=<median wall> cpu_seconds=<median cpu> tests=<n> workers=<J> runs=<R>`,
where cpu is the user + system time of the runner and every process it waited
for. A run fails when the runner exits nonzero or runs a different number of
tests than this script discovers; then there is no final line, nothing is
saved and nothing compared. The exit status is nonzero when a run fails or
when a comparison with --before misses its floor.
"""
import argparse
import os
import re
import resource
import statistics
import subprocess
import sys
import time
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS)
RAN = re.compile(r"^Ran (\d+) tests in [\d.]+s with \d+ workers", re.MULTILINE)
TAIL = 40


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def discover(names):
    """Count the tests the runner should run, the way tests/run.py collects them."""
    if TESTS not in sys.path:
        sys.path.insert(0, TESTS)
    loader = unittest.TestLoader()
    if names:
        suite = unittest.TestSuite(loader.loadTestsFromName(n) for n in names)
    else:
        suite = loader.discover(TESTS, top_level_dir=TESTS)
    return sum(1 for _ in flatten(suite))


def children_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def run_once(jobs, names):
    """Run the suite once: (exit status, wall seconds, cpu seconds, tests the runner ran, output)."""
    cmd = [sys.executable, os.path.join("tests", "run.py"), "-j", str(jobs), "--nice", "10", *names]
    cpu_began, began = children_cpu(), time.monotonic()
    proc = subprocess.run(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace")
    wall, cpu = time.monotonic() - began, children_cpu() - cpu_began
    counts = RAN.findall(proc.stdout)
    ran = int(counts[-1]) if counts else None
    return proc.returncode, wall, cpu, ran, proc.stdout


def read_saved(path):
    """The fields of a final line saved with --save, as floats."""
    with open(path) as f:
        line = f.read().strip()
    fields = dict(part.split("=", 1) for part in line.split() if "=" in part)
    try:
        return {key: float(fields[key]) for key in ("suite_seconds", "cpu_seconds", "tests")}
    except (KeyError, ValueError):
        raise ValueError(f"{path} does not hold a line saved by --save: {line!r}")


def positive(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}")
    if not value > 0 or value == float("inf"):
        raise argparse.ArgumentTypeError(f"must be a positive number: {text!r}")
    return value


def at_least_one(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}")
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1: {text!r}")
    return value


def compare(saved, after, cpu_after, tests_after, target, ratio):
    """Print the comparison with a saved measurement; True when the floor is passed."""
    before = saved["suite_seconds"]
    floor = before / ratio
    speedup = f"{before / after:.2f}" if after else "inf"
    print(f"target={target:g}s floor={floor:.1f}s before={before:.1f}s after={after:.1f}s"
          f" speedup={speedup}x tests_before={saved['tests']:.0f} tests_after={tests_after}"
          f" cpu_before={saved['cpu_seconds']:.1f}s cpu_after={cpu_after:.1f}s")
    passed = after <= floor and tests_after >= saved["tests"]
    print("floor pass" if passed else "floor missed")
    print("target reached" if after <= target else "target missed")
    return passed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("names", nargs="*", help="unittest names to run (default: the whole suite)")
    parser.add_argument("--runs", type=at_least_one, default=3, help="runs to take the median of (default: 3)")
    parser.add_argument("--jobs", type=at_least_one, default=max(1, (os.cpu_count() or 4) // 2),
                        help="workers for tests/run.py (default: half the CPUs)")
    parser.add_argument("--save", metavar="PATH", help="also write the final line to PATH")
    parser.add_argument("--before", metavar="PATH", help="compare with a line saved by --save")
    parser.add_argument("--target", type=positive, metavar="T", help="seconds to reach (with --before)")
    parser.add_argument("--floor-ratio", type=positive, metavar="X",
                        help="pass when after <= before/X (with --before)")
    args = parser.parse_args(argv)

    saved = None
    if args.before is not None:
        if args.target is None or args.floor_ratio is None:
            parser.error("--before needs --target and --floor-ratio")
        try:
            saved = read_saved(args.before)
        except (OSError, ValueError) as e:
            parser.error(f"--before: {e}")
    elif args.target is not None or args.floor_ratio is not None:
        parser.error("--target and --floor-ratio need --before")

    tests = discover(args.names)
    if not tests:
        print("no tests discovered", file=sys.stderr)
        return 1

    walls, cpus, ok = [], [], True
    for i in range(1, args.runs + 1):
        status, wall, cpu, ran, output = run_once(args.jobs, args.names)
        good = status == 0 and ran == tests
        walls.append(wall)
        cpus.append(cpu)
        print(f"run {i}: {wall:.1f}s wall, {cpu:.1f}s cpu, {'?' if ran is None else ran} tests,"
              f" {'ok' if good else 'failed'}", flush=True)
        if not good:
            ok = False
            print("\n".join(output.splitlines()[-TAIL:]))
            if status == 0:
                print(f"tests/run.py ran {'no count of' if ran is None else ran} tests;"
                      f" {tests} were discovered")

    if not ok:
        print("a run failed, so no measurement is reported")
        return 1
    wall, cpu = round(statistics.median(walls), 1), round(statistics.median(cpus), 1)
    line = f"suite_seconds={wall:.1f} cpu_seconds={cpu:.1f} tests={tests} workers={args.jobs} runs={args.runs}"
    print(line)
    if args.save:
        with open(args.save, "w") as f:
            f.write(line + "\n")
    if saved and not compare(saved, wall, cpu, tests, args.target, args.floor_ratio):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
