"""Tests for scripts/skilleval.py. Run: python3 -m unittest -v tests.test_skilleval

Every model call goes to tests/fake_claude.py; no test calls the real claude.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import skilleval  # noqa: E402

FAKE = ROOT / "tests" / "fake_claude.py"
SAMPLE = ROOT / "tests" / "fixtures" / "skilleval" / "sample-skill.md"
ENV_KEYS = ("QUASAR_SKILLEVAL_CLAUDE", "QUASAR_SKILLEVAL_CACHE", "QUASAR_SKILLEVAL_TIMEOUT",
            "FAKE_CLAUDE_LOG", "FAKE_CLAUDE_MODE")


class FakeClaudeCase(unittest.TestCase):
    """Points skilleval at the fake runner and a temporary cache, and logs its calls."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        saved = {k: os.environ.get(k) for k in ENV_KEYS}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)
        self.cache = self.tmp / "cache"
        self.log = self.tmp / "calls.jsonl"
        os.environ["QUASAR_SKILLEVAL_CLAUDE"] = str(FAKE)
        os.environ["QUASAR_SKILLEVAL_CACHE"] = str(self.cache)
        os.environ["FAKE_CLAUDE_LOG"] = str(self.log)
        os.environ.pop("FAKE_CLAUDE_MODE", None)
        os.environ.pop("QUASAR_SKILLEVAL_TIMEOUT", None)

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def run_main(self, *argv) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = skilleval.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class CallModelTests(FakeClaudeCase):

    def test_plain_call_returns_text_and_cost(self):
        r = skilleval.call_model("haiku", "sys", "hello")
        self.assertEqual(r, {"text": "[without skill] hello", "data": None, "cost_usd": 0.0125,
                             "cached": False})
        (call,) = self.calls()
        argv = call["argv"]
        self.assertEqual(argv[:6], ["-p", "--model", "haiku", "--output-format", "json", "--system-prompt"])
        self.assertEqual(argv[6], "sys")
        for f in ("--tools", "--setting-sources"):
            self.assertEqual(argv[argv.index(f) + 1], "")
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("--no-session-persistence", argv)
        self.assertNotIn("--json-schema", argv)
        self.assertEqual(call["stdin"], "hello")

    def test_schema_call_returns_structured_output(self):
        r = skilleval.call_model("sonnet", "sys", "Question: a b\nExpected answer: b\n",
                                 skilleval.LEAK_SCHEMA)
        self.assertEqual(r["data"]["leaks"], True)
        argv = self.calls()[0]["argv"]
        self.assertEqual(json.loads(argv[argv.index("--json-schema") + 1]), skilleval.LEAK_SCHEMA)

    def test_cache_returns_stored_result_for_free(self):
        first = skilleval.call_model("haiku", "s", "p", cache_dir=self.cache)
        second = skilleval.call_model("haiku", "s", "p", cache_dir=self.cache)
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(second["cost_usd"], 0.0)
        self.assertEqual(second["text"], first["text"])
        self.assertEqual(len(self.calls()), 1)

    def test_cache_key_covers_every_input(self):
        skilleval.call_model("haiku", "s", "p", cache_dir=self.cache)
        variants = [
            dict(model="sonnet", system="s", prompt="p"),
            dict(model="haiku", system="s2", prompt="p"),
            dict(model="haiku", system="s", prompt="p2"),
            dict(model="haiku", system="s", prompt="p", schema=skilleval.LEAK_SCHEMA),
            dict(model="haiku", system="s", prompt="p", sample=1),
        ]
        for v in variants:
            with self.subTest(**{k: str(x)[:20] for k, x in v.items()}):
                r = skilleval.call_model(cache_dir=self.cache, **v)
                self.assertFalse(r["cached"])
        self.assertEqual(len(self.calls()), 1 + len(variants))

    def test_no_cache_dir_always_calls(self):
        skilleval.call_model("haiku", "s", "p")
        skilleval.call_model("haiku", "s", "p")
        self.assertEqual(len(self.calls()), 2)
        self.assertFalse(self.cache.exists())

    def test_failures_raise_model_error(self):
        cases = {
            "exit": "exited 3",
            "garbage": "isn't JSON",
            "is_error": "reported an error",
            "no_structured": "no structured_output",
        }
        for mode, message in cases.items():
            with self.subTest(mode=mode):
                os.environ["FAKE_CLAUDE_MODE"] = mode
                with self.assertRaisesRegex(skilleval.ModelError, message):
                    skilleval.call_model("haiku", "s", "p", {"type": "object", "properties": {}},
                                         cache_dir=self.cache)
        self.assertFalse(self.cache.exists(), "a failed call must not be cached")

    def test_missing_executable_raises_model_error(self):
        os.environ["QUASAR_SKILLEVAL_CLAUDE"] = str(self.tmp / "no-such-claude")
        with self.assertRaisesRegex(skilleval.ModelError, "not found"):
            skilleval.call_model("haiku", "s", "p")

    def test_timeout_raises_model_error(self):
        os.environ["FAKE_CLAUDE_MODE"] = "sleep"
        os.environ["QUASAR_SKILLEVAL_TIMEOUT"] = "0.5"
        with self.assertRaisesRegex(skilleval.ModelError, "longer than 0.5s"):
            skilleval.call_model("haiku", "s", "p")


