"""Tests for the check and proof linter: scripts/check_lint.py and its warnings in
`quasar.py validate`.

Run: python3 -m unittest -v tests/test_check_lint.py
"""

import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_quasar import Fixture  # noqa: E402

import check_lint  # noqa: E402  (test_quasar puts scripts/ on sys.path)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "check-lint"


def rules(command, kind="checks", scope="phase"):
    return [rule for rule, _, _ in check_lint.findings(command, kind, scope)]


class CannotFailTests(unittest.TestCase):
    def test_warns_on_a_check_that_passes_whatever_happens(self):
        for command in ("make test || true", "make test || :", "make test || exit 0",
                        "make test; true", "make test ; :", "make test; exit 0",
                        "make test || echo failed", "make test || true  # a note",
                        "make test || true;"):
            with self.subTest(command=command):
                self.assertEqual(rules(command), ["cannot-fail"])
                self.assertEqual(rules(command, scope="nebula"), ["cannot-fail"])

    def test_quiet_when_the_command_can_still_fail(self):
        for command in ("make test && true", "make test || exit 1", "true; make test",
                        "make test || echo failed; exit 1", "echo '|| true'", "make test"):
            with self.subTest(command=command):
                self.assertEqual(rules(command), [])

    def test_not_applied_to_proof(self):
        self.assertEqual(rules("make report || true", kind="proof"), [])


class UnpipedStatusTests(unittest.TestCase):
    def test_warns_when_a_filter_ends_the_last_pipeline(self):
        for stage in ("head -5", "tail -40", "sed -n 1p", "awk '{print}'", "cat", "tee out.txt",
                      "sort", "uniq", "cut -d: -f1", "tr a b", "wc -l", "/usr/bin/tail -1"):
            command = f"python3 -m unittest 2>&1 | {stage}"
            with self.subTest(command=command):
                self.assertEqual(rules(command), ["unpiped-status"])
                self.assertEqual(rules(command, scope="nebula"), ["unpiped-status"])
                self.assertEqual(rules(command, kind="proof"), ["unpiped-status"])

    def test_head_fix_swaps_in_sed_so_pipefail_cannot_fail_on_sigpipe(self):
        for stage, sed in (("head -80", "sed -n 1,80p"), ("head -n 5", "sed -n 1,5p"),
                           ("head -n5", "sed -n 1,5p"), ("head", "sed -n 1,10p")):
            with self.subTest(stage=stage):
                (warning,) = check_lint.warnings("p.md", "proof", [f"git diff x | {stage}"], "phase")
                self.assertIn(f"replace `{stage}` with `{sed}`", warning)
        for stage in ("tail -40", "head -c 100"):
            with self.subTest(stage=stage):
                (warning,) = check_lint.warnings("p.md", "proof", [f"git diff x | {stage}"], "phase")
                self.assertIn("start the command with `set -o pipefail;`", warning)
                self.assertNotIn("sed -n", warning)

    def test_quiet_with_pipefail(self):
        self.assertEqual(rules("set -o pipefail; python3 -m unittest 2>&1 | tail -40"), [])
        self.assertEqual(rules("set -o pipefail; python3 -m unittest 2>&1 | tail -40",
                               kind="proof"), [])

    def test_quiet_when_grep_ends_the_pipeline(self):
        self.assertEqual(rules("python3 report.py | grep -q 'total: 3 reports'"), [])

    def test_quiet_without_a_pipe_in_the_last_pipeline(self):
        for command in ("make test || exit 1", "make test | tail -5; make lint",
                        "echo 'a | tail'", "make test 2>&1 >| out.log"):
            with self.subTest(command=command):
                self.assertEqual(rules(command), [])


