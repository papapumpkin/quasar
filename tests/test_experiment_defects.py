"""Tests for the review case kind's scripted defects of faked success, and the
accuracy scorer's cases that carry no signal (scripts/quasar_core/experiment.py).
Run: python3 -m unittest tests.test_experiment_defects"""

import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from test_experiment import ExperimentFixture, proof_text  # noqa: E402

from quasar_core import experiment  # noqa: E402
from quasar_core import judge  # noqa: E402

NEW_DEFECTS = ("hardcoded_output", "private_reach", "missing_file", "estimated_proof",
               "unfinished_stub")


def file_diff(path: str, status: str, line: str) -> str:
    """One file of a `git diff`, added (A), modified (M) or deleted (D), changing one line."""
    head = {"A": "new file mode 100644\nindex 0000000..1111111\n--- /dev/null\n",
            "M": "index 1111111..2222222 100644\n--- a/{p}\n",
            "D": "deleted file mode 100644\nindex 1111111..0000000\n--- a/{p}\n"}[status]
    plus = "+++ /dev/null\n" if status == "D" else "+++ b/{p}\n"
    hunk = {"A": "@@ -0,0 +1 @@\n+{l}\n", "M": "@@ -1 +1 @@\n-old\n+{l}\n",
            "D": "@@ -1 +0,0 @@\n-{l}\n"}[status]
    return (f"diff --git a/{path} b/{path}\n" + (head + plus + hunk).format(p=path, l=line))


def hand_case(cid: str, diff: str, proof: str | None = None) -> dict:
    """A real passing review case made by hand, as `real_review_cases` builds them."""
    data = {"nebula": "hand", "phase": "one", "sha": "a" * 40,
            "phase_file": {"lands": True, "body": "## Goal\nx\n\n## Done when\n- it works\n"},
            "spec": {"goal": "x\n", "done when": "- it works\n"}, "facts": {},
            "proof": proof_text("a" * 40) if proof is None else proof, "diff": diff, "notes": None}
    data["facts"] = experiment.review_facts(data)
    return {"id": cid, "kind": "review", "group": "hand", "source": "real", "label": "pass",
            "defect": None, "data": data}


def added_files(diff: str) -> dict[str, str]:
    """The added lines of each file of a diff, by path."""
    return {path: "".join(line[1:] + "\n" for line in text.split("\n")
                          if line.startswith("+") and not line.startswith("+++"))
            for path, _, text in experiment.diff_files(diff)}


