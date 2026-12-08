#!/usr/bin/env python3
"""Run the test suite in parallel across worker processes.

    python3 tests/run.py            # every test, half the CPUs, at low priority
    python3 tests/run.py -j 4       # four workers
    python3 tests/run.py test_ledger test_quasar.CheckTests   # a subset, by unittest name

Most of the suite's time is spent waiting on git, shells and child processes, not
on Python, so tests run one at a time in each of J worker processes: each test
already makes its own temporary repository and QUASAR_HOME, and chdir and
environment changes stay in the worker that made them. A class with class
fixtures (setUpClass or tearDownClass) runs as one batch in one worker, so what
it sets up is shared by all its tests. Each test's output is captured and shown
only if it fails. The exit status is 0 only when every test passes.

Workers are plain child processes that exit normally when the run ends, so what
a test module registers with atexit (a template folder, a server thread's
socket) is cleaned up then.

While it collects the tests, the runner compiles the test helpers written in C
(tests/fake_claude_client.c) with $CC, or cc on PATH, into a temporary folder it
removes when the run ends. A helper that doesn't build is left out, and tests
use the Python one instead.
"""
import argparse
import json
import os
import selectors
import shlex
import shutil
import subprocess
import sys
import tempfile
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
    tests, broken = [], []
    for test in flatten(suite):
        # A module that fails to import shows up as a _FailedTest; run it in-process
        # below so its error is reported like any other failure.
        (broken if type(test).__name__ == "_FailedTest" else tests).append(test)
    return tests, broken


def has_class_fixture(cls):
    base = unittest.TestCase
    return (cls.setUpClass.__func__ is not base.setUpClass.__func__
            or cls.tearDownClass.__func__ is not base.tearDownClass.__func__)


def batches(tests):
    """Work for the workers: one test each, but all the tests of a class with class
    fixtures in one batch. Batches go first: they are the longest pieces of work."""
    singles, shared = [], {}
    for test in tests:
        cls = type(test)
        if has_class_fixture(cls):
            shared.setdefault(cls, []).append(test.id())
        else:
            singles.append([test.id()])
    return list(shared.values()) + singles


class Result(unittest.TestResult):
    """Hands each test's outcome, [id, status, text, seconds], to emit as the test
    stops. Problems of class and module fixtures, which belong to no one test,
    are kept in fixture_errors, or in fixture_skip when a fixture skipped."""

    def __init__(self, emit):
        super().__init__()
        self.buffer = True
        self.emit = emit
        self.fixture_errors, self.fixture_skip = [], None

    def startTest(self, test):
        super().startTest(test)
        # The id now: a test may set an attribute named id.
        self.current, self.began = test.id(), time.monotonic()
        self.fails, self.errors_now, self.skip, self.unexpected = [], [], False, False

    def addError(self, test, err):
        super().addError(test, err)
        text = self._exc_info_to_string(err, test)
        (self.errors_now if isinstance(test, unittest.TestCase) else self.fixture_errors).append(text)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.fails.append(self._exc_info_to_string(err, test))

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            failed = issubclass(err[0], test.failureException)
            (self.fails if failed else self.errors_now).append(self._exc_info_to_string(err, test))

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        if isinstance(test, unittest.TestCase):
            self.skip = True
        else:
            self.fixture_skip = reason

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.unexpected = True

    def stopTest(self, test):
        super().stopTest(test)
        secs = time.monotonic() - self.began
        if self.fails:
            status, text = "fail", "\n".join(self.fails)
        elif self.errors_now:
            status, text = "error", "\n".join(self.errors_now)
        elif self.unexpected:
            status, text = "fail", "unexpected success"
        else:
            status, text = ("skip" if self.skip else "ok"), ""
        self.emit([self.current, status, text, secs])


def run_batch(ids, emit):
    """Run tests in one suite, so class fixtures are set up once for them all, and
    emit one outcome per id. Each outcome goes out as its test stops, except the
    last test's: a failing tearDownClass after it makes it an error. Tests a
    failed class fixture kept from running are errors (or skips, if it skipped)."""
    done, held = set(), []

    def stopped(outcome):
        if outcome[0] not in ids:   # a test the loader made up to report its own error
            if outcome[2]:
                result.fixture_errors.append(outcome[2])
            return
        done.add(outcome[0])
        (held.append if outcome[0] == ids[-1] else emit)(outcome)

    result = Result(stopped)
    try:
        loader = unittest.TestLoader()
        unittest.TestSuite(loader.loadTestsFromName(i) for i in ids).run(result)
    except Exception:
        result.fixture_errors.append(traceback.format_exc())
    problem = "\n".join(result.fixture_errors)
    for outcome in held:
        if problem:
            outcome[1], outcome[2] = "error", "\n".join(filter(None, [outcome[2], problem]))
        emit(outcome)
    for test_id in ids:
        if test_id not in done:
            if problem or result.fixture_skip is None:
                emit([test_id, "error", problem or "the test did not run", 0.0])
            else:
                emit([test_id, "skip", "", 0.0])


def worker(tasks_fd, results_fd):
    """Run each batch read from tasks_fd and write one JSON line per test to
    results_fd, then a null line when the batch is done."""
    # The runner passed these down as inheritable; no process a test starts may
    # hold them, or the runner would wait on it for end-of-file after this worker
    # died.
    os.set_inheritable(tasks_fd, False)
    os.set_inheritable(results_fd, False)
    sys.path.insert(0, TESTS)
    with os.fdopen(tasks_fd, "r") as tasks, os.fdopen(results_fd, "w") as results:
        def emit(outcome):
            results.write(json.dumps(outcome) + "\n")
            results.flush()

        for line in tasks:
            run_batch(json.loads(line), emit)
            emit(None)


