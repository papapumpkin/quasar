"""Tests for tests/surface.py, the snapshot of the CLIs' surface and the test suite
that a refactor must keep.

Run: python3 tests/run.py -v test_surface (also picked up by discovery).
"""

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SURFACE = Path(__file__).resolve().parent / "surface.py"

QUASAR = '''\
#!/usr/bin/env python3
"""Fake quasar: a scheduler with a nested group."""
import argparse
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("status", help="STATUS HELP")
    p.add_argument("--mode", choices=["fast", "slow"], help="how to look")
    p.add_argument("--dir", default=HERE, help="where to look (default: %(default)s)")
    audit = sub.add_parser("audit", help="keep audit records")
    actions = audit.add_subparsers(dest="action", required=True)
    actions.add_parser("start", help="start an audit")
    record = actions.add_parser("record", help="record a result")
    record.add_argument("kind", choices=["findings", "issues"])
    record.add_argument("tags", nargs="*", choices=["x", "y"])
    # EXTRA
    parser.parse_args()


main()
'''

SKILLEVAL = '''\
#!/usr/bin/env python3
"""Fake skilleval: measure a skill."""
import argparse

parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
sub = parser.add_subparsers(dest="command", required=True)
sub.add_parser("atomize", help="split a skill")
sub.add_parser("probe", help="ask the model")
parser.parse_args()
'''

SAMPLE_TESTS = '''\
import unittest


class SampleTests(unittest.TestCase):

    def test_one(self):
        self.assertEqual(1 + 1, 2)

    def test_two(self):
        assert "a" in "abc"


class OtherTests(unittest.TestCase):

    def test_three(self):
        self.assertTrue(True)
'''

QUASAR_HEADERS = [
    "## help scripts/quasar.py",
    "## help scripts/quasar.py status",
    "## help scripts/quasar.py audit",
    "## help scripts/quasar.py audit start",
    "## help scripts/quasar.py audit record",
    "## help scripts/skilleval.py",
    "## help scripts/skilleval.py atomize",
    "## help scripts/skilleval.py probe",
]


def surface(*args, cwd=None):
    return subprocess.run([sys.executable, str(SURFACE), *map(str, args)], cwd=cwd,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)


