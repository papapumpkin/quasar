"""Tests for `quasar.py experiment` (scripts/quasar_core/experiment.py). Run: python3 -m unittest discover tests"""

import json
import os
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from test_quasar import NEBULA_MD, Fixture, phase, sh  # noqa: E402

from quasar_core import audit  # noqa: E402
from quasar_core import core  # noqa: E402
from quasar_core import experiment  # noqa: E402
from quasar_core import judge  # noqa: E402
from quasar_core import judge_replay  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import scheduler  # noqa: E402
from quasar_core import spectext  # noqa: E402
from quasar_core.skilleval import modelcall  # noqa: E402

NEBULAS = ("alpha", "beta", "gamma", "delta")


def proof_text(sha: str, output: str = "ok") -> str:
    return (f"# Proof: demo\n\nCommit: `{sha}`\n\n## `python3 -m unittest`\n\nexit 0\n\n"
            f"````text\n{output}\n````\n")


def result(p=None, answers=None, error=None, latency=10):
    output = None if p is None else {"p_accept": p, "answers": answers or {}}
    return {"case": "x", "arm": "x", "output": output, "latency_ms": latency, "input_tokens": None,
            "cost_usd": None, "error": error}


class ExperimentFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.base = self.git("rev-parse", "HEAD")
        self.files = Path(self.tmp.name) / "files"
        self.files.mkdir()
        self.written = 0
        experiment._FAKE_CALLS.clear()

    def git(self, *args):
        return sh("git", *args, cwd=self.repo)

    def ok(self, *argv):
        code, out = self.run_cli(*argv)
        self.assertEqual(code, 0, out)
        return out

    def refused(self, *argv):
        code, out = self.run_cli(*argv)
        self.assertEqual(code, 1, out)
        return out

    def file(self, data) -> str:
        self.written += 1
        path = self.files / f"{self.written}.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        return str(path)

    @property
    def root(self) -> Path:
        return nebula_store.quasar_home() / nebula_store.repo_key(self.repo) / "experiments"

    def commit(self, base, files, message):
        self.git("checkout", "-q", "--detach", base)
        for path, content in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        sha = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        return sha

    def nebula(self, name, phases):
        """A past nebula's folder. Each phase: (pid, sha, merge_index or None, rounds as
        [(verdict, sha)], proof sha or None, lands)."""
        d = nebula_store.quasar_home() / nebula_store.repo_key(self.repo) / name
        (d / "phases").mkdir(parents=True)
        (d / "nebula.md").write_text(NEBULA_MD)
        state = {"nebula": name, "base_sha": self.base, "phases": {}}
        for i, (pid, sha, index, rounds, proof, lands) in enumerate(phases, 1):
            (d / "phases" / f"{i:02d}-{pid}.md").write_text(
                phase(pid, done=f"- {name} {pid} works\n- its tests pass",
                      lands=None if lands else "false"))
            state["phases"][pid] = {"status": "passed", "commit": sha, "approved_sha": sha,
                                    "checked_sha": sha, **({"merge_index": index} if index else {})}
            for n, (verdict, at) in enumerate(rounds, 1):
                (d / "reviews" / pid).mkdir(parents=True, exist_ok=True)
                (d / "reviews" / pid / f"{n:03d}.md").write_text(f"Verdict: {verdict} at {at}\n\nreport\n")
            if proof:
                (d / "proofs").mkdir(exist_ok=True)
                (d / "proofs" / f"{pid}.md").write_text(proof_text(proof, f"ok in {self.repo}"))
        (d / "state.json").write_text(json.dumps(state))
        return d

    def past_nebulas(self):
        """Four nebulas of two landed passing phases each (the first adds a test);
        alpha also has a rejected phase and one phase per skip reason."""
        for name in NEBULAS:
            one = self.commit(self.base, {f"src/{name}_one.py": f"# from {Path.home()}\n",
                                          f"tests/test_{name}_one.py": "assert True\n"}, f"{name} one")
            old = self.commit(one, {f"src/{name}_two.py": "draft\n"}, f"{name} two draft")
            two = self.commit(one, {f"src/{name}_two.py": "print(2)\n"}, f"{name} two")
            phases = [("one", one, 1, [("pass", one)], one, True),
                      ("two", two, 2, [("fail", old), ("pass", two)], two, True)]
            if name == "alpha":
                three = self.commit(two, {"src/alpha_three.py": "3\n"}, "alpha three")
                rejected = self.commit(three, {"src/alpha_four.py": "4\n"}, "alpha rejected")
                lost = "d" * 40
                phases += [
                    ("mismatch", three, 3, [("pass", two)], three, True),
                    ("rejected", rejected, 4, [("pass", rejected), ("fail", rejected)], rejected, True),
                    ("lost", lost, 5, [("pass", lost)], lost, True),
                    ("unreviewed", two, None, [], two, True),
                    ("throwaway", two, None, [("pass", two)], two, False),
                    ("unproved", two, None, [("pass", two)], None, True)]
            self.nebula(name, phases)

    def cases(self) -> dict:
        return {c["id"]: c for c in experiment.load_cases(self.root)}

    def review_case(self, cid, group, label, **extra):
        data = {"nebula": group, "phase": "one", "sha": "a" * 40,
                "phase_file": {"lands": True, "body": "## Goal\nx\n\n## Done when\n- it works\n"},
                "spec": {"goal": "x\n", "done when": "- it works\n"}, "facts": {},
                "proof": proof_text("a" * 40), "diff": "", "notes": None}
        data["facts"] = experiment.review_facts(data)
        return {"id": cid, "kind": "review", "group": group, "source": "written", "label": label,
                "defect": None if label == "pass" else "planted", "data": data, **extra}

    def add_review_cases(self, n_per_group=3):
        """Written review cases in four groups: in each, passing ones and one failing."""
        for g in ("ga", "gb", "gc", "gd"):
            for i in range(n_per_group):
                label = "fail" if i == 0 else "pass"
                self.ok("experiment", "add-case", self.file(self.review_case(f"{g}-{i}", g, label)))

    def experiment(self, name="exp", arms=None, **extra):
        arms = arms or [
            {"name": "base", "kind": "fake", "options": {"pass_p": 0.5, "fail_p": 0.5}},
            {"name": "sharp", "kind": "fake", "options": {"pass_p": 0.9, "fail_p": 0.2}}]
        return {"name": name, "hypothesis": "Sharper arms cover more.", "case_kind": "review",
                "scorer": "gate", "baseline": arms[0]["name"], "arms": arms, "budget_usd": 1.0,
                **extra}

    def results(self, name="exp"):
        return experiment.read_results(self.root / "runs" / name / "results.jsonl")


