"""resample, which re-asks compare's regressed atoms with fresh samples, and compare --resample.

Run: python3 tests/run.py test_skilleval_resample. Every model call goes to tests/fake_claude.py.
"""

import json
import os
import re
import subprocess
import sys
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_skilleval import ROOT, SAMPLE, FakeClaudeCase, help_of, run_main  # noqa: E402

from quasar_core.skilleval import common  # noqa: E402
from quasar_core.skilleval import modelcall  # noqa: E402
from quasar_core.skilleval import paired_tasks  # noqa: E402
from quasar_core.skilleval import probe_results  # noqa: E402
from quasar_core.skilleval import probing  # noqa: E402
from quasar_core.skilleval import resampling  # noqa: E402

DEMO = ROOT / "tests" / "fixtures" / "skilleval" / "resample-demo.sh"
# The fake model's a03 asks for line 16, "2 minutes for green, 4 minutes for black": changing it
# makes a03 a real loss. Line 12 is no atom's line, so changing it regresses nothing.
LOSS_EDIT = ("4 minutes for black", "5 minutes for black")
NEUTRAL_EDIT = ("Warm the pot first", "Warm the teapot first")
PASS = "PASS: nothing the base taught was lost."
C18_9 = 48620   # C(18, 9): the ways to place the 9 passes of one file among 18 samples


def read_json(path: Path) -> dict:
    return json.loads(path.read_text())


def write_json(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc, indent=2))


def set_with_strict(results: Path, atom_id: str, verdicts: list[bool]) -> None:
    """Rewrite one atom's with-skill strict verdicts in a results file, and its outcome to match."""
    doc = read_json(results)
    atom = next(a for a in doc["atoms"] if a["id"] == atom_id)
    atom["with"]["strict"] = verdicts
    atom["outcome"] = probe_results.atom_outcomes(atom)
    write_json(results, doc)


def side_of(strict: str) -> dict:
    """One file's re-sampled verdicts, strict written as T and F; lenient passes whenever strict does."""
    return {"answers": [f"answer {i}" for i in range(len(strict))], "lenient": [c == "T" for c in strict],
            "strict": [c == "T" for c in strict], "reasons": ["r"] * len(strict)}


def system_of(call: dict) -> str:
    argv = call["argv"]
    return argv[argv.index("--system-prompt") + 1]


def cache_keys(cache: Path) -> set[str]:
    return {p.stem for p in cache.rglob("*.json")}


class ResampleCase(FakeClaudeCase):
    """Atomizes sample-skill.md into 6 atoms with the fake model, probes it and an edited copy, and
    runs resample and compare on the two probes."""

    def setUp(self):
        super().setUp()
        self.d = self.tmp / "work"
        self.d.mkdir()
        self.atoms = self.d / "atoms.json"
        self.base, self.new = self.d / "base.json", self.d / "new.json"
        self.edited, self.out = self.d / "edited.md", self.d / "resample.json"
        code, _, err = run_main("atomize", str(SAMPLE), "--out", str(self.d), "--count", "6")
        self.assertEqual(code, 0, err)
        self.atom = {a["id"]: a for a in read_json(self.atoms)["atoms"]}

    def probe(self, skill: Path, out: Path, *extra, samples: int = 3) -> None:
        code, _, err = run_main("probe", str(skill), "--atoms", str(self.atoms), "--out", str(out),
                                "--samples", str(samples), *extra)
        self.assertEqual(code, 0, err)

    def probe_pair(self, edit=LOSS_EDIT, *extra, base_samples: int = 3, new_samples: int = 3) -> None:
        """Probe sample-skill.md as BASE and a copy with edit applied as NEW, then clear the call log."""
        self.edited.write_text(SAMPLE.read_text().replace(*edit))
        self.probe(SAMPLE, self.base, *extra, samples=base_samples)
        self.probe(self.edited, self.new, *extra, samples=new_samples)
        self.log.unlink(missing_ok=True)

    def resample(self, *extra) -> tuple[int, str, str]:
        return run_main("resample", str(self.base), str(self.new), "--skill", str(self.edited),
                        "--out", str(self.out), *extra)

    def resampled(self, *extra) -> dict:
        code, out, err = self.resample(*extra)
        self.assertEqual(code, 0, err)
        return read_json(self.out)

    def compare(self, *extra) -> tuple[int, str, str]:
        return run_main("compare", str(self.base), str(self.new), "--skill", str(self.edited), *extra)

    def answer_calls(self) -> list[dict]:
        return [c for c in self.calls() if "--json-schema" not in c["argv"]]

    def judge_calls(self) -> list[dict]:
        return [c for c in self.calls() if "--json-schema" in c["argv"]]

    def section(self, text: str, heading: str) -> list[str]:
        rest = text[text.index(heading + "\n") + len(heading) + 1:]
        end = rest.find("\n## ")
        return (rest if end < 0 else rest[:end]).strip("\n").splitlines()


