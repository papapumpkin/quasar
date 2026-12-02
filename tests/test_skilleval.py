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
        self.assertEqual(r, {"text": "", "data": None, "cost_usd": 0.0125, "cached": False})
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


if __name__ == "__main__":
    unittest.main()