class ExperimentRunnerCaseTests(ExperimentFixture):
    """The review case kind's building, with only its builder registered."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(experiment.CASE_BUILDERS,
                                  {"review": experiment.CASE_BUILDERS["review"]}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_experiment_runner_builds_review_cases_from_past_nebulas(self):
        self.past_nebulas()
        out = json.loads(self.ok("experiment", "cases"))
        self.assertEqual(out["skipped"], {"no_reviews": 1, "not_landed": 1, "proof_mismatch": 1,
                                          "missing_commit": 1})
        halves = experiment.split(NEBULAS)
        self.assertEqual(out["split"], halves)
        self.assertEqual(out["by_source"], {"real": 9, "scripted": 60})
        self.assertEqual(out["by_label"], {"fail": 61, "pass": 8})
        self.assertEqual(out["by_kind"], {"review": 69})
        cases = self.cases()
        for c in cases.values():
            self.assertIsNone(experiment.case_problem(c), c["id"])

        two = self.git("rev-parse", "HEAD")  # main, unchanged: phases are detached commits
        self.assertEqual(two, self.base)
        real = {c["id"].rsplit("--", 1)[0]: c for c in cases.values() if c["source"] == "real"}
        self.assertEqual(sorted(real), sorted(
            [f"{n}--{p}" for n in NEBULAS for p in ("one", "two")] + ["alpha--rejected"]))
        self.assertEqual(real["alpha--rejected"]["label"], "fail")
        self.assertEqual(real["alpha--two"]["label"], "pass")
        alpha_two = real["alpha--two"]["data"]
        self.assertIn("src/alpha_two.py", alpha_two["diff"])
        self.assertNotIn("alpha_one", alpha_two["diff"])
        self.assertEqual(alpha_two["facts"]["added"], ["src/alpha_two.py"])
        self.assertEqual(alpha_two["phase_file"]["lands"], True)
        self.assertEqual(alpha_two["spec"], spectext.sections(alpha_two["phase_file"]["body"]))
        self.assertIsNone(alpha_two["notes"])
        alpha_one = real["alpha--one"]
        self.assertEqual(alpha_one["id"], f"alpha--one--{alpha_one['data']['sha'][:8]}")
        self.assertEqual(alpha_one["data"]["facts"]["added"],
                         ["src/alpha_one.py", "tests/test_alpha_one.py"])
        self.assertTrue(alpha_one["data"]["facts"]["tests_changed"])
        for c in real.values():
            self.assertEqual(c["data"]["facts"], experiment.review_facts(c["data"]), c["id"])

        scripted = [c for c in cases.values() if c["source"] == "scripted"]
        by_defect = {}
        for c in scripted:
            by_defect.setdefault(c["defect"], []).append(c)
            self.assertEqual(c["label"], "fail")
            self.assertEqual(c["data"]["facts"], experiment.review_facts(c["data"]), c["id"])
            source = cases[c["id"].rsplit("--", 1)[0]]
            self.assertEqual((source["source"], source["label"]), ("real", "pass"))
            self.assertEqual(c["id"], f"{source['id']}--{c['defect'].replace('_', '-')}")
        self.assertEqual({k: len(v) for k, v in by_defect.items()},
                         {"no_tests": 4, "failing_proof": 8, "wrong_spec": 8, "scratch_file": 8,
                          "hardcoded_output": 8, "private_reach": 8, "estimated_proof": 8,
                          "unfinished_stub": 8})
        for c in by_defect["no_tests"]:
            self.assertNotIn("tests/", c["data"]["diff"])
            self.assertFalse(c["data"]["facts"]["tests_changed"])
            self.assertEqual(c["data"]["facts"]["deleted"], [])
        for c in by_defect["failing_proof"]:
            parsed = judge.parse_proof(c["data"]["proof"])[1][-1]
            self.assertEqual(parsed.exit, "1")
            self.assertEqual(parsed.lines[0], "Traceback (most recent call last):")
        half_of = {g: h for h, gs in halves.items() for g in gs}
        for c in by_defect["wrong_spec"]:
            donor = next(d for d in real.values()
                         if d["data"]["phase_file"]["body"] == c["data"]["phase_file"]["body"])
            self.assertNotEqual(donor["group"], c["group"])
            self.assertEqual(half_of[donor["group"]], half_of[c["group"]])
            self.assertEqual(c["data"]["nebula"], c["group"])
            self.assertEqual(c["data"]["spec"], donor["data"]["spec"])
            self.assertEqual(c["data"]["diff"], cases[c["id"].rsplit("--", 1)[0]]["data"]["diff"])
        for c in by_defect["scratch_file"]:
            self.assertIn("debug_scratch.py", c["data"]["facts"]["added"])

        self.assertEqual(out.pop("kept_referenced"), 0)
        again = json.loads(self.ok("experiment", "cases", "--summary"))
        self.assertEqual(again, out)

    def test_experiment_runner_cases_cap_rebuild_exclude_and_written(self):
        self.past_nebulas()
        self.ok("experiment", "add-case", self.file(self.review_case("mine-1", "alpha", "fail")))
        with mock.patch.object(experiment, "CASE_CAP", 15):
            out = json.loads(self.ok("experiment", "cases"))
        self.assertEqual(out["by_source"], {"real": 9, "scripted": 6, "written": 1})
        self.assertEqual(out["written_by_group"], {"alpha": 1})
        defects = sorted(c["defect"] for c in self.cases().values() if c["source"] == "scripted")
        self.assertEqual(defects, ["failing_proof", "hardcoded_output", "no_tests", "private_reach",
                                   "scratch_file", "wrong_spec"])
        out = json.loads(self.ok("experiment", "cases", "--rebuild", "--exclude", "beta"))
        self.assertEqual(out["by_source"], {"real": 7, "scripted": 43, "written": 1})
        self.assertNotIn("beta", {c["group"] for c in self.cases().values()})
        self.assertIn("mine-1", self.cases())

    def test_experiment_runner_add_case_refuses_malformed_cases(self):
        good = self.review_case("ok-1", "ga", "pass")
        self.ok("experiment", "add-case", self.file(good))
        bad = [
            "{not json",
            {**good, "id": "Bad_id"},
            {**good, "id": "ok-2", "source": "real"},
            {**good, "id": "ok-3", "kind": "nope"},
            {**good, "id": "ok-4", "extra": 1},
            {k: v for k, v in good.items() if k != "group"},
            {**good, "id": "ok-5", "data": {**good["data"], "notes": "a claim"}},
            {**good, "id": "ok-6", "data": {k: v for k, v in good["data"].items() if k != "diff"}},
            {**good, "id": "ok-7", "data": {**good["data"], "phase_file": {"lands": "yes", "body": ""}}},
        ]
        for case in bad:
            self.assertIn("error", self.refused("experiment", "add-case", self.file(case)))
        self.assertIn("already exists", self.refused("experiment", "add-case", self.file(good)))
        self.assertEqual(list(self.cases()), ["ok-1"])

    def test_experiment_runner_stores_no_local_paths(self):
        self.past_nebulas()
        self.ok("experiment", "cases")
        self.add_review_cases(1)
        planted = self.review_case("paths-1", "ga", "pass")
        planted["data"]["proof"] = f"ran in {self.repo}/tests and {Path.home()}/x and {self.root}"
        self.ok("experiment", "add-case", self.file(planted))
        exp = self.experiment(hypothesis=f"Paths like {self.repo} and {Path.home()} are scrubbed.")
        self.ok("experiment", "run", self.file(exp))
        stored = [p.read_text() for p in self.root.rglob("*") if p.is_file()]
        self.assertTrue(any("<repo>" in t for t in stored))
        self.assertTrue(any("<experiments>" in t for t in stored))
        report = (self.root / "runs" / "exp" / "report.md").read_text()
        self.assertIn("Paths like <repo> and ~ are scrubbed.", report)
        for text in stored:
            self.assertNotIn(str(self.repo), text)
            self.assertNotIn(os.path.realpath(self.repo), text)
            self.assertNotIn(str(Path.home()), text)


class ExperimentRunnerRunTests(ExperimentFixture):
    def test_experiment_runner_run_writes_results_and_resumes(self):
        self.add_review_cases()
        arms = [{"name": "base", "kind": "fake",
                 "options": {"pass_p": 0.5, "fail_p": 0.5, "error_every": 5, "latency_ms": 7}},
                {"name": "sharp", "kind": "fake", "options": {"pass_p": 0.9, "fail_p": 0.2,
                                                              "cost_usd": 0.01}}]
        path = self.file(self.experiment(arms=arms))
        self.assertEqual(self.ok("experiment", "run", path, "--limit", "4").strip(), "exp")
        lines = self.results()
        self.assertEqual(len(lines), 8)
        self.assertEqual([r["case"] for r in lines[::2]], ["ga-0", "ga-1", "ga-2", "gb-0"])
        self.assertEqual(set(lines[0]), {"case", "arm", "output", "latency_ms", "input_tokens",
                                         "cost_usd", "error"})
        self.assertEqual(lines[0]["output"], {"p_accept": 0.5, "answers": {}})
        self.assertEqual(lines[0]["latency_ms"], 7)
        self.ok("experiment", "run", path)
        lines = self.results()
        self.assertEqual(len(lines), 24)
        errors = [r for r in lines if r["error"]]
        self.assertEqual([(r["case"], r["arm"]) for r in errors], [("gb-1", "base"), ("gd-0", "base")])
        self.ok("experiment", "run", path)   # only the two errors are run again
        lines = self.results()
        self.assertEqual([(r["case"], r["arm"], r["error"]) for r in lines[24:]],
                         [("gb-1", "base", None), ("gd-0", "base", None)])
        report = self.ok("experiment", "report", "exp")
        self.assertIn("| base | baseline | 12 | 0 | 7 | n/a | $0.00 |", report)
        self.assertIn("| sharp | candidate | 12 | 0 | 0 | n/a | $0.12 |", report)
        self.assertEqual(report, (self.root / "runs" / "exp" / "report.md").read_text())
        self.assertFalse((self.root / "runs" / "exp" / "report.json").exists())

    def test_experiment_runner_refuses_malformed_experiments(self):
        self.add_review_cases(1)
        good = self.experiment()
        bad = [
            "[]",
            {k: v for k, v in good.items() if k != "hypothesis"},
            {**good, "extra": 1},
            {**good, "name": "Bad name"},
            {**good, "case_kind": "nope"},
            {**good, "scorer": "nope"},
            {**good, "baseline": "missing"},
            {**good, "budget_usd": -1},
            {**good, "budget_usd": True},
            {**good, "arms": []},
            {**good, "arms": [{"name": "base", "kind": "nope", "options": {}}]},
            {**good, "arms": good["arms"] + [good["arms"][0]]},
            {**good, "candidates": ["missing"]},
            {**good, "candidates": ["base"]},
        ]
        for exp in bad:
            self.assertIn("error", self.refused("experiment", "run", self.file(exp)))
        self.assertFalse((self.root / "runs").exists())
        self.ok("experiment", "run", self.file(good))
        changed = {**good, "hypothesis": "Something else."}
        self.assertIn("rename", self.refused("experiment", "run", self.file(changed)))
        self.assertIn("--limit", self.refused("experiment", "run", self.file(good), "--limit", "0"))
        self.assertIn("no experiment run", self.refused("experiment", "report", "nope"))

    def test_experiment_runner_budget_stops_an_arm(self):
        self.add_review_cases()
        arms = [{"name": "base", "kind": "fake", "options": {"pass_p": 0.5, "fail_p": 0.5}},
                {"name": "pricey", "kind": "fake",
                 "options": {"pass_p": 0.9, "fail_p": 0.2, "cost_usd": 0.4}}]
        self.ok("experiment", "run", self.file(self.experiment(arms=arms)))
        pricey = [r for r in self.results() if r["arm"] == "pricey"]
        self.assertEqual([r["error"] for r in pricey[:3]], [None] * 3)
        self.assertEqual({r["error"] for r in pricey[3:]}, {experiment.BUDGET_ERROR})
        report = self.ok("experiment", "report", "--latest")
        self.assertIn("| pricey | candidate | 3 | 9 |", report)
        self.assertIn("- pricey stopped at its budget: $1.20 spent of $1.00.", report)
        self.assertIn("| pricey | n/a | 0/2 (0%) | 0 | 9 |", report)
        self.assertNotIn("Hypothesis supported", report)

    def test_experiment_runner_report_latest_and_accuracy(self):
        self.add_review_cases()
        arms = [{"name": "broken", "kind": "fake", "options": {"error_every": 1}},
                {"name": "oracle", "kind": "fake", "options": {"label_from_case": True}}]
        self.ok("experiment", "run", self.file(self.experiment("first")))
        self.ok("experiment", "run", self.file(self.experiment("second", arms=arms, scorer="accuracy")))
        report = self.ok("experiment", "report", "--latest")
        self.assertIn("# Experiment second", report)
        self.assertIn("- Winner: oracle", report)
        self.assertIn("- Hypothesis supported", report)
        self.assertIn("| oracle | 6/6 (100%) | 12/12 (100%) | 0 | yes |", report)
        self.assertIn("| broken | n/a | 0/12 (0%) | 12 | no: no scored test case |", report)


class ExperimentRunnerRuleTests(unittest.TestCase):
    """The comparison rule of nebula.md's Decisions, on the gate scorer directly."""

    def setUp(self):
        names = [f"g{i}" for i in range(10)]
        halves = experiment.split(names)
        self.fit, self.test = halves["fit"][0], halves["test"][0]
        self.cases = ([self.case(f"ff{i}", self.fit, "fail") for i in range(3)]
                      + [self.case("fp0", self.fit, "pass")]
                      + [self.case(f"tp{i}", self.test, "pass") for i in range(6)]
                      + [self.case("tf0", self.test, "fail")])

    @staticmethod
    def case(cid, group, label):
        return {"id": cid, "group": group, "label": label}

    def arm(self, fit_fail=(0.2, 0.4, 0.6), test_pass=(0.9, 0.7, 0.65, 0.5, 0.5, 0.5),
            test_fail=0.1, latency=10, overrides=None):
        ps = dict(zip(["ff0", "ff1", "ff2"], fit_fail)) | {"fp0": 0.8} \
            | dict(zip([f"tp{i}" for i in range(6)], test_pass)) | {"tf0": test_fail}
        out = {cid: result(p, latency=latency) for cid, p in ps.items()}
        return out | (overrides or {})

    def score(self, arms, baseline="base", **extra):
        exp = {"baseline": baseline, "arms": [{"name": n} for n in arms], **extra}
        return experiment.gate_scorer(self.cases, arms, exp)

    def test_experiment_runner_rule_worked_example_and_veto(self):
        example = self.arm(test_pass=(0.9, 0.7, 0.65, 0.5), test_fail=0.62)
        cases = [c for c in self.cases if c["id"] not in ("tp4", "tp5")]
        example["tp1"] = result(0.7, answers={"no_scratch": 0.04})
        m = experiment.gate_metrics(cases, example, {"fit": [self.fit], "test": [self.test]})
        self.assertEqual((m["threshold"], m["covered"], m["passing_test"], m["coverage"]),
                         (0.6, 2, 4, 0.5))
        self.assertEqual((m["misses"], m["qualifies"], m["why"]), (1, False, "1 miss"))
        boundary = dict(example, tf0=result(0.6), tp2=result(0.6))
        m = experiment.gate_metrics(cases, boundary, {"fit": [self.fit], "test": [self.test]})
        self.assertEqual((m["covered"], m["misses"], m["qualifies"]), (1, 0, True))

    def test_experiment_runner_rule_errors_and_thresholds(self):
        one_error = self.arm(overrides={"tp5": result(error="timeout")})
        two_errors = self.arm(overrides={"tp5": result(error="timeout"), "tp4": None})
        no_p = self.arm(overrides={"tp5": result(), "tp4": result(1.5)})
        no_fail_fit = self.arm(overrides={f"ff{i}": result(error="x") for i in range(3)})
        out = self.score({"base": self.arm(), "one": one_error, "two": two_errors, "nop": no_p,
                          "nofit": no_fail_fit})
        arms = out["arms"]
        self.assertEqual((arms["one"]["errors"], arms["one"]["qualifies"]), (1, True))
        self.assertEqual((arms["two"]["errors"], arms["two"]["why"]), (2, "errors over 10%"))
        self.assertEqual((arms["nop"]["errors"], arms["nop"]["why"]), (2, "errors over 10%"))
        self.assertEqual((arms["nofit"]["threshold"], arms["nofit"]["why"]),
                         (None, "no failing fit case"))
        self.assertEqual(arms["base"]["threshold"], 0.6)
        self.assertEqual(out["winner"], "base")

    def test_experiment_runner_rule_margin_candidates_latency_and_no_winner(self):
        base = self.arm()                                            # covers 3 of 6
        plus1 = self.arm(test_pass=(0.9, 0.9, 0.9, 0.9, 0.5, 0.5))   # covers 4
        plus2 = self.arm(test_pass=(0.9, 0.9, 0.9, 0.9, 0.9, 0.5))   # covers 5
        fast = self.arm(test_pass=(0.9,) * 6, latency=5)
        slow = self.arm(test_pass=(0.9,) * 6, latency=50)
        missing = self.arm(test_fail=0.95)
        self.assertEqual(self.score({"base": base, "plus1": plus1})["winner"], "base")
        self.assertEqual(self.score({"base": base, "plus2": plus2})["winner"], "plus2")
        out = self.score({"base": base, "slow": slow, "fast": fast})
        self.assertEqual(out["winner"], "fast")
        out = self.score({"base": base, "plus2": plus2, "fast": fast}, candidates=["plus2"])
        self.assertEqual(out["winner"], "plus2")
        one = self.arm(test_pass=(0.9, 0.5, 0.5, 0.5, 0.5, 0.5))      # covers 1
        self.assertEqual(self.score({"base": missing, "one": one})["winner"], None)
        self.assertEqual(self.score({"base": missing, "plus2": plus2})["winner"], "plus2")
        out = self.score({"base": missing, "other": missing})
        self.assertIsNone(out["winner"])
        self.assertIn("No competing arm qualifies.", out["lines"])
        exp = {"name": "rule", "hypothesis": "h", "case_kind": "review", "scorer": "gate",
               "baseline": "base", "arms": [{"name": "base"}, {"name": "other"}]}
        cases = [dict(c, kind="review") for c in self.cases]
        lines = [dict(r, case=cid, arm=a) for a, rs in (("base", missing), ("other", missing))
                 for cid, r in rs.items()]
        report = "\n".join(experiment.report_lines(exp, cases, lines))
        self.assertIn("- No winner", report)
        self.assertIn("- Hypothesis not supported", report)


