#!/usr/bin/env python3
"""Run the test suite in parallel across worker processes.

    python3 tests/run.py            # every test, half the CPUs, at low priority
    python3 tests/run.py -j 4       # four workers
    python3 tests/run.py test_ledger test_quasar.CheckTests   # a subset, by unittest name

Most of the suite's time is spent waiting on git, shells and child processes, not
on Python, so tests run one per worker process: each test already makes its own
temporary repository and QUASAR_HOME, and chdir and environment changes stay in
the worker that made them. Each test's output is captured and shown only if it
fails. The exit status is 0 only when every test passes.
"""
import argparse
import io
import multiprocessing
import os
import sys
import time
import traceback
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def collect(names):
    loader = unittest.TestLoader()
    if names:
        suite = unittest.TestSuite(loader.loadTestsFromName(n) for n in names)
    else:
        suite = loader.discover(TESTS, top_level_dir=TESTS)
    ids, broken = [], []
    for test in flatten(suite):
        # A module that fails to import shows up as a _FailedTest; run it in-process
        # below so its error is reported like any other failure.
        (broken if type(test).__name__ == "_FailedTest" else ids).append(test)
    return [t.id() for t in ids], broken


class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.buffer = True


def run_one(test_id):
    began = time.monotonic()
    result = Result()
    try:
        unittest.TestLoader().loadTestsFromName(test_id).run(result)
    except Exception:
        return test_id, "error", traceback.format_exc(), time.monotonic() - began
    for kind, problems in (("fail", result.failures), ("error", result.errors)):
        if problems:
            return test_id, kind, "\n".join(text for _, text in problems), time.monotonic() - began
    if result.unexpectedSuccesses:
        return test_id, "fail", "unexpected success", time.monotonic() - began
    status = "skip" if result.skipped and not result.testsRun - len(result.skipped) else "ok"
    return test_id, status, "", time.monotonic() - began


def init_worker(niceness):
    sys.path.insert(0, TESTS)
    # Run at low priority so the machine stays responsive; git and the shells the
    # tests start inherit it.
    if niceness:
        os.nice(niceness)
    # Workers must not inherit a stdin the tests could block on.
    sys.stdin = open(os.devnull)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("names", nargs="*", help="unittest names to run (default: discover all)")
    parser.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 4) // 2),
                        help="worker processes (default: half the CPUs)")
    parser.add_argument("--nice", type=int, default=10,
                        help="priority to lower workers by, 0 for none (default: 10)")
    parser.add_argument("-v", "--verbose", action="store_true", help="print every test as it finishes")
    parser.add_argument("--durations", type=int, default=0, metavar="N", help="show the N slowest tests")
    args = parser.parse_args(argv)

    sys.path.insert(0, TESTS)
    ids, broken = collect(args.names)
    began = time.monotonic()
    results = []
    for test in broken:
        r = Result()
        test.run(r)
        for _, text in r.errors + r.failures:
            results.append((test.id(), "error", text, 0.0))

    ctx = multiprocessing.get_context("spawn")
    # Workers live for the whole run: on GitHub's macOS runners each new process
    # pays a one-off ~35s stall, so recycling them costs minutes.
    with ctx.Pool(args.jobs, initializer=init_worker, initargs=(args.nice,)) as pool:
        for done, res in enumerate(pool.imap_unordered(run_one, ids), 1):
            results.append(res)
            test_id, status, _, secs = res
            if args.verbose:
                print(f"{status:5} {secs:6.2f}s {test_id}", flush=True)
            elif status in ("fail", "error"):
                print(f"\n{status.upper()}: {test_id}", flush=True)
            elif done % 50 == 0:
                print(".", end="", flush=True)

    elapsed = time.monotonic() - began
    bad = [r for r in results if r[1] in ("fail", "error")]
    for test_id, status, text, _ in sorted(bad):
        print(f"\n{'=' * 70}\n{status.upper()}: {test_id}\n{'-' * 70}\n{text}")
    if args.durations:
        print(f"\nSlowest {args.durations} tests:")
        for test_id, _, _, secs in sorted(results, key=lambda r: -r[3])[:args.durations]:
            print(f"  {secs:6.2f}s  {test_id}")
    skipped = sum(1 for r in results if r[1] == "skip")
    print(f"\nRan {len(results)} tests in {elapsed:.1f}s with {args.jobs} workers"
          f" — {len(bad)} failed, {skipped} skipped")
    return 1 if bad or not results else 0


if __name__ == "__main__":
    sys.exit(main())