class ResampleCallTests(ResampleCase):

    def test_asks_only_the_regressed_atom_in_the_with_arm_of_both_files_with_fresh_samples(self):
        self.probe_pair()
        before = cache_keys(self.cache)
        code, out, err = self.resample()
        self.assertEqual((code, err), (0, ""))
        a03 = self.atom["a03"]
        systems = {"base": probing.arm_system("with", SAMPLE.read_text()),
                   "new": probing.arm_system("with", self.edited.read_text())}
        answers = self.answer_calls()
        self.assertEqual(len(answers), 1 * 2 * 9)
        self.assertEqual(sorted(system_of(c) for c in answers), sorted([systems["base"]] * 9 + [systems["new"]] * 9))
        self.assertEqual({c["stdin"] for c in answers}, {a03["question"]})
        judges = self.judge_calls()
        self.assertEqual(len(judges), 2 * 9)
        self.assertEqual({system_of(c) for c in judges}, {probing.JUDGE_SYSTEM})

        doc = read_json(self.out)
        self.assertEqual(list(doc), list(resampling.RESAMPLE_KEYS))
        self.assertEqual({k: doc[k] for k in ("version", "method", "base", "new", "answerer", "judge", "samples",
                                              "first_sample", "alpha")},
                         {"version": 1, "method": "resample", "base": str(self.base), "new": str(self.new),
                          "answerer": modelcall.HAIKU, "judge": modelcall.SONNET, "samples": 9,
                          "first_sample": 3, "alpha": "0.05"})
        self.assertEqual((doc["base_sha256"], doc["new_sha256"]),
                         (common.sha256_file(self.base), common.sha256_file(self.new)))
        self.assertEqual((doc["base_skill_sha256"], doc["new_skill_sha256"]),
                         (common.sha256_file(SAMPLE), common.sha256_file(self.edited)))
        self.assertEqual(doc["cost_usd"], round(36 * 0.0125, 6))
        self.assertEqual([a["id"] for a in doc["atoms"]], ["a03"])
        atom = doc["atoms"][0]
        self.assertEqual((atom["base"]["strict"], atom["new"]["strict"]), ([True] * 9, [False] * 9))
        for side in ("base", "new"):
            self.assertEqual(sorted(atom[side]), sorted(probe_results.ARM_LISTS))
            self.assertTrue(all(len(atom[side][k]) == 9 for k in probe_results.ARM_LISTS))

        # Every call was made at sample indices 3 to 11, after the probes' 0 to 2.
        expected = set()
        for side in ("base", "new"):
            for n, answer in zip(range(3, 12), atom[side]["answers"]):
                expected.add(modelcall.cache_key(modelcall.HAIKU, systems[side], a03["question"], None, n))
                expected.add(modelcall.cache_key(modelcall.SONNET, probing.JUDGE_SYSTEM,
                                                 probing.judge_prompt(a03, answer), probing.JUDGE_SCHEMA, n))
        self.assertEqual(cache_keys(self.cache) - before, expected)

        self.assertEqual(out.splitlines(), [
            f"- a03: base strict 9/9 TTTTTTTTT, new strict 0/9 FFFFFFFFF, p {1 / C18_9:.4g}, "
            f"q {1 / C18_9:.4g}: loss",
            "resample: 1 atom(s), 9 samples per file from sample 3, cost $0.4500",
        ])

    def test_a_rerun_makes_no_call_and_more_samples_pay_only_for_the_extra_ones(self):
        self.probe_pair()
        first = self.resampled()
        self.log.unlink(missing_ok=True)
        code, out, _ = self.resample()
        self.assertEqual(code, 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual(out.splitlines()[-1], "resample: 1 atom(s), 9 samples per file from sample 3, cost $0.0000")
        self.assertEqual(read_json(self.out)["atoms"], first["atoms"])

        before = cache_keys(self.cache)
        more = self.resampled("--samples", "12")
        self.assertEqual((len(self.answer_calls()), len(self.judge_calls())), (2 * 3, 2 * 3))
        self.assertEqual((more["samples"], more["first_sample"]), (12, 3))
        for side in ("base", "new"):
            self.assertEqual(more["atoms"][0][side]["answers"][:9], first["atoms"][0][side]["answers"])
        a03 = self.atom["a03"]
        answer_keys = {modelcall.cache_key(modelcall.HAIKU, probing.arm_system("with", text), a03["question"],
                                           None, n)
                       for text in (SAMPLE.read_text(), self.edited.read_text()) for n in range(12, 15)}
        self.assertLessEqual(answer_keys, cache_keys(self.cache) - before)

    def test_samples_start_after_the_larger_of_the_two_probes(self):
        self.probe_pair(base_samples=3, new_samples=5)
        doc = self.resampled("--samples", "4")
        self.assertEqual((doc["first_sample"], doc["samples"]), (5, 4))
        self.assertEqual(len(self.answer_calls()), 2 * 4)

    def test_answers_identical_in_both_files_are_judged_once_per_sample(self):
        # a02's rule line is unchanged, so both files give the same answer at each sample.
        self.probe_pair()
        set_with_strict(self.new, "a02", [True, False, False])
        doc = self.resampled()
        self.assertEqual([a["id"] for a in doc["atoms"]], ["a02", "a03"])
        self.assertEqual(len(self.answer_calls()), 2 * 2 * 9)
        self.assertEqual(len(self.judge_calls()), 2 * 9 + 9)
        a02 = doc["atoms"][0]
        self.assertEqual(a02["base"]["answers"], a02["new"]["answers"])
        self.assertEqual((a02["base"]["strict"], a02["new"]["strict"]), ([True] * 9, [True] * 9))

    def test_with_no_regression_it_makes_no_call_and_writes_an_empty_record(self):
        self.probe_pair(NEUTRAL_EDIT)
        code, out, err = self.resample()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.calls(), [])
        self.assertEqual(read_json(self.out)["atoms"], [])
        self.assertEqual(out, "resample: 0 atom(s), 9 samples per file from sample 3, cost $0.0000\n")

    def test_a_failed_model_call_exits_1_and_writes_and_prints_nothing(self):
        self.probe_pair()
        os.environ["FAKE_CLAUDE_MODE"] = "exit"
        code, out, err = self.resample()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("atom a03", err)
        self.assertFalse(self.out.exists())

    def test_the_context_file_opens_every_system_prompt(self):
        context = self.d / "context.md"
        context.write_text("Work carefully.\n\n")
        self.probe_pair(LOSS_EDIT, "--context", str(context))
        self.resampled("--context", str(context))
        self.assertEqual({system_of(c) for c in self.answer_calls()},
                         {probing.arm_system("with", text, context="Work carefully.")
                          for text in (SAMPLE.read_text(), self.edited.read_text())})

    def test_base_skill_gives_the_base_text_when_base_was_probed_on_another_file(self):
        other = self.d / "other.md"
        other.write_text(SAMPLE.read_text().replace(*NEUTRAL_EDIT))
        self.edited.write_text(SAMPLE.read_text().replace(*LOSS_EDIT))
        self.probe(other, self.base)
        self.probe(self.edited, self.new)
        self.log.unlink(missing_ok=True)
        self.resampled("--base-skill", str(other))
        self.assertIn(probing.arm_system("with", other.read_text()), {system_of(c) for c in self.answer_calls()})