class ExperimentRunnerRegistryTests(ExperimentFixture):
    """A made-up case kind, arm kind and scorer, none about reviews."""

    def setUp(self):
        super().setUp()

        def check(data):
            if set(data) != {"question"} or not isinstance(data["question"], str):
                raise ValueError('a riddle is {"question": str}')

        def guesser(options, case):
            if "answer" in options:
                answer = options["answer"]
            else:
                answer = "yes" if case["data"]["question"].endswith("?") else "no"
            return {"output": {"answer": answer}, "latency_ms": options.get("latency_ms", 1),
                    "input_tokens": len(case["data"]["question"]), "cost_usd": 0.001, "error": None}

        def agreement(cases, results, exp):
            arms = {}
            for name, rs in results.items():
                right = sum(rs[c["id"]] is not None and rs[c["id"]]["output"]["answer"] == c["label"]
                            for c in cases)
                arms[name] = {"qualifies": True, "score": right / len(cases), "count": right,
                              "latency": experiment.median_latency(rs.values())}
            winner, why = experiment.pick_winner(arms, exp, "agreement")
            return {"arms": arms, "winner": winner,
                    "lines": [f"- {n}: {a['count']} of {len(cases)} agree" for n, a in arms.items()] + why}

        experiment.register_case_kind("riddle", check)
        experiment.register_arm("guess", guesser)
        experiment.register_scorer("agreement", agreement)
        self.addCleanup(experiment.CASE_KINDS.pop, "riddle")
        self.addCleanup(experiment.ARMS.pop, "guess")
        self.addCleanup(experiment.SCORERS.pop, "agreement")

    def test_experiment_runner_made_up_kinds_run_end_to_end(self):
        questions = [("is it red?", "yes"), ("it is blue", "no"), ("is it big?", "yes"),
                     ("it is small", "no"), ("is it far?", "yes"), ("it is near", "no")]
        for i, (q, label) in enumerate(questions):
            case = {"id": f"riddle-{i}", "kind": "riddle", "group": f"set{i % 3}", "source": "written",
                    "label": label, "defect": None, "data": {"question": q}}
            self.ok("experiment", "add-case", self.file(case))
        bad = {"id": "riddle-x", "kind": "riddle", "group": "set0", "source": "written",
               "label": "yes", "defect": None, "data": {"question": 3}}
        self.assertIn("a riddle is", self.refused("experiment", "add-case", self.file(bad)))
        exp = {"name": "riddles", "hypothesis": "Reading the question beats always saying yes.",
               "case_kind": "riddle", "scorer": "agreement", "baseline": "always-yes",
               "arms": [{"name": "always-yes", "kind": "guess", "options": {"answer": "yes"}},
                        {"name": "reader", "kind": "guess", "options": {}}],
               "budget_usd": 1}
        self.ok("experiment", "run", self.file(exp))
        report = self.ok("experiment", "report", "riddles")
        self.assertIn("- Case kind: riddle", report)
        self.assertIn("- reader: 6 of 6 agree", report)
        self.assertIn("- Winner: reader", report)
        self.assertIn("- Hypothesis supported", report)
        self.assertIn("| reader | candidate | 6 | 0 | 1 | 10 | $0.01 |", report)


class ExperimentRunnerNebulaTests(ExperimentFixture):
    def listings(self):
        return [self.run_cli(*argv) for argv in (
            ("list",), ("findings",), ("findings", "--json"), ("judge-report", "demo"),
            ("judge-report", "demo", "--all"), ("signals", "--json"), ("signals",), ("lessons",),
            ("lessons", "--check"))]

    def test_experiment_runner_nebula_commands_skip_the_experiments_folder(self):
        self.write_nebula([phase("one")])
        before = self.listings()
        self.add_review_cases(1)
        self.ok("experiment", "run", self.file(self.experiment()))
        self.assertTrue((self.root / "runs" / "exp" / "report.md").is_file())
        self.assertEqual(before, self.listings())
        self.assertNotIn("experiments", self.ok("list"))
        self.assertIn("no nebula named experiments", self.refused("findings", "experiments"))

    def test_experiment_runner_experiments_is_a_reserved_nebula_name(self):
        for argv in (("validate", "experiments"), ("start", "experiments", "one"),
                     ("dir", "experiments"), ("status", "experiments")):
            self.assertIn("reserved", self.refused(*argv))
        self.assertFalse(self.root.exists())