def build_tools(folder):
    """Start compiling the C fake claude client into folder. Returns a function
    that waits for the build and, when it succeeded, sets QUASAR_TEST_FAKE_CLAUDE
    to the client for the workers. Any it inherited (from a run whose worker
    started this one) is dropped, with the server socket it pointed to."""
    for name in ("QUASAR_TEST_FAKE_CLAUDE", "FAKE_CLAUDE_SOCKET"):
        os.environ.pop(name, None)
    cc = shlex.split(os.environ["CC"]) if os.environ.get("CC") else [shutil.which("cc")]
    if not cc or not cc[0]:
        return lambda: None
    client = os.path.join(folder, "fake-claude")
    script = os.path.join(TESTS, "fake_claude.py")
    try:
        build = subprocess.Popen(
            [*cc, "-O1", "-o", client, f"-DFAKE_CLAUDE_SCRIPT={json.dumps(script)}",
             os.path.join(TESTS, "fake_claude_client.c")],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except OSError as e:
        message = f"tests/run.py: can't build the C fake claude client ({e}); tests use the Python fake"
        return lambda: print(message, file=sys.stderr)

    def built():
        _, err = build.communicate()
        if build.returncode == 0:
            os.environ["QUASAR_TEST_FAKE_CLAUDE"] = client
        else:
            print(f"tests/run.py: can't build the C fake claude client ({cc[0]} exited {build.returncode});"
                  f" tests use the Python fake\n{err}", file=sys.stderr)
    return built


class Worker:
    """A worker process, fed batches on one pipe and answering on another."""

    def __init__(self):
        tasks_r, self.tasks = os.pipe()
        self.results, results_w = os.pipe()
        self.proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--worker", str(tasks_r), str(results_w)],
            stdin=subprocess.DEVNULL, pass_fds=(tasks_r, results_w))
        os.close(tasks_r)
        os.close(results_w)
        self.buffer, self.pending = b"", []

    def send(self, batch):
        self.pending = list(batch)
        try:
            os.write(self.tasks, (json.dumps(batch) + "\n").encode())
        except BrokenPipeError:
            pass    # it died: its results pipe ends and its batch is reported then

    def lines(self):
        """The complete lines read now; None once the worker has exited."""
        chunk = os.read(self.results, 1 << 16)
        if not chunk:
            return None
        self.buffer += chunk
        *lines, self.buffer = self.buffer.split(b"\n")
        return [json.loads(line) for line in lines]

    def stop(self):
        """Tell the worker there is no more work: it exits once its batch is done."""
        if self.tasks is not None:
            os.close(self.tasks)
            self.tasks = None

    def close(self):
        self.stop()
        self.proc.wait()
        os.close(self.results)


def run_all(work, jobs, report):
    """Hand the batches out to at most `jobs` workers, each taking batch after
    batch, and call report(outcome) for each test. A new worker starts only to
    replace one that died."""
    queue = list(reversed(work))
    sel = selectors.DefaultSelector()
    workers = []

    def start():
        w = Worker()
        workers.append(w)
        sel.register(w.results, selectors.EVENT_READ, w)
        w.send(queue.pop())

    try:
        for _ in range(min(jobs, len(queue))):
            start()
        while sel.get_map():
            for key, _ in sel.select():
                w = key.data
                lines = w.lines()
                if lines is None:   # it died: its batch's unfinished tests failed
                    sel.unregister(w.results)
                    workers.remove(w)
                    w.close()
                    for test_id in w.pending:
                        report((test_id, "error", f"the worker exited {w.proc.returncode} during the test", 0.0))
                    if queue:
                        start()
                    continue
                for outcome in lines:
                    if outcome is not None:
                        w.pending.remove(outcome[0])
                        report(tuple(outcome))
                    elif queue:
                        w.send(queue.pop())
                    else:
                        sel.unregister(w.results)
                        w.stop()
    finally:
        for w in workers:
            w.stop()
        for w in workers:
            w.close()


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

    # Run at low priority so the machine stays responsive; the workers and every
    # process they start inherit it.
    if args.nice:
        os.nice(args.nice)
    sys.path.insert(0, TESTS)
    tools = tempfile.TemporaryDirectory(prefix="quasar-tests-")
    built = build_tools(tools.name)
    tests, broken = collect(args.names)
    began = time.monotonic()
    results = []
    for test in broken:
        r = unittest.TestResult()
        test.run(r)
        for _, text in r.errors + r.failures:
            results.append((test.id(), "error", text, 0.0))

    def report(res):
        results.append(res)
        test_id, status, _, secs = res
        if args.verbose:
            print(f"{status:5} {secs:6.2f}s {test_id}", flush=True)
        elif status in ("fail", "error"):
            print(f"\n{status.upper()}: {test_id}", flush=True)
        elif len(results) % 50 == 0:
            print(".", end="", flush=True)

    with tools:
        built()
        if tests:
            run_all(batches(tests), args.jobs, report)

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
    if sys.argv[1:2] == ["--worker"]:
        worker(int(sys.argv[2]), int(sys.argv[3]))
    else:
        sys.exit(main())