class ResampleScenarioTests(ResampleCase):

    def test_a_scenario_regression_is_asked_and_judged_as_its_scenario(self):
        code, _, err = run_main("scenarios", str(SAMPLE), "--atoms", str(self.atoms), "--out", str(self.d))
        self.assertEqual(code, 0, err)
        scenarios = self.d / "scenarios.json"
        self.probe_pair(LOSS_EDIT, "--scenarios", str(scenarios))
        doc = self.resampled()
        self.assertEqual([a["id"] for a in doc["atoms"]], ["a03"])
        scenario = next(sc for sc in read_json(scenarios)["scenarios"] if sc["id"] == "a03")
        answers = self.answer_calls()
        self.assertEqual(len(answers), 2 * 9)
        self.assertEqual({system_of(c) for c in answers},
                         {probing.arm_system("with", text, base=probing.SCENARIO_SYSTEM)
                          for text in (SAMPLE.read_text(), self.edited.read_text())})
        self.assertEqual({c["stdin"] for c in answers}, {probing.scenario_prompt(scenario)})
        self.assertEqual({system_of(c) for c in self.judge_calls()}, {probing.SCENARIO_JUDGE_SYSTEM})
        self.assertEqual({c["stdin"] for c in self.judge_calls()},
                         {probing.scenario_judge_prompt(scenario, a)
                          for side in ("base", "new") for a in doc["atoms"][0][side]["answers"]})

        code, out, err = self.compare("--resample", str(self.out))
        self.assertEqual(code, 1, err)
        self.assertRegex("\n".join(self.section(out, "## Re-sampled regressions")),
                         r"\n- a03: base strict 9/9 T{9}, new strict 0/9 F{9}, p .*: loss$")