class ExperimentRunnerDemoTests(ExperimentFixture):
    def test_experiment_runner_demo_report(self):
        self.past_nebulas()
        out = json.loads(self.ok("experiment", "cases"))
        print("--- quasar experiment cases ---")
        print(json.dumps({k: out[k] for k in ("cases", "by_source", "by_label", "split", "skipped")}))
        exp = self.experiment("demo", hypothesis="A sharper judge covers more passing test cases "
                                                 "without letting a failing one through.")
        print("--- quasar experiment run (two fake arms) ---")
        print(self.ok("experiment", "run", self.file(exp)).strip())
        report = self.ok("experiment", "report", "demo")
        self.assertLess(len(report.splitlines()), 100)
        self.assertIn("- Winner: sharp", report)
        self.assertIn("- Hypothesis supported", report)
        print("--- quasar experiment report demo ---")
        print(report)


class ClaudeArmTests(ExperimentFixture):
    """The `claude` arm on a made-up `quiz` case kind, with Claude faked and a temp cache."""

    def setUp(self):
        super().setUp()
        self.cache = Path(self.tmp.name) / "cache"
        patcher = mock.patch.dict(os.environ, {"QUASAR_SKILLEVAL_CACHE": str(self.cache)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = []
        self.replies = []   # each: a label, a dict as structured output, or a ModelError
        patcher = mock.patch.object(modelcall, "run_claude", self.fake_claude)
        patcher.start()
        self.addCleanup(patcher.stop)

        def check(data):
            if set(data) != {"prompt"} or not isinstance(data["prompt"], str):
                raise ValueError('a quiz is {"prompt": str}')

        experiment.register_case_kind("quiz", check)
        self.addCleanup(experiment.CASE_KINDS.pop, "quiz")

    def fake_claude(self, model, system, prompt, schema):
        self.calls.append({"model": model, "system": system, "prompt": prompt, "schema": schema})
        reply = self.replies.pop(0) if self.replies else prompt.split()[-1].rstrip("?")
        if isinstance(reply, modelcall.ModelError):
            raise reply
        data = reply if isinstance(reply, dict) else {"label": reply}
        return {"text": "", "data": data, "cost_usd": 0.25}

    def quiz(self, cid="quiz-1", prompt="Say yes", label="yes", group="g1", data=None):
        return {"id": cid, "kind": "quiz", "group": group, "source": "written", "label": label,
                "defect": None, "data": {"prompt": prompt} if data is None else data}

    def ask(self, options=None, case=None):
        result = experiment.ARMS["claude"](options or {}, case or self.quiz())
        self.assertEqual(set(result), set(experiment.RESULT_KEYS))
        self.assertIsNone(result["input_tokens"])
        self.assertIsInstance(result["latency_ms"], int)
        return result

    def cache_files(self):
        return sorted(self.cache.rglob("*.json")) if self.cache.exists() else []

    def test_claude_arm_success(self):
        (self.repo / "prompts").mkdir()
        (self.repo / "prompts" / "system.md").write_text("You answer quizzes.\n")
        result = self.ask({"model": "haiku", "system_file": "prompts/system.md"})
        self.assertEqual((result["output"], result["cost_usd"], result["error"]),
                         ({"label": "yes"}, 0.25, None))
        self.assertEqual(self.calls, [{"model": "haiku", "system": "You answer quizzes.\n",
                                       "prompt": "Say yes", "schema": experiment.LABEL_SCHEMA}])
        self.assertEqual(experiment.LABEL_SCHEMA["properties"], {"label": {"type": "string"}})
        self.assertEqual(len(self.cache_files()), 1)
        again = self.ask({"model": "haiku", "system_file": "prompts/system.md"})
        self.assertEqual((again["output"], again["cost_usd"]), ({"label": "yes"}, 0.0))
        self.assertEqual(len(self.calls), 1)   # answered from the cache
        self.ask()
        self.assertEqual((self.calls[-1]["model"], self.calls[-1]["system"]), ("opus", ""))

    def test_claude_arm_model_error(self):
        self.replies = [modelcall.ModelError("claude exited 1: overloaded")]
        result = self.ask()
        self.assertIsNone(result["output"])
        self.assertEqual(result["cost_usd"], 0.0)
        self.assertIn("overloaded", result["error"])
        self.assertEqual(self.cache_files(), [])
        self.cache.write_text("a file where the cache folder goes")
        unwritable = self.ask()
        self.assertEqual(unwritable["cost_usd"], 0.0)
        self.assertIn("sample 1 of 1", unwritable["error"])

    def test_cleanups_claude_arm_rejects_absolute_system_file(self):
        outside = Path(self.tmp.name) / "outside.md"
        outside.write_text("Not in the repository.\n")
        result = self.ask({"system_file": str(outside)})
        self.assertIsNone(result["output"])
        self.assertIn("system_file must be a path relative to the repository", result["error"])
        self.assertEqual(self.calls, [])

    def test_cleanups_claude_arm_counts_cost_of_reply_failing_validation(self):
        self.replies = ["yes", {"answer": "yes"}]
        result = self.ask({"samples": 3})
        self.assertIsNone(result["output"])
        self.assertIn("no string label", result["error"])
        self.assertEqual(result["cost_usd"], 0.5)
        self.assertEqual(len(self.calls), 2)

    def test_claude_arm_missing_prompt(self):
        for data in ({}, {"prompt": 3}):
            result = self.ask(case=self.quiz(data=data))
            self.assertIsNone(result["output"])
            self.assertIn("no string prompt", result["error"])
        self.assertEqual(self.calls, [])

    def test_claude_arm_missing_system_file(self):
        result = self.ask({"system_file": "prompts/absent.md"})
        self.assertIsNone(result["output"])
        self.assertIn("can't read system_file prompts/absent.md", result["error"])
        self.assertEqual(self.calls, [])

    def test_claude_arm_reply_without_string_label(self):
        for reply in ({"answer": "yes"}, {"label": 1}):
            self.replies = [reply]
            result = self.ask()
            self.assertIsNone(result["output"])
            self.assertIn("no string label", result["error"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.cache_files(), [])   # a bad reply is never cached

    def test_claude_arm_error_on_second_sample_keeps_first_cost(self):
        self.replies = ["yes", modelcall.ModelError("claude timed out")]
        result = self.ask({"samples": 3})
        self.assertIsNone(result["output"])
        self.assertEqual(result["cost_usd"], 0.25)
        self.assertIn("sample 2 of 3", result["error"])
        self.assertIn("timed out", result["error"])
        self.assertEqual(len(self.calls), 2)

    def test_claude_arm_majority_over_three_samples(self):
        self.replies = ["no", "yes", "no"]
        result = self.ask({"samples": 3})
        self.assertEqual((result["output"], result["cost_usd"], result["error"]),
                         ({"label": "no"}, 0.75, None))
        self.assertEqual(len(self.calls), 3)
        keys = {modelcall.cache_key("opus", "", "Say yes", experiment.LABEL_SCHEMA, i) for i in range(3)}
        self.assertEqual(len(keys), 3)
        self.assertEqual({f.stem for f in self.cache_files()}, keys)
        again = self.ask({"samples": 3})   # each sample has its own cached answer
        self.assertEqual((again["output"], again["cost_usd"]), ({"label": "no"}, 0.0))
        self.assertEqual(len(self.calls), 3)
        self.replies = ["a", "b", "c"]   # a three-way tie goes to the label answered first
        tie = self.ask({"samples": 3}, self.quiz(prompt="Pick one"))
        self.assertEqual(tie["output"], {"label": "a"})

    def test_claude_arm_even_samples(self):
        for samples in (2, 0, -1, True, "3"):
            result = self.ask({"samples": samples})
            self.assertIsNone(result["output"])
            self.assertIn("samples must be an odd number", result["error"])
        self.assertEqual(self.calls, [])

    def test_claude_arm_experiment_end_to_end_with_accuracy(self):
        (self.repo / "system.md").write_text("Answer with the last word.\n")
        questions = [("Say yes", "yes"), ("Say no", "no"), ("Say maybe", "maybe"), ("Say no", "no"),
                     ("Say yes", "no"), ("Say no", "no"), ("Say yes", "yes"), ("Say maybe", "maybe")]
        for i, (prompt, label) in enumerate(questions):
            self.ok("experiment", "add-case",
                    self.file(self.quiz(f"quiz-{i}", prompt, label, group=f"set{i % 2}")))
        exp = {"name": "quizzes", "hypothesis": "Asking Claude beats always answering yes.",
               "case_kind": "quiz", "scorer": "accuracy", "baseline": "always-yes",
               "arms": [{"name": "always-yes", "kind": "claude",
                         "options": {"model": "haiku", "system_file": "system.md"}},
                        {"name": "claude", "kind": "claude",
                         "options": {"system_file": "system.md", "samples": 3}}],
               "budget_usd": 10}
        always_yes = mock.patch.object(modelcall, "run_claude", side_effect=lambda m, s, p, sc: (
            {"text": "", "data": {"label": "yes"}, "cost_usd": 0.01} if m == "haiku"
            else self.fake_claude(m, s, p, sc)))
        with always_yes:
            self.ok("experiment", "run", self.file(exp))
        lines = self.results("quizzes")
        self.assertEqual(len(lines), 16)
        self.assertTrue(all(r["error"] is None for r in lines))
        self.assertEqual(sum(r["cost_usd"] for r in lines if r["arm"] == "claude"), 3 * 0.75)   # repeated prompts are cached
        report = self.ok("experiment", "report", "quizzes")
        self.assertIn("- Case kind: quiz", report)
        self.assertIn("- Winner: claude", report)
        self.assertNotIn(str(Path.home()), report)
        print("--- quasar experiment report quizzes (claude arms, Claude faked) ---")
        print(report)


def ev(event, phase, **fields):
    """A ledger event as `record` writes it, with the keys the next kind drops."""
    return {"ts": "2026-12-03T10:00:00Z", "event": event, "phase": phase, **fields,
            **({"quasar_version": "2.13.0"} if event == "start" else {})}


REPLAY_PHASES = (phase("one"), phase("two", deps=("one",)), phase("three", deps=("one",)),
                 phase("four", deps=("two", "three", "five")), phase("five", deps=("one",)))
REPLAY_LEDGER = [
    ev("start", "one", spec_hash="one-1"),                                   # 1
    ev("agent", "one", role="coder", agent_id="a1"),                         # 2
    ev("check", "one", sha="1" * 40, ok=True, failed=None),                  # 3
    ev("agent", "one", role="reviewer", agent_id="a2"),                      # 4
    ev("review", "one", sha="1" * 40, verdict="pass", round=1),              # 5
    ev("land", "one", sha="1" * 40, outcome="landed"),                       # 6
    ev("start", "two", spec_hash="two-1"),                                   # 7
    ev("start", "three", spec_hash="three-1"),                               # 8
    ev("check", "two", sha="2" * 40, ok=False, failed="tests"),              # 9
    ev("check", "three", sha="3" * 40, ok=True, failed=None),                # 10
    ev("check", "two", sha="4" * 40, ok=True, failed=None),                  # 11
    ev("review", "three", sha="3" * 40, verdict="pass", round=1),            # 12
    ev("review", "two", sha="4" * 40, verdict="fail", round=1),              # 13
    ev("land", "three", sha="3" * 40, outcome="behind"),                     # 14
    ev("check", "two", sha="5" * 40, ok=True, failed=None),                  # 15
    ev("check", "three", sha="6" * 40, ok=True, failed=None),                # 16
    ev("land", "three", sha="6" * 40, outcome="needs-review"),               # 17
    ev("review", "two", sha="5" * 40, verdict="pass", round=2),              # 18
    ev("review", "three", sha="6" * 40, verdict="pass", round=2),            # 19
    ev("land", "two", sha="5" * 40, outcome="landed"),                       # 20
    ev("land", "three", sha="6" * 40, outcome="landed"),                     # 21
    ev("start", "four", spec_hash="four-1"),                                 # 22
    ev("set", "four", status="spec-defect", note="needs phase five"),        # 23
    ev("set", "four", status="pending", note="spec fixed"),                  # 24
    ev("start", "five", spec_hash="five-1"),                                 # 25: added mid-run
    ev("check", "five", sha="7" * 40, ok=True, failed=None),                 # 26
    ev("review", "five", sha="7" * 40, verdict="pass", round=1),             # 27
    ev("land", "five", sha="7" * 40, outcome="landed"),                      # 28
    ev("start", "four", spec_hash="four-2"),                                 # 29
    ev("check", "four", sha="8" * 40, ok=True, failed=None),                 # 30
    ev("review", "four", sha="8" * 40, verdict="fail", round=1),             # 31
    ev("start", "four", spec_hash="four-3"),                                 # 32: a spec fix
    ev("check", "four", sha="9" * 40, ok=True, failed=None),                 # 33
    ev("review", "four", sha="9" * 40, verdict="pass", round=2),             # 34
    ev("land", "four", sha="9" * 40, outcome="landed"),                      # 35
    ev("agent", "-", role="reviewer", agent_id="a3"),                        # 36
    ev("agent", "-", role="dreamer", agent_id="a4"),                         # 37
]
REPLAY_LABELS = {
    "one-0": "start", "one-1": "wait", "one-3": "review", "one-5": "land",
    "two-6": "start", "three-6": "start",
    "two-7": "wait", "three-8": "wait", "two-9": "wait", "three-10": "review", "two-11": "review",
    "three-12": "land", "two-13": "fix", "three-14": "rebase", "two-15": "review", "three-16": "land",
    "three-17": "review", "two-18": "land", "three-19": "land",
    "four-21": "start", "four-23": "fix-spec", "four-24": "blocked",
    "five-25": "wait", "five-26": "review", "five-27": "land",
    "four-29": "wait", "four-30": "review", "four-32": "wait", "four-33": "review", "four-34": "land",
    "-35": "final-review",
}


class NextCasesTests(ExperimentFixture):
    """The `next` case kind, its scripted cases, the `next` arm and the accuracy
    scorer's all-cases comparison."""

    def ledger_nebula(self, name, phases, events):
        d = self.write_nebula(list(phases), name)
        (d / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        return d

    def next_case(self, cid="next-mine-1", label="wait", **data):
        """A written next case; `data` replaces fields of its data after the prompt is made."""
        case = experiment.next_case(cid, "mine", "written", [{"id": "a", "depends_on": [], "lands": True}],
                                    [{"event": "start", "phase": "a", "spec_hash": "h"}], "a", label)
        case["data"].update(data)
        return case

    def test_next_cases_real_rules(self):
        self.ledger_nebula("replay", REPLAY_PHASES, REPLAY_LEDGER)
        cases, skipped = experiment.real_next_cases(self.repo, [])
        got = {c["id"]: c for c in cases}
        self.assertEqual({cid: c["label"] for cid, c in got.items()},
                         {f"next-replay-{k}": v for k, v in REPLAY_LABELS.items()})
        self.assertEqual(dict(skipped), {"next: start then set spec-defect": 1,
                                         "next: review fail then start": 1})
        for c in cases:
            self.assertIsNone(experiment.case_problem(c), c["id"])
            self.assertEqual((c["group"], c["source"], c["defect"]), ("replay", "real", None))
            self.assertTrue(experiment.NAME_RE.match(c["id"]), c["id"])
        empty = got["next-replay-one-0"]["data"]
        self.assertEqual(empty["events"], [])
        self.assertEqual([p["id"] for p in empty["phases"]], ["one", "two", "three", "four"])
        self.assertEqual(empty["phases"][3]["depends_on"], ["two", "three"])   # five came later
        fix = got["next-replay-two-13"]["data"]
        self.assertEqual(len(fix["events"]), 11)   # 13 events less the two coder/reviewer agents
        self.assertEqual(fix["events"][-1], {"event": "review", "phase": "two", "sha": "4" * 40,
                                             "verdict": "fail", "round": 1})
        self.assertEqual(fix["events"][0], {"event": "start", "phase": "one", "spec_hash": "one-1"})
        self.assertEqual(fix["focus"], "two")
        blocked = got["next-replay-four-24"]["data"]
        self.assertIn("five", [p["id"] for p in blocked["phases"]])
        self.assertEqual(blocked["phases"][3]["depends_on"], ["two", "three", "five"])
        final = got["next-replay--35"]["data"]
        self.assertEqual(final["focus"], "-")
        self.assertEqual(final["events"][-1]["event"], "land")
        whole = got["next-replay-four-34"]["data"]
        self.assertNotIn("agent", [e["event"] for e in whole["events"]])
        cut = experiment.ledger_next_cases("replay", [{"id": p, "depends_on": [], "lands": True}
                                                      for p in ("one", "two", "three", "four", "five")],
                                           REPLAY_LEDGER + [ev("start", "six", spec_hash="x")])[1]
        self.assertEqual(cut["next: an event of a phase not in the spec"], 1)

    def test_cleanup_restart_replay(self):
        pid = "sample"
        old_sha, new_sha, rebased_sha = ("a" * 40, "b" * 40, "c" * 40)
        specs = [{"id": pid, "depends_on": [], "lands": True}]
        abandoned = [
            ev("start", pid, spec_hash="same-spec"),
            ev("check", pid, sha=old_sha, ok=True),
            ev("review", pid, sha=old_sha, verdict="pass"),
        ]
        markers = {"restart_after_cleanup": True, "restart_count": 1}
        restart = ev("start", pid, spec_hash="same-spec", worktree="/synthetic/private",
                     branch="synthetic/private-branch", **markers)
        resumed = ev("start", pid, spec_hash="same-spec", restart_after_cleanup=False, restart_count=1)
        checked = ev("check", pid, sha=new_sha, ok=True, failed=None)
        early_behind = ev("land", pid, sha=new_sha, outcome="behind")
        approved = ev("review", pid, sha=new_sha, verdict="pass")
        rebased = ev("check", pid, sha=rebased_sha, ok=True)
        landed = ev("land", pid, sha=rebased_sha, outcome="landed")
        legacy_start = ev("start", pid, spec_hash="same-spec")
        histories = {
            "fresh-restart": (abandoned + [restart, checked, approved], "review"),
            "early-behind": (abandoned + [restart, resumed, early_behind, checked, approved], "review"),
            "approved-rebase": (
                abandoned + [restart, checked, approved, resumed, early_behind, rebased, landed], "land"
            ),
            "legacy-rebase": (
                abandoned + [legacy_start, early_behind, rebased, landed], "land"
            ),
        }
        for name, (history, _) in histories.items():
            self.ledger_nebula(name, (phase(pid),), history)

        cases, _ = experiment.real_next_cases(self.repo, [])
        by_id = {case["id"]: case for case in cases}
        for name, (history, expected) in histories.items():
            with self.subTest(history=name):
                prefix = history[:-1]
                case = by_id[f"next-{name}-{pid}-{len(prefix)}"]
                self.assertIsNone(experiment.case_problem(case))
                live = scheduler.next_actions(specs, prefix)[0]["action"]
                replay = experiment.ARMS["next"]({}, case)["output"]["label"]
                self.assertEqual((live, case["label"], replay), (expected, expected, expected))
                private_keys = {"ts", "quasar_version", "worktree", "branch", "failed"}
                self.assertEqual(case["data"]["events"], [
                    {key: value for key, value in event.items() if key not in private_keys}
                    for event in prefix
                ])
                self.assertNotIn("synthetic/private", json.dumps(case["data"]["events"]))
                self.assertNotIn("synthetic/private", case["data"]["prompt"])
                for key, value in markers.items():
                    if name == "legacy-rebase":
                        self.assertNotIn(key, case["data"]["prompt"])
                    else:
                        self.assertIn(f"{key}={json.dumps(value)}", case["data"]["prompt"])
                print(f"{name} live={live} labelled={case['label']} replay={replay}")

        # Use the collected early-behind case to replay the identical prefix.
        prefix = histories["early-behind"][0][:-1]
        misleading = prefix + [ev("land", pid, sha=new_sha, outcome="landed")]
        cases, skipped = experiment.ledger_next_cases("unapproved", specs, misleading)
        self.assertNotIn(f"next-unapproved-{pid}-{len(prefix)}", {case["id"] for case in cases})
        self.assertEqual(skipped["next: check ok then land landed"], 1)
        live = scheduler.next_actions(specs, prefix)[0]["action"]
        case = by_id[f"next-early-behind-{pid}-{len(prefix)}"]
        replay = experiment.ARMS["next"]({}, case)["output"]["label"]
        self.assertEqual((live, replay), ("review", "review"))
        print(f"unapproved live={live} replay={replay} land label omitted")

    def test_revoked_cleanup_restart_replay(self):
        pid = "sample"
        older, source, rebased = ("a" * 40, "b" * 40, "c" * 40)
        restart = ev("start", pid, spec_hash="same-spec", restart_after_cleanup=True,
                     restart_count=1, worktree="/synthetic/private", branch="synthetic/private-ref")
        initial = [
            ev("check", pid, sha=older, ok=True),
            ev("review", pid, sha=older, verdict="pass"),
            ev("check", pid, sha=source, ok=True),
            ev("review", pid, sha=source, verdict="pass"),
        ]
        revoke = ev("review", pid, sha=source, verdict="fail")
        unrelated = ev("review", pid, sha=older, verdict="fail")
        reject_target = ev("review", pid, sha=rebased, verdict="fail")
        behind = ev("land", pid, sha=source, outcome="behind")
        checked = ev("check", pid, sha=rebased, ok=True)
        approved = ev("review", pid, sha=rebased, verdict="pass")
        landed = ev("land", pid, sha=rebased, outcome="landed")
        attempt = [restart, *initial]
        revoked = attempt + [revoke, behind, checked]
        rejected_target = attempt + [behind, checked, reject_target, behind, checked]
        needs_review = ev("land", pid, sha=rebased, outcome="needs-review")
        changed, changed_rebased = ("d" * 40, "e" * 40)
        changed_behind = ev("land", pid, sha=changed, outcome="behind")
        same_spec = ev("start", pid, spec_hash="same-spec", restart_after_cleanup=False,
                       restart_count=1)
        changed_checked = ev("check", pid, sha=changed_rebased, ok=True)
        changed_pass = ev("review", pid, sha=changed_rebased, verdict="pass")
        changed_landed = ev("land", pid, sha=changed_rebased, outcome="landed")
        changed_attempt = attempt + [
            ev("check", pid, sha=changed, ok=True),
            ev("land", pid, sha=changed, outcome="needs-review"),
            changed_behind,
        ]
        repeated_behind = changed_attempt + [changed_behind, changed_checked]
        restarted_attempt = changed_attempt + [same_spec, changed_checked]
        changed_spec = ev("start", pid, spec_hash="new-spec", review_reset=True,
                          restart_after_cleanup=False, restart_count=1)
        histories = {
            "revoked-source": (revoked, approved, "review"),
            "restored": (revoked + [approved, checked], landed, "land"),
            "unrelated-rejection": (attempt + [unrelated, behind, checked], landed, "land"),
            "unrelated-before-behind": (attempt + [unrelated, initial[-2]], initial[-1], "review"),
            "rejected-target": (rejected_target, approved, "review"),
            "needs-review-recheck": (attempt + [behind, checked, needs_review, checked], approved, "review"),
            "needs-review-restored": (
                attempt + [behind, checked, needs_review, checked, approved, checked], landed, "land"
            ),
            "needs-review-rebase": (changed_attempt + [changed_checked], changed_pass, "review"),
            "needs-review-repeated-behind": (repeated_behind, changed_pass, "review"),
            "needs-review-same-spec-start": (restarted_attempt, changed_pass, "review"),
            "needs-review-rebase-restored": (
                restarted_attempt + [changed_pass, changed_checked], changed_landed, "land"
            ),
            "needs-review-rebase-false-land": (restarted_attempt, changed_landed, None),
            "changed-spec": (attempt + [changed_spec, behind, checked], approved, "review"),
            "approved-rebase": (attempt + [behind, checked], landed, "land"),
            "legacy-rebase": ([ev("start", pid, spec_hash="same-spec"), *initial,
                               revoke, behind, checked], landed, "land"),
            "revoked-false-land": (revoked, landed, None),
            "rejected-target-false-land": (rejected_target, landed, None),
        }
        for name, (prefix, following, _) in histories.items():
            self.ledger_nebula(name, [phase(pid)], prefix + [following])

        cases, skipped = experiment.real_next_cases(self.repo, [])
        by_id = {case["id"]: case for case in cases}
        for name, (prefix, _, expected) in histories.items():
            with self.subTest(scenario=name):
                cid = f"next-{name}-{pid}-{len(prefix)}"
                if expected is None:
                    self.assertNotIn(cid, by_id)
                    print(f"{name}: land label omitted")
                    continue
                case = by_id[cid]
                self.assertIsNone(experiment.case_problem(case))
                self.assertNotIn("synthetic/private", json.dumps(case))
                private_keys = {"ts", "quasar_version", "worktree", "branch"}
                self.assertEqual(case["data"]["events"], [
                    {key: value for key, value in event.items() if key not in private_keys}
                    for event in prefix
                ])
                replay = experiment.ARMS["next"]({}, case)["output"]["label"]
                live = scheduler.next_actions(case["data"]["phases"], prefix)[0]["action"]
                self.assertEqual((live, case["label"], replay), (expected, expected, expected))
                print(f"{name}: live={live} labelled={case['label']} replay={replay}")
        self.assertEqual(skipped["next: check ok then land landed"], 3)

    def test_next_cases_build_real(self):
        self.ledger_nebula("replay", REPLAY_PHASES, REPLAY_LEDGER)
        self.ledger_nebula("plain", (phase("solo"),), [
            ev("start", "solo", spec_hash="s"), ev("check", "solo", sha="a" * 40, ok=True),
            ev("review", "solo", sha="a" * 40, verdict="pass", round=1),
            ev("land", "solo", sha="a" * 40, outcome="landed"), ev("agent", "-", role="reviewer")])
        self.ledger_nebula("running", (phase("busy"),), [ev("start", "busy", spec_hash="b")])
        self.write_nebula([phase("idle")], "quiet")   # no ledger: skipped without error
        self.ok("experiment", "cases")
        cases = [c for c in self.cases().values() if c["kind"] == "next"]
        real = [c for c in cases if c["source"] == "real"]
        self.assertEqual(Counter(c["group"] for c in real), {"replay": 31, "plain": 5, "running": 1})
        skipped = json.loads((self.root / "skipped.json").read_text())["next"]
        self.assertEqual(skipped, {"next: start then set spec-defect": 1,
                                   "next: review fail then start": 1,
                                   "next: start then the end of the ledger": 1})
        print("--- next cases from fixture ledgers: labels of real cases, then skips ---")
        print(json.dumps(dict(sorted(Counter(c["label"] for c in real).items()))))
        print(json.dumps(skipped))
        out = json.loads(self.ok("experiment", "cases", "--rebuild", "--exclude", "replay"))
        self.assertEqual(out["by_kind"]["next"], 6 + len(experiment.scripted_next_cases()))

    def test_next_cases_scripted(self):
        scripted = experiment.scripted_next_cases()
        by_path = Counter(c["id"].removeprefix("next-scripted-").rsplit("-", 1)[0] for c in scripted)
        self.assertEqual(set(by_path), {"fix", "repeat-fail", "review-cap", "cap-reset", "rebase",
                                        "land-after-rebase", "needs-review", "fix-spec",
                                        "set-pending", "blocked", "start-after-passed-no-land"})
        self.assertTrue(all(n >= 2 for n in by_path.values()), by_path)
        self.assertEqual(len({c["group"] for c in scripted}), len(scripted))
        expected = {"fix": "fix", "repeat-fail": "repeat-fail", "review-cap": "review-cap",
                    "cap-reset": "fix", "rebase": "rebase",
                    "land-after-rebase": "land", "needs-review": "review", "fix-spec": "fix-spec",
                    "set-pending": "start", "blocked": "blocked", "start-after-passed-no-land": "start"}
        for c in scripted:
            path = c["id"].removeprefix("next-scripted-").rsplit("-", 1)[0]
            self.assertEqual((c["label"], c["source"]), (expected[path], "scripted"), c["id"])
            self.assertIsNone(experiment.case_problem(c), c["id"])
        cap = next(c for c in scripted if c["id"] == "next-scripted-cap-reset-2")["data"]["events"]
        self.assertEqual(sum(e.get("verdict") == "fail" for e in cap), core.REVIEW_CAP + 2)
        prompt = scripted[0]["data"]["prompt"]
        for kind in experiment.NEXT_LABELS:
            self.assertIn(f"- {kind}: ", prompt)
        self.assertNotIn("check-state", prompt)
        self.assertIn('{"label": "<action kind>"}', prompt)
        self.assertIn("for phase a?", prompt)
        self.assertIn("3. review a sha=111111111111 verdict=fail round=1", prompt)
        self.assertNotIn("/", prompt)

    def test_cleanups_final_review_case_id_differs_from_phase_ids(self):
        events = []
        for k, pid in enumerate(("demo", "b--5", "c-")):
            events += [ev("start", pid, spec_hash="h"), ev("check", pid, sha=str(k) * 40, ok=True),
                       ev("review", pid, sha=str(k) * 40, verdict="pass", round=1),
                       ev("land", pid, sha=str(k) * 40, outcome="landed")]
        events.append(ev("agent", "-", role="reviewer", agent_id="a1"))
        specs = [{"id": p, "depends_on": [], "lands": True} for p in ("demo", "b--5", "c-")]
        cases, _ = experiment.ledger_next_cases("demo", specs, events)
        ids = [c["id"] for c in cases]
        self.assertEqual(len(ids), len(set(ids)))
        (final,) = [c for c in cases if c["data"]["focus"] == "-"]
        n = len(events) - 1
        self.assertEqual(final["id"], f"next-demo--{n}")
        self.assertTrue(experiment.NAME_RE.match(final["id"]))
        for pid in ("demo", "b--5", "c-"):
            for i in range(n + 2):
                self.assertNotEqual(f"next-demo-{pid}-{i}", final["id"])

    def test_next_cases_check_rejects_bad_shapes(self):
        good = self.next_case()
        self.assertIsNone(experiment.case_problem(good))
        phases = good["data"]["phases"]
        bad = [
            {**good, "label": "check-state"},
            {**good, "defect": "planted"},
            {**good, "data": {k: v for k, v in good["data"].items() if k != "prompt"}},
            {**good, "data": {**good["data"], "extra": 1}},
            self.next_case(focus="b"),
            self.next_case(focus=3),
            self.next_case(prompt=""),
            self.next_case(phases=[{"id": "a", "depends_on": []}]),
            self.next_case(phases=[{"id": "a", "depends_on": ["z"], "lands": True}]),
            self.next_case(phases=phases + phases),
            self.next_case(phases="a"),
            self.next_case(events=[{"event": "start", "phase": "a", "ts": "now"}]),
            self.next_case(events=[{"event": "launch", "phase": "a"}]),
            self.next_case(events=[{"event": "agent", "phase": "-", "role": "dreamer"}]),
            self.next_case(events=[{"event": "start"}]),
            self.next_case(events=[{"event": "start", "phase": "a", "restart_after_cleanup": "true"}]),
            self.next_case(events=[{"event": "start", "phase": "a", "restart_count": True}]),
            self.next_case(events=[{"event": "start", "phase": "a", "restart_count": 0}]),
            self.next_case(events=[{"event": "check", "phase": "a", "restart_count": 1}]),
            *(self.next_case(events=[{"event": "review", "phase": "a", "round": 1, **bad}])
              for bad in ({"failed_done_when": [0]}, {"failed_done_when": ["2"]},
                          {"failed_done_when": 2}, {"failed_done_when": [True]},
                          {"failed_done_when": [2], "round": None})),
            self.next_case(events=[{"event": "check", "phase": "a", "failed_done_when": [2]}]),
        ]
        for case in bad:
            self.assertIsNotNone(experiment.case_problem(case), case)
            self.assertIn("error", self.refused("experiment", "add-case", self.file(case)))
        final = self.next_case(focus="-", label="final-review",
                               events=[{"event": "agent", "phase": "-", "role": "reviewer"}])
        self.assertIsNone(experiment.case_problem(final))

    def test_next_cases_repeat_fail_real_labels(self):
        pid, specs = "p", [{"id": "p", "depends_on": [], "lands": True}]
        pair = [ev("start", pid, spec_hash="s1"), ev("check", pid, sha="1" * 40, ok=True),
                ev("review", pid, sha="1" * 40, verdict="fail", round=1, failed_done_when=[2, 5]),
                ev("check", pid, sha="2" * 40, ok=True),
                ev("review", pid, sha="2" * 40, verdict="fail", round=2, failed_done_when=[5])]
        point = f"next-demo-{pid}-{len(pair)}"   # after the second review
        following = {
            "check": (ev("check", pid, sha="3" * 40, ok=True), "repeat-fail"),
            "candidate": (ev("candidate-submitted", pid, sha="3" * 40), "repeat-fail"),
            "set": (ev("set", pid, status="spec-defect"), "repeat-fail"),
            "spec fix": (ev("start", pid, spec_hash="s2"), "repeat-fail"),
            "review_reset": (ev("start", pid, spec_hash="s1", review_reset=True), "repeat-fail"),
            "same-spec start": (ev("start", pid, spec_hash="s1"), None),
            "end": (None, None),
        }
        for why, (n, label) in following.items():
            with self.subTest(next_event=why):
                cases, skipped = experiment.ledger_next_cases("demo", specs, pair + [n] * (n is not None))
                got = {c["id"]: c for c in cases}
                self.assertNotIn("fix", [c["label"] for c in cases if c["id"] == point])
                if label is None:
                    self.assertNotIn(point, got)
                    self.assertEqual(sum(v for k, v in skipped.items() if k.startswith("next: review fail")), 1)
                    continue
                case = got[point]
                self.assertEqual(case["label"], label)
                self.assertIsNone(experiment.case_problem(case))
                self.assertEqual([e.get("failed_done_when") for e in case["data"]["events"]],
                                 [None, None, [2, 5], None, [5]])
                self.assertIn("failed_done_when=[5]", case["data"]["prompt"])
                self.assertEqual(experiment.ARMS["next"]({}, case)["output"]["label"], "repeat-fail")
                print(f"{why}: labelled={case['label']}")
        # No shared item, or a review between without the field, leaves the fix label.
        apart = [*pair[:4], {**pair[4], "failed_done_when": [3]}, ev("check", pid, sha="3" * 40, ok=True)]
        past = [*pair[:2], {k: v for k, v in pair[2].items() if k != "failed_done_when"}, *pair[3:]]
        for events in (apart, past + [ev("check", pid, sha="3" * 40, ok=True)]):
            labels = {c["id"]: c["label"] for c in experiment.ledger_next_cases("demo", specs, events)[0]}
            self.assertEqual(labels[point], "fix")
        # At the cap the review-cap labels are unchanged.
        capped = [ev("start", pid, spec_hash="s1")]
        for k in range(core.REVIEW_CAP):
            capped += [ev("check", pid, sha=str(k) * 40, ok=True),
                       ev("review", pid, sha=str(k) * 40, verdict="fail", round=k + 1, failed_done_when=[1])]
        for n, label in ((ev("start", pid, spec_hash="s2"), "review-cap"),
                         (ev("check", pid, sha="9" * 40, ok=True), "fix")):
            labels = {c["id"]: c["label"] for c in experiment.ledger_next_cases("demo", specs, capped + [n])[0]}
            self.assertEqual(labels[f"next-demo-{pid}-{len(capped)}"], label)

    def test_next_cases_repeat_fail_scripted_answered_by_next_arm(self):
        scripted = [c for c in experiment.scripted_next_cases() if "-repeat-fail-" in c["id"]]
        self.assertGreaterEqual(len(scripted), 2)
        for c in scripted:
            self.assertEqual(c["label"], "repeat-fail")
            self.assertTrue(any(e.get("failed_done_when") for e in c["data"]["events"]))
            self.assertEqual(experiment.ARMS["next"]({}, c)["output"]["label"], "repeat-fail", c["id"])
        self.assertIn("- repeat-fail: ", scripted[0]["data"]["prompt"])
        self.assertIn("repeat-fail", experiment.NEXT_MEANINGS)

    def test_next_cases_replay_without_failed_done_when_keeps_labels(self):
        """Each existing scripted path's events replayed as a ledger, labelled as before
        failed_done_when existed: `<phase>-<event>:<label>` in event order."""
        before = {
            "fix-1": "a-0:start a-1:wait a-2:review",
            "fix-2": "a-0:start b-0:start a-1:wait b-2:wait a-3:review a-4:land b-6:review b-7:fix b-8:review",
            "review-cap-1": "a-0:start a-1:wait a-2:review a-3:fix a-4:review a-5:fix a-6:review a-7:fix "
                            "a-8:review a-9:fix a-10:review",
            "review-cap-2": "a-0:start b-0:start a-1:wait b-2:wait b-3:review b-4:fix b-5:review a-7:review "
                            "a-8:land b-10:wait b-11:review b-12:fix b-13:review b-14:fix b-15:review",
            "cap-reset-1": "a-0:start a-1:wait a-2:review a-3:fix a-4:review a-5:fix a-6:review a-7:fix "
                           "a-8:review a-10:wait a-11:review",
            "cap-reset-2": "a-0:start a-1:wait a-2:review a-3:fix a-4:review a-5:fix a-6:review a-7:fix "
                           "a-8:review a-9:fix a-10:review a-11:review-cap a-12:wait a-13:review a-14:fix "
                           "a-15:review",
            "rebase-1": "a-0:start a-1:wait a-2:review a-3:land",
            "rebase-2": "a-0:start b-0:start a-1:wait b-2:wait a-3:review a-4:land b-6:review b-7:land",
            "land-after-rebase-1": "a-0:start a-1:wait a-2:review a-3:land a-4:rebase",
            "land-after-rebase-2": "a-0:start b-0:start a-1:wait b-2:wait b-3:review a-5:review a-6:land",
            "needs-review-1": "a-0:start a-1:wait a-2:review a-3:land a-4:rebase a-5:land",
            "needs-review-2": "a-0:start b-0:start a-1:wait b-2:wait a-3:review a-4:land b-6:review b-7:land "
                              "b-8:rebase b-9:land",
            "fix-spec-1": "a-0:start",
            "fix-spec-2": "a-0:start a-1:wait a-2:review a-3:land b-4:start b-5:wait b-6:review",
            "set-pending-1": "a-0:start a-2:fix-spec",
            "set-pending-2": "a-0:start a-1:wait a-2:review a-3:land b-4:start b-6:fix-spec",
            "blocked-1": "a-0:start",
            "blocked-2": "a-0:start a-1:wait a-2:review a-3:land b-4:start b-6:fix-spec",
            "start-after-passed-no-land-1": "a-0:start a-1:wait a-2:review a-3:land",
            "start-after-passed-no-land-2": "a-0:start b-0:start a-1:wait b-2:wait b-3:review b-4:land "
                                            "a-6:review a-7:land",
        }
        got = {}
        for path, made in experiment._scripted_paths().items():
            if path == "repeat-fail":
                continue
            for n, (phases, events, _, _) in enumerate(made, 1):
                self.assertFalse(any("failed_done_when" in e for e in events))
                name = f"{path}-{n}"
                cases, _ = experiment.ledger_next_cases(name, phases, events)
                points = sorted(((c["id"].removeprefix(f"next-{name}-"), c["label"]) for c in cases),
                                key=lambda p: (int(p[0].rsplit("-", 1)[1]), p[0]))
                got[name] = " ".join(f"{point}:{label}" for point, label in points)
        self.assertEqual(got, before)

    def test_next_cases_next_arm_on_scripted(self):
        print("--- the next arm on every scripted case: id, label, answer ---")
        for c in experiment.scripted_next_cases():
            r = experiment.ARMS["next"]({}, c)
            self.assertEqual(set(r), set(experiment.RESULT_KEYS))
            self.assertEqual((r["cost_usd"], r["error"]), (0, None))
            self.assertIn(r["output"]["label"], experiment.NEXT_LABELS)
            print(c["id"], c["label"], r["output"]["label"])
        done = self.next_case(focus="-", label="done")
        self.assertEqual(experiment.ARMS["next"]({}, done)["output"], {"label": "done"})

    def test_next_cases_experiment_end_to_end(self):
        cache = Path(self.tmp.name) / "cache"
        env = mock.patch.dict(os.environ, {"QUASAR_SKILLEVAL_CACHE": str(cache)})
        env.start()
        self.addCleanup(env.stop)
        calls = []

        def fake_claude(model, system, prompt, schema):
            calls.append(system)
            if "ok=false\n\nWhich one action is due now for phase two?" in prompt:
                raise modelcall.ModelError("claude exited 1: overloaded")
            return {"text": "", "data": {"label": "wait"}, "cost_usd": 0.05}

        self.ledger_nebula("replay", REPLAY_PHASES, REPLAY_LEDGER)
        self.ok("experiment", "cases")
        events = [{"event": "start", "phase": "a", "spec_hash": "h"},
                  {"event": "check", "phase": "a", "sha": "f" * 40, "ok": True}]
        wrong = experiment.next_case("next-mislabelled-1", "mine", "written",
                                     [{"id": "a", "depends_on": [], "lands": True}], events, "a", "wait")
        self.ok("experiment", "add-case", self.file(wrong))
        (self.repo / "run-skill.md").write_text("# Running a nebula\n")
        exp = {"name": "next-vs-claude", "hypothesis": "quasar next decides as well as a model "
                                                       "reading the run skill.",
               "case_kind": "next", "scorer": "accuracy", "baseline": "claude",
               "arms": [{"name": "claude", "kind": "claude", "options": {"system_file": "run-skill.md"}},
                        {"name": "script", "kind": "next", "options": {}}],
               "budget_usd": 15}
        with mock.patch.object(modelcall, "run_claude", side_effect=fake_claude):
            self.ok("experiment", "run", self.file(exp))
        self.assertEqual(set(calls), {"# Running a nebula\n"})
        n = len(self.cases())
        report = self.ok("experiment", "report", "next-vs-claude")
        self.assertIn("| script | ", report)
        self.assertIn(f"| {n - 1}/{n} (", report.split("| script | ")[1])
        self.assertIn("- script wrong where the baseline claude is right (1): next-mislabelled-1",
                      report)
        self.assertIn("- script right where the baseline claude is wrong (", report)
        self.assertNotIn(str(Path.home()), report)
        scorer = experiment.SCORERS["accuracy"]
        cases = experiment.load_cases(self.root, "next")
        results = {a: {r["case"]: r for r in self.results("next-vs-claude") if r["arm"] == a}
                   for a in ("claude", "script")}
        arms = scorer(cases, results, exp)["arms"]
        errored = [cid for cid, r in results["claude"].items() if r["error"]]
        self.assertEqual(errored, ["next-replay-two-9"])
        self.assertIn(errored[0], arms["script"]["better_than_baseline"])
        self.assertEqual(arms["script"]["worse_than_baseline"], ["next-mislabelled-1"])
        self.assertEqual(arms["claude"]["correct_all"], sum(c["label"] == "wait" for c in cases) - 1)
        self.assertNotIn("worse_than_baseline", arms["claude"])
        print("--- quasar experiment report next-vs-claude (Claude faked) ---")
        print(report)


class RebuildGuardTests(ExperimentFixture):
    """`experiment cases --rebuild` scoped by --kind, and never removing a case a run uses."""

    def setUp(self):
        super().setUp()
        import test_judge_replay
        self.replay = test_judge_replay
        self.built = {"review": ([], {}), judge_replay.KIND: ([], {}, set())}
        builders = {kind: (lambda repo, exclude, kind=kind: self.built[kind]) for kind in self.built}
        for patcher in (mock.patch.dict(experiment.CASE_BUILDERS, builders, clear=True),
                        mock.patch.dict(experiment.ARMS, {judge_replay.KIND: test_judge_replay.fake_arm})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def built_review(self, cid, label="pass"):
        return self.review_case(cid, "ga", label, source="real")

    def build(self, *args) -> dict:
        return json.loads(self.ok("experiment", "cases", *args))

    def skips(self) -> dict:
        return json.loads((self.root / "skipped.json").read_text())

    def stored(self, cid) -> dict:
        return json.loads((experiment.cases_dir(self.root) / f"{cid}.json").read_text())

    def test_rebuild_guard_scoped_rebuild_keeps_other_kinds(self):
        replay_case = self.replay.fixture("older", 1, "pass", real=True)
        self.built = {"review": ([self.built_review("r-1")], Counter(no_reviews=1)),
                      judge_replay.KIND: ([replay_case], Counter(replay_invalid_spec=2), {("n", "p", "a")})}
        self.ok("experiment", "add-case", self.file(self.review_case("mine-1", "ga", "fail")))
        out = self.build()
        self.assertEqual(out["kept_referenced"], 0)
        self.assertEqual(out["skipped"], {"no_reviews": 1, "replay_invalid_spec": 2})
        conflicts = (self.root / judge_replay.CONFLICTS_FILE).read_text()

        self.built = {"review": ([self.built_review("r-2")], Counter(not_landed=3)),
                      judge_replay.KIND: ([], Counter(replay_incomplete_ledger=9), set())}
        out = self.build("--rebuild", "--kind", "review")
        self.assertEqual(sorted(self.cases()), sorted(["mine-1", "r-2", replay_case["id"]]))
        self.assertEqual(self.skips(), {judge_replay.KIND: {"replay_invalid_spec": 2},
                                        "review": {"not_landed": 3}})
        self.assertEqual(out["skipped"], {"not_landed": 3, "replay_invalid_spec": 2})
        self.assertEqual((self.root / judge_replay.CONFLICTS_FILE).read_text(), conflicts)
        self.assertEqual(out["kept_referenced"], 0)
        self.assertNotIn("kept_referenced", self.build("--summary"))

    def test_rebuild_guard_reads_an_old_flat_skip_file(self):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "skipped.json").write_text(json.dumps(
            {"no_reviews": 1, "next: invalid spec": 2, "replay_invalid_spec": 3}))
        self.assertEqual(self.build("--summary")["skipped"],
                         {"next: invalid spec": 2, "no_reviews": 1, "replay_invalid_spec": 3})
        self.build("--kind", "review")
        self.assertEqual(self.skips(), {judge_replay.KIND: {"replay_invalid_spec": 3},
                                        "next": {"next: invalid spec": 2}, "review": {}})

    def test_rebuild_guard_referenced_case_survives_unscoped_rebuild(self):
        self.built["review"] = ([self.built_review("r-1"), self.built_review("r-2")], {})
        self.build()
        self.ok("experiment", "run", self.file(self.experiment()), "--limit", "1")
        self.assertEqual({r["case"] for r in self.results()}, {"r-1"})
        original = self.stored("r-1")

        self.built["review"] = ([self.built_review("r-1", label="fail")], {})
        out = self.build("--rebuild")
        self.assertEqual(out["kept_referenced"], 1)
        self.assertEqual(sorted(self.cases()), ["r-1"])
        self.assertEqual(self.stored("r-1"), original)

    def test_rebuild_guard_old_replay_report_checks_only_its_frozen_cases(self):
        frozen = [self.replay.fixture("older", 1, "pass", real=True),
                  self.replay.fixture("older", 2, "fail", real=True),
                  self.replay.fixture("later", 3, "pass", real=True),
                  self.replay.fixture("later", 4, "fail", real=True)]
        self.built[judge_replay.KIND] = (frozen, Counter(replay_invalid_spec=1), set())
        self.build("--kind", judge_replay.KIND)
        definition = str(self.replay.DEFINITION)
        run_id = self.ok("experiment", "run", definition).strip()
        report = self.ok("experiment", "report", run_id)

        added = self.replay.fixture("newer", 5, "fail", real=True)
        self.built[judge_replay.KIND] = ([added], Counter(replay_incomplete_ledger=4), set())
        out = self.build("--rebuild", "--kind", judge_replay.KIND)
        self.assertEqual(out["kept_referenced"], 4)
        self.assertEqual(sorted(self.cases()), sorted(c["id"] for c in [*frozen, added]))
        self.assertEqual(self.skips(), {judge_replay.KIND: {"replay_incomplete_ledger": 4}})
        self.assertEqual(self.ok("experiment", "report", run_id), report)
        self.assertIn("replay inputs changed", self.refused("experiment", "run", definition))

        path = experiment.cases_dir(self.root) / f"{frozen[0]['id']}.json"
        edited = {**frozen[0], "group": "edited"}
        audit.write_json(path, edited)
        self.assertIsNone(experiment.case_problem(edited))
        out = self.refused("experiment", "report", run_id)
        self.assertIn(f"replay inputs changed: frozen case {frozen[0]['id']} is missing or edited", out)
        path.unlink()
        self.assertIn("replay inputs changed", self.refused("experiment", "report", run_id))
        audit.write_json(path, frozen[0])
        self.assertEqual(self.ok("experiment", "report", run_id), report)

    def test_rebuild_guard_refuses_unknown_kind_and_kind_with_summary(self):
        out = self.refused("experiment", "cases", "--rebuild", "--kind", "nope")
        self.assertIn(f"unknown case kind nope; the buildable kinds are {judge_replay.KIND}, review", out)
        out = self.refused("experiment", "cases", "--summary", "--kind", "review")
        self.assertIn("--kind limits which cases are built; --summary builds nothing", out)
        self.assertFalse((self.root / "skipped.json").exists())


if __name__ == "__main__":
    unittest.main()
