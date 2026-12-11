"""compare --waivers: each waived atom's verdict vectors, and the claims a reason makes checked against them."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_skilleval import BASE, ReportCompareCase, help_of  # noqa: E402
from quasar_core.skilleval import common  # noqa: E402
from quasar_core.skilleval import comparing  # noqa: E402
from quasar_core.skilleval import modelcall  # noqa: E402
from quasar_core.skilleval import probe_results  # noqa: E402

FLAT_NOVEL = {"with": ("TTT", "TTT"), "without": ("FFF", "FFF")}


def arm_of(strict: str, lenient: str) -> dict:
    """An arm whose strict and lenient verdicts are written as T and F, one letter per sample."""
    return {"answers": [f"answer {i}" for i in range(len(strict))],
            "lenient": [c == "T" for c in lenient], "strict": [c == "T" for c in strict],
            "reasons": ["r"] * len(strict)}


def result_atom(atom_id: str, arms: dict) -> dict:
    atom = {"id": atom_id, **{name: arm_of(*v) for name, v in arms.items()}}
    atom["outcome"] = probe_results.atom_outcomes(atom)
    return atom


class WaiverCase(ReportCompareCase):
    """Writes a base and a new probe of the same atoms with given verdict vectors, and compares them."""

    def pair(self, base: dict, new: dict, base_text: str = "one\ntwo\nthree\n",
             new_text: str | None = None) -> None:
        """base and new map atom id to {arm: (strict, lenient)}; atom i covers line i of the file."""
        ids = list(base)
        d = self.tmp / "pair"
        d.mkdir()
        base_skill, new_skill = d / "base.md", d / "new.md"
        base_skill.write_text(base_text)
        new_skill.write_text(base_text if new_text is None else new_text)
        atoms = d / "atoms.json"
        atoms.write_text(json.dumps({
            "version": 1, "skill": str(base_skill), "skill_sha256": common.sha256_file(base_skill),
            "skill_text": base_text, "model": modelcall.SONNET, "draw": 0, "cost_usd": 0.0,
            "dropped_leaks": 0, "dropped_invalid": 0,
            "atoms": [{"id": i, "kind": "contract", "lines": [n, n], "question": f"question {i}?",
                       "answer": f"answer {i}"} for n, i in enumerate(ids, 1)],
        }))
        for name, skill, spec in (("base", base_skill, base), ("new", new_skill, new)):
            doc = {"version": 1, "skill": str(skill), "skill_sha256": common.sha256_file(skill),
                   "skill_words": len(skill.read_text().split()), "atoms_file": str(atoms),
                   "atoms_sha256": common.sha256_file(atoms), "answerer": modelcall.HAIKU,
                   "judge": modelcall.SONNET, "samples": 3, "cost_usd": 0.0,
                   "atoms": [result_atom(i, spec[i]) for i in ids]}
            (d / f"{name}.json").write_text(json.dumps(doc))
        self.base, self.new, self.new_skill = d / "base.json", d / "new.json", new_skill

    def compare(self, waivers: dict, *flags) -> tuple[int, str]:
        path = self.tmp / "waivers.json"
        path.write_text(json.dumps(waivers))
        code, out, err = self.run_main("compare", str(self.base), str(self.new), "--waivers", str(path), *flags)
        self.assertIn(code, (0, 1), err)
        return code, out

    def waived(self, out: str) -> list[str]:
        return self.section(out, "## Waived atoms").strip("\n").splitlines()

    def result(self, out: str) -> str:
        return self.section(out, "## Result").strip("\n").splitlines()[0]


PASS = "PASS: nothing the base taught was lost."


class WaiverLinesTests(WaiverCase):

    def test_regression_waiver_shows_vectors_and_claims(self):
        self.pair({"a1": FLAT_NOVEL, "a2": FLAT_NOVEL, "a3": FLAT_NOVEL},
                  {"a1": FLAT_NOVEL, "a2": {"with": ("TFF", "TTT"), "without": ("FFF", "FFF")},
                   "a3": FLAT_NOVEL})
        code, out = self.compare({"a2": "Sampling flip. Strict is 1 of 3 against 3 of 3 in the base, "
                                        "and lenient is 3 of 3 in both."})
        self.assertEqual(code, 0)
        self.assertEqual(self.waived(out), [
            "- a2 (waived regression): Sampling flip. Strict is 1 of 3 against 3 of 3 in the base, "
            "and lenient is 3 of 3 in both.",
            "  - with, base: strict 3/3 TTT, lenient 3/3 TTT",
            "  - with, new: strict 1/3 TFF, lenient 3/3 TTT",
            "  - without, base: strict 0/3 FFF, lenient 0/3 FFF",
            "  - without, new: strict 0/3 FFF, lenient 0/3 FFF",
            '  - claim "strict is 1 of 3 against 3 of 3 in the base": holds',
            '  - claim "lenient is 3 of 3 in both": holds',
        ])
        self.assertEqual(self.section(out, "## Regressions").strip().splitlines()[-1], "None.")
        self.assertEqual(self.result(out), PASS)

    def test_harmful_waiver_with_a_contradicted_claim_exits_1(self):
        harmful = {"with": ("FFF", "TFT"), "without": ("TTF", "TTT")}
        self.pair({"a1": FLAT_NOVEL, "a2": harmful, "a3": FLAT_NOVEL},
                  {"a1": FLAT_NOVEL, "a2": harmful, "a3": FLAT_NOVEL})
        code, out = self.compare({"a2": "Bad atom: every answer passes lenient."})
        self.assertEqual(code, 1)
        self.assertEqual(self.waived(out), [
            "- a2 (waived harmful): Bad atom: every answer passes lenient.",
            "  - with, base: strict 0/3 FFF, lenient 2/3 TFT",
            "  - with, new: strict 0/3 FFF, lenient 2/3 TFT",
            "  - without, base: strict 2/3 TTF, lenient 3/3 TTT",
            "  - without, new: strict 2/3 TTF, lenient 3/3 TTT",
            '  - claim "every answer passes lenient": contradicted (with, new: lenient 2/3 TFT)',
        ])
        self.assertEqual(self.result(out), "FAIL: 1 waiver reason(s) contradicted by the record.")
        self.assertEqual(self.section(out, "## Harmful atoms in new").strip(), "None.")

    def test_waiver_with_nothing_to_waive_is_checked_and_counted(self):
        self.pair({"a1": FLAT_NOVEL, "a2": FLAT_NOVEL, "a3": FLAT_NOVEL},
                  {"a1": FLAT_NOVEL, "a2": FLAT_NOVEL, "a3": FLAT_NOVEL})
        code, out = self.compare({"a1": "strict is 2 of 3 in both", "a3": "Strict was 3 of 3 in the base "
                                                                            "and is 0 of 3 now; lenient is 3 of 3 in both"})
        self.assertEqual(code, 1)
        self.assertEqual(self.waived(out), [
            "- a1 (nothing to waive in this run): strict is 2 of 3 in both",
            "  - with, base: strict 3/3 TTT, lenient 3/3 TTT",
            "  - with, new: strict 3/3 TTT, lenient 3/3 TTT",
            "  - without, base: strict 0/3 FFF, lenient 0/3 FFF",
            "  - without, new: strict 0/3 FFF, lenient 0/3 FFF",
            '  - claim "strict is 2 of 3 in both": contradicted '
            "(with, base: strict 3/3 TTT; with, new: strict 3/3 TTT)",
            "- a3 (nothing to waive in this run): Strict was 3 of 3 in the base and is 0 of 3 now; "
            "lenient is 3 of 3 in both",
            "  - with, base: strict 3/3 TTT, lenient 3/3 TTT",
            "  - with, new: strict 3/3 TTT, lenient 3/3 TTT",
            "  - without, base: strict 0/3 FFF, lenient 0/3 FFF",
            "  - without, new: strict 0/3 FFF, lenient 0/3 FFF",
            '  - claim "strict was 3 of 3 in the base and is 0 of 3 now": contradicted '
            "(with, base: strict 3/3 TTT; with, new: strict 3/3 TTT)",
            '  - claim "lenient is 3 of 3 in both": holds',
        ])
        self.assertEqual(self.result(out), "FAIL: 2 waiver reason(s) contradicted by the record.")

    def test_multi_line_reason_keeps_its_continuation_before_the_vectors(self):
        self.pair({"a1": FLAT_NOVEL, "a2": FLAT_NOVEL, "a3": FLAT_NOVEL},
                  {"a1": {"with": ("FTF", "TTT"), "without": ("FFF", "FFF")}, "a2": FLAT_NOVEL,
                   "a3": FLAT_NOVEL})
        code, out = self.compare({"a1": "Flip on untouched text.\nStrict was 3 of 3 in the base and is 1 of 3 now."})
        self.assertEqual(code, 0)
        self.assertEqual(self.waived(out), [
            "- a1 (waived regression): Flip on untouched text.",
            "  Strict was 3 of 3 in the base and is 1 of 3 now.",
            "  - with, base: strict 3/3 TTT, lenient 3/3 TTT",
            "  - with, new: strict 1/3 FTF, lenient 3/3 TTT",
            "  - without, base: strict 0/3 FFF, lenient 0/3 FFF",
            "  - without, new: strict 0/3 FFF, lenient 0/3 FFF",
            '  - claim "strict was 3 of 3 in the base and is 1 of 3 now": holds',
        ])

    def test_only_the_with_and_without_arms_are_printed(self):
        extra = {**FLAT_NOVEL, "placebo": ("FFF", "TTT")}
        self.pair({"a1": extra, "a2": FLAT_NOVEL, "a3": FLAT_NOVEL},
                  {"a1": extra, "a2": FLAT_NOVEL, "a3": FLAT_NOVEL})
        for path in (self.base, self.new):
            doc = json.loads(path.read_text())
            for atom in doc["atoms"]:
                atom.setdefault("placebo", atom["with"])
            doc.update(placebo_file="evals/placebo.md", placebo_sha256=common.sha256_file("evals/placebo.md"))
            path.write_text(json.dumps(doc))
        _, out = self.compare({"a1": "bad atom"})
        self.assertEqual([line.split(":")[0] for line in self.waived(out)],
                         ["- a1 (nothing to waive in this run)", "  - with, base", "  - with, new",
                          "  - without, base", "  - without, new"])

    def test_the_research_followups_claim_is_contradicted(self):
        self.pair({"a1": FLAT_NOVEL, "a2": FLAT_NOVEL, "a3": FLAT_NOVEL},
                  {"a1": FLAT_NOVEL, "a2": FLAT_NOVEL,
                   "a3": {"with": ("FFT", "TFT"), "without": ("FFF", "FFF")}})
        code, out = self.compare({"a3": "Sampling flip: every answer passes lenient."})
        self.assertEqual(code, 1)
        self.assertIn('  - claim "every answer passes lenient": contradicted (with, new: lenient 2/3 TFT)',
                      self.waived(out))
        self.assertEqual(self.result(out), "FAIL: 1 waiver reason(s) contradicted by the record.")


class WaiverExitTests(WaiverCase):

    def setUp(self):
        super().setUp()
        harmful = {"with": ("FFF", "FFF"), "without": ("TTT", "TTT")}
        flip = {"with": ("TFF", "TTT"), "without": ("FFF", "FFF")}
        self.pair({"a1": FLAT_NOVEL, "a2": FLAT_NOVEL, "a3": harmful},
                  {"a1": flip, "a2": FLAT_NOVEL, "a3": harmful},
                  new_text="one\ntwo\ninserted\nthree\n")

    def test_contradicted_claim_item_comes_after_the_other_failures(self):
        false = {"a1": "every answer passes strict"}
        for flags, line in (
                ((), "FAIL: 1 waiver reason(s) contradicted by the record."),
                (("--no-harmful",), "FAIL: 1 harmful atom(s) with --no-harmful, "
                                    "1 waiver reason(s) contradicted by the record."),
                (("--skill", "NEW", "--no-moved"), "FAIL: 1 moved atom(s) with --no-moved, "
                                                   "1 waiver reason(s) contradicted by the record."),
                (("--skill", "NEW", "--no-harmful", "--no-moved"),
                 "FAIL: 1 harmful atom(s) with --no-harmful, 1 moved atom(s) with --no-moved, "
                 "1 waiver reason(s) contradicted by the record.")):
            with self.subTest(flags=flags):
                flags = tuple(str(self.new_skill) if f == "NEW" else f for f in flags)
                code, out = self.compare(false, *flags)
                self.assertEqual((code, self.result(out)), (1, line))

    def test_an_unwaived_regression_comes_first(self):
        code, out = self.compare({"a2": "strict is 2 of 3 in both"})
        self.assertEqual((code, self.result(out)),
                         (1, "FAIL: 1 regression(s), 1 waiver reason(s) contradicted by the record."))

    def test_claims_that_hold_leave_the_exit_status_alone(self):
        holding = {"a1": "strict is 1 of 3 against 3 of 3 in the base; lenient is 3 of 3 in both"}
        for flags, without_claims in (((), 0), (("--no-harmful",), 1),
                                      (("--skill", "NEW", "--no-moved"), 1)):
            with self.subTest(flags=flags):
                flags = tuple(str(self.new_skill) if f == "NEW" else f for f in flags)
                plain_code, plain = self.compare({"a1": "sampling flip"}, *flags)
                code, out = self.compare(holding, *flags)
                self.assertEqual((code, plain_code), (without_claims, without_claims))
                self.assertEqual(self.result(out), self.result(plain))
                self.assertNotIn("contradicted", out)

    def test_without_waivers_nothing_is_added(self):
        code, out, _ = self.run_main("compare", str(self.base), str(self.new))
        self.assertEqual(code, 1)
        self.assertEqual(self.section(out, "## Waived atoms").strip(), "None.")
        self.assertEqual(self.result(out), "FAIL: 1 regression(s).")


class WaiverClaimTests(unittest.TestCase):
    """waiver_claims on the with-arm vectors of one atom: base strict TTT and lenient TTT,
    new strict TFF and lenient TFT."""

    base = result_atom("a1", {"with": ("TTT", "TTT"), "without": ("FFF", "FFF")})
    new = result_atom("a1", {"with": ("TFF", "TFT"), "without": ("FFF", "FFF")})
    both_strict = "with, base: strict 3/3 TTT; with, new: strict 1/3 TFF"
    both_lenient = "with, base: lenient 3/3 TTT; with, new: lenient 2/3 TFT"

    def claims(self, reason: str, base=None, new=None) -> list:
        return comparing.waiver_claims(reason, base or self.base, new or self.new)

    def test_every_answer_passes(self):
        flat = result_atom("a1", {"with": ("TTT", "TTT"), "without": ("FFF", "FFF")})
        self.assertEqual(self.claims("Every answer passes strict.", new=flat),
                         [("every answer passes strict", True, "with, new: strict 3/3 TTT")])
        self.assertEqual(self.claims("all answers pass lenient", new=flat),
                         [("all answers pass lenient", True, "with, new: lenient 3/3 TTT")])
        self.assertEqual(self.claims("every answer passes lenient"),
                         [("every answer passes lenient", False, "with, new: lenient 2/3 TFT")])
        self.assertEqual(self.claims("All answers pass strict"),
                         [("all answers pass strict", False, "with, new: strict 1/3 TFF")])

    def test_in_both(self):
        flat = result_atom("a1", {"with": ("TFF", "TTT"), "without": ("FFF", "FFF")})
        self.assertEqual(self.claims("lenient is 3 of 3 in both", new=flat),
                         [("lenient is 3 of 3 in both", True,
                           "with, base: lenient 3/3 TTT; with, new: lenient 3/3 TTT")])
        self.assertEqual(self.claims("lenient is 3 of 3 in both"),
                         [("lenient is 3 of 3 in both", False, self.both_lenient)])
        self.assertEqual(self.claims("strict is 1 of 9 in both", base=flat, new=flat)[0][1], False)

    def test_against_in_the_base(self):
        self.assertEqual(self.claims("Strict is 1 of 3 against 3 of 3 in the base"),
                         [("strict is 1 of 3 against 3 of 3 in the base", True, self.both_strict)])
        self.assertEqual(self.claims("strict is 3 of 3 against 1 of 3 in the base"),
                         [("strict is 3 of 3 against 1 of 3 in the base", False, self.both_strict)])

    def test_was_in_the_base_and_is_now(self):
        self.assertEqual(self.claims("lenient was 3 of 3 in the base and is 2 of 3 now"),
                         [("lenient was 3 of 3 in the base and is 2 of 3 now", True, self.both_lenient)])
        self.assertEqual(self.claims("Lenient was 3 of 3 in the base and is 3 of 3 now"),
                         [("lenient was 3 of 3 in the base and is 3 of 3 now", False, self.both_lenient)])

    def test_claims_come_in_reason_order(self):
        reason = ("Strict was 3 of 3 in the base and is 1 of 3 now, lenient is 3 of 3 in both, "
                  "and every answer passes lenient.")
        self.assertEqual([(text, holds) for text, holds, _ in self.claims(reason)],
                         [("strict was 3 of 3 in the base and is 1 of 3 now", True),
                          ("lenient is 3 of 3 in both", False), ("every answer passes lenient", False)])

    def test_not_every_answer_is_no_claim(self):
        self.assertEqual(self.claims("Not every answer passes strict, which is the point."), [])
        self.assertEqual(self.claims("not all answers pass lenient"), [])

    def test_matches_on_word_boundaries_only(self):
        for reason in ("every answer passes strictly", "nonstrict is 1 of 3 against 3 of 3 in the base",
                       "strict is 1 of 3 in bothways", "strict was 3 of 3 in the base and is 1 of 3 nowhere",
                       "strict is 1 of 3  in both", "strict is 1 of 3\nin both"):
            with self.subTest(reason=reason):
                self.assertEqual(self.claims(reason), [])
        self.assertEqual(self.claims("strict is 112 of 300 in both")[0][0], "strict is 112 of 300 in both")

    def test_counts_in_words_and_answer_text_are_not_claims(self):
        for reason in ("strict is one of three against three of three in the base",
                       "lenient is three of three in both",
                       "every answer says to read the proof file word for word",
                       "all three answers give both labels and pass lenient",
                       "the unedited prompt passed strict 7 and 7 of 9, lenient 9 of 9 every time"):
            with self.subTest(reason=reason):
                self.assertEqual(self.claims(reason), [])


class WaiverWordingTests(WaiverCase):

    def test_reasons_with_no_recognised_claim_add_no_line_and_no_failure(self):
        self.pair({"a1": FLAT_NOVEL, "a2": FLAT_NOVEL, "a3": FLAT_NOVEL},
                  {"a1": {"with": ("TFF", "TFT"), "without": ("FFF", "FFF")}, "a2": FLAT_NOVEL,
                   "a3": FLAT_NOVEL})
        code, out = self.compare({"a1": "strict is one of three against three of three in the base; "
                                        "every answer quotes the rule word for word"})
        self.assertEqual(code, 0)
        self.assertFalse([line for line in self.waived(out) if "claim" in line])
        self.assertEqual(self.result(out), PASS)

    def test_fixture_waiver_reason_makes_no_claim(self):
        path = self.tmp / "waivers.json"
        path.write_text(json.dumps({"a05": "noise flip: lines 16-17 unchanged"}))
        code, out, _ = self.run_main("compare", BASE, BASE, "--waivers", str(path))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.waived(out)), 5)

    def test_help_describes_vectors_claims_and_exit_status(self):
        text = help_of("compare")
        for phrase in ("strict K/N V, lenient K/N V", "with-skill arm",
                       "every answer passes <mode>, all answers pass <mode>",
                       "<mode> is K of N in both", "<mode> is K of N against K2 of N2 in the base",
                       "<mode> was K of N in the base and is K2 of N2 now",
                       "still waives its atom but makes compare exit 1"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