class ResampleRefusalTests(ResampleCase):
    """Each input error exits 2 before any call, and each test's inputs trip only its own refusal."""

    def setUp(self):
        super().setUp()
        self.probe_pair()

    def refused(self, *extra, says: str) -> None:
        code, out, err = self.resample(*extra)
        self.assertEqual(code, 2, out + err)
        self.assertIn(says, err)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.out.exists())

    def edit(self, path: Path, **fields) -> None:
        write_json(path, {**read_json(path), **fields})

    def test_1_missing_malformed_or_not_a_probe(self):
        good = self.base.read_text()
        self.base.unlink()
        self.refused(says="can't read results")
        self.base.write_text(good)
        self.edit(self.new, samples=0)
        self.refused(says="malformed results")
        transcripts = {"version": 1, "method": "transcripts", "skill": "s", "skill_sha256": "x",
                       "atoms_file": "a", "atoms_sha256": "y", "judge": modelcall.SONNET, "sessions": 0,
                       "cost_usd": 0.0, "atoms": []}
        write_json(self.new, transcripts)
        self.refused(says="resample needs the results of question or scenario probes")

    def test_2_not_comparable_in_compares_order(self):
        good = {p: p.read_text() for p in (self.base, self.new, self.atoms)}

        def restore():
            for p, text in good.items():
                p.write_text(text)

        self.edit(self.new, context_sha256="0" * 64, atoms_sha256="0" * 64)
        self.refused(says="differ in context_sha256")
        restore()
        self.edit(self.new, atoms_sha256="0" * 64)
        self.refused(says="probed with different atoms")
        restore()
        self.atoms.write_text(good[self.atoms] + "\n")
        self.refused(says="has changed since")
        restore()
        doc = read_json(self.base)
        doc["atoms"][0]["id"] = "a99"
        write_json(self.base, doc)
        self.refused(says="its atoms don't match the atoms in")
        restore()
        self.probe(self.edited, self.new, "--placebo", str(ROOT / "evals" / "placebo.md"))
        self.log.unlink(missing_ok=True)
        self.refused(says="differ in placebo_sha256")

    def test_3_different_answerer_or_judge(self):
        self.edit(self.new, answerer="us.anthropic.claude-other-1")
        self.refused(says="different answerer models")
        self.edit(self.new, answerer=modelcall.HAIKU, judge="us.anthropic.claude-other-1")
        self.refused(says="different judge models")

    def test_4_a_bare_alias(self):
        for field, alias in (("answerer", "haiku"), ("judge", "sonnet"), ("judge", "opus")):
            with self.subTest(field=field, alias=alias):
                good = {p: p.read_text() for p in (self.base, self.new)}
                self.edit(self.base, **{field: alias})
                self.edit(self.new, **{field: alias})
                self.refused(says=f"bare alias '{alias}'")
                for p, text in good.items():
                    p.write_text(text)

    def test_5_identical_files(self):
        self.probe(SAMPLE, self.new)
        self.log.unlink(missing_ok=True)
        self.refused("--skill", str(SAMPLE), says="probed on the same file")

    def test_6_skill_is_not_the_file_new_was_probed_on(self):
        code, _, err = run_main("resample", str(self.base), str(self.new), "--skill", str(SAMPLE),
                                "--out", str(self.out))
        self.assertEqual(code, 2)
        self.assertIn(f"{self.new} is stale", err)
        self.edited.unlink()
        self.refused(says="--skill")
        self.assertEqual(self.calls(), [])

    def test_7_base_skill_differs_or_the_atoms_file_lacks_the_base_text(self):
        self.refused("--base-skill", str(self.edited), says=f"{self.base} is stale")
        other = self.d / "other.md"
        other.write_text(SAMPLE.read_text().replace(*NEUTRAL_EDIT))
        self.probe(other, self.base)
        self.log.unlink(missing_ok=True)
        self.refused(says="give that file with --base-skill")

    def test_7_an_atoms_file_without_the_base_text_needs_base_skill(self):
        doc = read_json(self.atoms)
        del doc["skill_text"]
        write_json(self.atoms, doc)
        for results in (self.base, self.new):
            self.edit(results, atoms_sha256=common.sha256_file(self.atoms))
        self.refused(says="give that file with --base-skill")
        self.assertEqual(self.resample("--base-skill", str(SAMPLE))[0], 0)

    def test_8_context_missing_changed_or_unexpected(self):
        context = self.d / "context.md"
        context.write_text("Work carefully.\n")
        self.refused("--context", str(context), says="probed without a context file")
        self.probe_pair(LOSS_EDIT, "--context", str(context))
        self.refused(says="give it with --context")
        other = self.d / "other-context.md"
        other.write_text("Work quickly.\n")
        self.refused("--context", str(other), says="has changed since")

    def test_invalid_samples_or_alpha_exit_2_from_argument_parsing(self):
        for flag, value in (("--samples", "0"), ("--alpha", "1"), ("--alpha", "0"), ("--alpha", "x")):
            with self.subTest(flag=flag, value=value), self.assertRaises(SystemExit) as stop:
                run_main("resample", str(self.base), str(self.new), "--skill", str(self.edited),
                         "--out", str(self.out), flag, value)
            self.assertEqual(stop.exception.code, 2)
        self.assertEqual(self.calls(), [])

    def test_report_and_compare_refuse_a_resample_file_as_results(self):
        self.resampled()
        for argv in (("report", str(self.out)), ("compare", str(self.out), str(self.new)),
                     ("compare", str(self.base), str(self.out))):
            with self.subTest(argv=argv):
                code, _, err = run_main(*argv)
                self.assertEqual(code, 2)
                self.assertIn("unknown results method 'resample'", err)