class OutcomeTests(unittest.TestCase):

    def test_outcome_table(self):
        self.assertEqual(skilleval.outcome(True, True), "redundant")
        self.assertEqual(skilleval.outcome(True, False), "harmful")
        self.assertEqual(skilleval.outcome(False, True), "novel")
        self.assertEqual(skilleval.outcome(False, False), "ineffective")
        self.assertEqual(skilleval.OUTCOMES, ("redundant", "harmful", "novel", "ineffective"))

    def test_arm_passes_by_strict_majority(self):
        cases = [
            ([], False), ([True], True), ([False], False),
            ([True, False], False), ([True, True], True),
            ([True, False, False], False), ([True, True, False], True), ([True, True, True], True),
        ]
        for verdicts, expected in cases:
            with self.subTest(verdicts=verdicts):
                self.assertIs(skilleval.arm_passes(verdicts), expected)


def good_atoms_doc() -> dict:
    return {
        "version": 1, "skill": "s.md", "skill_sha256": "0" * 64, "model": "sonnet", "draw": 0,
        "cost_usd": 0.1, "dropped_leaks": 0, "dropped_invalid": 0,
        "atoms": [
            {"id": "a01", "kind": "proposition", "lines": [1, 2], "question": "q1", "answer": "x"},
            {"id": "a02", "kind": "contract", "lines": [3, 3], "question": "q2", "answer": "y"},
        ],
    }


class LoadAtomsTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def write(self, doc) -> Path:
        path = self.tmp / "atoms.json"
        path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
        return path

    def test_accepts_a_good_file(self):
        self.assertEqual(skilleval.load_atoms(self.write(good_atoms_doc())), good_atoms_doc())

    def test_rejects_each_malformation(self):
        def without(key):
            def f(d):
                del d[key]
            return f

        def atom(**changes):
            def f(d):
                for k, v in changes.items():
                    if v is None:
                        del d["atoms"][0][k]
                    else:
                        d["atoms"][0][k] = v
            return f

        def dup_id(d):
            d["atoms"][1]["id"] = "a01"

        cases = [(f"missing {k}", without(k), k) for k in skilleval.ATOMS_KEYS]
        cases += [
            ("version 2", lambda d: d.update(version=2), "version"),
            ("atoms not a list", lambda d: d.update(atoms={}), "not a list"),
        ]
        cases += [(f"atom missing {f}", atom(**{f: None}), f"missing {f}") for f in skilleval.ATOM_FIELDS]
        cases += [
            ("unknown kind", atom(kind="fact"), "kind 'fact'"),
            ("one line number", atom(lines=[1]), "not two integers"),
            ("string lines", atom(lines=["1", "2"]), "not two integers"),
            ("line zero", atom(lines=[0, 2]), "1 <= first <= last"),
            ("reversed lines", atom(lines=[3, 2]), "1 <= first <= last"),
            ("duplicate id", dup_id, "more than once"),
        ]
        for name, change, message in cases:
            with self.subTest(name):
                doc = good_atoms_doc()
                change(doc)
                with self.assertRaisesRegex(ValueError, message):
                    skilleval.load_atoms(self.write(doc))

    def test_rejects_invalid_json(self):
        with self.assertRaisesRegex(ValueError, "not valid JSON"):
            skilleval.load_atoms(self.write("{nope"))


