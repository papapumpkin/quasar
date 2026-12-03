"""Tests for `quasar.py experiment` (scripts/experiment.py). Run: python3 -m unittest discover tests"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from test_quasar import NEBULA_MD, Fixture, phase, sh  # noqa: E402

import experiment  # noqa: E402
import judge  # noqa: E402
import quasar  # noqa: E402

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
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True,
                              check=True).stdout.strip()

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
        return quasar.quasar_home() / quasar.repo_key(self.repo) / "experiments"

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
        d = quasar.quasar_home() / quasar.repo_key(self.repo) / name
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
    def test_experiment_runner_builds_review_cases_from_past_nebulas(self):
        self.past_nebulas()
        out = json.loads(self.ok("experiment", "cases"))
        self.assertEqual(out["skipped"], {"no_reviews": 1, "not_landed": 1, "proof_mismatch": 1,
                                          "missing_commit": 1})
        halves = experiment.split(NEBULAS)
        self.assertEqual(out["split"], halves)
        self.assertEqual(out["by_source"], {"real": 9, "scripted": 28})
        self.assertEqual(out["by_label"], {"fail": 29, "pass": 8})
        self.assertEqual(out["by_kind"], {"review": 37})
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
        self.assertEqual(alpha_two["spec"], quasar.sections(alpha_two["phase_file"]["body"]))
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
                         {"no_tests": 4, "failing_proof": 8, "wrong_spec": 8, "scratch_file": 8})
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
        self.assertEqual(defects, ["failing_proof", "failing_proof", "no_tests", "no_tests",
                                   "scratch_file", "wrong_spec"])
        out = json.loads(self.ok("experiment", "cases", "--rebuild", "--exclude", "beta"))
        self.assertEqual(out["by_source"], {"real": 7, "scripted": 19, "written": 1})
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
        self.assertIn("| oracle | 6/6 (100%) | 0 | yes |", report)
        self.assertIn("| broken | n/a | 12 | no: no scored test case |", report)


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


if __name__ == "__main__":
    unittest.main()