class VerdictTests(unittest.TestCase):
    """The verdict rule on hand-built resample files, with p and q computed by hand."""

    def verdicts(self, counts: list[tuple[int, int]], alpha: str = "0.05") -> list[tuple[Fraction, Fraction, str]]:
        doc = {"samples": 9, "alpha": alpha,
               "atoms": [{"id": f"a{i}", "base": side_of("T" * kb + "F" * (9 - kb)),
                          "new": side_of("T" * kn + "F" * (9 - kn))} for i, (kb, kn) in enumerate(counts)]}
        got = resampling.resample_verdicts(doc)
        self.assertEqual(list(got), [f"a{i}" for i in range(len(counts))])
        for i, (kb, kn) in enumerate(counts):
            self.assertEqual((got[f"a{i}"]["kb"], got[f"a{i}"]["kn"]), (kb, kn))
        return [(v["p"], v["q"], v["verdict"]) for v in got.values()]

    def test_each_verdict_on_one_atom(self):
        # With 18 samples and t passes, p = P(BASE holds kb or more of them) = sum C(t, x) C(18 - t, 9 - x) / C(18, 9).
        cases = [
            ((9, 0), Fraction(1, C18_9), "loss"),                                # 1 way of 48620
            ((9, 6), Fraction(5005, C18_9), "flip"),                             # C(15, 9) = 5005; new passes
            ((3, 0), Fraction(5005, C18_9), "flip"),                             # C(15, 6) = 5005; base fails
            ((7, 3), Fraction(120 * 28 + 45 * 8 + 10, C18_9), "unresolved"),     # x = 7, 8, 9 of 10 passes
        ]
        for counts, p, verdict in cases:
            with self.subTest(counts=counts):
                self.assertEqual(self.verdicts([counts]), [(p, p, verdict)])
                self.assertIsInstance(p, Fraction)

    def test_alpha_decides_a_loss(self):
        p = Fraction(120 * 28 + 45 * 8 + 10, C18_9)   # 7 of 9 against 3 of 9: about 0.0767
        self.assertEqual(self.verdicts([(7, 3)], alpha="0.08"), [(p, p, "loss")])
        self.assertEqual(self.verdicts([(7, 3)], alpha="1/20"), [(p, p, "unresolved")])

    def test_benjamini_hochberg_across_atoms_changes_verdicts_that_p_alone_gives(self):
        p_loss = Fraction(1, C18_9)
        p_close = Fraction(2002, C18_9)                          # 9 vs 5: C(14, 9) = 2002, about 0.041
        p_unsure = Fraction(120 * 28 + 45 * 8 + 10, C18_9)       # 7 vs 3: about 0.077
        self.assertEqual(self.verdicts([(9, 5)]), [(p_close, p_close, "loss")])
        # Ranked by p: q = p * 3 / rank, then the running minimum from the largest p down.
        self.assertEqual(self.verdicts([(9, 0), (9, 5), (7, 3)]), [
            (p_loss, p_loss * 3, "loss"),
            (p_close, p_close * 3 / 2, "flip"),                  # q about 0.062 > 0.05, and new passes 5 of 9
            (p_unsure, p_unsure, "unresolved"),
        ])
        p_low = Fraction(36 * 36 + 9 * 9 + 1, C18_9)             # 7 vs 2: about 0.028, a loss alone
        self.assertEqual(self.verdicts([(7, 2)]), [(p_low, p_low, "loss")])
        self.assertEqual(self.verdicts([(7, 2), (7, 3)]), [(p_low, p_low * 2, "unresolved"),
                                                           (p_unsure, p_unsure, "unresolved")])


