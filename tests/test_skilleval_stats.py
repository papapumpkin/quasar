"""Tests for the stats command and report's Significance section in scripts/skilleval.py.

Run: python3 tests/run.py test_skilleval_stats. No test calls a model, except the demo's, which
go to tests/fake_claude.py.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_skilleval import BASE, ROOT, ReportCompareCase, help_of  # noqa: E402

from quasar_core.skilleval import modelcall  # noqa: E402
from quasar_core.skilleval import paired_tasks  # noqa: E402
from quasar_core.skilleval import probe_results  # noqa: E402
from quasar_core.skilleval import pvalues  # noqa: E402
from quasar_core.skilleval import results_kinds  # noqa: E402

DEMO = ROOT / "tests" / "fixtures" / "skilleval" / "stats-demo.sh"
BASE_TABLE = [
    "| atom | outcome | without | with | p | q | supported | borderline |",
    "| --- | --- | ---: | ---: | ---: | ---: | --- | --- |",
    "| a01 | redundant | 2/3 | 3/3 | - | - | no | yes |",
    "| a02 | redundant | 3/3 | 3/3 | - | - | no | no |",
    "| a03 | novel | 0/3 | 3/3 | 0.05 | 0.05 | yes | no |",
    "| a04 | novel | 0/3 | 3/3 | 0.05 | 0.05 | yes | no |",
    "| a05 | novel | 0/3 | 3/3 | 0.05 | 0.05 | yes | no |",
    "| a06 | harmful | 3/3 | 1/3 | 0.2 | 0.2 | no | yes |",
    "| a07 | ineffective | 0/3 | 1/3 | - | - | no | yes |",
    "| a08 | novel | 0/3 | 3/3 | 0.05 | 0.05 | yes | no |",
    "| a09 | redundant | 2/3 | 3/3 | - | - | no | yes |",
    "| a10 | ineffective | 1/3 | 0/3 | - | - | no | yes |",
]
BASE_LINES = [
    "Supported at alpha 0.05 (Benjamini–Hochberg q at most alpha): 4 novel, 0 harmful.",
    "Smallest possible p with 3 samples per arm: 0.05.",
    "Borderline (one changed verdict would change the outcome): a01, a06, a07, a09, a10.",
]


class FisherGreaterTests(unittest.TestCase):

    def test_the_contract_examples(self):
        for args, p in [((3, 3, 0, 3), Fraction(1, 20)), ((9, 9, 0, 9), Fraction(1, 48620)),
                        ((9, 9, 5, 9), Fraction(7, 170)), ((9, 9, 2, 9), Fraction(1, 884)),
                        ((5, 9, 5, 9), Fraction(3313, 4862))]:
            with self.subTest(args=args):
                self.assertEqual(pvalues.fisher_greater(*args), p)
                self.assertIsInstance(pvalues.fisher_greater(*args), Fraction)

    def test_unequal_arm_sizes(self):
        # 2 passes among 6 samples: both in arm a's 2 is C(2,2)C(4,0)/C(6,2) = 1/15.
        self.assertEqual(pvalues.fisher_greater(2, 2, 0, 4), Fraction(1, 15))
        # 1 pass among 4: it lands in arm a's 3 samples with probability 3/4.
        self.assertEqual(pvalues.fisher_greater(1, 3, 0, 1), Fraction(3, 4))
        # 3 passes among 7, arm a has 5 and holds all 3: C(3,3)C(4,2)/C(7,5) = 6/21.
        self.assertEqual(pvalues.fisher_greater(3, 5, 0, 2), Fraction(2, 7))

    def test_no_evidence_gives_one(self):
        self.assertEqual(pvalues.fisher_greater(0, 3, 3, 3), 1)
        self.assertEqual(pvalues.fisher_greater(0, 4, 0, 4), 1)
        self.assertEqual(pvalues.fisher_greater(4, 4, 4, 4), 1)

    def test_impossible_counts_raise_value_error(self):
        for args in [(0, 0, 0, 3), (0, 3, 0, 0), (4, 3, 0, 3), (0, 3, 4, 3), (-1, 3, 0, 3), (0, 3, -1, 3)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                pvalues.fisher_greater(*args)


class BenjaminiHochbergTests(unittest.TestCase):

    def test_empty(self):
        self.assertEqual(pvalues.benjamini_hochberg([]), [])

    def test_step_up_in_the_given_order(self):
        # Sorted: 1/100 (rank 1), 3/100 (2), 4/100 (3), 5/100 (4); p * 4 / rank is 1/25, 3/50, 4/75, 1/20.
        self.assertEqual(pvalues.benjamini_hochberg([Fraction(4, 100), Fraction(1, 100), Fraction(5, 100),
                                                     Fraction(3, 100)]),
                         [Fraction(1, 20), Fraction(1, 25), Fraction(1, 20), Fraction(1, 20)])

    def test_made_monotone(self):
        # Rank 1 alone would be 1/50 * 2 = 1/25, above rank 2's 3/100 * 2 / 2, so it takes 3/100.
        self.assertEqual(pvalues.benjamini_hochberg([Fraction(1, 50), Fraction(3, 100)]),
                         [Fraction(3, 100), Fraction(3, 100)])

    def test_ties_share_the_value_of_the_highest_rank(self):
        self.assertEqual(pvalues.benjamini_hochberg([Fraction(1, 20)] * 3), [Fraction(1, 20)] * 3)
        self.assertEqual(pvalues.benjamini_hochberg([Fraction(1, 10), Fraction(1, 2), Fraction(1, 10)]),
                         [Fraction(3, 20), Fraction(1, 2), Fraction(3, 20)])

    def test_never_above_one(self):
        # Rank 1 alone would be 9/10 * 2 = 9/5.
        self.assertEqual(pvalues.benjamini_hochberg([Fraction(9, 10), Fraction(1)]), [Fraction(1), Fraction(1)])
        self.assertEqual(pvalues.benjamini_hochberg([Fraction(1)]), [Fraction(1)])


class AlphaValueTests(unittest.TestCase):

    def test_decimals_are_read_exactly(self):
        self.assertEqual(pvalues.alpha_value("0.05"), Fraction(1, 20))
        self.assertEqual(pvalues.alpha_value("0.1"), Fraction(1, 10))
        self.assertIsInstance(pvalues.alpha_value("0.1"), Fraction)

    def test_bad_values_raise_argument_type_error(self):
        for raw in ("0", "1", "abc", None, "-0.1", "1.5", "", "1/0", 0.05):
            with self.subTest(raw=raw), self.assertRaises(argparse.ArgumentTypeError):
                pvalues.alpha_value(raw)


class BorderlineCountTests(unittest.TestCase):

    def test_one_changed_verdict_flips_the_vote_exactly_at_half(self):
        for n, yes in [(1, {0, 1}), (2, {1, 2}), (3, {1, 2}), (4, {2, 3}), (7, {3, 4})]:
            for k in range(n + 1):
                with self.subTest(n=n, k=k):
                    self.assertEqual(pvalues.borderline_count(k, n), k in yes)


def verdicts(k: int, n: int) -> list[bool]:
    return [True] * k + [False] * (n - k)


def stats_arm(k: int, n: int) -> dict:
    return {"answers": ["a"] * n, "lenient": verdicts(k, n), "strict": verdicts(k, n), "reasons": ["r"] * n}


def stats_results(specs: list, n: int, *, placebo: bool = False) -> dict:
    """A question probe's results; specs are (id, k_without, k_with[, k_placebo]) strict pass counts.

    The atoms file it names does not exist: stats never reads it.
    """
    atoms = []
    for spec in specs:
        atom = {"id": spec[0], "without": stats_arm(spec[1], n), "with": stats_arm(spec[2], n)}
        if placebo:
            atom["placebo"] = stats_arm(spec[3], n)
        atom["outcome"] = probe_results.atom_outcomes(atom)
        atoms.append(atom)
    doc = {"version": 1, "skill": "missing/SKILL.md", "skill_sha256": "0" * 64, "skill_words": 10,
           "atoms_file": "missing/atoms.json", "atoms_sha256": "0" * 64, "answerer": modelcall.HAIKU,
           "judge": modelcall.SONNET, "samples": n, "cost_usd": 0.0, "atoms": atoms}
    if placebo:
        doc.update(placebo_file="evals/placebo.md", placebo_sha256="f" * 64)
    return doc


class StatsCase(ReportCompareCase):

    def write(self, doc: dict, name: str = "results.json") -> Path:
        path = self.tmp / name
        path.write_text(json.dumps(doc))
        return path

    def stats(self, path, *flags) -> dict:
        code, out, err = self.run_main("stats", str(path), "--json", *flags)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    @staticmethod
    def by_id(doc: dict) -> dict:
        return {a["id"]: a for a in doc["atoms"]}


class StatsCommandTests(StatsCase):

    def test_json_for_the_base_fixture(self):
        doc = self.stats(BASE)
        self.assertEqual(list(doc), ["samples", "alpha", "p_floor", "supported", "borderline", "placebo_sha256",
                                     "atoms"])
        self.assertEqual((doc["samples"], doc["alpha"], doc["p_floor"]), (3, 0.05, 0.05))
        self.assertEqual(doc["supported"], {"novel": 4, "harmful": 0})
        self.assertEqual(doc["borderline"], ["a01", "a06", "a07", "a09", "a10"])
        self.assertIsNone(doc["placebo_sha256"])
        self.assertEqual([a["id"] for a in doc["atoms"]], [f"a{i:02}" for i in range(1, 11)])
        atoms = self.by_id(doc)
        self.assertEqual(atoms["a03"], {"id": "a03", "outcome": "novel", "passes": {"without": 0, "with": 3},
                                        "p_novel": 0.05, "q_novel": 0.05, "p_harmful": None, "q_harmful": None,
                                        "supported": True, "borderline": False})
        self.assertEqual(atoms["a06"], {"id": "a06", "outcome": "harmful", "passes": {"without": 3, "with": 1},
                                        "p_novel": None, "q_novel": None, "p_harmful": 0.2, "q_harmful": 0.2,
                                        "supported": False, "borderline": True})
        for redundant_or_ineffective in ("a01", "a02", "a07", "a09", "a10"):
            a = atoms[redundant_or_ineffective]
            self.assertEqual((a["p_novel"], a["q_novel"], a["p_harmful"], a["q_harmful"], a["supported"]),
                             (None, None, None, None, False), redundant_or_ineffective)

    def test_markdown_for_the_base_fixture(self):
        code, out, err = self.run_main("stats", BASE)
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "\n".join(BASE_TABLE + [""] + [f"- {line}" for line in BASE_LINES]) + "\n")
        self.assertNotIn("Full table", out)

    def test_needs_no_atoms_file(self):
        path = self.write(stats_results([("a1", 0, 3)], 3))
        self.assertFalse((self.tmp / "missing").exists())
        doc = self.stats(path)
        self.assertEqual(self.by_id(doc)["a1"]["p_novel"], 0.05)
        code, _, err = self.run_main("report", str(path))
        self.assertEqual(code, 2)
        self.assertIn("is missing", err)

    def test_scenario_probe_results(self):
        doc = stats_results([("a1", 3, 0), ("a2", 0, 1)], 3)
        doc.update(method="scenario", scenarios_file="missing/scenarios.json", scenarios_sha256="1" * 64)
        stats = self.stats(self.write(doc))
        self.assertEqual([(a["outcome"], a["p_harmful"], a["borderline"]) for a in stats["atoms"]],
                         [("harmful", 0.05, False), ("ineffective", None, True)])

    def test_q_values_within_each_family(self):
        # Novel: 1/252, 1/42 and 1/12 at ranks 1-3 give 1/84, 1/28 and 1/12. Harmful: one atom, q = p.
        path = self.write(stats_results([("a1", 0, 5), ("a2", 2, 5), ("a3", 0, 4), ("a4", 5, 0), ("a5", 5, 5)], 5))
        doc = self.stats(path)
        atoms = self.by_id(doc)
        self.assertEqual([atoms[i]["p_novel"] for i in ("a1", "a2", "a3")],
                         [float(Fraction(1, 252)), float(Fraction(1, 12)), float(Fraction(1, 42))])
        self.assertEqual([atoms[i]["q_novel"] for i in ("a1", "a2", "a3")],
                         [float(Fraction(1, 84)), float(Fraction(1, 12)), float(Fraction(1, 28))])
        self.assertEqual((atoms["a4"]["p_harmful"], atoms["a4"]["q_harmful"]),
                         (float(Fraction(1, 252)), float(Fraction(1, 252))))
        self.assertEqual([atoms[i]["supported"] for i in ("a1", "a2", "a3", "a4", "a5")],
                         [True, False, True, True, False])
        self.assertEqual(doc["supported"], {"novel": 2, "harmful": 1})
        self.assertEqual(doc["p_floor"], float(Fraction(1, 252)))
        exact = pvalues.significance(results_kinds.load_results(path), Fraction(1, 20))
        self.assertEqual([a["q_novel"] for a in exact["atoms"][:3]],
                         [Fraction(1, 84), Fraction(1, 12), Fraction(1, 28)])
        self.assertEqual((exact["alpha"], exact["p_floor"]), (Fraction(1, 20), Fraction(1, 252)))

    def test_a_q_equal_to_alpha_is_supported_and_one_above_it_is_not(self):
        # Two atoms at the 3-sample floor 1/20 each have q = 1/20 exactly.
        path = self.write(stats_results([("a1", 0, 3), ("a2", 0, 3), ("a3", 3, 0)], 3))
        doc = self.stats(path, "--alpha", "0.05")
        self.assertEqual([a["supported"] for a in doc["atoms"]], [True, True, True])
        self.assertEqual(doc["supported"], {"novel": 2, "harmful": 1})
        doc = self.stats(path, "--alpha", "0.0499")
        self.assertEqual([a["supported"] for a in doc["atoms"]], [False, False, False])
        self.assertEqual((doc["alpha"], doc["supported"]), (0.0499, {"novel": 0, "harmful": 0}))

    def test_borderline_follows_the_deciding_arms(self):
        n3 = stats_results([("a1", 1, 3), ("a2", 0, 2), ("a3", 3, 3), ("a4", 0, 0)], 3)
        self.assertEqual(self.stats(self.write(n3))["borderline"], ["a1", "a2"])
        for n, specs, ids in [(2, [("a1", 1, 2), ("a2", 0, 2), ("a3", 2, 2)], ["a1", "a2", "a3"]),
                              (4, [("a1", 2, 4), ("a2", 0, 3), ("a3", 1, 4), ("a4", 4, 0)], ["a1", "a2"]),
                              (7, [("a1", 3, 7), ("a2", 0, 4), ("a3", 2, 7), ("a4", 5, 7)], ["a1", "a2"])]:
            with self.subTest(n=n):
                self.assertEqual(self.stats(self.write(stats_results(specs, n), f"n{n}.json"))["borderline"], ids)

    def test_rejects_other_results_and_a_bad_alpha(self):
        transcripts = {"version": 1, "method": "transcripts", "skill": "s", "skill_sha256": "x", "atoms_file": "a",
                       "atoms_sha256": "y", "judge": modelcall.SONNET, "sessions": 0, "cost_usd": 0.0, "atoms": []}
        tasks = {"version": 1, "method": "tasks", "skill": "s", "skill_sha256": "x", "tasks_file": "t",
                 "tasks_sha256": "y", "model": modelcall.HAIKU, "trials": 1, "cost_usd": 0.0,
                 "cost_usd_total": 0.0, "arms": ["without"], "results": [],
                 "summary": {"without": dict.fromkeys(paired_tasks.SUMMARY_KEYS)}}
        for doc in (transcripts, tasks):
            with self.subTest(method=doc["method"]):
                path = self.write(doc, f"{doc['method']}.json")
                results_kinds.load_results(path)
                code, out, err = self.run_main("stats", str(path))
                self.assertEqual((code, out), (2, ""))
                self.assertIn(f"{doc['method']!r} results", err)
        for bad in ("0", "1", "abc", "-1"):
            with self.subTest(alpha=bad), self.assertRaises(SystemExit) as cm:
                self.run_main("stats", BASE, "--alpha", bad)
            self.assertEqual(cm.exception.code, 2)


class StatsPlaceboTests(StatsCase):

    def test_the_larger_p_of_the_two_controls_is_taken(self):
        # n = 5. Against 0 of 5 the floor is 1/252; against 2 of 5 it is C(7,5)/C(10,5) = 1/12.
        path = self.write(stats_results([("a1", 0, 5, 2), ("a2", 2, 5, 0), ("a3", 0, 5, 0)], 5, placebo=True))
        doc = self.stats(path)
        self.assertEqual(doc["placebo_sha256"], "f" * 64)
        atoms = self.by_id(doc)
        self.assertEqual(atoms["a1"]["passes"], {"without": 0, "with": 5, "placebo": 2})
        self.assertEqual([atoms[i]["p_novel"] for i in ("a1", "a2", "a3")],
                         [float(Fraction(1, 12)), float(Fraction(1, 12)), float(Fraction(1, 252))])
        code, out, err = self.run_main("stats", str(path))
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[:2], ["| atom | outcome | without | with | placebo | p | q | supported | borderline |",
                                     "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |"])
        self.assertIn("| a1 | novel | 0/5 | 5/5 | 2/5 | 0.08333 | 0.08333 | no | yes |", lines)
        # BH over 1/252, 1/12, 1/12: the floor atom's q is 1/252 * 3 = 1/84.
        self.assertIn("| a3 | novel | 0/5 | 5/5 | 0/5 | 0.003968 | 0.0119 | yes | no |", lines)

    def test_nonspecific_atoms_are_in_the_novel_family_but_not_counted_as_novel(self):
        # a1: 3 of 5 placebo passes give p = C(8,5)/C(10,5) = 2/9; a2 at the floor 1/252. BH over both.
        path = self.write(stats_results([("a1", 0, 5, 3), ("a2", 0, 5, 0)], 5, placebo=True))
        doc = self.stats(path, "--alpha", "0.5")
        atoms = self.by_id(doc)
        self.assertEqual(atoms["a1"]["outcome"], "nonspecific")
        self.assertEqual((atoms["a1"]["p_novel"], atoms["a1"]["q_novel"]),
                         (float(Fraction(2, 9)), float(Fraction(2, 9))))
        self.assertEqual(atoms["a2"]["q_novel"], float(Fraction(2, 252)))
        self.assertEqual((atoms["a1"]["supported"], atoms["a2"]["supported"]), (True, True))
        self.assertEqual(doc["supported"], {"novel": 1, "harmful": 0})

    def test_the_placebo_arm_decides_borderline_only_for_taught_atoms(self):
        specs = [("a1", 0, 3, 1), ("a2", 0, 3, 2), ("a3", 3, 3, 1), ("a4", 0, 0, 2), ("a5", 3, 0, 1), ("a6", 0, 3, 0)]
        doc = self.stats(self.write(stats_results(specs, 3, placebo=True)))
        self.assertEqual(doc["borderline"], ["a1", "a2"])


class ReportSignificanceTests(StatsCase):

    def test_markdown_section_follows_the_outcome_counts(self):
        code, out, err = self.run_main("report", BASE)
        self.assertEqual(code, 0, err)
        headings = [line for line in out.splitlines() if line.startswith("## ")]
        self.assertEqual(headings[:3], ["## Summary", "## Outcome counts", "## Significance"])
        self.assertEqual(self.section(out, "## Significance"),
                         "\n" + "".join(f"- {line}\n" for line in BASE_LINES)
                         + "- Full table: skilleval.py stats tests/fixtures/skilleval/results-base.json\n")

    def test_no_borderline_atom_says_none(self):
        _, _, results = self.make_case("one\ntwo\n", [("a1", [1, 1], "novel"), ("a2", [2, 2], "harmful")])
        doc = json.loads(results.read_text())
        for atom in doc["atoms"]:
            for arm in ("without", "with"):
                atom[arm] = {k: v * 3 for k, v in atom[arm].items()}
        doc["samples"] = 3
        results.write_text(json.dumps(doc))
        code, out, err = self.run_main("report", str(results))
        self.assertEqual(code, 0, err)
        section = self.section(out, "## Significance")
        self.assertIn("1 novel, 1 harmful", section)
        self.assertIn("would change the outcome): none.", section)

    def test_html_section_sits_between_the_counts_table_and_the_per_line_view(self):
        out = self.tmp / "report.html"
        code, _, err = self.run_main("report", BASE, "--html", str(out))
        self.assertEqual(code, 0, err)
        text = out.read_text()
        expected = ("</table>\n<h2>Significance</h2>\n"
                    + "".join(f"<p>{line}</p>\n" for line in BASE_LINES)
                    + "<p>Full table: skilleval.py stats tests/fixtures/skilleval/results-base.json</p>\n"
                    "<h2>Per-line view</h2>")
        self.assertIn(expected, text)
        self.assertEqual(text.count("<h2>"), 3)

    def test_outcomes_and_exit_statuses_are_unchanged(self):
        code, out, _ = self.run_main("report", BASE)
        self.assertEqual(code, 0)
        self.assertIn("| novel | 2 | 4 |", out)
        code, _, _ = self.run_main("compare", BASE, "tests/fixtures/skilleval/results-regressed.json")
        self.assertEqual(code, 1)


class StatsDocsTests(unittest.TestCase):

    def test_help_explains_every_number(self):
        text = help_of("stats")
        for phrase in ("one-sided Fisher exact test", "Benjamini-Hochberg", "about one would look significant by "
                       "chance", "borderline:", "1 / C(2n, n)", "At --samples 3 it is 0.05", "--alpha", "--json",
                       "no model call"):
            self.assertIn(phrase, text)

    def test_readme_lists_stats_and_the_report_section(self):
        readme = (ROOT / "README.md").read_text()
        section = readme[readme.index("## Evaluating skills"):readme.index("## Plugin contents")]
        self.assertRegex(section, r"skilleval\.py stats evals/skills/<target>/results-baseline\.json")
        self.assertIn("`## Significance`", section)


class StatsDemoTests(unittest.TestCase):

    def test_the_stats_demo_runs_and_shows_the_floor_and_borderline_atoms(self):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("QUASAR_SKILLEVAL_", "FAKE_CLAUDE_"))}
        before = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
        run = subprocess.run(["sh", str(DEMO.relative_to(ROOT))], cwd=ROOT, env=env, capture_output=True,
                             text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        lines = run.stdout.splitlines()
        self.assertLessEqual(len(lines), 60)
        self.assertIn("| atom | outcome | without | with | placebo | p | q | supported | borderline |", lines)
        floor_row = r"\| a\d+ \| novel \| 0/5 \| 5/5 \| 0/5 \| 0\.003968 \| 0\.003968 \| yes \| no \|"
        self.assertTrue(any(re.fullmatch(floor_row, line) for line in lines), run.stdout)
        self.assertIn("- Smallest possible p with 5 samples per arm: 0.003968.", lines)
        self.assertIn("- Borderline (one changed verdict would change the outcome): none.", lines)
        for line in BASE_TABLE + [f"- {line}" for line in BASE_LINES]:
            self.assertIn(line, lines)
        after = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