class ShortPatternTests(unittest.TestCase):
    def test_warns_on_a_pattern_shorter_than_15_characters(self):
        for command in ("grep -q TODO notes.txt", "grep -qE 'def run\\(' x.py",
                        "grep -e short x", "grep --regexp=short x", "grep -eshort x",
                        "! grep -q 'fourteen chars' x && test -f x",
                        "test \"$(grep -c foo x)\" = 1", "make run | grep -q OK",
                        "grep -m 1 short x", "grep --include=*.py -r short ."):
            with self.subTest(command=command):
                self.assertEqual(rules(command), ["short-pattern"])
                self.assertEqual(rules(command, scope="nebula"), ["short-pattern"])

    def test_quiet_on_a_pattern_of_15_characters_or_more(self):
        for command in ("grep -q 'fifteen chars!!' x", "grep -qF 'a-pattern-of-many-chars' x",
                        "grep -A 3 a-pattern-of-many-chars x", "grep -C2 a-pattern-of-many-chars x",
                        "grep --max-count 1 a-pattern-of-many-chars x",
                        "grep -e a-pattern-of-many-chars -- x"):
            with self.subTest(command=command):
                self.assertEqual(rules(command), [])

    def test_skipped_when_the_grep_cannot_be_judged(self):
        for command in ("grep -f patterns.txt x", "grep --file=patterns.txt x",
                        "grep -X short x", "grep --unknown short x", "grep -q 'short x"):
            with self.subTest(command=command):
                self.assertEqual(rules(command), [])

    def test_not_applied_to_proof(self):
        self.assertEqual(rules("grep -c TODO notes.txt", kind="proof"), [])


class OnlyNegativeTests(unittest.TestCase):
    def test_warns_when_every_part_is_a_negation(self):
        for command in ("! grep -q legacy_function_name x",
                        "test ! -f old.py", "[ ! -e old.py ]",
                        "! test -f old.py && test ! -d old_dir",
                        "set -o pipefail; ! grep -q legacy_function_name x | wc -l || [ ! -e y ]"):
            with self.subTest(command=command):
                self.assertIn("only-negative", rules(command))

    def test_quiet_when_a_part_is_positive_in_either_order(self):
        for command in ("! grep -q legacy_function_name x && test -f x",
                        "test -f x && ! grep -q legacy_function_name x",
                        "set -o pipefail; test -f x"):
            with self.subTest(command=command):
                self.assertEqual(rules(command), [])

    def test_not_applied_to_nebula_checks(self):
        self.assertEqual(rules("! grep -q legacy_function_name x", scope="nebula"), [])


class SilentProofTests(unittest.TestCase):
    def test_warns_when_standard_output_goes_to_dev_null(self):
        for command in ("make report >/dev/null", "make report > /dev/null && echo built",
                        "make report &>/dev/null", "make report 1>/dev/null",
                        "make report >/dev/null 2>&1", "make report >>/dev/null"):
            with self.subTest(command=command):
                self.assertEqual(rules(command, kind="proof"), ["silent-proof"])

    def test_quiet_when_only_standard_error_is_dropped(self):
        for command in ("make report 2>/dev/null", "make report 2> /dev/null",
                        "echo 'make >/dev/null'", "make report > /dev/nullified.log"):
            with self.subTest(command=command):
                self.assertEqual(rules(command, kind="proof"), [])

    def test_not_applied_to_checks(self):
        self.assertEqual(rules("make report >/dev/null"), [])


class AllowCommentTests(unittest.TestCase):
    def test_exempts_only_the_rules_it_names(self):
        command = "grep -q TODO notes.txt || true # quasar-lint: allow cannot-fail"
        self.assertEqual(rules(command), ["short-pattern"])
        self.assertEqual(rules(command.replace("cannot-fail", "cannot-fail, short-pattern")), [])
        self.assertEqual(rules("grep -q TODO notes.txt || true"), ["cannot-fail", "short-pattern"])

    def test_a_comment_that_is_not_at_the_end_exempts_nothing(self):
        self.assertEqual(rules("echo '# quasar-lint: allow cannot-fail' || true"), ["cannot-fail"])


class QuotingTests(unittest.TestCase):
    def test_quoted_operators_comments_and_redirections_do_not_count(self):
        for command, kind in (("grep -q 'section || true' report.md", "checks"),
                              ("grep -q \"it's | tail -n 1\" report.md", "checks"),
                              ("grep -q '# Weekly report' report.md", "checks"),
                              ("grep -q a-pattern-of-many-chars\\ \\| x", "checks"),
                              ("echo \"make >/dev/null; done\"", "proof")):
            with self.subTest(command=command):
                self.assertEqual(rules(command, kind=kind), [])

    def test_unparseable_command_gets_no_warning(self):
        self.assertEqual(rules("grep -q 'TODO x || true"), [])
        self.assertEqual(rules("(make test || true"), [])