class AtomizeTests(FakeClaudeCase):

    def atomize(self, out, *extra):
        return self.run_main("atomize", str(SAMPLE), "--out", str(out), "--count", "6", *extra)

    def test_writes_atoms_without_leaks_or_malformed_atoms(self):
        out = self.tmp / "out"
        code, stdout, stderr = self.atomize(out)
        self.assertEqual(code, 0, stderr)
        doc = skilleval.load_atoms(out / "atoms.json")
        self.assertEqual(list(doc), list(skilleval.ATOMS_KEYS))
        self.assertEqual(doc["skill"], str(SAMPLE))
        self.assertEqual(doc["skill_sha256"], skilleval.sha256_file(SAMPLE))
        self.assertEqual((doc["model"], doc["draw"]), ("sonnet", 0))
        self.assertEqual(doc["dropped_leaks"], 1)
        self.assertEqual(doc["dropped_invalid"], 2)
        atoms = doc["atoms"]
        self.assertEqual(len(atoms), 5)
        self.assertEqual([a["id"] for a in atoms], [f"a{i:02d}" for i in range(1, 6)])
        starts = [a["lines"][0] for a in atoms]
        self.assertEqual(starts, sorted(starts))
        n_lines = len(SAMPLE.read_text().splitlines())
        for a in atoms:
            self.assertIn(a["kind"], ("proposition", "contract"))
            self.assertLessEqual(a["lines"][1], n_lines)
            self.assertNotIn(a["answer"].lower(), a["question"].lower())
        self.assertIn("contract", {a["kind"] for a in atoms})
        # 1 atomizer call + one leak check per well-formed atom (6), each costing 0.0125
        self.assertEqual(len(self.calls()), 7)
        self.assertAlmostEqual(doc["cost_usd"], 7 * 0.0125)
        self.assertEqual(stdout.strip(),
                         "atoms: 5 kept, 1 leaks dropped, 2 invalid dropped, cost $0.0875")

    def test_atomizer_prompt_numbers_lines_and_asks_for_count(self):
        self.atomize(self.tmp / "out")
        first = self.calls()[0]
        self.assertIn("about 6 atoms", first["stdin"])
        self.assertIn("   1 | ---", first["stdin"])
        self.assertIn("sonnet", first["argv"])

    def test_repeat_run_is_cached_and_free(self):
        self.atomize(self.tmp / "one")
        before = len(self.calls())
        code, stdout, _ = self.atomize(self.tmp / "two")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls()), before, "a repeated atomize must not call the executable")
        self.assertTrue(stdout.strip().endswith("cost $0.0000"), stdout)
        one = json.loads((self.tmp / "one" / "atoms.json").read_text())
        two = json.loads((self.tmp / "two" / "atoms.json").read_text())
        self.assertEqual(two["cost_usd"], 0.0)
        self.assertEqual(one["atoms"], two["atoms"])

    def test_new_draw_calls_again(self):
        self.atomize(self.tmp / "one")
        before = len(self.calls())
        code, stdout, _ = self.atomize(self.tmp / "two", "--draw", "1")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls()), 2 * before)
        self.assertEqual(json.loads((self.tmp / "two" / "atoms.json").read_text())["draw"], 1)
        self.assertTrue(stdout.strip().endswith("cost $0.0875"), stdout)

    def test_default_cache_comes_from_environment(self):
        self.atomize(self.tmp / "out")
        self.assertTrue(any(self.cache.rglob("*.json")), "calls should be cached in QUASAR_SKILLEVAL_CACHE")

    def test_cache_flag_overrides_default(self):
        other = self.tmp / "other-cache"
        self.atomize(self.tmp / "out", "--cache", str(other))
        self.assertTrue(any(other.rglob("*.json")))
        self.assertFalse(self.cache.exists())

    def test_any_jobs_count_gives_the_same_atoms(self):
        results = []
        for jobs, cache in (("1", "c1"), ("8", "c8")):
            out = self.tmp / f"out-{jobs}"
            code, _, stderr = self.atomize(out, "--jobs", jobs, "--cache", str(self.tmp / cache))
            self.assertEqual(code, 0, stderr)
            results.append(json.loads((out / "atoms.json").read_text())["atoms"])
        self.assertEqual(results[0], results[1])

    def test_model_failure_is_reported_on_stderr(self):
        os.environ["FAKE_CLAUDE_MODE"] = "exit"
        code, stdout, stderr = self.atomize(self.tmp / "out")
        self.assertEqual(code, 1)
        self.assertIn("error:", stderr)
        self.assertFalse((self.tmp / "out" / "atoms.json").exists())

    def test_missing_skill_is_an_error(self):
        code, _, stderr = self.run_main("atomize", str(self.tmp / "nope.md"), "--out", str(self.tmp / "o"))
        self.assertEqual(code, 1)
        self.assertIn("no such file", stderr)
        self.assertEqual(self.calls(), [])

    def test_runs_as_a_script(self):
        out = self.tmp / "out"
        p = subprocess.run([str(ROOT / "scripts" / "skilleval.py"), "atomize", str(SAMPLE),
                            "--out", str(out), "--count", "6"],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r"^atoms: 5 kept, 1 leaks dropped, 2 invalid dropped, cost \$\d+\.\d{4}\n$")
        self.assertTrue(os.access(FAKE, os.X_OK), "tests/fake_claude.py must be executable")