class CompareResampleTests(ResampleCase):
    """compare --resample on probes where a03 is a real regression and a02 a simulated 3-sample one."""

    def setUp(self):
        super().setUp()
        self.probe_pair()
        set_with_strict(self.new, "a02", [True, False, False])
        self.rs = self.d / "hand.json"

    def write_resample(self, vectors: dict, **changes) -> None:
        """A resample file for BASE and NEW; vectors maps atom id to (base strict, new strict) as T and F."""
        n = len(next(iter(vectors.values()))[0]) if vectors else 9
        doc = {"version": 1, "method": "resample", "base": str(self.base),
               "base_sha256": common.sha256_file(self.base), "new": str(self.new),
               "new_sha256": common.sha256_file(self.new), "base_skill_sha256": "b", "new_skill_sha256": "n",
               "answerer": modelcall.HAIKU, "judge": modelcall.SONNET, "samples": n, "first_sample": 3,
               "alpha": "0.05", "cost_usd": 0.0,
               "atoms": [{"id": i, "base": side_of(b), "new": side_of(nw)} for i, (b, nw) in vectors.items()]}
        write_json(self.rs, {**doc, **changes})

    def compare_rs(self, *extra, waivers: dict | None = None) -> tuple[int, str]:
        if waivers is not None:
            path = self.d / "waivers.json"
            write_json(path, waivers)
            extra += ("--waivers", str(path))
        code, out, err = self.compare("--resample", str(self.rs), *extra)
        self.assertIn(code, (0, 1), err)
        return code, out

    def result(self, out: str) -> list[str]:
        return self.section(out, "## Result")

    def regressions(self, out: str) -> list[str]:
        return [line for line in self.section(out, "## Regressions") if line.startswith("### ") or line == "None."]

    def test_a_flip_is_cleared_and_named_under_the_result(self):
        self.probe_pair(NEUTRAL_EDIT)
        set_with_strict(self.new, "a02", [True, False, False])
        self.assertEqual(self.compare()[0], 1)
        code, _, err = self.resample("--out", str(self.rs))
        self.assertEqual(code, 0, err)
        code, out = self.compare_rs()
        self.assertEqual(code, 0)
        self.assertEqual(self.regressions(out), ["None."])
        self.assertEqual(self.result(out), [PASS, "Re-sampled as sampling flips: a02."])
        self.assertEqual(self.section(out, "## Re-sampled regressions")[-1],
                         "- a02: base strict 9/9 TTTTTTTTT, new strict 9/9 TTTTTTTTT, p 1, q 1: flip")

    def test_the_section_in_full_with_a_loss_and_an_unresolved_atom_still_failing(self):
        self.write_resample({"a02": ("TTTTTTTFF", "TTTFFFFFF"), "a03": ("TTTTTTTTT", "FFFFFFFFF")})
        code, out = self.compare_rs()
        self.assertEqual(code, 1)
        self.assertEqual(self.regressions(out), ["### a02", "### a03"])
        p2, p3 = Fraction(3730, C18_9), Fraction(1, C18_9)
        self.assertEqual(self.section(out, "## Re-sampled regressions"), [
            "Only the with-skill arm was asked again, 9 fresh samples of each file from sample 3: p is the "
            "one-sided Fisher exact p that the base file passes strict more often than the new one, q is p "
            "corrected (Benjamini–Hochberg) across the atoms below, and an atom is a loss when q is at most "
            "alpha 0.05, a flip when the fresh samples don't reproduce the regression (the new file passes by "
            "strict majority or the base file fails by it), else unresolved.",
            "",
            f"- a02: base strict 7/9 TTTTTTTFF, new strict 3/9 TTTFFFFFF, p {float(p2):.4g}, q {float(p2):.4g}: "
            "unresolved",
            f"- a03: base strict 9/9 TTTTTTTTT, new strict 0/9 FFFFFFFFF, p {float(p3):.4g}, "
            f"q {float(p3 * 2):.4g}: loss",
            "",
            "Unresolved atoms still count as regressions: rerun resample with a larger --samples (for example "
            "18), which reuses the samples already cached and pays only for the new ones.",
        ])
        self.assertEqual(self.result(out), ["FAIL: 2 regression(s)."])
        headings = [line for line in out.splitlines() if line.startswith("## ")]
        self.assertEqual(headings, ["## Outcome counts", "## Regressions", "## Harmful atoms in new",
                                    "## Waived atoms", "## Moved atoms", "## Re-sampled regressions", "## Result"])

    def test_waived_atoms_are_marked_and_a_waived_flip_is_still_named(self):
        self.write_resample({"a02": ("TTTTTTTTT", "TTTTTTTTT"), "a03": ("TTTTTTTTT", "FFFFFFFFF")})
        code, out = self.compare_rs(waivers={"a02": "Checked by hand.", "a03": "Changed on purpose."})
        self.assertEqual(code, 0)
        lines = self.section(out, "## Re-sampled regressions")
        self.assertTrue(lines[2].startswith("- a02 (waived): ") and lines[2].endswith(": flip"), lines)
        self.assertTrue(lines[3].startswith("- a03 (waived): ") and lines[3].endswith(": loss"), lines)
        waived = self.section(out, "## Waived atoms")
        self.assertIn("- a02 (waived regression and harmful): Checked by hand.", waived)
        self.assertIn("- a03 (waived regression): Changed on purpose.", waived)
        self.assertEqual(self.result(out), [PASS, "Re-sampled as sampling flips: a02."])

    def test_a_sampling_flip_claim_is_contradicted_on_a_loss_and_holds_on_a_flip(self):
        self.write_resample({"a02": ("TTTTTTTTT", "TTTTTTTTT"), "a03": ("TTTTTTTTT", "FFFFFFFFF")})
        code, out = self.compare_rs(waivers={"a02": "A Sampling Flip.",
                                             "a03": "Sampling flip: strict is 0 of 3 against 3 of 3 in the base."})
        self.assertEqual(code, 1)
        waived = self.section(out, "## Waived atoms")
        a02 = waived[:waived.index("- a03 (waived regression): Sampling flip: strict is 0 of 3 against 3 of 3 "
                                   "in the base.")]
        self.assertEqual(a02[-1], '  - claim "sampling flip": holds')
        self.assertEqual(waived[-2:], ['  - claim "strict is 0 of 3 against 3 of 3 in the base": holds',
                                       '  - claim "sampling flip": contradicted (re-sampled: loss, base strict '
                                       '9/9, new strict 0/9)'])
        self.assertEqual(self.result(out), ["FAIL: 1 waiver reason(s) contradicted by the record.",
                                            "Re-sampled as sampling flips: a02."])

    def test_a_sampling_flip_claim_is_undecided_on_an_unresolved_or_unsampled_atom_and_without_resample(self):
        self.write_resample({"a02": ("TTTTTTTFF", "TTTFFFFFF"), "a03": ("TTTTTTTTT", "FFFFFFFFF")})
        waivers = {"a01": "sampling flip", "a02": "sampling flip", "a03": "Lost on purpose."}
        code, out = self.compare_rs(waivers=waivers)
        self.assertEqual(code, 0)
        self.assertFalse([line for line in self.section(out, "## Waived atoms") if "claim" in line])
        path = self.d / "waivers.json"
        write_json(path, {"a03": "sampling flip"})
        code, out, _ = self.compare("--waivers", str(path))
        self.assertEqual(code, 1)
        self.assertFalse([line for line in self.section(out, "## Waived atoms") if "claim" in line])
        self.assertNotIn("## Re-sampled regressions", out)

    def test_with_no_regressions_the_section_holds_only_none(self):
        self.probe_pair(NEUTRAL_EDIT)
        self.write_resample({})
        code, out = self.compare_rs()
        self.assertEqual(code, 0)
        self.assertEqual(self.section(out, "## Re-sampled regressions"), ["None."])
        self.assertEqual(self.result(out), [PASS])

    def test_without_resample_the_output_is_unchanged(self):
        self.write_resample({"a02": ("TTTTTTTTT", "TTTTTTTTT"), "a03": ("TTTTTTTTT", "FFFFFFFFF")})
        code, out, _ = self.compare()
        self.assertEqual(code, 1)
        self.assertEqual(self.regressions(out), ["### a02", "### a03"])
        self.assertNotIn("Re-sampled", out)
        self.assertEqual(self.result(out), ["FAIL: 2 regression(s)."])

    def refused(self, says: str, *extra) -> None:
        code, out, err = self.compare("--resample", str(self.rs), *extra)
        self.assertEqual(code, 2, out + err)
        self.assertIn(says, err)

    def test_a_missing_or_malformed_file_exits_2(self):
        self.refused("--resample")
        self.rs.write_text("not json")
        self.refused("not valid JSON")
        vectors = {"a02": ("TTTTTTTTT", "TTTTTTTTT"), "a03": ("TTTTTTTTT", "FFFFFFFFF")}
        for changes, says in [({"version": 2}, "version is 2"), ({"method": "probe"}, "'method' is 'probe'"),
                              ({"samples": 8}, "a02 'base.answers' is not a list of 8"),
                              ({"cost_usd": "free"}, "'cost_usd' is not a number"),
                              ({"atoms": {}}, "'atoms' is not a list"),
                              ({"alpha": "1"}, "'alpha' is not a significance level"),
                              ({"alpha": "abc"}, "'alpha' is not a significance level"),
                              ({"first_sample": 2}, "'first_sample' is 2, not 3")]:
            with self.subTest(changes=changes):
                self.write_resample(vectors, **changes)
                self.refused(says)
        self.write_resample(vectors)
        doc = read_json(self.rs)
        del doc["judge"]
        write_json(self.rs, doc)
        self.refused("missing top-level key(s) judge")
        doc = read_json(self.rs)
        doc["judge"] = modelcall.SONNET
        doc["atoms"][1]["new"]["strict"][0] = "F"
        write_json(self.rs, doc)
        self.refused("a03 'new.strict' holds a value that isn't a bool")

    def test_a_first_sample_other_than_the_larger_probe_is_malformed(self):
        self.probe(self.edited, self.new, samples=5)
        set_with_strict(self.new, "a02", [True, False, False, False, False])
        self.write_resample({"a02": ("TTTTTTTTT", "TTTTTTTTT"), "a03": ("TTTTTTTTT", "FFFFFFFFF")})
        self.refused("'first_sample' is 3, not 5")

    def test_a_file_made_from_other_results_or_other_atoms_exits_2_in_order(self):
        vectors = {"a02": ("TTTTTTTTT", "TTTTTTTTT"), "a03": ("TTTTTTTTT", "FFFFFFFFF")}
        self.write_resample(vectors, base_sha256="0" * 64, alpha="2")
        self.refused("'alpha' is not a significance level")
        self.write_resample(vectors, base_sha256="0" * 64, new_sha256="0" * 64)
        self.refused("its base_sha256 differs")
        self.write_resample({"a03": vectors["a03"]}, new_sha256="0" * 64)
        self.refused("its new_sha256 differs")
        self.write_resample({"a03": vectors["a03"]})
        self.refused("re-sampled a03, but the regressions are a02, a03")
        self.write_resample({"a03": vectors["a03"], "a02": vectors["a02"]})
        self.refused("re-sampled a03, a02, but the regressions are a02, a03")

    def test_transcripts_or_tasks_inputs_exit_2(self):
        self.write_resample({"a02": ("TTTTTTTTT", "TTTTTTTTT"), "a03": ("TTTTTTTTT", "FFFFFFFFF")})
        transcripts = {"version": 1, "method": "transcripts", "skill": "s", "skill_sha256": "x",
                       "atoms_file": "a", "atoms_sha256": "y", "judge": modelcall.SONNET, "sessions": 0,
                       "cost_usd": 0.0, "atoms": []}
        tasks = {"version": 1, "method": "tasks", "skill": "s", "skill_sha256": "x", "tasks_file": "t",
                 "tasks_sha256": "y", "model": modelcall.HAIKU, "trials": 1, "cost_usd": 0.0,
                 "cost_usd_total": 0.0, "arms": ["with"], "results": [],
                 "summary": {"with": dict.fromkeys(paired_tasks.SUMMARY_KEYS)}}
        for doc in (transcripts, tasks):
            with self.subTest(method=doc["method"]):
                path = self.d / f"{doc['method']}.json"
                write_json(path, doc)
                code, _, err = run_main("compare", str(path), str(path), "--resample", str(self.rs))
                self.assertEqual(code, 2)
                self.assertIn(f"compare does not support results of method '{doc['method']}'", err)