class TreeCase(unittest.TestCase):
    """Builds synthetic checkouts in a temporary folder whose name has a space."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="surface tests "))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def tree(self, name, quasar=QUASAR, skilleval=SKILLEVAL, tests=None):
        root = self.tmp / name
        (root / "scripts").mkdir(parents=True)
        (root / "tests").mkdir()
        (root / "scripts" / "quasar.py").write_text(quasar)
        (root / "scripts" / "skilleval.py").write_text(skilleval)
        for module, source in (tests if tests is not None else {"test_sample.py": SAMPLE_TESTS}).items():
            (root / "tests" / module).write_text(source)
        return root

    def compare(self, before, after):
        proc = surface("compare", before, after)
        self.assertNotIn(str(self.tmp), proc.stdout)
        return proc


class SnapshotTests(TreeCase):

    def test_snapshot_lists_every_command_then_tests_then_assertions(self):
        proc = surface("snapshot", self.tree("a"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertEqual([line for line in lines if line.startswith("## help")], QUASAR_HEADERS)
        tests_at = lines.index("## tests")
        self.assertEqual(lines[tests_at + 1:], [
            "test_sample.OtherTests",
            "test_sample.OtherTests.test_three",
            "test_sample.SampleTests",
            "test_sample.SampleTests.test_one",
            "test_sample.SampleTests.test_two",
            "## assertions 3",
        ])
        status = proc.stdout.split("## help scripts/quasar.py status\n")[1].split("\n## ")[0]
        self.assertIn("usage: quasar.py status [-h] [--mode {fast,slow}]", status)
        self.assertTrue(status.endswith("exit status 0"), status)

    def test_two_folders_with_the_same_tree_give_identical_snapshots(self):
        first, second = self.tree("first copy"), self.tree("second")
        a, b = surface("snapshot", first), surface("snapshot", second, cwd=self.tmp)
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(a.stdout, b.stdout)
        self.assertIn("<root>/scripts", a.stdout)
        self.assertNotIn(str(self.tmp), a.stdout)
        self.assertNotIn(os.path.realpath(self.tmp), a.stdout)

    def test_snapshot_fails_when_a_test_module_fails_to_import(self):
        root = self.tree("a", tests={"test_sample.py": SAMPLE_TESTS,
                                     "test_broken.py": "import no_such_module_here\n"})
        proc = surface("snapshot", root)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("## assertions", proc.stdout)
        self.assertNotIn("_FailedTest", proc.stdout)
        self.assertIn("test_broken", proc.stderr)
        self.assertIn("no_such_module_here", proc.stderr)

    def test_snapshot_fails_on_a_tree_with_no_tests(self):
        proc = surface("snapshot", self.tree("a", tests={"helper.py": "VALUE = 1\n"}))
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("## assertions", proc.stdout)
        self.assertIn("no tests found", proc.stderr)

    def test_snapshot_fails_when_a_help_command_crashes(self):
        proc = surface("snapshot", self.tree("a", skilleval="raise SystemExit(3)\n"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("## assertions", proc.stdout)
        self.assertIn("scripts/skilleval.py --help: exit status 3", proc.stderr)


class CompareTests(TreeCase):

    def assertFails(self, proc, *expected):
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNotIn("surface pass", proc.stdout)
        for text in expected:
            self.assertIn(text, proc.stdout)
        self.assertLessEqual(len(proc.stdout.splitlines()), 150)

    def test_identical_trees_pass(self):
        proc = self.compare(self.tree("a"), self.tree("b"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), [
            "help commands compared: 8 (before 8, after 8)",
            "tests: before 3 in 2 classes, after 3 in 2 classes, missing ids 0",
            "assertions: before 3, after 3",
            "surface pass",
        ])

    def test_a_changed_help_string_fails_with_a_diff(self):
        after = self.tree("b", quasar=QUASAR.replace("STATUS HELP", "STATUS TEXT"))
        proc = self.compare(self.tree("a"), after)
        self.assertFails(proc, "--- before: scripts/quasar.py\n", "+++ after: scripts/quasar.py\n",
                         "-    status        STATUS HELP", "+    status        STATUS TEXT",
                         "help commands compared: 8 (before 8, after 8)")

    def test_an_added_subcommand_fails(self):
        after = self.tree("b", quasar=QUASAR.replace("# EXTRA", 'sub.add_parser("land", help="land it")'))
        self.assertFails(self.compare(self.tree("a"), after),
                         "help command added: scripts/quasar.py land",
                         "help commands compared: 8 (before 8, after 9)")

    def test_a_removed_nested_subcommand_fails(self):
        after = self.tree("b", quasar=QUASAR.replace('actions.add_parser("start", help="start an audit")', ""))
        self.assertFails(self.compare(self.tree("a"), after),
                         "help command removed: scripts/quasar.py audit start",
                         "help commands compared: 7 (before 8, after 7)")

    def test_a_removed_test_fails(self):
        source = SAMPLE_TESTS.replace("    def test_two(self):\n        assert \"a\" in \"abc\"\n", "")
        after = self.tree("b", tests={"test_sample.py": source + "\n    def test_four(self):\n        assert 1\n"})
        self.assertFails(self.compare(self.tree("a"), after),
                         "test missing: test_sample.SampleTests.test_two",
                         "tests: before 3 in 2 classes, after 3 in 2 classes, missing ids 1")

    def test_a_removed_class_fails(self):
        source = SAMPLE_TESTS.split("class OtherTests")[0]
        self.assertFails(self.compare(self.tree("a"), self.tree("b", tests={"test_sample.py": source})),
                         "test missing: test_sample.OtherTests\n",
                         "test missing: test_sample.OtherTests.test_three",
                         "missing ids 2")

    def test_a_removed_assertion_fails(self):
        source = SAMPLE_TESTS.replace("self.assertTrue(True)", "pass")
        self.assertFails(self.compare(self.tree("a"), self.tree("b", tests={"test_sample.py": source})),
                         "assertions dropped: before 3, after 2")

    def test_adding_tests_and_assertions_passes(self):
        added = SAMPLE_TESTS + textwrap.dedent('''
            class NewTests(unittest.TestCase):

                def test_more(self):
                    self.assertIn(1, [1])
                    assert 2
            ''')
        proc = self.compare(self.tree("a"), self.tree("b", tests={"test_sample.py": added}))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("tests: before 3 in 2 classes, after 4 in 3 classes, missing ids 0", proc.stdout)
        self.assertIn("assertions: before 3, after 5", proc.stdout)
        self.assertEqual(proc.stdout.splitlines()[-1], "surface pass")

    def test_compare_fails_when_before_has_nothing_to_compare(self):
        empty = {"helper.py": "VALUE = 1\n"}
        proc = self.compare(self.tree("a", tests=empty), self.tree("b", tests=empty))
        self.assertFails(proc, "before snapshot failed: no tests found",
                         "before has no test ids: nothing to compare")

    def test_compare_fails_when_after_snapshot_fails(self):
        after = self.tree("b", tests={"test_sample.py": SAMPLE_TESTS, "test_broken.py": "raise ImportError('x')\n"})
        self.assertFails(self.compare(self.tree("a"), after),
                         "after snapshot failed: test discovery: a test module failed to import: test_broken")

    def test_many_broken_test_modules_print_one_line_each_within_150_lines(self):
        broken = {f"test_broken_{i}.py": f"import no_such_module_{i}\n" for i in range(30)}
        after = self.tree("b", tests={"test_sample.py": SAMPLE_TESTS, **broken})
        proc = self.compare(self.tree("a"), after)
        self.assertFails(proc, "after snapshot failed: test discovery: a test module failed to import:"
                         " test_broken_7: ModuleNotFoundError: No module named 'no_such_module_7'\n")
        self.assertNotIn("Traceback", proc.stdout)
        self.assertEqual(sum("failed to import" in line for line in proc.stdout.splitlines()), 30)

    def test_a_long_difference_is_cut_to_150_lines(self):
        many = "\n".join(f"    def test_{i}(self):\n        pass\n" for i in range(300))
        before = self.tree("a", tests={"test_many.py": "import unittest\n\n\nclass ManyTests(unittest.TestCase):\n"
                                       + many})
        proc = self.compare(before, self.tree("b"))
        self.assertFails(proc, "more lines\n", "missing ids 301")


OLD = '''\
"""The old module."""
import os

LIMIT = 3
first, (second, *rest) = 1, (2, 3)
TABLE: dict = {}


def run_git(args):
    """Run git."""
    return os.getcwd(), args


def status():
    return run_git(["status"])


class Store:
    def save(self):
        return self.path
'''

GITOPS = '''\
import os

LIMIT = 3
first, (second, *rest) = 1, (2, 3)


def run_git(args):
    """Run git, now documented differently."""
    return os.getcwd(), args
'''

COMMANDS = '''\
from quasar_core import gitops

TABLE: dict = {}


def status():
    return gitops.run_git(["status"])


class Store:
    def save(self):
        return self.path

def helper():
    return 1
'''


class SplitTests(TreeCase):

    def files(self, **sources):
        paths = []
        for name, source in sources.items():
            path = self.tmp / f"{name}.py"
            path.write_text(source)
            paths.append(path)
        return paths

    def test_a_clean_split_passes_and_counts_identical_definitions(self):
        proc = surface("split", *self.files(old=OLD, gitops=GITOPS, commands=COMMANDS))
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertEqual(proc.stdout.splitlines(), [
            "8 names checked: 8 identical, 0 differ, 0 missing or duplicated",
            "split pass",
        ])

    def test_a_changed_definition_is_reported_but_passes(self):
        changed = GITOPS.replace("return os.getcwd(), args", "return os.getcwd(), list(args)")
        proc = surface("split", *self.files(old=OLD, gitops=changed, commands=COMMANDS))
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("differ from the old definition: run_git\n", proc.stdout)
        self.assertIn("8 names checked: 7 identical, 1 differ", proc.stdout)
        self.assertEqual(proc.stdout.splitlines()[-1], "split pass")

    def test_only_the_attribute_on_a_plain_name_is_reduced(self):
        old, new = self.files(old="def f(self):\n    return self.cache.get(1)\n",
                              new="def f(self):\n    return self.other.get(1)\n")
        proc = surface("split", old, new)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("differ from the old definition: f\n", proc.stdout)
        self.assertIn("1 names checked: 0 identical, 1 differ", proc.stdout)
        old, new = self.files(old="def g():\n    return quasar.os.path.join(1)\n",
                              new="def g():\n    return x.join(1)\n")
        self.assertIn("differ from the old definition: g\n", surface("split", old, new).stdout)

    def test_a_dropped_definition_fails_naming_it(self):
        dropped = COMMANDS.replace("TABLE: dict = {}\n", "")
        proc = surface("split", *self.files(old=OLD, gitops=GITOPS, commands=dropped))
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("missing: TABLE is defined in none of the new files", proc.stdout)
        self.assertNotIn("split pass", proc.stdout)

    def test_a_definition_in_two_new_files_fails_naming_both(self):
        old, gitops, commands = self.files(old=OLD, gitops=GITOPS, commands=COMMANDS + "\nLIMIT = 3\n")
        proc = surface("split", old, gitops, commands)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn(f"duplicated: LIMIT is defined in {gitops}, {commands}", proc.stdout)
        self.assertNotIn("split pass", proc.stdout)


if __name__ == "__main__":
    unittest.main()