RESULTS_KEYS = ["version", "skill", "skill_sha256", "skill_words", "atoms_file", "atoms_sha256",
                "answerer", "judge", "samples", "cost_usd", "atoms"]


class ProbeTests(FakeClaudeCase):

    def setUp(self):
        super().setUp()
        code, _, stderr = self.run_main("atomize", str(SAMPLE), "--out", str(self.tmp / "atoms"),
                                        "--count", "6")
        self.assertEqual(code, 0, stderr)
        self.atoms_file = self.tmp / "atoms" / "atoms.json"
        self.atoms = skilleval.load_atoms(self.atoms_file)["atoms"]
        self.log.unlink()
        self.results = self.tmp / "results.json"

    def probe(self, *extra, skill=SAMPLE):
        return self.run_main("probe", str(skill), "--atoms", str(self.atoms_file),
                             "--out", str(self.results), *extra)

    def test_writes_results_in_the_contract_format(self):
        code, stdout, stderr = self.probe("--samples", "3")
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.results.read_text())
        self.assertEqual(list(doc), RESULTS_KEYS)
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["skill"], str(SAMPLE))
        self.assertEqual(doc["skill_sha256"], skilleval.sha256_file(SAMPLE))
        self.assertEqual(doc["skill_words"], len(SAMPLE.read_text().split()))
        self.assertEqual(doc["atoms_file"], str(self.atoms_file))
        self.assertEqual(doc["atoms_sha256"], skilleval.sha256_file(self.atoms_file))
        self.assertEqual((doc["answerer"], doc["judge"], doc["samples"]), ("haiku", "sonnet", 3))
        # 5 atoms x 2 arms x 3 samples, one answer and one judge call each
        self.assertEqual(len(self.calls()), 60)
        self.assertAlmostEqual(doc["cost_usd"], 60 * 0.0125)
        self.assertEqual([e["id"] for e in doc["atoms"]], [a["id"] for a in self.atoms])
        strict_outcomes = set()
        for entry in doc["atoms"]:
            with self.subTest(atom=entry["id"]):
                self.assertEqual(list(entry), ["id", "without", "with", "outcome"])
                for arm in ("without", "with"):
                    self.assertEqual(list(entry[arm]), ["answers", "lenient", "strict", "reasons"])
                    for field in entry[arm].values():
                        self.assertEqual(len(field), 3)
                    for a in entry[arm]["answers"]:
                        self.assertTrue(a.startswith(f"[{arm} skill] "), a)
                for mode in ("lenient", "strict"):
                    expected = skilleval.outcome(skilleval.arm_passes(entry["without"][mode]),
                                                 skilleval.arm_passes(entry["with"][mode]))
                    self.assertEqual(entry["outcome"][mode], expected)
                strict_outcomes.add(entry["outcome"]["strict"])
        self.assertGreaterEqual(len(strict_outcomes), 2)
        counts = {o: sum(e["outcome"]["strict"] == o for e in doc["atoms"]) for o in skilleval.OUTCOMES}
        self.assertEqual(stdout.strip(), "probe: 5 atoms, strict: "
                         + ", ".join(f"{n} {o}" for o, n in counts.items()) + ", cost $0.7500")

    def test_arms_differ_only_by_the_skill_text(self):
        code, _, stderr = self.probe()
        self.assertEqual(code, 0, stderr)
        skill_text = SAMPLE.read_text()
        questions = {a["question"] for a in self.atoms}
        answers = [c for c in self.calls() if "--json-schema" not in c["argv"]]
        judges = [c for c in self.calls() if "--json-schema" in c["argv"]]
        self.assertEqual((len(answers), len(judges)), (10, 10))
        systems = {"with": set(), "without": set()}
        for c in answers:
            argv = c["argv"]
            self.assertEqual(argv[argv.index("--model") + 1], "haiku")
            self.assertIn(c["stdin"], questions)
            system = argv[argv.index("--system-prompt") + 1]
            systems["with" if skill_text in system else "without"].add(system)
        self.assertEqual(len(systems["with"]), 1)
        self.assertEqual(len(systems["without"]), 1)
        (with_system,), (without_system,) = systems["with"], systems["without"]
        self.assertTrue(with_system.startswith(without_system))
        self.assertNotIn("Brewing tea", without_system)
        for c in judges:
            argv = c["argv"]
            self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
            self.assertEqual(json.loads(argv[argv.index("--json-schema") + 1]), skilleval.JUDGE_SCHEMA)
            self.assertRegex(c["stdin"], r"(?m)^Question: .+\nExpected answer: .+\nGiven answer: .+$")

    def test_model_flags_are_used(self):
        code, _, stderr = self.probe("--answerer", "small", "--judge", "big")
        self.assertEqual(code, 0, stderr)
        models = [c["argv"][c["argv"].index("--model") + 1] for c in self.calls()]
        self.assertEqual(sorted(set(models)), ["big", "small"])
        doc = json.loads(self.results.read_text())
        self.assertEqual((doc["answerer"], doc["judge"]), ("small", "big"))

    def test_rerun_makes_no_calls_and_costs_nothing(self):
        self.probe("--samples", "3")
        first = json.loads(self.results.read_text())
        before = len(self.calls())
        code, stdout, _ = self.probe("--samples", "3")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls()), before, "a repeated probe must not call the executable")
        self.assertTrue(stdout.strip().endswith("cost $0.0000"), stdout)
        second = json.loads(self.results.read_text())
        self.assertEqual(second["cost_usd"], 0.0)
        self.assertEqual(second["atoms"], first["atoms"])

    def test_more_samples_pay_only_for_new_ones(self):
        self.probe("--samples", "1")
        self.assertEqual(len(self.calls()), 20)
        code, _, _ = self.probe("--samples", "3")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls()), 60)
        self.assertAlmostEqual(json.loads(self.results.read_text())["cost_usd"], 40 * 0.0125)

    def test_an_edited_skill_is_probed_with_its_own_hash(self):
        edited = self.tmp / "edited.md"
        edited.write_text(SAMPLE.read_text().replace("80 °C", "75 °C") + "\nOne more line here.\n")
        code, _, stderr = self.probe(skill=edited)
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.results.read_text())
        self.assertEqual(doc["skill"], str(edited))
        self.assertEqual(doc["skill_sha256"], skilleval.sha256_file(edited))
        self.assertNotEqual(doc["skill_sha256"], skilleval.sha256_file(SAMPLE))
        self.assertEqual(doc["skill_words"], len(SAMPLE.read_text().split()) + 4)
        systems = [c["argv"][c["argv"].index("--system-prompt") + 1] for c in self.calls()
                   if "--json-schema" not in c["argv"]]
        with_systems = {s for s in systems if "<skill>" in s}
        self.assertEqual(len(with_systems), 1)
        self.assertIn(edited.read_text(), with_systems.pop())

    def test_judge_verdict_rejects_missing_and_mistyped_fields(self):
        good = {"lenient": True, "strict": False, "reason": "r"}
        self.assertEqual(skilleval.judge_verdict(good), good)
        for field, bad in (("lenient", None), ("strict", None), ("reason", None),
                           ("lenient", "yes"), ("strict", 1), ("reason", 3)):
            with self.subTest(field=field, bad=bad):
                data = dict(good)
                if bad is None:
                    del data[field]
                else:
                    data[field] = bad
                with self.assertRaisesRegex(skilleval.ModelError, f"no (bool|str) '{field}'"):
                    skilleval.judge_verdict(data)

    def test_model_failure_names_the_atom_and_leaves_out_alone(self):
        for mode, message in (("bad_judge", "judge's reply has no bool 'lenient'"),
                              ("exit", "exited 3")):
            for existing in (True, False):
                with self.subTest(mode=mode, existing=existing):
                    if existing:
                        self.results.write_text("previous results\n")
                    else:
                        self.results.unlink(missing_ok=True)
                    os.environ["FAKE_CLAUDE_MODE"] = mode
                    code, stdout, stderr = self.probe("--cache", str(self.tmp / f"cache-{mode}"))
                    self.assertEqual(code, 1)
                    self.assertEqual(stdout, "")
                    self.assertRegex(stderr, r"^error: atom a\d\d: ")
                    self.assertIn(message, stderr)
                    if existing:
                        self.assertEqual(self.results.read_text(), "previous results\n")
                    else:
                        self.assertFalse(self.results.exists())
                    self.assertEqual(sorted(p.name for p in self.tmp.iterdir() if p.name.startswith(".")), [])

    def test_missing_skill_or_bad_atoms_is_an_error(self):
        code, _, stderr = self.probe(skill=self.tmp / "nope.md")
        self.assertEqual(code, 1)
        self.assertIn("no such file", stderr)
        self.atoms_file.write_text("{nope")
        code, _, stderr = self.probe()
        self.assertEqual(code, 1)
        self.assertIn("not valid JSON", stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.results.exists())

    def test_runs_as_a_script(self):
        p = subprocess.run([str(ROOT / "scripts" / "skilleval.py"), "probe", str(SAMPLE),
                            "--atoms", str(self.atoms_file), "--out", str(self.results)],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r"^probe: 5 atoms, strict: \d+ redundant, \d+ harmful, "
                                   r"\d+ novel, \d+ ineffective, cost \$\d+\.\d{4}\n$")


if __name__ == "__main__":
    unittest.main()