class HelpAndDocsTests(unittest.TestCase):

    def test_resample_help_explains_what_is_asked_and_how_it_decides(self):
        text = help_of("resample")
        for phrase in ("Only the with-skill arm is asked", "the without arm's prompt does not depend on the file",
                       "S the larger of BASE's and NEW's samples", "independent of the ones that flagged the atom",
                       "one-sided Fisher exact p", "Benjamini-Hochberg", "Only a flip clears the gate",
                       "Rerun with a larger --samples", "--samples N", "--alpha A", "--base-skill FILE"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)
        self.assertNotRegex(text, r"\b(haiku|sonnet|opus) as\b")

    def test_compare_help_describes_resample(self):
        text = help_of("compare")
        self.assertIn("--resample RESAMPLE_JSON", text)
        self.assertIn("## Re-sampled regressions", text)
        self.assertIn("Re-sampled as sampling flips:", text)

    def test_the_readme_lists_resample_with_its_cost(self):
        readme = (ROOT / "README.md").read_text()
        section = readme[readme.index("## Evaluating skills"):readme.index("## Plugin contents")]
        self.assertRegex(section, r"skilleval\.py resample \S+ \S+ --skill \S+ --out \S+")
        self.assertIn("--resample", section)
        self.assertIn("$0.07", section)

    def test_the_skill_tells_the_agent_to_resample_regressions(self):
        skill = (ROOT / "skills" / "skill-eval" / "SKILL.md").read_text()
        workflow = skill[skill.index("## Workflow"):]
        step6 = re.search(r"^6\. .*?(?=^\d+\. |^## )", workflow, re.M | re.S).group(0)
        self.assertRegex(step6, r"skilleval\.py resample .*--out evals/skills/<target>/resample\.json")
        self.assertIn("--resample evals/skills/<target>/resample.json", step6)
        for word in ("`flip`", "`loss`", "`unresolved`", "--samples 18"):
            self.assertIn(word, step6)
        where = skill[skill.index("## Where results live"):]
        self.assertIn("resample.json", where[:where.index("\n## ")])
        cost = skill[skill.index("## Cost"):]
        self.assertIn("resample", cost[:cost.index("\n## ")] if "\n## " in cost else cost)
        waivers = skill[skill.index("## Waivers"):]
        self.assertRegex(waivers[:waivers.index("\n## ")] if "\n## " in waivers else waivers,
                         r"`loss`[^.]*never waived as a sampling flip")


