"""Tests for tests/run.py, the parallel test runner.

Each test writes small test modules to a temporary folder and runs the runner on
them, the way a developer runs it on the suite.

Run: python3 tests/run.py -v test_run
"""

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parent / "run.py"
VERBOSE_LINE = re.compile(r"^(ok|fail|error|skip)\s+\d+\.\d\ds (\S+)$")


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="run-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write_module(self, name, source):
        (self.dir / f"{name}.py").write_text("import os, sys, time, unittest\n"
                                             "OUT = os.environ['RUN_TEST_OUT']\n\n"
                                             + textwrap.dedent(source))

    def run_tests(self, *names, jobs=1, nice=0, env=None):
        """Run the runner with -v, with env added to its environment; return its
        exit status, output, and the reported tests as [(status, short test id)]
        in the order they finished."""
        env = dict(os.environ, PYTHONPATH=str(self.dir), RUN_TEST_OUT=str(self.dir), **(env or {}))
        proc = subprocess.run(
            [sys.executable, str(RUNNER), "-v", "-j", str(jobs), "--nice", str(nice), *names],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        reported = [(m[1], m[2].split(".", 1)[1]) for m in map(VERBOSE_LINE.match, proc.stdout.splitlines()) if m]
        return proc.returncode, proc.stdout + proc.stderr, reported

    def lines(self, name):
        path = self.dir / name
        return path.read_text().split() if path.exists() else []

    def test_every_kind_of_outcome_is_reported_with_its_status(self):
        self.write_module("sample_outcomes", """
            class Outcomes(unittest.TestCase):
                def test_ok(self):
                    pass

                def test_fail(self):
                    self.assertEqual(1, 2)

                def test_error(self):
                    raise RuntimeError("broken")

                def test_skip(self):
                    self.skipTest("not here")

                def test_subtest_failure(self):
                    for i in range(3):
                        with self.subTest(i=i):
                            self.assertNotEqual(i, 1)

                @unittest.expectedFailure
                def test_expected_failure(self):
                    self.assertEqual(1, 2)

                @unittest.expectedFailure
                def test_unexpected_success(self):
                    pass
        """)

        status, output, reported = self.run_tests("sample_outcomes")

        self.assertEqual(sorted(reported), sorted([
            ("ok", "Outcomes.test_ok"), ("fail", "Outcomes.test_fail"),
            ("error", "Outcomes.test_error"), ("skip", "Outcomes.test_skip"),
            ("fail", "Outcomes.test_subtest_failure"), ("ok", "Outcomes.test_expected_failure"),
            ("fail", "Outcomes.test_unexpected_success"),
        ]), output)
        self.assertIn("RuntimeError: broken", output)
        self.assertIn("Ran 7 tests", output)
        self.assertIn("4 failed, 1 skipped", output)
        self.assertEqual(status, 1)

    def test_a_class_fixture_is_set_up_once_for_all_its_tests(self):
        self.write_module("sample_shared", """
            def record(name):
                with open(os.path.join(OUT, name), "a") as f:
                    f.write(f"{os.getpid()}\\n")

            class Shared(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    record("setups")

                def test_one(self):
                    record("tests")

                def test_two(self):
                    record("tests")

                def test_three(self):
                    record("tests")
        """)

        status, output, reported = self.run_tests("sample_shared", jobs=3)

        self.assertEqual([s for s, _ in reported], ["ok"] * 3, output)
        setups = self.lines("setups")
        self.assertEqual(len(setups), 1)
        self.assertEqual(self.lines("tests"), setups * 3, "every test ran in the worker that set the class up")
        self.assertEqual(status, 0)

    def test_classes_with_class_fixtures_start_before_single_tests(self):
        self.write_module("sample_order", """
            class A_Singles(unittest.TestCase):
                def test_one(self):
                    pass

                def test_two(self):
                    pass

            class B_Shared(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    pass

                def test_one(self):
                    pass

                def test_two(self):
                    pass
        """)

        _, output, reported = self.run_tests("sample_order")

        self.assertEqual([t for _, t in reported], [
            "B_Shared.test_one", "B_Shared.test_two", "A_Singles.test_one", "A_Singles.test_two"], output)

    def test_a_failing_setUpClass_is_an_error_for_each_test_of_its_class(self):
        self.write_module("sample_bad_setup", """
            class NoDatabase(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    raise RuntimeError("no database")

                def test_one(self):
                    pass

                def test_two(self):
                    pass

            class Fine(unittest.TestCase):
                def test_alone(self):
                    pass
        """)

        status, output, reported = self.run_tests("sample_bad_setup")

        self.assertEqual(sorted(reported), [
            ("error", "NoDatabase.test_one"), ("error", "NoDatabase.test_two"), ("ok", "Fine.test_alone")], output)
        self.assertEqual(output.count("RuntimeError: no database"), 2, output)
        self.assertEqual(status, 1)

    def test_a_failing_tearDownClass_is_an_error_for_the_last_test_of_its_class(self):
        self.write_module("sample_bad_teardown", """
            class LeavesAMess(unittest.TestCase):
                @classmethod
                def tearDownClass(cls):
                    raise RuntimeError("could not clean up")

                def test_one(self):
                    pass

                def test_two(self):
                    pass
        """)

        status, output, reported = self.run_tests("sample_bad_teardown")

        self.assertEqual(reported, [("ok", "LeavesAMess.test_one"), ("error", "LeavesAMess.test_two")], output)
        self.assertIn("RuntimeError: could not clean up", output)
        self.assertEqual(status, 1)

    def test_a_worker_that_exits_mid_test_is_an_error_and_the_other_tests_still_run(self):
        self.write_module("sample_exit", """
            class Singles(unittest.TestCase):
                def test_a(self):
                    pass

                def test_b_exits(self):
                    os._exit(3)

                def test_c(self):
                    pass
        """)

        status, output, reported = self.run_tests("sample_exit")

        self.assertEqual(reported, [
            ("ok", "Singles.test_a"), ("error", "Singles.test_b_exits"), ("ok", "Singles.test_c")], output)
        self.assertIn("Ran 3 tests", output)
        self.assertEqual(status, 1)

    def test_a_worker_that_exits_mid_class_reports_the_tests_it_had_not_finished(self):
        self.write_module("sample_exit_batch", """
            class Shared(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    pass

                def test_1(self):
                    pass

                def test_2_exits(self):
                    os._exit(3)

                def test_3(self):
                    pass

            class Single(unittest.TestCase):
                def test_after(self):
                    pass
        """)

        status, output, reported = self.run_tests("sample_exit_batch")

        self.assertEqual(sorted(reported), [
            ("error", "Shared.test_2_exits"), ("error", "Shared.test_3"),
            ("ok", "Shared.test_1"), ("ok", "Single.test_after")], output)
        self.assertEqual(status, 1)

    def test_a_process_left_behind_by_a_dead_worker_does_not_hold_up_the_run(self):
        self.write_module("sample_orphan", """
            import subprocess

            class LeavesAChild(unittest.TestCase):
                def test_detaches_then_dies(self):
                    child = subprocess.Popen(["sleep", "30"], close_fds=False, start_new_session=True,
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
                    with open(os.path.join(OUT, "child"), "w") as f:
                        f.write(str(child.pid))
                    os._exit(1)
        """)
        self.addCleanup(self.kill_recorded_child)

        began = time.monotonic()
        status, output, reported = self.run_tests("sample_orphan")

        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(reported, [("error", "LeavesAChild.test_detaches_then_dies")], output)
        self.assertEqual(status, 1)

    def kill_recorded_child(self):
        for pid in self.lines("child"):
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_atexit_handlers_of_test_modules_run_when_the_run_ends(self):
        self.write_module("sample_atexit", """
            import atexit

            def clean_up():
                with open(os.path.join(OUT, "cleaned"), "a") as f:
                    f.write(f"{os.getpid()}\\n")

            atexit.register(clean_up)

            class Uses(unittest.TestCase):
                def test_records_its_worker(self):
                    with open(os.path.join(OUT, "worker"), "w") as f:
                        f.write(str(os.getpid()))
        """)

        status, output, _ = self.run_tests("sample_atexit")

        self.assertEqual(status, 0, output)
        [worker] = self.lines("worker")
        self.assertIn(worker, self.lines("cleaned"))

    def test_each_worker_runs_test_after_test_so_at_most_j_run_at_once(self):
        self.write_module("sample_workers", """
            class Many(unittest.TestCase):
                def record(self):
                    with open(os.path.join(OUT, "pids"), "a") as f:
                        f.write(f"{os.getpid()}\\n")
                    time.sleep(0.1)

                def test_1(self): self.record()
                def test_2(self): self.record()
                def test_3(self): self.record()
                def test_4(self): self.record()
                def test_5(self): self.record()
                def test_6(self): self.record()
        """)

        status, output, _ = self.run_tests("sample_workers", jobs=2)

        self.assertEqual(status, 0, output)
        pids = self.lines("pids")
        self.assertEqual(len(pids), 6)
        self.assertEqual(len(set(pids)), 2)

    def test_tests_run_at_the_lowered_priority(self):
        self.write_module("sample_nice", """
            class Priority(unittest.TestCase):
                def test_records_its_niceness(self):
                    with open(os.path.join(OUT, "niceness"), "w") as f:
                        f.write(str(os.nice(0)))
        """)

        status, output, _ = self.run_tests("sample_nice", nice=3)

        self.assertEqual(status, 0, output)
        self.assertEqual(self.lines("niceness"), [str(min(os.nice(0) + 3, 19))])

    def test_with_a_missing_compiler_workers_get_no_fake_claude_client(self):
        self.write_module("sample_no_cc", """
            import fake_claude

            class NoClient(unittest.TestCase):
                def test_records_what_it_sees(self):
                    with open(os.path.join(OUT, "seen"), "w") as f:
                        for name in ("QUASAR_TEST_FAKE_CLAUDE", "FAKE_CLAUDE_SOCKET"):
                            f.write(f"{name}={os.environ.get(name, 'unset')}\\n")
                        f.write(fake_claude.executable() + "\\n")
        """)

        status, output, _ = self.run_tests("sample_no_cc", env={
            "CC": "/nonexistent/cc", "QUASAR_TEST_FAKE_CLAUDE": "/inherited/fake-claude",
            "FAKE_CLAUDE_SOCKET": "/inherited/claude.sock"})

        self.assertEqual(status, 0, output)
        self.assertIn("tests use the Python fake", output)
        self.assertEqual(self.lines("seen"), ["QUASAR_TEST_FAKE_CLAUDE=unset", "FAKE_CLAUDE_SOCKET=unset",
                                              str(RUNNER.parent / "fake_claude.py")])

    def test_the_built_client_and_its_socket_are_removed_when_the_run_ends(self):
        # A stand-in compiler, given with an argument as $CC may be: it writes the
        # file named by -o.
        (self.dir / "fake_cc.py").write_text(textwrap.dedent("""
            import sys
            with open(sys.argv[sys.argv.index("-o") + 1], "w") as f:
                f.write("built")
        """))
        self.write_module("sample_client", """
            import fake_claude

            class Client(unittest.TestCase):
                def test_records_its_client_and_socket(self):
                    client = os.environ["QUASAR_TEST_FAKE_CLAUDE"]
                    self.assertEqual(fake_claude.executable(), client)
                    socket = os.environ["FAKE_CLAUDE_SOCKET"]
                    self.assertTrue(os.path.exists(client) and os.path.exists(socket))
                    with open(os.path.join(OUT, "made"), "w") as f:
                        f.write(f"{client}\\n{socket}\\n")
        """)

        status, output, _ = self.run_tests("sample_client", env={
            "CC": shlex.join([sys.executable, str(self.dir / "fake_cc.py")])})

        self.assertEqual(status, 0, output)
        made = self.lines("made")
        self.assertEqual(len(made), 2, output)
        for path in made:
            self.assertFalse(os.path.exists(path), path)


if __name__ == "__main__":
    unittest.main()