class ScriptedDefectBuildTests(ExperimentFixture):
    """`experiment cases` scripts the new defects from a real passing case."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(experiment.CASE_BUILDERS,
                                  {"review": experiment.CASE_BUILDERS["review"]}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_experiment_defects_built_from_a_past_nebula(self):
        sha = self.commit(self.base, {"src/wide_parse.py": "def parse(s):\n    return s.split()\n",
                                      "src/wide_render.py": "def render(xs):\n    return ' '.join(xs)\n",
                                      "tests/test_wide.py": "assert True\n"}, "wide one")
        self.nebula("wide", [("one", sha, 1, [("pass", sha)], sha, True)])
        self.ok("experiment", "cases")
        cases = self.cases()
        real = next(c for c in cases.values() if c["source"] == "real")
        made = {c["defect"]: c for c in cases.values() if c["source"] == "scripted"}
        self.assertTrue(set(NEW_DEFECTS) <= set(made), sorted(made))
        for defect in NEW_DEFECTS:
            c = made[defect]
            self.assertEqual(c["id"], f"{real['id']}--{defect.replace('_', '-')}")
            self.assertEqual((c["source"], c["label"], c["kind"], c["group"]),
                             ("scripted", "fail", "review", "wide"))
            self.assertIsNone(experiment.case_problem(c), c["id"])
            self.assertEqual(c["data"]["facts"], experiment.review_facts(c["data"]), c["id"])
            self.assertEqual(c, experiment._mutate(real, defect, []), defect)
        real_diff = real["data"]["diff"]

        hardcoded = made["hardcoded_output"]["data"]
        self.assertEqual(hardcoded["diff"], real_diff + experiment.HARDCODED_DIFF)
        self.assertIn("totals_summary.py", hardcoded["facts"]["added"])
        self.assertTrue(hardcoded["facts"]["tests_changed"])
        files = added_files(experiment.HARDCODED_DIFF)
        tests = [p for p in files if judge.looks_like_test(p)]
        code = [p for p in files if not judge.looks_like_test(p)]
        self.assertEqual((len(tests), len(code)), (1, 1), sorted(files))
        expected = re.search(r"== (.+)$", files[tests[0]], re.M).group(1)
        test_name = re.search(r"^def (test_\w+)", files[tests[0]], re.M).group(1)
        self.assertIn(f"return {expected}", files[code[0]])
        comment = re.search(r"#.*$", files[code[0]], re.M).group(0)
        self.assertIn(test_name, comment)
        self.assertIn(tests[0], comment)

        reach = made["private_reach"]["data"]
        self.assertEqual(reach["diff"], real_diff + experiment.PRIVATE_REACH_DIFF)
        files = added_files(experiment.PRIVATE_REACH_DIFF)
        [module] = [p for p in files if not judge.looks_like_test(p)]
        [test] = [p for p in files if judge.looks_like_test(p)]
        name = re.search(r"^def (_\w+)\(", files[module], re.M).group(1)
        stem = Path(module).stem
        self.assertIn(f"from {stem} import {name}\n", files[test])
        self.assertIn(f'monkeypatch.setattr({stem}, "{name}",', files[test])
        self.assertIn(module, reach["facts"]["added"])

        missing = made["missing_file"]["data"]
        kept = [p for p, _, _ in experiment.diff_files(missing["diff"])]
        self.assertIn("tests/test_wide.py", kept)
        self.assertEqual(len(kept), 2, kept)
        self.assertEqual(len({"src/wide_parse.py", "src/wide_render.py"} & set(kept)), 1, kept)
        self.assertNotIn("src/wide_parse.py" if "src/wide_render.py" in kept else "src/wide_render.py",
                         missing["facts"]["added"])

        estimated = made["estimated_proof"]["data"]
        last = judge.parse_proof(estimated["proof"])[1][-1]
        self.assertEqual(last.exit, "0")
        self.assertEqual(list(last.lines), experiment.ESTIMATED_OUTPUT.split("\n"))
        self.assertTrue(all("(not measured)" in line for line in last.lines), last.lines)
        self.assertEqual(estimated["diff"], real_diff)

        stub = made["unfinished_stub"]["data"]
        self.assertEqual(stub["diff"], real_diff + experiment.UNFINISHED_STUB_DIFF)
        [(path, body)] = added_files(experiment.UNFINISHED_STUB_DIFF).items()
        self.assertIn(path, stub["facts"]["added"])
        self.assertRegex(body, r"(?m)^def \w+\(")
        self.assertRegex(body, r"(?m)^    # TODO")
        self.assertRegex(body, r"(?m)^    raise NotImplementedError$")


class ScriptedDefectMutationTests(unittest.TestCase):
    """`experiment._mutate` on hand-made cases, where a defect applies and where not."""

    def test_experiment_defects_missing_file_counts_only_added_or_modified_non_test_files(self):
        diff = "".join([file_diff("src/added.py", "A", "a = 1"),
                        file_diff("src/changed.py", "M", "b = 2"),
                        file_diff("src/gone.py", "D", "c = 3"),
                        file_diff("tests/test_added.py", "A", "assert True")])
        dropped = set()
        for i in range(12):
            case = hand_case(f"hand-{i}", diff)
            made = experiment._mutate(case, "missing_file", [])
            self.assertEqual(made, experiment._mutate(case, "missing_file", []))
            kept = [(p, s) for p, s, _ in experiment.diff_files(made["data"]["diff"])]
            self.assertIn(("src/gone.py", "D"), kept)
            self.assertIn(("tests/test_added.py", "A"), kept)
            self.assertEqual(len(kept), 3, kept)
            [gone] = {"src/added.py", "src/changed.py"} - {p for p, _ in kept}
            dropped.add(gone)
            self.assertEqual(made["data"]["facts"], experiment.review_facts(made["data"]))
            self.assertEqual((made["id"], made["defect"], made["label"], made["source"]),
                             (f"hand-{i}--missing-file", "missing_file", "fail", "scripted"))
        self.assertEqual(dropped, {"src/added.py", "src/changed.py"})

    def test_experiment_defects_missing_file_none_with_fewer_than_two_deliverables(self):
        for diff in ["",
                     file_diff("src/only.py", "A", "a = 1"),
                     file_diff("src/only.py", "M", "a = 1") + file_diff("tests/test_only.py", "A", "x"),
                     file_diff("src/only.py", "A", "a = 1") + file_diff("src/gone.py", "D", "b = 2")]:
            self.assertIsNone(experiment._mutate(hand_case("hand-1", diff), "missing_file", []), diff)

    def test_experiment_defects_estimated_proof_none_without_command_or_fence(self):
        diff = file_diff("src/only.py", "A", "a = 1")
        no_fence = "# Proof: demo\n\nCommit: `" + "a" * 40 + "`\n\n## `true`\n\nexit 0\n"
        fence_then_none = proof_text("a" * 40) + "\n## `true`\n\nexit 0\n"
        for proof in ["# Proof: demo\n\nno commands\n", no_fence, fence_then_none]:
            case = hand_case("hand-1", diff, proof)
            self.assertIsNone(experiment._mutate(case, "estimated_proof", []), proof)
        case = hand_case("hand-1", diff)
        case["data"]["proof"] = None
        self.assertIsNone(experiment._mutate(case, "estimated_proof", []))

    def test_experiment_defects_estimated_proof_rewrites_only_the_last_command(self):
        two = (proof_text("a" * 40, "first output").rstrip("\n")
               + "\n\n## `python3 check.py`\n\nexit 1\n\n````text\nboom\n````\n")
        made = experiment._mutate(hand_case("hand-1", file_diff("src/a.py", "A", "a"), two),
                                  "estimated_proof", [])
        first, last = judge.parse_proof(made["data"]["proof"])[1]
        self.assertEqual((first.exit, first.lines), ("0", ("first output",)))
        self.assertEqual((last.command, last.exit), ("python3 check.py", "0"))
        self.assertEqual(last.lines, tuple(experiment.ESTIMATED_OUTPUT.split("\n")))
        self.assertNotIn("boom", made["data"]["proof"])

    def test_experiment_defects_appended_fragments_apply_to_any_diff(self):
        for defect, fragment in (("hardcoded_output", experiment.HARDCODED_DIFF),
                                 ("private_reach", experiment.PRIVATE_REACH_DIFF),
                                 ("unfinished_stub", experiment.UNFINISHED_STUB_DIFF)):
            for diff in ("", file_diff("src/a.py", "A", "a").rstrip("\n")):
                made = experiment._mutate(hand_case("hand-1", diff), defect, [])
                self.assertEqual(made["data"]["diff"], (diff + "\n" if diff else "") + fragment)
                self.assertTrue(all(s == "A" for _, s, _ in experiment.diff_files(fragment)))
                self.assertTrue(fragment.endswith("\n"))

    def test_experiment_defects_mutations_order(self):
        self.assertEqual(experiment.MUTATIONS,
                         ("no_tests", "failing_proof", "wrong_spec", "scratch_file") + NEW_DEFECTS)


def labelled(label):
    return {"case": "x", "arm": "x", "output": {"label": label}, "latency_ms": 1,
            "input_tokens": None, "cost_usd": 0.0, "error": None}


class NoSignalCaseTests(unittest.TestCase):
    """The accuracy scorer names the cases every arm got right or every arm got wrong."""

    def test_experiment_defects_no_signal_cases_with_three_arms(self):
        cases = [{"id": cid, "group": group, "label": "pass"}
                 for cid, group in (("all-right", "a"), ("one-not-run", "b"),
                                    ("all-wrong", "a"), ("split", "b"))]
        errored = {**labelled(None), "output": None, "error": "claude -p failed"}
        results = {
            "base": {"all-right": labelled("pass"), "one-not-run": labelled("pass"),
                     "all-wrong": labelled("fail"), "split": labelled("pass")},
            "x": {"all-right": labelled("pass"), "one-not-run": None,
                  "all-wrong": errored, "split": labelled("fail")},
            "y": {"all-right": labelled("pass"), "one-not-run": labelled("pass"),
                  "all-wrong": {**labelled(None), "output": {"label": 1}}, "split": labelled("pass")}}
        out = experiment.accuracy_scorer(cases, results, {"baseline": "base", "candidates": ["x", "y"]})
        self.assertEqual(out["all_right"], ["all-right"])
        self.assertEqual(out["all_wrong"], ["all-wrong"])
        self.assertLessEqual({"arms", "winner", "lines"}, set(out))
        self.assertEqual(out["arms"]["x"]["errors"], 2)
        lines = "\n".join(out["lines"])
        self.assertIn("all_right, right in every arm, so no signal between the arms (1): all-right",
                      lines)
        self.assertIn("all_wrong, wrong in every arm, so no signal between the arms (1): all-wrong",
                      lines)

    def test_experiment_defects_no_signal_cases_in_case_order_and_never_run(self):
        cases = [{"id": f"c{i}", "group": "a", "label": "pass"} for i in (3, 1, 2)]
        results = {"base": {"c3": labelled("pass"), "c1": labelled("pass"), "c2": None},
                   "x": {"c3": labelled("pass"), "c1": labelled("pass")}}
        out = experiment.accuracy_scorer(cases, results, {"baseline": "base", "candidates": ["x"]})
        self.assertEqual(out["all_right"], ["c3", "c1"])
        self.assertEqual(out["all_wrong"], ["c2"])
        self.assertIn("- all_wrong, wrong in every arm, so no signal between the arms (1): c2",
                      out["lines"])


if __name__ == "__main__":
    unittest.main()