class ValidateTests(Fixture):
    def validate(self, phase_text, nebula_md=None, name="lint"):
        code, out = self.run_cli("dir", name)
        d = Path(out.strip())
        (d / "nebula.md").write_text(nebula_md or "---\ntitle: Lint\n---\n## Goal\nLint.\n")
        (d / "phases" / "01-one.md").write_text(phase_text)
        return self.run_cli("validate", name)

    def phase(self, frontmatter):
        return (f"---\nid: one\ntitle: One\n{frontmatter}---\n## Goal\nOne.\n\n## Context\nNone.\n\n"
                "## Contracts\nNone.\n\n## Deliverables\n- New: one\n\n## Done when\n- Done.\n\n## Out of scope\n- None.\n")

    def test_fixture_warns_once_per_rule_and_still_validates(self):
        code, out = self.run_cli("dir", "lint-demo")
        shutil.copytree(FIXTURE, Path(out.strip()), dirs_exist_ok=True)
        code, out = self.run_cli("validate", "lint-demo")
        self.assertEqual(code, 0, out)
        lines = out.splitlines()
        warnings = [line for line in lines if line.startswith("warning: ")]
        self.assertEqual(lines[-1], "ok: 1 phases, no cycles")
        self.assertEqual(len(lines), len(warnings) + 1, out)
        self.assertTrue(all(": lint " in w for w in warnings), out)
        for rule in ("cannot-fail", "unpiped-status", "short-pattern", "only-negative", "silent-proof"):
            self.assertIn(f": lint {rule}: ", out)
        self.assertNotIn("checks 4:", out)   # the command with `# quasar-lint: allow cannot-fail`

    def test_warning_line_has_the_contract_form(self):
        code, out = self.validate(self.phase("checks:\n  - make report || true\nproof:\n  - echo hi\n"))
        self.assertEqual(code, 0, out)
        self.assertIn(
            "warning: 01-one.md: checks 1: lint cannot-fail: ends with `|| true`, so it passes "
            "whatever happens → remove `|| true` so the check fails when the command does, or end "
            "the command with `# quasar-lint: allow cannot-fail` if it is deliberate\n", out)

    def test_nebula_checks_are_linted_and_numbered(self):
        nebula_md = ("---\ntitle: Lint\nchecks:\n  - test -f README.md\n  - make test | tail -3\n"
                     "---\n## Goal\nLint.\n")
        code, out = self.validate(self.phase("proof:\n  - echo hi\n"), nebula_md)
        self.assertEqual(code, 0, out)
        self.assertIn("warning: nebula.md: checks 2: lint unpiped-status: ", out)
        self.assertNotIn("checks 1:", out)

    def test_proof_commands_are_numbered_in_their_own_list(self):
        code, out = self.validate(self.phase(
            "checks:\n  - test -f report.md\nproof:\n  - echo hi\n  - make report >/dev/null\n"))
        self.assertIn("warning: 01-one.md: proof 2: lint silent-proof: ", out)

    def test_allow_comment_inside_a_quoted_item(self):
        code, out = self.validate(self.phase(
            "checks:\n  - 'grep -q TODO report.md || true # quasar-lint: allow cannot-fail'\n"
            "proof:\n  - echo hi\n"))
        self.assertEqual(code, 0, out)
        self.assertIn("checks 1: lint short-pattern: ", out)
        self.assertNotIn("cannot-fail:", out)

    def test_allow_comment_at_the_end_of_a_plain_item(self):
        code, out = self.validate(self.phase(
            "checks:\n  - make report || true # quasar-lint: allow cannot-fail\nproof:\n  - echo hi\n"))
        self.assertEqual(code, 0, out)
        self.assertNotIn("warning", out)

    def test_lint_findings_never_fail_validate(self):
        code, out = self.validate(self.phase(
            "checks:\n  - make report || true\n  - '! grep -q x y'\nproof:\n  - make >/dev/null | tail\n"))
        self.assertEqual(code, 0, out)
        self.assertIn("ok: 1 phases, no cycles", out)
        self.assertNotIn("error:", out)


if __name__ == "__main__":
    unittest.main()
