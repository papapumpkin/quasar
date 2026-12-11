"""Tests for probe's placebo arm and the nonspecific outcome in scripts/skilleval.py.

Run: python3 tests/run.py test_skilleval_placebo. Every model call goes to tests/fake_claude.py.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_skilleval import (  # noqa: E402
    ATOMS_SAMPLE, BASE, ROOT, SAMPLE, FakeClaudeCase, ReportCompareCase, ScenarioCase, help_of, schema_of,
    system_of,
)

from quasar_core.skilleval import atomizer  # noqa: E402
from quasar_core.skilleval import common  # noqa: E402
from quasar_core.skilleval import probe_results  # noqa: E402
from quasar_core.skilleval import probing  # noqa: E402
from quasar_core.skilleval import reporting  # noqa: E402
from quasar_core.skilleval import results_kinds  # noqa: E402

PLACEBO = ROOT / "evals" / "placebo.md"
DEMO = ROOT / "tests" / "fixtures" / "skilleval" / "placebo-demo.sh"
PLACEBO_RESULTS_KEYS = ["version", "skill", "skill_sha256", "skill_words", "atoms_file", "atoms_sha256",
                        "method", "context_sha256", "scenarios_file", "scenarios_sha256", "placebo_file",
                        "placebo_sha256", "answerer", "judge", "samples", "cost_usd", "atoms"]


def answer_calls(calls: list[dict]) -> list[dict]:
    return [c for c in calls if schema_of(c) is None]


def judge_calls(calls: list[dict]) -> list[dict]:
    return [c for c in calls if schema_of(c) == "lenient"]


class FitPlaceboTests(unittest.TestCase):

    def test_a_shorter_placebo_is_repeated_with_a_blank_line_between_copies(self):
        self.assertEqual(probing.fit_placebo("a b\nc\n", 5), "a b\nc\n\na b")

    def test_an_equal_placebo_is_its_lines_without_a_trailing_newline(self):
        self.assertEqual(probing.fit_placebo("a b\nc\n", 3), "a b\nc")

    def test_a_longer_placebo_is_cut_at_a_whole_line(self):
        self.assertEqual(probing.fit_placebo("a b\nc\n", 2), "a b")
        self.assertEqual(probing.fit_placebo("a b\nc\n", 1), "a b")

    def test_every_trailing_newline_is_stripped_before_copies_are_joined(self):
        self.assertEqual(probing.fit_placebo("a b\n\n\n", 4), "a b\n\na b")

    def test_the_recommended_placebo_fits_a_skill_word_for_word(self):
        text = PLACEBO.read_text()
        words = len(SAMPLE.read_text().split())
        fitted = probing.fit_placebo(text, words)
        lines = fitted.split("\n")
        self.assertGreaterEqual(len(fitted.split()), words)
        self.assertLess(len("\n".join(lines[:-1]).split()), words)
        self.assertTrue(text.startswith(fitted))
        self.assertEqual(probing.fit_placebo(text, 3 * len(text.split())).split(), 3 * text.split())


class OutcomeTests(unittest.TestCase):

    def test_all_outcomes_adds_nonspecific_after_the_four(self):
        self.assertEqual(probe_results.OUTCOMES, ("redundant", "harmful", "novel", "ineffective"))
        self.assertEqual(probe_results.ALL_OUTCOMES, probe_results.OUTCOMES + ("nonspecific",))

    def test_the_placebo_arm_decides_only_between_novel_and_nonspecific(self):
        table = {
            (True, True): ("redundant", "redundant"),
            (True, False): ("harmful", "harmful"),
            (False, True): ("novel", "nonspecific"),
            (False, False): ("ineffective", "ineffective"),
        }
        for (without, with_), (placebo_fails, placebo_passes) in table.items():
            with self.subTest(without=without, with_=with_):
                self.assertEqual(probe_results.outcome(without, with_, False), placebo_fails)
                self.assertEqual(probe_results.outcome(without, with_, True), placebo_passes)
                self.assertEqual(probe_results.outcome(without, with_), placebo_fails)

    def test_atom_outcomes_reads_the_placebo_arm_per_mode(self):
        def arm(lenient, strict):
            return {"lenient": [lenient], "strict": [strict]}
        atom = {"without": arm(False, False), "with": arm(True, True), "placebo": arm(True, False)}
        self.assertEqual(probe_results.atom_outcomes(atom), {"lenient": "nonspecific", "strict": "novel"})
        del atom["placebo"]
        self.assertEqual(probe_results.atom_outcomes(atom), {"lenient": "novel", "strict": "novel"})

    def test_urgency_puts_nonspecific_between_ineffective_and_novel_marked_s(self):
        self.assertEqual(probe_results.URGENCY, ("harmful", "ineffective", "nonspecific", "novel", "redundant"))
        self.assertEqual(reporting.MARKERS["nonspecific"], "S")
        self.assertIn("nonspecific", reporting.HTML_COLOURS)
        self.assertEqual(len(set(reporting.HTML_COLOURS.values())), len(reporting.HTML_COLOURS))


class PlaceboProbeTests(FakeClaudeCase):
    """probe --placebo on atoms whose questions name a rule number (atomize --count 6: a01..a05)."""

    def setUp(self):
        super().setUp()
        code, _, stderr = self.run_main("atomize", str(SAMPLE), "--out", str(self.tmp / "atoms"),
                                        "--count", "6")
        self.assertEqual(code, 0, stderr)
        self.atoms_file = self.tmp / "atoms" / "atoms.json"
        self.log.unlink()
        self.results = self.tmp / "results.json"

    def probe(self, *extra, skill=SAMPLE, atoms=None):
        return self.run_main("probe", str(skill), "--atoms", str(atoms or self.atoms_file),
                             "--out", str(self.results), *extra)

    def test_asks_a_third_arm_with_the_fitted_placebo_in_the_skill_block(self):
        code, stdout, stderr = self.probe("--samples", "2", "--placebo", str(PLACEBO))
        self.assertEqual(code, 0, stderr)
        atoms = atomizer.load_atoms(self.atoms_file)["atoms"]
        answers = answer_calls(self.calls())
        # 5 atoms x 3 arms x 2 samples
        self.assertEqual(len(answers), len(atoms) * 3 * 2)
        self.assertLessEqual(len(judge_calls(self.calls())), len(answers))
        fitted = probing.fit_placebo(PLACEBO.read_text(), len(SAMPLE.read_text().split()))
        systems = {system_of(c) for c in answers}
        self.assertEqual(systems, {probing.arm_system("without", SAMPLE.read_text()),
                                   probing.arm_system("with", SAMPLE.read_text()),
                                   probing.arm_system("with", fitted)})
        with_placebo = [c for c in answers if system_of(c) == probing.arm_system("with", fitted)]
        self.assertEqual(len(with_placebo), len(atoms) * 2)

    def test_writes_the_placebo_arm_and_its_file_in_the_results(self):
        code, stdout, stderr = self.probe("--samples", "2", "--placebo", str(PLACEBO))
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.results.read_text())
        self.assertIsNone(probe_results.results_problem(doc))
        self.assertEqual(list(doc), PLACEBO_RESULTS_KEYS)
        self.assertEqual(doc["placebo_file"], common.stored_path(PLACEBO))
        self.assertEqual(doc["placebo_sha256"], common.sha256_file(PLACEBO))
        for entry in doc["atoms"]:
            with self.subTest(atom=entry["id"]):
                self.assertEqual(list(entry), ["id", "without", "with", "placebo", "outcome"])
                self.assertEqual(list(entry["placebo"]), ["answers", "lenient", "strict", "reasons"])
                for field in entry["placebo"].values():
                    self.assertEqual(len(field), 2)
                self.assertEqual(entry["outcome"], probe_results.atom_outcomes(entry))

    def test_an_atom_whose_rule_only_the_skill_states_stays_novel(self):
        code, stdout, stderr = self.probe("--samples", "2", "--placebo", str(PLACEBO))
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.results.read_text())
        by_id = {a["id"]: a for a in doc["atoms"]}
        novel = [a for a in doc["atoms"] if a["outcome"]["strict"] == "novel"]
        self.assertTrue(novel)
        for a in novel:
            self.assertEqual(a["with"]["strict"], [True, True])
            self.assertEqual(a["placebo"]["strict"], [False, False])
            # The fake echoes the placebo's own line for the rule number, which is not the answer.
            self.assertNotEqual(a["placebo"]["answers"], a["with"]["answers"])
        self.assertNotIn("nonspecific", [a["outcome"]["strict"] for a in by_id.values()])
        counts = {o: sum(a["outcome"]["strict"] == o for a in doc["atoms"]) for o in probe_results.ALL_OUTCOMES}
        self.assertEqual(stdout, f"probe: {len(doc['atoms'])} atoms, strict: "
                         + ", ".join(f"{n} {o}" for o, n in counts.items())
                         + f", cost ${doc['cost_usd']:.4f}\n")

    def test_an_atom_the_placebo_answers_as_well_is_nonspecific(self):
        self.chdir(ROOT)
        code, stdout, stderr = self.probe("--samples", "2", "--placebo", str(PLACEBO), atoms=ATOMS_SAMPLE)
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.results.read_text())
        nonspecific = [a for a in doc["atoms"] if a["outcome"]["strict"] == "nonspecific"]
        self.assertTrue(nonspecific)
        for a in nonspecific:
            self.assertEqual(a["placebo"]["answers"], a["with"]["answers"])
            self.assertEqual(a["placebo"]["strict"], [True, True])
            self.assertEqual(a["without"]["strict"], [False, False])
        self.assertNotIn("novel", [a["outcome"]["strict"] for a in doc["atoms"]])
        self.assertIn(f"{len(nonspecific)} nonspecific, cost $", stdout)

    def test_without_the_flag_the_results_have_no_placebo(self):
        code, stdout, stderr = self.probe("--samples", "2")
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.results.read_text())
        self.assertFalse({"placebo_file", "placebo_sha256"} & set(doc))
        self.assertTrue(all("placebo" not in a for a in doc["atoms"]))
        self.assertNotIn("nonspecific", stdout)
        self.assertEqual(len(answer_calls(self.calls())), 5 * 2 * 2)

    def test_a_bad_placebo_file_exits_2_before_any_model_call(self):
        empty = self.tmp / "empty.md"
        empty.write_text(" \n\n\t\n")
        cases = {"missing": (self.tmp / "nope.md", "no such file"), "no words": (empty, "has no words"),
                 "a directory": (self.tmp, "can't read it")}
        for name, (path, message) in cases.items():
            with self.subTest(name):
                code, stdout, stderr = self.probe("--placebo", str(path))
                self.assertEqual(code, 2, stderr)
                self.assertIn(message, stderr)
                self.assertEqual(self.calls(), [])
                self.assertFalse(self.results.exists())

    def test_a_skill_with_no_words_exits_2_with_a_placebo(self):
        blank = self.tmp / "blank.md"
        blank.write_text("\n\n")
        code, stdout, stderr = self.probe("--placebo", str(PLACEBO), skill=blank)
        self.assertEqual(code, 2, stderr)
        self.assertIn("has no words to fit the placebo to", stderr)
        self.assertEqual(self.calls(), [])


class PlaceboOptionsTests(ScenarioCase):
    """--placebo with --context and with --scenarios."""

    def test_the_placebo_arm_gets_the_context_as_the_with_arm_does(self):
        context = self.tmp / "context.md"
        context.write_text("Work in the house style.\n")
        code, _, stderr = self.probe("--placebo", str(PLACEBO), "--context", str(context))
        self.assertEqual(code, 0, stderr)
        fitted = probing.fit_placebo(PLACEBO.read_text(), len(SAMPLE.read_text().split()))
        systems = {system_of(c) for c in answer_calls(self.calls())}
        self.assertIn(probing.arm_system("with", fitted, context="Work in the house style."), systems)
        self.assertEqual(len(systems), 3)

    def test_scenario_probes_ask_the_placebo_with_the_scenario_prompt(self):
        self.assertEqual(self.scenarios()[0], 0)
        self.log.unlink()
        code, stdout, stderr = self.probe("--placebo", str(PLACEBO), "--scenarios", str(self.scen_file),
                                          "--samples", "2")
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.results.read_text())
        self.assertIsNone(probe_results.results_problem(doc))
        self.assertEqual(doc["method"], "scenario")
        self.assertTrue(all(len(a["placebo"]["strict"]) == 2 for a in doc["atoms"]))
        fitted = probing.fit_placebo(PLACEBO.read_text(), len(SAMPLE.read_text().split()))
        answers = answer_calls(self.calls())
        self.assertEqual(len(answers), len(doc["atoms"]) * 3 * 2)
        self.assertIn(probing.arm_system("with", fitted, base=probing.SCENARIO_SYSTEM),
                      {system_of(c) for c in answers})
        self.assertTrue(stdout.startswith(f"probe: {len(doc['atoms'])} scenarios, strict: "))


def placebo_arm(passes: bool, answer: str) -> dict:
    return {"answers": [answer], "lenient": [passes], "strict": [passes], "reasons": ["r"]}


class PlaceboResultsCase(ReportCompareCase):

    def placebo_case(self, skill_text: str, specs: list, name: str = "case",
                     placebo: str = "evals/placebo.md") -> tuple[Path, Path, Path]:
        """make_case with a placebo arm; specs are (id, [first, last], strict outcome, placebo passes)."""
        skill, atoms, results = self.make_case(skill_text, [s[:3] for s in specs], name)
        doc = json.loads(results.read_text())
        rebuilt = {k: v for k, v in doc.items() if k not in ("answerer", "judge", "samples", "cost_usd", "atoms")}
        rebuilt.update(placebo_file=placebo, placebo_sha256=common.sha256_file(placebo))
        entries = []
        for (atom_id, _, _, passes), entry in zip(specs, doc["atoms"]):
            entry = {k: entry[k] for k in ("id", "without", "with")}
            entry["placebo"] = placebo_arm(passes, f"placebo answer {atom_id}")
            entry["outcome"] = probe_results.atom_outcomes(entry)
            entries.append(entry)
        rebuilt.update({k: doc[k] for k in ("answerer", "judge", "samples", "cost_usd")}, atoms=entries)
        results.write_text(json.dumps(rebuilt))
        return skill, atoms, results


class ResultsProblemTests(PlaceboResultsCase):

    def setUp(self):
        super().setUp()
        _, _, results = self.placebo_case("one\ntwo\n", [("a1", [1, 1], "novel", True),
                                                          ("a2", [2, 2], "redundant", False)])
        self.doc = json.loads(results.read_text())

    def test_a_placebo_results_document_is_valid(self):
        self.assertIsNone(probe_results.results_problem(self.doc))

    def test_placebo_file_and_hash_come_together_as_non_empty_strings(self):
        for key in ("placebo_file", "placebo_sha256"):
            with self.subTest(dropped=key):
                doc = {k: v for k, v in self.doc.items() if k != key}
                self.assertIn("is set without", probe_results.results_problem(doc))
            for bad in ("", None, 3):
                with self.subTest(key=key, value=bad):
                    self.assertIn(f"'{key}' is not a non-empty string",
                                  probe_results.results_problem({**self.doc, key: bad}))

    def test_every_atom_has_a_placebo_arm_exactly_when_the_file_is_named(self):
        doc = json.loads(json.dumps(self.doc))
        del doc["atoms"][1]["placebo"]
        self.assertEqual(probe_results.results_problem(doc), "atom a2 has no 'placebo' object")
        doc = json.loads(json.dumps(self.doc))
        doc["atoms"][0]["placebo"]["strict"] = [True, True]
        self.assertEqual(probe_results.results_problem(doc), "atom a1 'placebo.strict' is not a list of 1")
        doc = {k: v for k, v in self.doc.items() if k not in ("placebo_file", "placebo_sha256")}
        self.assertEqual(probe_results.results_problem(doc),
                         "atom a1 has a 'placebo' arm, but the results name no placebo file")

    def test_results_written_before_the_placebo_arm_still_load_unchanged(self):
        loaded = results_kinds.load_results(BASE)
        self.assertEqual(loaded, {**results_kinds.PROBE_DEFAULTS, **json.loads(Path(BASE).read_text()),
                                  "method": "question"})
        self.assertEqual(probe_results.outcomes_of(loaded), probe_results.OUTCOMES)
        self.assertEqual(list(probe_results.outcome_counts(loaded)["strict"]), list(probe_results.OUTCOMES))


class PlaceboReportTests(PlaceboResultsCase):

    SKILL = "line one\nline two\nline three\nline four\n"
    SPECS = [("a1", [1, 1], "novel", True), ("a2", [2, 2], "novel", False),
             ("a3", [3, 3], "ineffective", False), ("a4", [4, 4], "redundant", True)]

    def report(self, results, *extra):
        code, stdout, stderr = self.run_main("report", str(results), *extra)
        self.assertEqual(code, 0, stderr)
        return stdout

    def test_lists_nonspecific_atoms_after_the_ineffective_ones_with_the_placebo_answers(self):
        _, _, results = self.placebo_case(self.SKILL, self.SPECS)
        out = self.report(results)
        headings = [line for line in out.splitlines() if line.startswith("## ")]
        self.assertEqual(headings, ["## Summary", "## Outcome counts", "## Significance", "## Harmful atoms",
                                    "## Ineffective atoms", "## Nonspecific atoms", "## Per-line view"])
        section = self.section(out, "## Nonspecific atoms")
        self.assertEqual([line for line in section.splitlines() if line.startswith("### ")],
                         ["### a1 (contract, line 1)"])
        self.assertIn("- Outcome: lenient nonspecific, strict nonspecific\n", section)
        self.assertIn("- With the skill:\n  1. strict pass: skilled answer a1\n"
                      "- With the placebo:\n  1. strict pass: placebo answer a1\n", section)
        self.assertIn("- With the placebo:\n  1. strict fail: placebo answer a3\n",
                      self.section(out, "## Ineffective atoms"))

    def test_summary_counts_and_per_line_view_name_the_placebo(self):
        _, _, results = self.placebo_case(self.SKILL, self.SPECS)
        out = self.report(results)
        self.assertIn("- Method: question; no context file; placebo evals/placebo.md\n", out)
        counts = self.section(out, "## Outcome counts")
        self.assertEqual([line.split(" | ")[0] for line in counts.splitlines() if line.startswith("| ")][2:],
                         [f"| {o}" for o in probe_results.ALL_OUTCOMES])
        self.assertIn("| nonspecific | 1 | 1 |", counts)
        self.assertIn("| novel | 1 | 1 |", counts)
        view = self.section(out, "## Per-line view")
        self.assertIn("Markers by strict outcome: H harmful, I ineffective, S nonspecific, N novel, "
                      "R redundant, · uncovered.", view)
        self.assertIn("1 S line one\n2 N line two\n3 I line three\n4 R line four\n", view)

    def test_a_harmful_atom_is_not_listed_again_as_nonspecific(self):
        _, _, results = self.placebo_case(self.SKILL, self.SPECS)
        doc = json.loads(results.read_text())
        a2 = doc["atoms"][1]
        a2["without"]["lenient"], a2["placebo"]["strict"] = [True], [True]
        a2["with"]["lenient"] = [False]
        results.write_text(json.dumps(doc))
        out = self.report(results)
        self.assertEqual(probe_results.atom_outcomes(a2), {"lenient": "harmful", "strict": "nonspecific"})
        self.assertIn("### a2 ", self.section(out, "## Harmful atoms"))
        self.assertNotIn("### a2 ", self.section(out, "## Nonspecific atoms"))

    def test_no_nonspecific_atom_is_none(self):
        _, _, results = self.placebo_case(self.SKILL, [(i, lines, o, False) for i, lines, o, _ in self.SPECS])
        self.assertEqual(self.section(self.report(results), "## Nonspecific atoms").strip(), "None.")

    def test_html_counts_colours_and_marks_nonspecific_only_for_placebo_results(self):
        _, _, results = self.placebo_case(self.SKILL, self.SPECS)
        page = self.tmp / "placebo.html"
        self.report(results, "--html", str(page))
        text = page.read_text()
        self.assertIn('<tr class="nonspecific"><td>nonspecific</td><td>1</td><td>1</td></tr>', text)
        self.assertIn(f".nonspecific{{background:{reporting.HTML_COLOURS['nonspecific']}}}", text)
        self.assertIn('<span class="nonspecific">S nonspecific</span>', text)
        self.assertIn('<div class="l nonspecific"><span class="n">1</span><span class="m">S</span>', text)
        self.assertNotIn("With the placebo", text)
        self.assertIn("Method: question; no context file; placebo evals/placebo.md.", text)

        _, _, plain = self.make_case(self.SKILL, [s[:3] for s in self.SPECS], "plain")
        page = self.tmp / "plain.html"
        out = self.report(plain, "--html", str(page))
        self.assertNotIn("nonspecific", page.read_text())
        self.assertNotIn("nonspecific", out)
        self.assertNotIn("placebo", out)

    def test_the_committed_results_report_no_placebo(self):
        out = self.report(BASE)
        self.assertNotIn("nonspecific", out)
        self.assertNotIn("placebo", out)


class PlaceboCompareTests(PlaceboResultsCase):

    SKILL = "line one\nline two\n"

    def compare(self, base, new):
        return self.run_main("compare", str(base), str(new))

    def test_refuses_a_placebo_result_against_one_without_either_way(self):
        _, _, plain = self.make_case(self.SKILL, [("a1", [1, 1], "novel"), ("a2", [2, 2], "novel")], "plain")
        doc = json.loads(plain.read_text())
        _, _, placebo = self.placebo_case(self.SKILL, [("a1", [1, 1], "novel", True), ("a2", [2, 2], "novel", False)])
        fixed = json.loads(placebo.read_text())
        fixed["atoms_file"], fixed["atoms_sha256"] = doc["atoms_file"], doc["atoms_sha256"]
        placebo.write_text(json.dumps(fixed))
        for base, new in ((plain, placebo), (placebo, plain)):
            with self.subTest(base=base.parent.name):
                code, stdout, stderr = self.compare(base, new)
                self.assertEqual(code, 2, stderr)
                self.assertEqual(stdout, "")
                self.assertIn("differ in placebo_sha256", stderr)

    def test_refuses_two_placebo_results_with_different_placebo_files(self):
        other = self.tmp / "other-placebo.md"
        other.write_text("Water the beds at dawn.\n")
        _, _, base = self.placebo_case(self.SKILL, [("a1", [1, 1], "novel", True)], "base")
        doc = json.loads(base.read_text())
        doc.update(placebo_file=str(other), placebo_sha256=common.sha256_file(other))
        new = self.tmp / "new.json"
        new.write_text(json.dumps(doc))
        code, stdout, stderr = self.compare(base, new)
        self.assertEqual(code, 2, stderr)
        self.assertIn("differ in placebo_sha256", stderr)

    def test_counts_nonspecific_and_decides_regressions_by_the_with_arm_only(self):
        _, _, base = self.placebo_case(self.SKILL, [("a1", [1, 1], "novel", True), ("a2", [2, 2], "novel", False)])
        doc = json.loads(base.read_text())
        a1, a2 = doc["atoms"]
        a1["with"]["strict"] = [False]
        a1["placebo"]["strict"] = [True]
        a2["placebo"]["strict"] = a2["placebo"]["lenient"] = [True]
        new = self.tmp / "new.json"
        new.write_text(json.dumps(doc))
        code, stdout, stderr = self.compare(base, new)
        self.assertEqual(code, 1, stderr)
        self.assertIn("| nonspecific | 1 | 1 | 2 | 1 |", stdout)
        counts = self.section(stdout, "## Outcome counts")
        self.assertEqual([line.split(" | ")[0] for line in counts.splitlines() if line.startswith("| ")][2:],
                         [f"| {o}" for o in probe_results.ALL_OUTCOMES])
        regressions = self.section(stdout, "## Regressions")
        self.assertIn("### a1", regressions)
        self.assertNotIn("### a2", regressions)
        self.assertIn("FAIL: 1 regression(s).", stdout)


class PlaceboJudgeSampleTests(ScenarioCase):
    """judge-sample draws only without and with answers from a placebo probe (a guard)."""

    def test_draws_no_placebo_answer(self):
        code, _, stderr = self.probe("--samples", "2", "--placebo", str(PLACEBO))
        self.assertEqual(code, 0, stderr)
        labels = self.tmp / "labels.json"
        code, stdout, stderr = self.run_main("judge-sample", str(self.results), "--out", str(labels),
                                             "--count", "1000")
        self.assertEqual(code, 0, stderr)
        items = json.loads(labels.read_text())["items"]
        self.assertEqual(len(items), 5 * 2 * 2)
        self.assertEqual({item["key"].split("/")[1] for item in items}, {"without", "with"})
        self.assertIn("(10 without, 10 with)", stdout)


class HelpTests(unittest.TestCase):

    def test_probe_help_describes_the_placebo_the_fitting_and_nonspecific(self):
        text = help_of("probe")
        self.assertIn("--placebo FILE", text)
        self.assertIn("fitted to the skill's word count", text)
        self.assertIn("cut at the first whole line", text)
        self.assertIn("nonspecific", text)
        self.assertIn("evals/placebo.md", text)

    def test_compare_help_mentions_the_placebo_refusal(self):
        text = help_of("compare")
        self.assertIn("placebo file", text)
        self.assertIn("exit 2", text)

    def test_readme_mentions_the_placebo_and_nonspecific(self):
        readme = (ROOT / "README.md").read_text()
        section = readme[readme.index("## Evaluating skills"):readme.index("## Plugin contents")]
        self.assertIn("--samples 3 [--placebo evals/placebo.md]", section)
        self.assertIn("`nonspecific`", section)


class DemoTests(unittest.TestCase):

    def test_the_placebo_demo_runs_and_shows_novel_nonspecific_and_the_refusal(self):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("QUASAR_SKILLEVAL_", "FAKE_CLAUDE_"))}
        before = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
        run = subprocess.run(["sh", str(DEMO.relative_to(ROOT))], cwd=ROOT, env=env, capture_output=True,
                             text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        lines = run.stdout.splitlines()
        self.assertLessEqual(len(lines), 60)
        self.assertIn("Strict outcomes: a01 ineffective, a02 redundant, a03 novel, a04 ineffective, "
                      "a05 ineffective", lines)
        self.assertIn("Strict outcomes: a01 redundant, a02 nonspecific, a03 harmful, a04 nonspecific, "
                      "a05 ineffective, a06 nonspecific, a07 nonspecific, a08 redundant, a09 redundant, "
                      "a10 harmful", lines)
        self.assertEqual([line for line in lines if line.startswith("Listed under ## Nonspecific atoms:")],
                         ["Listed under ## Nonspecific atoms: none",
                          "Listed under ## Nonspecific atoms: a02 a04 a06 a07"])
        self.assertEqual([line for line in lines if line.startswith("| nonspecific |")],
                         ["| nonspecific | 0 | 0 |", "| nonspecific | 2 | 4 |"])
        self.assertIn("| novel | 0 | 1 |", lines)
        self.assertTrue(any("differ in placebo_sha256 (None vs '" in line for line in lines), run.stdout)
        self.assertEqual(lines[-1], "exit status: 2")
        after = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