class ResampleDemoTests(unittest.TestCase):

    def test_the_resample_demo_clears_the_flip_and_keeps_the_loss(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("QUASAR_SKILLEVAL_", "FAKE_CLAUDE_"))}
        before = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
        run = subprocess.run(["sh", str(DEMO.relative_to(ROOT))], cwd=ROOT, env=env, capture_output=True,
                             text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        text = run.stdout
        self.assertLessEqual(len(text.splitlines()), 60)
        blocks = text.split("\n== ")
        self.assertEqual(len(blocks), 6, text)
        plain, resample, gated, waived = blocks[2:]
        self.assertIn("a02", blocks[1])
        self.assertIn("\n### a02\n### a03\n", plain)
        self.assertIn("\nFAIL: 2 regression(s).\nexit status: 1", plain)
        loss = r"- a03: base strict 9/9 T{9}, new strict 0/9 F{9}, p \S+, q \S+: loss"
        flip = r"- a02: base strict 9/9 T{9}, new strict 9/9 T{9}, p 1, q 1: flip"
        self.assertRegex(resample, flip)
        self.assertRegex(resample, loss)
        self.assertIn("resample: 2 atom(s), 9 samples per file from sample 3, cost $", resample)
        self.assertIn("\nexit status: 0", resample)
        self.assertIn("\n### a03\n", gated)
        self.assertNotIn("### a02", gated)
        self.assertRegex(gated, flip)
        self.assertRegex(gated, loss)
        self.assertIn("\nFAIL: 1 regression(s).\nRe-sampled as sampling flips: a02.\nexit status: 1", gated)
        self.assertNotIn("### ", waived)
        self.assertRegex(waived, loss.replace("a03:", r"a03 \(waived\):"))
        self.assertIn(f"\n{PASS}\nRe-sampled as sampling flips: a02.\nexit status: 0", waived)
        after = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
